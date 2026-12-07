import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oui
import routeros_api


class ScriptedSocket:
    def __init__(self, replies):
        self.replies = replies
        self.sent = []
        self.incoming = b""

    def sendall(self, payload):
        self.sent.append(payload)
        if self.replies:
            self.incoming += self.replies.pop(0)

    def recv(self, size):
        if not self.incoming:
            return b""
        chunk, self.incoming = self.incoming[:size], self.incoming[size:]
        return chunk

    def settimeout(self, _timeout):
        return None

    def close(self):
        return None


def sentence(*words):
    return routeros_api.encode_sentence(words)


class OuiTests(unittest.TestCase):
    def test_vendor_labels(self):
        self.assertEqual(oui.vendor_for("88:3F:D3:39:19:6D"), "Huawei")
        self.assertEqual(oui.vendor_for("d0-ea-11-e8-2c-7e"), "MikroTik")
        self.assertEqual(oui.vendor_for("10:AF:1B:25:28:E2"), "")
        self.assertEqual(oui.vendor_for(""), "")

    def test_private_mac(self):
        self.assertEqual(oui.vendor_for("3A:11:22:33:44:55"), "Private MAC")
        self.assertEqual(oui.vendor_for("A2:99:88:77:66:55"), "Private MAC")
        self.assertNotEqual(oui.vendor_for("A8:99:88:77:66:55"), "Private MAC")


