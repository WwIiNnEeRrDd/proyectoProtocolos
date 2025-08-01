from flask import Flask, render_template
import requests
import urllib3
import ipaddress

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

app = Flask(__name__)

ROUTER_IP = "192.168.88.254"
USERNAME = "admin"
PASSWORD = "admin"
HEADERS = {
    "Accept": "application/yang-data+json"
}

def get_restconf_data(endpoint):
    url = f"https://{ROUTER_IP}{endpoint}"
    try:
        response = requests.get(url, auth=(USERNAME, PASSWORD), headers=HEADERS, verify=False, timeout=10)
        if response.status_code == 204:
            return None
        return response.json()
    except Exception as e:
        print(f"Error accediendo a {url}: {e}")
        return None

def traducir_opmode(op_mode: str):
    if op_mode == "ospf-ships-in-the-night":
        return "🟢 Activo"
    elif op_mode:
        return f"🟢 {op_mode.capitalize()}"
    return "🔴 Inactivo"

@app.route("/")
def dashboard():
    interfaces = []
    ospf_instances = []
    ospfv3_neighbors = []
    ospfv3_routes = []
    ospfv2_routes = []
    ospf_status = "🔴 Inactivo"
    ospfv3_status = "🔴 Inactivo"

    data = get_restconf_data("/restconf/data/ietf-interfaces:interfaces")
    if data:
        for intf in data.get("ietf-interfaces:interfaces", {}).get("interface", []):
            ipv4 = ", ".join([f"{a['ip']}/{a['netmask']}" for a in intf.get("ietf-ip:ipv4", {}).get("address", [])]) or "-"
            ipv6 = ", ".join([f"{a['ip']}/{a['prefix-length']}" for a in intf.get("ietf-ip:ipv6", {}).get("address", [])]) or "-"
            interfaces.append({
                "name": intf.get("name", "-"),
                "enabled": intf.get("enabled", False),
                "ipv4": ipv4,
                "ipv6": ipv6
            })

    # Crear diccionario IP → interfaz usando nuevo endpoint ospf-instance
    extra_ip_to_iface = {}
    ospf_state_data = get_restconf_data("/restconf/data/Cisco-IOS-XE-ospf-oper:ospf-oper-data/ospf-state/ospf-instance")
    if ospf_state_data:
        for instance in ospf_state_data.get("Cisco-IOS-XE-ospf-oper:ospf-instance", []):
            for area in instance.get("ospf-area", []):
                for iface in area.get("ospf-interface", []):
                    iface_name = iface.get("name", "-")
                    for ip in [iface.get("dr"), iface.get("bdr")]:
                        if ip:
                            extra_ip_to_iface[ip] = iface_name
                    for n in iface.get("ospf-neighbor", []):
                        if n.get("address"):
                            extra_ip_to_iface[n["address"]] = iface_name

    ospf_data = get_restconf_data("/restconf/data/Cisco-IOS-XE-ospf-oper:ospf-oper-data")
    if ospf_data:
        ospf_root = ospf_data.get("Cisco-IOS-XE-ospf-oper:ospf-oper-data", {})
        ospf_status = traducir_opmode(ospf_root.get("ospf-state", {}).get("op-mode", ""))

        for inst in ospf_root.get("ospfv2-instance", []):
            for area in inst.get("ospfv2-area", []):
                interface_list = []
                interface_lookup = {}
                neighbor_ip_to_interface = {}

                for iface in area.get("ospfv2-interface", []):
                    iface_name = iface.get("name", "-")
                    for key in [iface.get("dr-ip"), iface.get("address"), iface.get("ip-address"), iface.get("link-data")]:
                        if key:
                            try:
                                interface_lookup[int(ipaddress.IPv4Address(key))] = iface_name
                            except:
                                pass
                    for key in [iface.get("dr-ip"), iface.get("address"), iface.get("ip-address")]:
                        if key:
                            neighbor_ip_to_interface[key] = iface_name
                    for n in iface.get("ospfv2-neighbor", []):
                        interface_list.append({
                            "name": iface_name,
                            "state": iface.get("state", "-"),
                            "neighbor_id": n.get("nbr-id", "-"),
                            "neighbor_ip": n.get("address", "-"),
                            "neighbor_state": n.get("state", "-")
                        })

                ospf_instances.append({
                    "protocol": "OSPFv2",
                    "router_id": inst.get("router-id", "-"),
                    "process_id": inst.get("instance-id", "-"),
                    "area_id": area.get("area-id", "-"),
                    "interfaces": interface_list
                })

                for lsa in area.get("ospfv2-lsdb-area", []):
                    if lsa.get("lsa-type") == 1:
                        via = str(ipaddress.IPv4Address(lsa.get("advertising-router", 0)))
                        for link in lsa.get("ospfv2-router-lsa-links", []):
                            if link.get("link-type") == 3:
                                prefix = str(ipaddress.IPv4Address(link.get("link-id")))
                                link_data = link.get("link-data")
                                iface_name = interface_lookup.get(link_data)
                                if not iface_name:
                                    try:
                                        ip_guess = str(ipaddress.IPv4Address(link_data))
                                        iface_name = neighbor_ip_to_interface.get(ip_guess)
                                    except:
                                        pass
                                if not iface_name:
                                    iface_name = neighbor_ip_to_interface.get(via) or extra_ip_to_iface.get(via)
                                if not iface_name:
                                    iface_name = "Desconocida"
                                ospfv2_routes.append({
                                    "prefix": prefix,
                                    "via": via,
                                    "interface": iface_name
                                })

        ospfv2_routes = list({(r["prefix"], r["via"], r["interface"]): r for r in ospfv2_routes}.values())

        for router in ospf_root.get("ospfv3-router", []):
            for afi in router.get("ospfv3-afi", []):
                router_id = str(afi.get("router-id", "-"))
                prefix_to_interface = {}
                neighbor_id_to_interface = {}

                for area in afi.get("ospfv3-area", []):
                    for intf in area.get("ospfv3-intf", []):
                        intf_name = intf.get("name", "-")
                        for nbr in intf.get("ospfv3-nbr", []):
                            neighbor_id_to_interface[nbr.get("nbr-id", "-")] = intf_name
                        for lsa in intf.get("ospfv3-link-scope-lsa", []):
                            adv_router = str(lsa.get("advertising-router", "-"))
                            for prefix in lsa.get("link-lsa", {}).get("prefix", []):
                                p = prefix.get("prefix", "-")
                                prefix_to_interface[(adv_router, p)] = intf_name
                                if adv_router == router_id:
                                    ospfv3_routes.append({
                                        "prefix": p,
                                        "via": router_id,
                                        "interface": intf_name
                                    })
                        if intf.get("ospfv3-nbr"):
                            ospfv3_status = "🟢 Activo"
                        for n in intf.get("ospfv3-nbr", []):
                            ospfv3_neighbors.append({
                                "neighbor_id": n.get("nbr-id", "-"),
                                "priority": "-",
                                "state": n.get("nbr-state", "-"),
                                "dead_time": n.get("dead-timer", "-"),
                                "interface_id": "-",
                                "interface": intf_name
                            })

                    for lsa in area.get("ospfv3-area-scope-lsa", []):
                        if lsa.get("lsa-type") == 8201:
                            prefix_lsa = lsa.get("prefix-lsa", {})
                            adv_router = str(prefix_lsa.get("ref-adv-rtr", "-"))
                            for prefix in prefix_lsa.get("prefix", []):
                                p = prefix.get("prefix", "-")
                                iface = prefix_to_interface.get((adv_router, p)) or neighbor_id_to_interface.get(adv_router)
                                ospfv3_routes.append({
                                    "prefix": p,
                                    "via": adv_router,
                                    "interface": iface if iface else "Desconocida"
                                })

    ospfv3_routes = list({(r["prefix"], r["interface"]): r for r in ospfv3_routes}.values())

    return render_template("dashboard.html",
                           interfaces=interfaces,
                           ospf_status=ospf_status,
                           ospfv3_status=ospfv3_status,
                           ospf_instances=ospf_instances,
                           ospfv3_neighbors=ospfv3_neighbors,
                           ospfv3_routes=ospfv3_routes,
                           ospfv2_routes=ospfv2_routes)

if __name__ == "__main__":
    app.run(debug=True)