class RouterOsApiTests(unittest.TestCase):
    def test_drop_duration_uses_start_and_end(self):
        from datetime import datetime, timedelta

        start = datetime(2026, 10, 16, 8, 0, 0)
        end = start + timedelta(minutes=18, seconds=5)
        self.assertEqual(routeros_api.duration_label(start, end, end), "18m 5s")
        ongoing = routeros_api.health_event("ether1", "No carrier on the WAN port", start, None, start + timedelta(minutes=42))
        self.assertTrue(ongoing["open"])
        self.assertEqual(ongoing["duration"], "42m")
        self.assertIsNone(ongoing["endedAt"])

    def test_health_trend_opens_on_live_time(self):
        health = routeros_api.sample_health()
        self.assertEqual(len(health["trend"]), 12)
        self.assertEqual(len(health["trends"]["days"]), 7)
        self.assertEqual(len(health["trends"]["weeks"]), 8)
        self.assertEqual(len(health["trends"]["month"]), 30)
        self.assertEqual(len(health["trends"]["year"]), 12)
        self.assertGreater(sum(point["minutes"] for point in health["trend"]), 0)

    def test_sample_is_labeled_and_not_a_live_check(self):
        sample = routeros_api.sample_router("Tower")
        self.assertTrue(sample["sample"])
        self.assertEqual(sample["identity"], "Tower")
        self.assertGreater(len(sample["interfaces"]), 0)
        self.assertNotIn("password", sample)


    def test_password_round_trip(self):
        sealed = routeros_api.seal_password("Abcdefghijk123")
        self.assertNotIn("Abcdefghijk123", sealed)
        self.assertEqual(routeros_api.open_password(sealed), "Abcdefghijk123")

    def test_read_uses_login_and_prints_running_state(self):
        sock = ScriptedSocket(
            [
                sentence("!done"),
                sentence("!re", "=name=Tower") + sentence("!done"),
                sentence(
                    "!re",
                    "=version=7.16",
                    "=uptime=1d2h",
                    "=cpu-load=4",
                    "=board-name=hAP",
                    "=free-memory=1048576",
                    "=total-memory=2097152",
                )
                + sentence("!done"),
                sentence(
                    "!re",
                    "=name=isp-centric",
                    "=type=wg",
                    "=running=true",
                    "=disabled=false",
                    "=rx-byte=10",
                    "=tx-byte=20",
                )
                + sentence(
                    "!re",
                    "=name=<pppoe-0703198299>",
                    "=type=pppoe-in",
                    "=dynamic=true",
                    "=running=true",
                    "=disabled=false",
                    "=rx-byte=1",
                    "=tx-byte=1",
                )
                + sentence("!done"),
                sentence("!trap", "=message=no such command") + sentence("!done"),
                sentence("!re") + sentence("!done"),
            ]
        )

        def opener(_address, timeout):
            self.assertEqual(timeout, 4)
            return sock

        live = routeros_api.read_router("10.88.0.2", "secret-password", opener=opener)
        self.assertTrue(live["reachable"])
        self.assertEqual(live["identity"], "Tower")
        self.assertEqual(live["uptime"], "1d2h")
        self.assertEqual(live["cpuLoad"], "4")
        self.assertEqual(live["freeMemory"], "1 MB")
        self.assertEqual(live["interfaces"][0]["name"], "isp-centric")
        self.assertTrue(live["interfaces"][0]["running"])
        self.assertEqual(len(live["interfaces"]), 1)
        self.assertEqual(live["interfaceCount"], 1)
        self.assertIsNone(live["hotspotActive"])
        self.assertEqual(live["pppoeActive"], 1)
        self.assertNotIn(b"secret-password", b"".join(sock.sent[1:]))
        self.assertIn(b"/system/resource/print", sock.sent[2])

    def test_read_router_ports_skips_resource_and_sessions(self):
        sock = ScriptedSocket(
            [
                sentence("!done"),
                sentence(
                    "!re",
                    "=name=ether1",
                    "=type=ether",
                    "=running=true",
                    "=disabled=false",
                    "=comment=WAN",
                    "=rx-byte=10",
                    "=tx-byte=20",
                )
                + sentence("!done"),
            ]
        )
        live = routeros_api.read_router_ports("10.88.0.2", "secret-password", opener=lambda _address, _timeout: sock)
        self.assertTrue(live["reachable"])
        self.assertEqual(live["interfaces"][0]["name"], "ether1")
        self.assertEqual(live["interfaceCount"], 1)
        self.assertNotIn("identity", live)
        self.assertNotIn("cpuLoad", live)
        sent = b"".join(sock.sent)
        self.assertIn(b"/interface/print", sent)
        self.assertNotIn(b"/system/resource/print", sent)
        self.assertNotIn(b"/ip/hotspot/active/print", sent)

    def test_empty_reply_counts_as_zero_sessions(self):
        sock = ScriptedSocket(
            [
                sentence("!done"),
                sentence("!re", "=name=Tower") + sentence("!done"),
                sentence("!re", "=cpu-load=1", "=free-memory=80179200", "=total-memory=134217728") + sentence("!done"),
                sentence("!done"),
                sentence("!empty") + sentence("!done"),
                sentence("!empty") + sentence("!done"),
            ]
        )
        live = routeros_api.read_router("10.88.0.2", "secret-password", opener=lambda _address, _timeout: sock)
        self.assertEqual(live["hotspotActive"], 0)
        self.assertEqual(live["pppoeActive"], 0)
        self.assertEqual(live["freeMemory"], "76.5 MB")
        self.assertEqual(live["totalMemory"], "128 MB")

    def test_idle_bridge_ports_are_not_outages(self):
        self.assertIsNone(routeros_api.interface_outage({"name": "ether4", "running": False, "disabled": False, "slave": True, "type": "ether"}))
        self.assertIsNone(routeros_api.interface_outage({"name": "lo", "running": False, "disabled": False, "slave": False, "type": "loopback"}))
        self.assertEqual(
            routeros_api.interface_outage({"name": "ether1", "running": False, "disabled": False, "slave": False, "type": "ether"}),
            "ether1 link down",
        )
        labeled = routeros_api.label_port_roles(
            [{"name": "ether1", "comment": ""}, {"name": "ether2", "comment": "kept"}],
            {"ether1": ["wan"], "ether2": ["hotspot", "pppoe"]},
        )
        self.assertEqual(labeled[0]["comment"], "WAN")
        self.assertEqual(labeled[1]["comment"], "kept")

    def test_setup_reads_wifi_users_and_services(self):
        sock = ScriptedSocket(
            [
                sentence("!done"),
                sentence("!re", "=name=Tower") + sentence("!done"),
                sentence("!re", "=servers=1.1.1.1,8.8.8.8") + sentence("!done"),
                sentence("!re", "=name=winbox", "=port=8291", "=disabled=false") + sentence("!done"),
                sentence("!re", "=name=admin", "=group=full", "=disabled=false") + sentence("!done"),
                sentence("!re", "=name=wifi1", "=disabled=false", "=configuration.ssid=Office", "=security=default") + sentence("!done"),
                sentence("!re", "=name=default", "=passphrase=Office1234") + sentence("!done"),
                sentence("!trap", "=message=no such command") + sentence("!done"),
                sentence("!done"),
                sentence("!re", "=enabled=true") + sentence("!done"),
            ]
        )

        def opener(_address, timeout):
            self.assertEqual(timeout, 4)
            return sock

        setup = routeros_api.read_setup("10.88.0.2", "secret-password", opener=opener)
        self.assertEqual(setup["identity"], "Tower")
        self.assertEqual(setup["dns"], "1.1.1.1,8.8.8.8")
        self.assertEqual(setup["services"][0]["name"], "winbox")
        self.assertFalse(setup["services"][0]["disabled"])
        self.assertEqual(setup["users"][0]["name"], "admin")
        self.assertEqual(setup["wifi"][0]["ssid"], "Office")
        self.assertEqual(setup["wifi"][0]["password"], "Office1234")
        self.assertTrue(setup["wifi"][0]["passwordVisible"])
        self.assertFalse(setup["wifi"][0]["disabled"])
        self.assertTrue(setup["ntpEnabled"])
        self.assertNotIn("secret-password", setup["wifi"][0]["password"])

    def test_link_up_without_a_ping_is_unhealthy(self):
        self.assertEqual(routeros_api.classify_uplink({"running": "true", "disabled": "false"}, [{"received": "0"}]), "unhealthy")
        self.assertEqual(routeros_api.classify_uplink({"running": "true", "disabled": "false"}, [{"received": "1"}]), "healthy")
        self.assertEqual(routeros_api.classify_uplink({"running": "false", "disabled": "false"}, []), "unreachable")

    def test_planned_dhcp_route_is_not_proof_of_a_default_route(self):
        self.assertFalse(routeros_api.default_route_ok([], "ether2"))
        self.assertFalse(
            routeros_api.default_route_ok(
                [{"dst-address": "0.0.0.0/0", "distance": "1", "gateway": "1.2.3.4", "immediate-gw": "1.2.3.4%ether1"}],
                "ether2",
            )
        )
        self.assertTrue(
            routeros_api.default_route_ok(
                [{"dst-address": "0.0.0.0/0", "distance": "1", "gateway": "1.2.3.4", "immediate-gw": "1.2.3.4%ether2", "active": "true"}],
                "ether2",
            )
        )

    def test_apply_checks_the_route_on_the_router(self):
        def done(*words):
            return sentence("!re", *words) + sentence("!done")

        sock = ScriptedSocket(
            [
                sentence("!done"),
                done("=interface=ether2", "=.id=*1"),
                sentence("!done"),
                sentence("!done"),
                sentence("!done"),
                done("=name=Tower"),
                done("=name=ether2", "=running=true"),
                sentence("!done"),
                done("=comment=isp-centric-wan-nat-ether2", "=disabled=false"),
                done("=received=0"),
            ]
        )

        def opener(_address, timeout):
            self.assertEqual(timeout, 4)
            return sock

        report = routeros_api.apply_uplink_plan(
            "10.88.0.5",
            "secret-password",
            [
                {"kind": "dhcp-distance", "interface": "ether2", "distance": 1, "addDefaultRoute": True},
                {"kind": "nat", "interface": "ether2", "enabled": True},
                {"kind": "preserve-management", "interface": "isp-centric"},
            ],
            opener=opener,
        )
        self.assertTrue(report["applied"])
        self.assertTrue(report["gatewayOk"])
        self.assertTrue(report["natOk"])
        self.assertFalse(report["routeOk"])
        self.assertFalse(report["internetOk"])
        self.assertNotIn(b"secret-password", b"".join(sock.sent[1:]))

    def test_hotspot_switch_writes_without_a_script(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,
                sentence("!re", "=name=ether3", "=type=ether", "=comment=Hotspot") + done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
            ]
        )
        report = routeros_api.apply_hotspot_access("10.88.0.5", "secret-password", False, opener=lambda _address, _timeout: sock)
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/firewall/filter/add", sent)
        self.assertIn(b"isp-centric-hotspot-block", sent)
        self.assertNotIn(b"/system/script", sent)

    def test_port_choice_is_written_without_a_script(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,
                sentence("!re", "=.id=*1", "=name=ether1", "=type=ether") + done,
                done,
                done,
                done,
                done,
            ]
        )
        report = routeros_api.apply_port_uses(
            "10.88.0.5",
            "secret-password",
            {"ether1": ["wan"]},
            opener=lambda _address, _timeout: sock,
        )
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/dhcp-client/add", sent)
        self.assertIn(b"=comment=WAN", sent)
        self.assertNotIn(b"/system/script", sent)
        self.assertNotIn(b"secret-password", b"".join(sock.sent[1:]))

    def test_pppoe_enforcement_writes_firewall_without_a_script(self):
        message = routeros_api.router_change_message(routeros_api.RouterError("not enough permissions (9)"))
        self.assertIn("cannot change them", message)
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,
                sentence("!re", "=name=ether2", "=type=ether", "=comment=PPPoE") + done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
                done,
            ]
        )
        report = routeros_api.apply_pppoe_enforcement("10.88.0.5", "secret-password", True, opener=lambda _address, _timeout: sock)
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"pppoe-subscribed", sent)
        self.assertIn(b"dns-server=10.10.0.1", sent)
        self.assertIn(b"dst-port=53", sent)
        self.assertIn(b"in-interface=all-ppp", sent)
        self.assertIn(b"out-interface=all-ppp", sent)
        self.assertIn(b"dst-address-list=pppoe-suspended", sent)
        self.assertIn(b"dst-address-list=pppoe-expired", sent)
        self.assertIn(b"/ip/firewall/nat/add", sent)
        self.assertIn(b"to-ports=8790", sent)
        self.assertIn(b"/ip/firewall/connection/print", sent)
        self.assertIn(b"/ipv6/firewall/filter/add", sent)
        self.assertIn(b"/interface/pppoe-server/server/add", sent)
        self.assertIn(b"=keepalive-timeout=60", sent)
        self.assertIn(b"in-interface=ether2", sent)
        self.assertNotIn(b"/system/script", sent)
        self.assertNotIn(b"secret-password", b"".join(sock.sent[1:]))

    def test_pppoe_port_skips_the_wan_interface(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,
                sentence("!re", "=name=ether1", "=type=ether") + sentence("!re", "=name=ether2", "=type=ether") + done,
                sentence("!re", "=.id=*9", "=interface=ether1", "=service-name=pppoe") + done,
                sentence("!re", "=interface=ether1", "=list=WAN") + sentence("!re", "=interface=bridge", "=list=LAN") + done,
                sentence("!re", "=interface=ether1") + done,
                done,
            ]
            + [done] * 50
        )
        report = routeros_api.apply_pppoe_enforcement("10.88.0.5", "secret-password", True, opener=lambda _address, _timeout: sock)
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/interface/pppoe-server/server/set", sent)
        self.assertIn(b"=interface=ether2", sent)

    def test_pppoe_port_honors_the_configured_access_interface(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,
                sentence("!re", "=name=ether1", "=type=ether") + sentence("!re", "=name=ether5", "=type=ether") + done,
                sentence("!re", "=.id=*9", "=interface=ether1", "=service-name=pppoe") + done,
                sentence("!re", "=interface=ether1", "=list=WAN") + done,
                sentence("!re", "=interface=ether1") + done,
                done,
            ]
            + [done] * 50
        )
        report = routeros_api.apply_pppoe_enforcement(
            "10.88.0.5", "secret-password", True, access="ether5", opener=lambda _address, _timeout: sock
        )
        self.assertTrue(report["applied"])
        self.assertIn(b"=interface=ether5", b"".join(sock.sent))

    def test_live_sessions_reads_devices_from_the_router(self):
        sock = ScriptedSocket(
            [
                sentence("!done"),
                sentence(
                    "!re",
                    "=name=<pppoe-user1>",
                    "=user=user1",
                    "=interface=ether3",
                    "=remote-address=8C:44:BB:2F:AA:E8",
                    "=uptime=18m29s",
                    "=dynamic=true",
                    "=running=true",
                )
                + sentence("!re", "=name=<pppoe-other>", "=user=other", "=remote-address=AA:BB:CC:DD:EE:FF", "=dynamic=true")
                + sentence("!done"),
                sentence("!re", "=name=user1", "=caller-id=8C:44:BB:2F:AA:E8", "=address=10.10.0.2", "=uptime=18m29s") + sentence("!done"),
                sentence("!re", "=name=<pppoe-user1>", "=rx-byte=2704487", "=tx-byte=25497108")
                + sentence("!re", "=name=ether1", "=rx-byte=9", "=tx-byte=9")
                + sentence("!done"),
            ]
        )
        sessions = routeros_api.live_sessions("10.88.0.2", "secret-password", "user1", opener=lambda _address, _timeout: sock)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["mac"], "8C:44:BB:2F:AA:E8")
        self.assertEqual(sessions[0]["ip"], "10.10.0.2")
        self.assertEqual(sessions[0]["interface"], "ether3")
        self.assertEqual(sessions[0]["uptime"], "18m29s")
        self.assertEqual(sessions[0]["seconds"], 18 * 60 + 29)
        self.assertEqual(sessions[0]["bytesIn"], 2704487)
        self.assertEqual(sessions[0]["bytesOut"], 25497108)

    def test_live_sessions_falls_back_to_active_rows(self):
        sock = ScriptedSocket(
            [
                sentence("!done"),
                sentence("!done"),
                sentence("!re", "=name=user1", "=caller-id=8c:44:bb:2f:aa:e8", "=address=10.10.0.2", "=uptime=5s") + sentence("!done"),
                sentence("!done"),
            ]
        )
        sessions = routeros_api.live_sessions("10.88.0.2", "secret-password", "user1", opener=lambda _address, _timeout: sock)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["mac"], "8c:44:bb:2f:aa:e8")
        self.assertEqual(sessions[0]["seconds"], 5)
        self.assertEqual(sessions[0]["bytesIn"], 0)
        self.assertEqual(routeros_api.norm_mac("8c-44-bb-2f-aa-e8"), routeros_api.norm_mac("8C:44:BB:2F:AA:E8"))

    def test_subscriber_access_port_prefers_cpe_bridge_port(self):
        hosts = [
            {"mac-address": "AA:BB:CC:DD:EE:01", "on-interface": "ether5"},
            {"mac-address": "CC:2D:21:B9:A2:BF", "on-interface": "ether2"},
        ]
        self.assertEqual(
            routeros_api.subscriber_access_port(hosts, "CC:2D:21:B9:A2:BF", "bridge"),
            "ether2",
        )
        self.assertEqual(routeros_api.subscriber_access_port(hosts, "", "bridge"), "")
        self.assertEqual(routeros_api.subscriber_access_port(hosts, "", "ether3"), "ether3")
        self.assertTrue(routeros_api.is_bridge_interface("bridge1"))
        self.assertFalse(routeros_api.is_bridge_interface("ether2"))

    def test_lan_gadgets_does_not_attribute_whole_bridge_to_one_session(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,
                # ARP: CPE + hotspot guest both appear on the bridge
                sentence(
                    "!re",
                    "=mac-address=CC:2D:21:B9:A2:BF",
                    "=address=10.10.0.240",
                    "=interface=bridge",
                    "=complete=true",
                )
                + sentence(
                    "!re",
                    "=mac-address=18:60:24:F4:68:F6",
                    "=address=192.168.88.249",
                    "=interface=bridge",
                    "=complete=true",
                )
                + sentence(
                    "!re",
                    "=mac-address=50:0F:F5:F8:7C:A8",
                    "=address=10.10.0.250",
                    "=interface=bridge",
                    "=complete=true",
                )
                + done,
                done,  # dhcp leases
                # Bridge hosts: CPE on ether2, hotspot guest on ether3
                sentence(
                    "!re",
                    "=mac-address=CC:2D:21:B9:A2:BF",
                    "=on-interface=ether2",
                )
                + sentence(
                    "!re",
                    "=mac-address=18:60:24:F4:68:F6",
                    "=on-interface=ether3",
                )
                + sentence(
                    "!re",
                    "=mac-address=50:0F:F5:F8:7C:A8",
                    "=on-interface=ether2",
                )
                + done,
                done,  # hotspot hosts
                done,  # hotspot active
                done,  # caps-man registrations
                done,  # wireless registrations
                done,  # dns static
                done,  # firewall connections
            ]
        )
        gadgets = routeros_api.lan_gadgets(
            "10.88.0.2",
            "secret-password",
            "bridge",
            peer_mac="CC:2D:21:B9:A2:BF",
            opener=lambda _address, _timeout: sock,
        )
        macs = {routeros_api.norm_mac(item["mac"]) for item in gadgets}
        self.assertIn(routeros_api.norm_mac("CC:2D:21:B9:A2:BF"), macs)
        self.assertIn(routeros_api.norm_mac("50:0F:F5:F8:7C:A8"), macs)
        self.assertNotIn(routeros_api.norm_mac("18:60:24:F4:68:F6"), macs)

    def test_lan_gadgets_names_and_tracks_ip_gadgets(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,  # login
                sentence(
                    "!re",
                    "=mac-address=88:3F:D3:39:19:6D",
                    "=address=10.10.0.241",
                    "=interface=ether2",
                    "=complete=true",
                )
                + done,
                sentence(
                    "!re",
                    "=mac-address=88:3F:D3:39:19:6D",
                    "=address=10.10.0.241",
                    "=host-name=Amina-Phone",
                    "=status=bound",
                )
                + sentence(
                    "!re",
                    "=mac-address=D0:EA:11:E8:2C:7E",
                    "=address=10.10.0.242",
                    "=status=bound",
                )
                + done,
                sentence("!re", "=mac-address=D0:EA:11:E8:2C:7E", "=on-interface=ether2") + done,
                done,  # hotspot hosts
                done,  # hotspot active
                done,  # caps-man registrations
                done,  # wireless registrations
                sentence("!re", "=name=ap.upstairs", "=address=10.10.0.242") + done,  # dns static
                sentence(
                    "!re",
                    "=src-address=10.10.0.241:51100",
                    "=dst-address=142.250.72.14:443",
                    "=orig-bytes=2000",
                    "=repl-bytes=90000",
                    "=orig-rate=8000",
                    "=repl-rate=1.2Mbps",
                )
                + sentence(
                    "!re",
                    "=src-address=203.0.113.9:53",
                    "=dst-address=10.10.0.242:5353",
                    "=orig-bytes=400",
                    "=repl-bytes=16",
                    "=orig-rate=0",
                    "=repl-rate=0",
                )
                + done,
            ]
        )
        gadgets = routeros_api.lan_gadgets(
            "10.88.0.2",
            "secret-password",
            "ether2",
            opener=lambda _address, _timeout: sock,
        )
        by_mac = {routeros_api.norm_mac(item["mac"]): item for item in gadgets}
        phone = by_mac["883FD339196D"]
        self.assertEqual(phone["name"], "Amina-Phone")
        self.assertEqual(phone["bytesIn"], 2000)
        self.assertEqual(phone["bytesOut"], 90000)
        self.assertEqual(phone["upBps"], 8000)
        self.assertEqual(phone["downBps"], 1200000)
        ap = by_mac["D0EA11E82C7E"]
        self.assertEqual(ap["name"], "ap.upstairs")
        self.assertEqual(ap["bytesOut"], 400)
        self.assertEqual(ap["bytesIn"], 16)
        self.assertTrue(ap["online"])

    def test_lan_gadgets_skips_connection_read_without_gadget_ips(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,  # login
                done,  # arp — nothing learned
                done,  # leases
                sentence("!re", "=mac-address=D0:EA:11:E8:2C:7E", "=on-interface=ether2") + done,
                sentence("!re", "=mac-address=D0:EA:11:E8:2C:7E", "=uptime=2m") + done,  # hotspot hosts
                done,  # hotspot active
                done,  # caps-man registrations
                done,  # wireless registrations
            ]
        )
        gadgets = routeros_api.lan_gadgets(
            "10.88.0.2",
            "secret-password",
            "ether2",
            opener=lambda _address, _timeout: sock,
        )
        self.assertEqual(len(gadgets), 1)
        self.assertEqual(gadgets[0]["via"], "hotspot")
        self.assertEqual(gadgets[0]["ip"], "")
        sent = b"".join(sock.sent)
        self.assertNotIn(b"/ip/dns/static/print", sent)
        self.assertNotIn(b"/ip/firewall/connection/print", sent)

    def test_lan_gadgets_drops_mac_only_cpe_interfaces(self):
        # A NAT'd CPE's secondary radio/LAN MACs show in the bridge host
        # table on its port — with no IP or endpoint sighting they are
        # infrastructure, not customer gadgets.
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,  # login
                sentence(
                    "!re",
                    "=mac-address=11:22:33:44:55:66",
                    "=address=10.10.0.51",
                    "=interface=ether2",
                    "=complete=true",
                )
                + done,  # arp
                done,  # leases
                sentence("!re", "=mac-address=88:3F:D3:39:19:AE", "=on-interface=ether2")
                + sentence("!re", "=mac-address=88:3F:D3:39:19:6D", "=on-interface=ether2")
                + sentence("!re", "=mac-address=88:3F:D3:39:19:EF", "=on-interface=ether2")
                + sentence("!re", "=mac-address=10:AF:1B:25:28:E2", "=on-interface=ether2")
                + sentence("!re", "=mac-address=11:22:33:44:55:66", "=on-interface=ether2")
                + sentence("!re", "=mac-address=CC:2D:21:B9:A2:BF", "=on-interface=ether2", "=local=true")
                + done,  # bridge hosts
                done,  # hotspot hosts
                done,  # hotspot active
                done,  # caps-man registrations
                done,  # wireless registrations
                done,  # dns static
                done,  # firewall connections
            ]
        )
        gadgets = routeros_api.lan_gadgets(
            "10.88.0.2",
            "secret-password",
            "ether2",
            opener=lambda _address, _timeout: sock,
        )
        self.assertEqual([item["mac"] for item in gadgets], ["11:22:33:44:55:66"])
        self.assertTrue(gadgets[0]["online"])

    def test_lan_gadgets_refuses_unresolved_bridge_scope(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,
                sentence(
                    "!re",
                    "=mac-address=18:60:24:F4:68:F6",
                    "=address=192.168.88.249",
                    "=interface=bridge",
                    "=complete=true",
                )
                + done,
                done,
                done,  # no bridge host for the dialing CPE
                done,
                done,
            ]
        )
        gadgets = routeros_api.lan_gadgets(
            "10.88.0.2",
            "secret-password",
            "bridge",
            peer_mac="CC:2D:21:B9:A2:BF",
            opener=lambda _address, _timeout: sock,
        )
        self.assertEqual(gadgets, [])

    def test_lan_gadgets_merges_wireless_registrations(self):
        done = sentence("!done")
        sock = ScriptedSocket(
            [
                done,  # login
                done,  # arp — nothing learned at L3
                done,  # leases
                sentence("!re", "=mac-address=88:3F:D3:38:F2:EF", "=on-interface=ether2") + done,
                done,  # hotspot hosts
                done,  # hotspot active
                sentence(  # caps-man registrations
                    "!re",
                    "=mac-address=88:3F:D3:38:F2:EF",
                    "=interface=cap-2floor",
                    "=bytes=90000,2000",
                    "=uptime=1h30m",
                    "=last-ip=192.168.8.55",
                )
                + sentence(  # another customer's client — must be ignored
                    "!re",
                    "=mac-address=AA:BB:CC:DD:EE:FF",
                    "=bytes=1,2",
                    "=uptime=5m",
                )
                + done,
                done,  # wireless registrations
                sentence("!re", "=name=amina-phone", "=address=192.168.8.55") + done,  # dns static
                done,  # firewall connections
            ]
        )
        gadgets = routeros_api.lan_gadgets(
            "10.88.0.2",
            "secret-password",
            "ether2",
            opener=lambda _address, _timeout: sock,
        )
        self.assertEqual(len(gadgets), 1)
        gadget = gadgets[0]
        self.assertEqual(gadget["ip"], "192.168.8.55")
        self.assertEqual(gadget["name"], "amina-phone")
        self.assertEqual(gadget["bytesOut"], 90000)
        self.assertEqual(gadget["bytesIn"], 2000)
        self.assertEqual(gadget["seconds"], 5400)
        self.assertTrue(gadget["online"])
        self.assertEqual(gadget["via"], "wifi")

    def test_hotspot_hosts_lists_connected_unpaid_devices(self):
        sock = ScriptedSocket(
            [
                sentence("!done"),
                sentence(
                    "!re",
                    "=mac-address=AA:BB:CC:DD:EE:FF",
                    "=address=10.5.50.10",
                    "=authorized=false",
                    "=bypassed=false",
                    "=uptime=4m12s",
                    "=idle-time=9s",
                    "=bytes-in=1204",
                    "=bytes-out=340",
                )
                + sentence("!re", "=mac-address=11:22:33:44:55:66", "=address=10.5.50.11", "=authorized=true")
                + sentence("!re", "=mac-address=99:88:77:66:55:44", "=address=10.5.50.12", "=authorized=false")
                + sentence("!done"),
            ]
        )
        hosts = routeros_api.hotspot_hosts(
            "10.88.0.5", "secret-password", macs=["aa:bb:cc:dd:ee:ff", "11:22:33:44:55:66"],
            opener=lambda _address, _timeout: sock,
        )
        self.assertEqual(len(hosts), 2)
        self.assertEqual(hosts[0]["mac"], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(hosts[0]["ip"], "10.5.50.10")
        self.assertFalse(hosts[0]["authorized"])
        self.assertTrue(hosts[1]["authorized"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/hotspot/host/print", sent)

    def test_a_selection_script_runs_and_is_removed(self):
        self.assertFalse(routeros_api.script_is_allowed("{ /system reboot; }"))
        source = "{\n# ISP CENTRIC port setup.\n/interface set [find where name=\"ether2\"] comment=\"LAN\";\n}"
        self.assertTrue(routeros_api.script_is_allowed(source))
        sock = ScriptedSocket(
            [
                sentence("!done"),
                sentence("!done"),
                sentence("!done", "=ret=*1"),
                sentence("!done"),
                sentence("!done"),
            ]
        )
        report = routeros_api.run_script("10.88.0.5", "secret-password", source, opener=lambda _address, _timeout: sock)
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/system/script/run", sent)
        self.assertIn(b"/system/script/remove", sent)
        self.assertNotIn(b"secret-password", b"".join(sock.sent[1:]))

    def inspect_replies(self, accept):
        done = sentence("!done")
        rp = routeros_api
        return [
            done,
            sentence("!re", "=.id=*1", "=service-name=pppoe", "=disabled=false") + done,
            sentence("!re", "=.id=*2", f"=comment={rp.PPPOE_DROP_PPP}")
            + sentence("!re", "=.id=*3", f"=comment={rp.PPPOE_ALLOW}")
            + done,
            sentence("!re", "=.id=*4", "=chain=dstnat", "=action=dst-nat", "=disabled=false", f"=comment={rp.PPPOE_PORTAL_NAT_SUS}")
            + sentence("!re", "=.id=*5", "=chain=dstnat", "=action=dst-nat", "=disabled=false", f"=comment={rp.PPPOE_PORTAL_NAT_EXP}")
            + sentence("!re", "=.id=*7", "=chain=srcnat", "=action=netmap", "=to-addresses=10.89.5.0/24", f"=comment={rp.PORTAL_NAT_SKIP}")
            + done,
            done,
            sentence("!re", "=.id=*6", "=address=10.88.0.1", "=service=ppp") + done,
            sentence("!re", f"=accept={accept}", "=port=3799") + done,
            done,
            done,
        ]

    def test_inspect_reads_routeros7_boolean_incoming_accept(self):
        for accept in ("true", "yes"):
            sock = ScriptedSocket(self.inspect_replies(accept))
            state = routeros_api.inspect_access(
                "10.88.0.5", "secret-password", radius_address="10.88.0.1", opener=lambda _address, _timeout: sock
            )
            self.assertTrue(state["pppoe"], accept)
            self.assertEqual(state["pppoe_missing"], [])
            self.assertFalse(state["read_failed"])

    def test_inspect_wants_the_portal_netmap(self):
        replies = self.inspect_replies("true")
        replies[3] = replies[3].replace(b"=action=netmap", b"=action=accept")
        sock = ScriptedSocket(replies)
        state = routeros_api.inspect_access(
            "10.88.0.5", "secret-password", radius_address="10.88.0.1", opener=lambda _address, _timeout: sock
        )
        self.assertEqual(state["pppoe_missing"], ["portal-map"])

    def test_wireguard_peers_own_only_their_portal_block(self):
        import wg_host

        lines = "\n".join(wg_host.peer_lines([("key-a", "10.88.0.2"), ("key-b", "10.88.0.3")]))
        self.assertIn("AllowedIPs = 10.88.0.2/32, 10.89.2.0/24", lines)
        self.assertIn("AllowedIPs = 10.88.0.3/32, 10.89.3.0/24", lines)
        self.assertNotIn("10.10.0.0/24", lines)

    def test_portal_map_round_trip(self):
        self.assertEqual(routeros_api.portal_map_network("10.88.0.5"), "10.89.5.0/24")
        self.assertIsNone(routeros_api.portal_map_network("192.168.1.5"))
        self.assertEqual(routeros_api.portal_map_client("10.89.5.37"), ("10.88.0.5", 37))
        self.assertIsNone(routeros_api.portal_map_client("10.10.0.37"))
        self.assertIsNone(routeros_api.portal_map_client("10.89.0.37"))

    def test_inspect_reports_what_is_missing(self):
        sock = ScriptedSocket(self.inspect_replies("false"))
        state = routeros_api.inspect_access(
            "10.88.0.5", "secret-password", radius_address="10.88.0.1", opener=lambda _address, _timeout: sock
        )
        self.assertFalse(state["pppoe"])
        self.assertEqual(state["pppoe_missing"], ["radius-incoming"])

    def test_enforcement_heal_keeps_live_sessions_and_connections(self):
        done = sentence("!done")
        replies = [done, sentence("!re", "=name=ether2", "=type=ether", "=comment=PPPoE") + done] + [done] * 60
        sock = ScriptedSocket(list(replies))
        routeros_api.apply_pppoe_enforcement("10.88.0.5", "secret-password", True, heal=True, opener=lambda _address, _timeout: sock)
        healed = b"".join(sock.sent)
        self.assertIn(b"isp-centric-pppoe-allow", healed)
        self.assertNotIn(b"/ppp/active/", healed)
        self.assertNotIn(b"/ip/firewall/connection/", healed)
        sock = ScriptedSocket(list(replies))
        routeros_api.apply_pppoe_enforcement("10.88.0.5", "secret-password", True, opener=lambda _address, _timeout: sock)
        explicit = b"".join(sock.sent)
        self.assertIn(b"/ppp/active/print", explicit)
        self.assertIn(b"/ip/firewall/connection/print", explicit)

    def test_heal_leaves_live_server_and_present_rules_alone(self):
        rp = routeros_api
        done = sentence("!done")
        filters = b"".join(
            sentence("!re", f"=.id=*{index + 10}", "=chain=forward", f"=comment={comment}")
            for index, comment in enumerate(sorted(rp.PPPOE_FILTERS))
        )

        class RouterSocket(ScriptedSocket):
            def sendall(self, payload):
                self.sent.append(payload)
                if b"/interface/pppoe-server/server/print" in payload:
                    self.incoming += sentence(
                        "!re", "=.id=*1", f"=service-name={rp.PPPOE_SERVICE}", "=interface=ether3", "=disabled=false"
                    ) + done
                elif b"/ip/firewall/filter/print" in payload:
                    self.incoming += filters + done
                else:
                    self.incoming += done

        sock = RouterSocket([])
        rp.apply_pppoe_enforcement(
            "10.88.0.5", "secret-password", True, heal=True, access="ether2", opener=lambda _address, _timeout: sock
        )
        sent = b"".join(sock.sent)
        self.assertNotIn(b"/interface/pppoe-server/server/set", sent)
        self.assertNotIn(b"/ip/firewall/filter/remove", sent)
        self.assertNotIn(b"/ip/firewall/filter/add", sent)
        self.assertNotIn(b"/ip/dhcp-server/set", sent)
        self.assertNotIn(b"/ppp/active/", sent)

    def test_watchdog_refresh_replaces_ping_only_script(self):
        done = sentence("!done")
        old_source = (
            ":do { /interface enable [find where name=isp-centric] } on-error={} ;"
            " :local ok [/ping 10.88.0.1 count=2 interval=1s] ;"
            " :if ($ok < 1) do={ :do { /interface wireguard peers disable [find where interface=isp-centric] } on-error={} }"
        )
        sock = ScriptedSocket(
            [
                done,
                sentence("!re", "=.id=*4", "=name=isp-centric-watch", f"=source={old_source}") + done,
                done,
                done,
                done,
                done,
            ]
        )
        changed = routeros_api.ensure_tunnel_watchdog(
            "10.88.0.5", "secret-password", "vpn.example.net", 51820, "10.88.0.1",
            opener=lambda _address, _timeout: sock,
        )
        self.assertTrue(changed)
        sent = b"".join(sock.sent)
        self.assertIn(b"/system/script/remove", sent)
        self.assertIn(b"/system/script/add", sent)
        self.assertIn(b"last-handshake", sent)
        self.assertIn(b"count=3", sent)
        self.assertIn(b"/system/scheduler/add", sent)

    def test_watchdog_refresh_is_a_noop_when_current(self):
        done = sentence("!done")
        new_source = routeros_api.watchdog_source("10.88.0.1", "vpn.example.net", 51820)
        sock = ScriptedSocket(
            [
                done,
                sentence("!re", "=.id=*4", "=name=isp-centric-watch", f"=source={new_source}") + done,
                sentence(
                    "!re", "=.id=*9", "=name=isp-centric-watch",
                    "=interval=2m", "=on-event=isp-centric-watch", "=disabled=false",
                )
                + done,
            ]
        )
        changed = routeros_api.ensure_tunnel_watchdog(
            "10.88.0.5", "secret-password", "vpn.example.net", 51820, "10.88.0.1",
            opener=lambda _address, _timeout: sock,
        )
        self.assertFalse(changed)
        sent = b"".join(sock.sent)
        self.assertNotIn(b"/system/script/add", sent)
        self.assertNotIn(b"/system/script/remove", sent)
        self.assertNotIn(b"/system/scheduler/set", sent)


if __name__ == "__main__":
    unittest.main()
