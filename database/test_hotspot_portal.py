import json
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from unittest import mock

import api
import portal_server
import pppoe_service
import pppoe_store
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


def sock_with(rows=None, count=80):
    done = sentence("!done")
    replies = [done]
    if rows:
        replies.append(sentence("!re", *rows) + done)
    replies += [done] * count
    return ScriptedSocket(replies)


def rule_sock(rules):
    """Replies !re rows to every command whose sentence contains the marker."""

    class RuleSocket(ScriptedSocket):
        def __init__(self):
            super().__init__([])
            self.rules = [(marker.encode(), words) for marker, words in rules]

        def sendall(self, payload):
            self.sent.append(payload)
            for marker, words in self.rules:
                if marker in payload:
                    self.incoming += sentence("!re", *words)
            self.incoming += sentence("!done")

    return RuleSocket()


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    def execute(self, query, params=()):
        self.queries.append((query, params))

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class HsVoucherCursor:
    """Minimal fake covering the hotspot_vouchers queries the portal runs."""

    def __init__(self):
        self.vouchers = {}
        self.rowcount = 0
        self._result = []
        self.statements = []

    def execute(self, sql, args=None):
        args = list(args or [])
        flat = " ".join(sql.split())
        self.statements.append(flat)
        self._result = []
        if flat.startswith("UPDATE hotspot_vouchers"):
            self.rowcount = 0
            if "username IN" in flat:
                wanted = set(args)
                for voucher in self.vouchers.values():
                    if voucher["status"] == "issued" and voucher["username"] in wanted:
                        voucher["status"] = "used"
                        self.rowcount += 1
            else:
                target = self.vouchers.get(args[-1])
                self.rowcount = 0
                if target and target["status"] == "issued":
                    target["status"] = "used"
                    self.rowcount = 1
        elif flat.startswith("INSERT INTO hotspot_vouchers"):
            vid, client_id, purchase_id, device_id, package_id, code, username, secret, seconds = args
            self.vouchers[vid] = {
                "id": vid,
                "purchase_id": purchase_id,
                "code": code,
                "username": username,
                "password": secret,
                "seconds": seconds,
                "status": "issued",
            }
        elif flat.startswith("SELECT id FROM hotspot_vouchers WHERE code"):
            self._result = [{"id": v["id"]} for v in self.vouchers.values() if v["code"] == args[0]]
        elif flat.startswith("SELECT id, code, username, password, status FROM hotspot_vouchers"):
            self._result = [v for v in self.vouchers.values() if v["purchase_id"] == args[0]]
        elif flat.startswith("SELECT code, status FROM hotspot_vouchers"):
            self._result = [
                {"code": v["code"], "status": v["status"]}
                for v in self.vouchers.values()
                if v["purchase_id"] == args[0]
            ]

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


def pending_purchase(**extra):
    pending = {
        "purchase_id": "pu-1",
        "client_id": "client-1",
        "device_id": "router-1",
        "package_id": "pkg-1",
        "seconds": 86400,
        "devices": 2,
        "ip": "10.5.50.10",
        "mac": "AA:BB:CC:DD:EE:FF",
    }
    pending.update(extra)
    return pending


class HotspotRouterTests(unittest.TestCase):
    def test_block_sharing_adds_ttl_rule_on_enable(self):
        sock = sock_with(("=name=ether3", "=type=ether", "=comment=Hotspot"))
        routeros_api.apply_hotspot_access(
            "10.88.0.5", "secret-password", True, block_sharing=True, opener=lambda _address, _timeout: sock
        )
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/firewall/mangle/add", sent)
        self.assertIn(b"=new-ttl=set:1", sent)
        self.assertIn(b"=chain=postrouting", sent)
        self.assertIn(routeros_api.HOTSPOT_NO_SHARE.encode(), sent)

    def test_sharing_left_alone_when_not_chosen(self):
        sock = sock_with(("=name=ether3", "=type=ether", "=comment=Hotspot"))
        routeros_api.apply_hotspot_access("10.88.0.5", "secret-password", True, opener=lambda _address, _timeout: sock)
        self.assertNotIn(b"/ip/firewall/mangle", b"".join(sock.sent))

    def test_allow_sharing_removes_the_rule(self):
        done = sentence("!done")
        rows = sentence("!re", "=.id=*9", "=out-interface=ether3", "=new-ttl=set:1", f"=comment={routeros_api.HOTSPOT_NO_SHARE}")
        sock = ScriptedSocket([rows + done, done])
        routeros_api._hotspot_sharing(sock, routeros_api.ByteReader(sock), "ether3", False)
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/firewall/mangle/remove", sent)
        self.assertIn(b"=.id=*9", sent)
        self.assertNotIn(b"/ip/firewall/mangle/add", sent)

    def test_block_sharing_keeps_a_matching_rule(self):
        done = sentence("!done")
        rows = (
            sentence("!re", "=.id=*9", "=out-interface=ether3", "=new-ttl=set:1", f"=comment={routeros_api.HOTSPOT_NO_SHARE}")
            + sentence("!re", "=.id=*8", "=out-interface=ether9", "=new-ttl=set:1", f"=comment={routeros_api.HOTSPOT_NO_SHARE}")
        )
        sock = ScriptedSocket([rows + done, done, done])
        routeros_api._hotspot_sharing(sock, routeros_api.ByteReader(sock), "ether3", True)
        sent = b"".join(sock.sent)
        self.assertIn(b"=.id=*8", sent)
        self.assertNotIn(b"=.id=*9", sent)
        self.assertNotIn(b"/ip/firewall/mangle/add", sent)

    def test_hotspot_enable_writes_captive_portal(self):
        sock = sock_with(("=name=ether3", "=type=ether", "=comment=Hotspot"))
        report = routeros_api.apply_hotspot_access("10.88.0.5", "secret-password", True, opener=lambda _address, _timeout: sock)
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/hotspot/add", sent)
        self.assertIn(b"=profile=hotspot-profile", sent)
        self.assertIn(b"hotspot.local", sent)
        self.assertIn(b"=html-directory=isp-portal", sent)
        self.assertIn(b"/ip/hotspot/walled-garden/ip/add", sent)
        self.assertIn(b"dst-address=10.88.0.1", sent)
        self.assertIn(b"/tool/fetch", sent)
        self.assertIn(b"hotspot-page/login.html", sent)
        self.assertIn(b"=action=masquerade", sent)
        self.assertIn(b"isp-centric-portal-nat", sent)
        self.assertNotIn(b"/system/script", sent)

    def test_pppoe_off_writes_dhcp_portal(self):
        sock = sock_with(("=name=ether2", "=type=ether", "=comment=PPPoE"))
        report = routeros_api.apply_pppoe_enforcement("10.88.0.5", "secret-password", False, opener=lambda _address, _timeout: sock)
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/hotspot/add", sent)
        self.assertIn(b"dhcp-portal", sent)
        self.assertIn(b"portal.local", sent)
        self.assertIn(b"/tool/fetch", sent)
        self.assertIn(b"/ip/hotspot/walled-garden/ip/add", sent)
        self.assertNotIn(b"/system/script", sent)

    def test_portal_nat_skips_blocked_pppoe_users(self):
        sock = sock_with(("=name=ether2", "=type=ether", "=comment=PPPoE"))
        report = routeros_api.apply_pppoe_enforcement("10.88.0.5", "secret-password", True, opener=lambda _address, _timeout: sock)
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"isp-centric-portal-nat-skip", sent)
        self.assertIn(b"src-address-list=pppoe-expired", sent)
        self.assertIn(b"src-address-list=pppoe-suspended", sent)
        self.assertIn(b"isp-centric-portal-nat", sent)

    def test_portal_nat_netmaps_blocked_users_into_the_router_block(self):
        sock = sock_with(("=name=ether2", "=type=ether", "=comment=PPPoE"))
        sock.getpeername = lambda: ("10.88.0.5", 8728)
        routeros_api.apply_pppoe_enforcement("10.88.0.5", "secret-password", True, opener=lambda _address, _timeout: sock)
        sent = b"".join(sock.sent)
        self.assertIn(b"=action=netmap", sent)
        self.assertIn(b"=to-addresses=10.89.5.0/24", sent)

    def test_identify_reads_router_and_host_from_a_netmapped_visitor(self):
        class Cursor:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params):
                self.calls.append((sql, params))

            def fetchall(self):
                return []

            def fetchone(self):
                return None

        cursor = Cursor()
        portal_server.identify(cursor, "10.89.5.37")
        self.assertIn("r.nasipaddress = %s AND r.framedipaddress LIKE %s", cursor.calls[0][0])
        self.assertEqual(cursor.calls[0][1], ("10.88.0.5", "%.37"))
        cursor = Cursor()
        portal_server.identify(cursor, "10.10.0.37")
        self.assertEqual(cursor.calls[0][1], ("10.10.0.37",))

    def test_pppoe_off_hardens_gate_and_drops_ipv6(self):
        # The dhcp-portal must not leave free paths open: an empty-password
        # hotspot user, a bypassed ip-binding, and an accept-all walled garden
        # all have to go, and IPv6 on the captive interface must be dropped —
        # the RouterOS hotspot only intercepts IPv4.
        sock = rule_sock(
            [
                ("/interface/print", ("=name=ether2", "=type=ether", "=comment=PPPoE")),
                ("/ip/hotspot/profile/print", ("=name=hsprof1", "=.id=*4", "=login-by=http-pap,trial")),
                ("/ip/hotspot/user/print", ("=name=admin", "=.id=*2")),
                ("/ip/hotspot/ip-binding/print", ("=address=10.10.0.9", "=type=bypassed", "=.id=*7")),
                ("/ip/hotspot/walled-garden/ip/print", ("=action=accept", "=dst-address=0.0.0.0/0", "=.id=*9")),
            ]
        )
        report = routeros_api.apply_pppoe_enforcement(
            "10.88.0.5", "secret-password", False, opener=lambda _address, _timeout: sock
        )
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/hotspot/add", sent)
        self.assertIn(b"dhcp-portal", sent)
        self.assertIn(b"/ip/hotspot/user/remove", sent)
        self.assertIn(b"/ip/hotspot/ip-binding/remove", sent)
        self.assertIn(b"/ip/hotspot/walled-garden/ip/remove", sent)
        self.assertIn(b"=login-by=http-pap", sent)
        self.assertNotIn(b"trial", sent)
        self.assertIn(b"/ipv6/firewall/filter/add", sent)
        self.assertIn(b"isp-centric-hotspot-drop-v6", sent)

    def test_pppoe_off_refuses_when_device_mode_blocks_hotspot(self):
        sock = rule_sock(
            [
                ("/interface/print", ("=name=ether2", "=type=ether", "=comment=PPPoE")),
                ("/system/device-mode/print", ("=hotspot=no",)),
            ]
        )
        with self.assertRaises(routeros_api.RouterError) as raised:
            routeros_api.apply_pppoe_enforcement(
                "10.88.0.5", "secret-password", False, opener=lambda _address, _timeout: sock
            )
        self.assertIn("device-mode", str(raised.exception))
        self.assertNotIn(b"/ip/hotspot/add", b"".join(sock.sent))

    def test_port_plan_hotspot_use_hardens_and_drops_ipv6(self):
        sock = rule_sock(
            [
                ("/interface/print", ("=name=ether3", "=type=ether")),
                ("/interface/bridge/port/print", ("=interface=ether3", "=bridge=bridge1", "=.id=*1")),
                ("/ip/hotspot/user/print", ("=name=admin", "=.id=*2")),
            ]
        )
        report = routeros_api.apply_port_uses(
            "10.88.0.5", "secret-password", {"ether3": ["hotspot"]}, opener=lambda _address, _timeout: sock
        )
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/hotspot/add", sent)
        self.assertIn(b"=interface=bridge1", sent)
        self.assertIn(b"/ip/hotspot/user/remove", sent)
        self.assertIn(b"/ipv6/firewall/filter/add", sent)
        self.assertIn(b"isp-centric-hotspot-drop-v6", sent)

    def test_port_plan_without_hotspot_clears_the_v6_drop(self):
        sock = rule_sock(
            [
                ("/interface/print", ("=name=ether3", "=type=ether")),
                (
                    "/ipv6/firewall/filter/print",
                    ("=chain=forward", "=action=drop", "=in-interface=ether3",
                     "=comment=isp-centric-hotspot-drop-v6", "=.id=*5"),
                ),
            ]
        )
        report = routeros_api.apply_port_uses(
            "10.88.0.5", "secret-password", {"ether3": ["lan"]}, opener=lambda _address, _timeout: sock
        )
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ipv6/firewall/filter/remove", sent)
        self.assertNotIn(b"/ipv6/firewall/filter/add", sent)

    def test_hotspot_off_keeps_ipv6_blocked(self):
        sock = sock_with(("=name=ether3", "=type=ether", "=comment=Hotspot"))
        report = routeros_api.apply_hotspot_access(
            "10.88.0.5", "secret-password", False, opener=lambda _address, _timeout: sock
        )
        self.assertTrue(report["applied"])
        sent = b"".join(sock.sent)
        self.assertIn(b"isp-centric-hotspot-block", sent)
        self.assertIn(b"/ipv6/firewall/filter/add", sent)
        self.assertIn(b"isp-centric-hotspot-drop-v6", sent)

    def test_authorize_writes_user_and_logs_in(self):
        sock = sock_with()
        report = routeros_api.authorize_hotspot_client(
            "10.88.0.5",
            "secret-password",
            "10.5.50.10",
            "AA:BB:CC:DD:EE:FF",
            "hs-abc123",
            "pw-xyz",
            "hs-pkg1",
            "5M/10M",
            2,
            "7200s",
            opener=lambda _address, _timeout: sock,
        )
        self.assertTrue(report["applied"])
        self.assertTrue(report["online"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/hotspot/user/profile/add", sent)
        self.assertIn(b"=name=hs-pkg1", sent)
        self.assertIn(b"=rate-limit=5M/10M", sent)
        self.assertIn(b"=shared-users=2", sent)
        self.assertIn(b"/ip/hotspot/user/add", sent)
        self.assertIn(b"=name=hs-abc123", sent)
        self.assertIn(b"=limit-uptime=7200s", sent)
        self.assertIn(b"/ip/hotspot/active/login", sent)
        self.assertIn(b"=ip=10.5.50.10", sent)
        self.assertIn(b"=mac-address=AA:BB:CC:DD:EE:FF", sent)
        self.assertNotIn(b"/system/script", sent)

    def test_authorize_locks_login_to_paying_device(self):
        done = sentence("!done")
        profile_row = sentence("!re", "=.id=*7", "=name=hs-pkg1", "=shared-users=5") + done
        active = (
            sentence("!re", "=.id=*A", "=user=hs-abc123", "=mac-address=11:22:33:44:55:66")
            + sentence("!re", "=.id=*B", "=user=hs-abc123", "=mac-address=AA:BB:CC:DD:EE:FF")
            + done
        )
        # login, gate sweep (profiles, users, bindings, walled ip, walled),
        # user profiles, profile set, users, user add, active sessions, then the rest.
        sock = ScriptedSocket([done] * 6 + [profile_row, done, done, done, active] + [done] * 20)
        routeros_api.authorize_hotspot_client(
            "10.88.0.5", "secret-password", "10.5.50.10", "aa-bb-cc-dd-ee-ff",
            "hs-abc123", "pw-xyz", "hs-pkg1", "5M/10M", 1, "7200s",
            opener=lambda _address, _timeout: sock,
        )
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/hotspot/user/profile/set", sent)
        self.assertIn(b"=shared-users=1", sent)
        self.assertIn(b"/ip/hotspot/user/add", sent)
        self.assertEqual(sent.count(b"=mac-address=AA:BB:CC:DD:EE:FF"), 2)
        self.assertIn(b"=.id=*A", sent)
        self.assertNotIn(b"=.id=*B", sent)

    def test_authorize_without_mac_skips_login(self):
        sock = sock_with()
        report = routeros_api.authorize_hotspot_client(
            "10.88.0.5", "secret-password", "10.5.50.10", "", "hs-abc123", "pw-xyz", "hs-pkg1", "", 1, "1h",
            opener=lambda _address, _timeout: sock,
        )
        self.assertFalse(report["online"])
        self.assertNotIn(b"/ip/hotspot/active/login", b"".join(sock.sent))

    def test_authorize_rejects_unsafe_names(self):
        with self.assertRaises(routeros_api.RouterError):
            routeros_api.authorize_hotspot_client(
                "10.88.0.5", "secret-password", "10.5.50.10", "AA", "bad name!", "pw", "p", "", 1, "1h",
                opener=lambda _address, _timeout: sock_with(),
            )

    def test_authorize_writes_byte_cap(self):
        sock = sock_with()
        routeros_api.authorize_hotspot_client(
            "10.88.0.5", "secret-password", "10.5.50.10", "AA:BB:CC:DD:EE:FF",
            "hs-abc123", "pw-xyz", "hs-pkg1", "5M/10M", 1, "7200s",
            limit_bytes=2147483648, opener=lambda _address, _timeout: sock,
        )
        self.assertIn(b"=limit-bytes-total=2147483648", b"".join(sock.sent))

    def test_user_counters_reads_bytes_and_flags(self):
        sock = rule_sock(
            [
                (
                    "/ip/hotspot/user/print",
                    ("=name=hs-u1", "=bytes-in=100", "=bytes-out=250", "=profile=hs-pkg1", "=disabled=false"),
                )
            ]
        )
        counters = routeros_api.hotspot_user_counters("10.88.0.5", "pw", opener=lambda _a, _t: sock)
        self.assertEqual(counters["hs-u1"]["bytesIn"], 100)
        self.assertEqual(counters["hs-u1"]["bytesOut"], 250)
        self.assertEqual(counters["hs-u1"]["profile"], "hs-pkg1")
        self.assertFalse(counters["hs-u1"]["disabled"])

    def test_limit_user_throttles_onto_fup_profile(self):
        sock = rule_sock(
            [
                ("/ip/hotspot/user/print", ("=.id=*1", "=name=hs-u1")),
                ("/ip/hotspot/active/print", ("=.id=*A", "=user=hs-u1")),
            ]
        )
        applied = routeros_api.limit_hotspot_user(
            "10.88.0.5", "secret-password", "hs-u1", "hs-pkg1-fup-2M-1M",
            rate_limit="2M/1M", blocked=False, opener=lambda _a, _t: sock,
        )
        self.assertTrue(applied)
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/hotspot/user/profile/add", sent)
        self.assertIn(b"=name=hs-pkg1-fup-2M-1M", sent)
        self.assertIn(b"=rate-limit=2M/1M", sent)
        self.assertIn(b"=profile=hs-pkg1-fup-2M-1M", sent)
        self.assertIn(b"=disabled=no", sent)
        self.assertIn(b"/ip/hotspot/active/remove", sent)

    def test_limit_user_blocks_at_cap(self):
        sock = rule_sock([("/ip/hotspot/user/print", ("=.id=*1", "=name=hs-u1"))])
        applied = routeros_api.limit_hotspot_user(
            "10.88.0.5", "secret-password", "hs-u1", "hs-pkg1",
            blocked=True, opener=lambda _a, _t: sock,
        )
        self.assertTrue(applied)
        sent = b"".join(sock.sent)
        self.assertIn(b"=disabled=yes", sent)
        self.assertNotIn(b"/ip/hotspot/user/profile/add", sent)

    def test_limit_user_missing_returns_false(self):
        sock = rule_sock([])
        applied = routeros_api.limit_hotspot_user(
            "10.88.0.5", "secret-password", "hs-ghost", "hs-pkg1",
            blocked=True, opener=lambda _a, _t: sock,
        )
        self.assertFalse(applied)


class PortalHelperTests(unittest.TestCase):
    def test_validity_seconds(self):
        self.assertEqual(portal_server.validity_seconds(2, "hours"), 7200)
        self.assertEqual(portal_server.validity_seconds(1, "weeks"), 604800)
        self.assertEqual(portal_server.validity_seconds(30, "days"), 2592000)

    def test_router_pages(self):
        login = portal_server.router_page("login.html").decode()
        self.assertIn("/hotspot?login=", login)
        self.assertIn("$(link-login-only)", login)
        self.assertIn("$(mac-esc)", login)
        self.assertIn("$(error)", portal_server.router_page("error.html").decode())
        self.assertIn("$(link-orig)", portal_server.router_page("status.html").decode())
        self.assertIsNone(portal_server.router_page("evil.txt"))

    def test_preview_html_fills_tokens_and_stops_redirects(self):
        import api

        login = api.hotspot_preview_html(portal_server.router_page("login.html"))
        self.assertNotIn("$(", login)
        self.assertNotIn('http-equiv="refresh"', login)
        status = api.hotspot_preview_html(portal_server.router_page("status.html"))
        self.assertNotIn('http-equiv="refresh"', status)
        error = api.hotspot_preview_html(portal_server.router_page("error.html"))
        self.assertNotIn("$(error)", error)
        self.assertIn("session ended", error)

    def test_hotspot_packages_filters_service_type_and_routers(self):
        rows = [
            {"id": "p1", "name": "Day pass", "price": "50.00", "download_mbps": 5, "upload_mbps": 5,
             "availability_routers": None, "service_type": "hotspot", "validity_amount": 1, "validity_unit": "days", "devices": 1},
            {"id": "p2", "name": "Monthly", "price": "1500.00", "download_mbps": 10, "upload_mbps": 10,
             "availability_routers": None, "service_type": "pppoe", "validity_amount": 1, "validity_unit": "months", "devices": 1},
            {"id": "p3", "name": "Other router", "price": "20.00", "download_mbps": 2, "upload_mbps": 2,
             "availability_routers": '["router-b"]', "service_type": "hotspot", "validity_amount": 6, "validity_unit": "hours", "devices": 1},
        ]
        offers = portal_server.hotspot_packages(FakeCursor(rows), "client-1", "router-a")
        self.assertEqual([offer["id"] for offer in offers], ["p1"])

    def test_login_url_carries_credentials(self):
        url = portal_server.hotspot_login_url(
            {"login": "http://10.5.50.1/login", "orig": "http://example.com/"},
            "hs-abc",
            "pw123",
        )
        self.assertTrue(url.startswith("http://10.5.50.1/login?"))
        self.assertIn("username=hs-abc", url)
        self.assertIn("password=pw123", url)
        self.assertIn("dst=http%3A%2F%2Fexample.com%2F", url)
        self.assertEqual(portal_server.hotspot_login_url({"login": "javascript:alert(1)"}, "u", "p"), "")
        self.assertEqual(portal_server.hotspot_login_url({"login": ""}, "u", "p"), "")

    def test_pay_page_redirects_paid_users_to_thank_you(self):
        row = {
            "first_name": "Amina",
            "last_name": "Wanjiku",
            "phone": "0712345678",
            "package_id": "pkg-1",
            "package_name": "Home 10",
            "pppoe_username": "0712345678",
            "price": "500.00",
            "cycle_days": 30,
        }
        offers = [
            {
                "id": "pkg-1",
                "name": "Home 10",
                "price": "500.00",
                "download_mbps": 10,
                "upload_mbps": 5,
                "simultaneous_devices": 1,
                "image_data_url": None,
                "period": "1 month",
            }
        ]
        html = portal_server.pay_page(row, offers, {"account_type": "paybill", "short_code": "123456"}).decode()
        self.assertIn("/thank-you?code=", html)
        self.assertIn("id=amount", html)
        self.assertIn("Math.ceil", html)
        self.assertIn("Buys ", html)
        self.assertIn('"cents": 50000', html)
        self.assertIn("Pay any amount", html)

    def test_thankyou_page_shows_voucher_receipt(self):
        body = portal_server.thankyou_page(
            {
                "code": "4821K",
                "amount": "500.00",
                "status": "issued",
                "package_name": "Home 10",
                "first_name": "Amina",
                "last_name": "Wanjiku",
                "pppoe_username": "0712345678",
                "days_purchased": 15,
                "next_due_date": "2026-11-24",
            }
        ).decode()
        self.assertIn("4821K", body)
        self.assertIn("Home 10", body)
        self.assertIn("0712345678", body)
        self.assertIn("Thank you, Amina Wanjiku!", body)
        self.assertIn("cannot be used again", body)
        self.assertIn("15 days", body)
        self.assertIn("2026-11-24", body)

    def test_pay_page_live_days_use_package_cycle(self):
        row = {
            "first_name": "Amina",
            "last_name": "Wanjiku",
            "phone": "0712345678",
            "package_id": "pkg-1",
            "package_name": "Home 10",
            "pppoe_username": "0712345678",
            "price": "1000.00",
            "cycle_days": 30,
        }
        offers = [
            {
                "id": "pkg-1",
                "name": "SIMBA",
                "price": "1000.00",
                "download_mbps": 10,
                "upload_mbps": 15,
                "simultaneous_devices": 1,
                "image_data_url": None,
                "validity_amount": 1,
                "validity_unit": "months",
                "period": "1 month",
            }
        ]
        html = portal_server.pay_page(row, offers, {"account_type": "paybill", "short_code": "123456"}).decode()
        # Month-validity packages quote the calendar month counted from today.
        expected = (pppoe_service.add_months(date.today(), 1) - date.today()).days
        self.assertIn(f'"days": {expected}', html)
        self.assertIn('"cents": 100000', html)

    def test_thankyou_page_marks_spent_voucher(self):
        body = portal_server.thankyou_page(
            {
                "code": "4821K",
                "amount": "500.00",
                "status": "used",
                "package_name": "Home 10",
                "first_name": "Amina",
                "last_name": "Wanjiku",
                "pppoe_username": "0712345678",
            }
        ).decode()
        self.assertIn("Voucher used", body)
        self.assertIn("Already used", body)

    def test_thankyou_page_handles_unknown_code(self):
        body = portal_server.thankyou_page(None).decode()
        self.assertIn("Thank you for your payment", body)


class HotspotVoucherTests(unittest.TestCase):
    def test_issue_hotspot_vouchers_one_per_device_slot(self):
        cursor = HsVoucherCursor()
        vouchers = portal_server.issue_hotspot_vouchers(cursor, pending_purchase(devices=3))
        self.assertEqual(len(vouchers), 3)
        self.assertEqual(len({v["code"] for v in vouchers}), 3)
        self.assertEqual(len({v["username"] for v in vouchers}), 3)
        # Idempotent: polling again returns the same vouchers, no extra inserts.
        again = portal_server.issue_hotspot_vouchers(cursor, pending_purchase(devices=3))
        self.assertEqual([v["code"] for v in again], [v["code"] for v in vouchers])
        inserts = [sql for sql in cursor.statements if sql.startswith("INSERT INTO hotspot_vouchers")]
        self.assertEqual(len(inserts), 3)

    def test_normalize_voucher_code(self):
        self.assertEqual(portal_server.normalize_voucher_code("4821k"), "4821K")
        self.assertEqual(portal_server.normalize_voucher_code(" 48-21 k "), "4821K")
        # Older XXXX-XXXX-XXXX codes are still recognised.
        self.assertEqual(portal_server.normalize_voucher_code("abcd-2345-wxyz"), "ABCD-2345-WXYZ")
        self.assertEqual(portal_server.normalize_voucher_code("abcd2345wxyz"), "ABCD-2345-WXYZ")
        self.assertEqual(portal_server.normalize_voucher_code(" ab-cd 2345 wx-yz "), "ABCD-2345-WXYZ")

    def test_hotspot_voucher_is_spent_once_online(self):
        cursor = HsVoucherCursor()
        vouchers = portal_server.issue_hotspot_vouchers(cursor, pending_purchase())
        self.assertEqual(pppoe_store.mark_hotspot_vouchers_used(cursor, ["someone-else"]), 0)
        self.assertEqual(pppoe_store.mark_hotspot_vouchers_used(cursor, [vouchers[0]["username"]]), 1)
        # A spent voucher can never be consumed again.
        self.assertEqual(pppoe_store.mark_hotspot_vouchers_used(cursor, [vouchers[0]["username"]]), 0)

    def test_paid_result_lists_vouchers_and_thank_you_target(self):
        cursor = HsVoucherCursor()
        vouchers = portal_server.issue_hotspot_vouchers(cursor, pending_purchase())
        row = {
            "purchase_id": "pu-1",
            "username": vouchers[0]["username"],
            "password": vouchers[0]["password"],
            "login_url": "http://10.5.50.1/login",
            "orig_url": "http://example.com/",
            "paid_at": None,
        }
        body = portal_server.hotspot_paid_result(cursor, row)
        self.assertEqual(body["purchase"], "pu-1")
        self.assertEqual([v["code"] for v in body["vouchers"]], [v["code"] for v in vouchers])
        # The router login hands off to the thank-you page once connected.
        self.assertIn("username=", body["loginUrl"])
        self.assertIn("dst=", body["loginUrl"])
        self.assertIn("thank-you", body["loginUrl"])

    def test_hotspot_page_offers_voucher_redemption(self):
        device = {"id": "router-1", "name": "Shop", "site": "CBD"}
        html = portal_server.hotspot_page(
            device, [], {"ip": "10.5.50.2", "mac": "AA:BB:CC:DD:EE:FF"}, None
        ).decode()
        self.assertIn("/hotspot/redeem", html)
        self.assertIn("Have a voucher?", html)
        self.assertIn("id=vcode", html)

    def test_thankyou_hotspot_page_lists_every_voucher(self):
        receipt = {
            "id": "pu-1",
            "amount": "1500.00",
            "devices": 2,
            "package_name": "Weekend bundle",
            "vouchers": [
                {"code": "4821K", "status": "used"},
                {"code": "7359M", "status": "issued"},
            ],
        }
        body = portal_server.thankyou_hotspot_page(receipt).decode()
        self.assertIn("Payment successful", body)
        self.assertIn("You're online", body)
        self.assertIn("4821K", body)
        self.assertIn("7359M", body)
        self.assertIn("Used", body)
        self.assertIn("Ready", body)
        self.assertIn("Each code connects one more device", body)

    def test_thankyou_hotspot_page_handles_unknown_purchase(self):
        body = portal_server.thankyou_hotspot_page(None).decode()
        self.assertIn("Payment successful", body)
        self.assertIn("You're online", body)


class IdentifyCursor:
    """Serves the radacct session + subscriber lookups portal_server.identify runs."""

    def __init__(self, sessions, subscribers):
        self.sessions = sessions
        self.subscribers = subscribers
        self.asked = []
        self.queries = []
        self._all = []
        self._one = None

    def execute(self, sql, args=None):
        flat = " ".join(sql.split())
        self.queries.append(flat)
        self._all = []
        self._one = None
        if flat.startswith("SELECT r.username FROM radacct"):
            self._all = list(self.sessions)
        elif "FROM pppoe_subscribers s" in flat:
            self.asked.append(args[0])
            row = self.subscribers.get(args[0])
            self._one = dict(row) if row else None

    def fetchall(self):
        return list(self._all)

    def fetchone(self):
        return self._one


def captive_row(**extra):
    row = {
        "subscriber_id": "sub-1",
        "client_id": "client-1",
        "first_name": "Amina",
        "last_name": "Wanjiku",
        "phone": "0712345678",
        "pppoe_username": "amina-home",
        "status": "active",
        "router_id": "router-1",
        "package_id": "pkg-1",
        "package_name": "Home 10",
        "download_mbps": 10,
        "upload_mbps": 5,
        "package_devices": 2,
        "price": "500.00",
        "billing_cycle": "monthly",
        "cycle_days": 30,
        "grace_days": 3,
    }
    row.update(extra)
    return row


class PortalIdentifyTests(unittest.TestCase):
    def test_identify_finds_subscriber_missing_billing_rows(self):
        # A subscriber with no pppoe_subscriptions or isp_packages row still
        # owns the session — the recharge page needs them found, not lost to
        # the INNER JOINs that used to hide them.
        row = captive_row(
            package_name=None,
            download_mbps=None,
            upload_mbps=None,
            package_devices=None,
            price=None,
            billing_cycle=None,
            cycle_days=None,
            grace_days=None,
        )
        cursor = IdentifyCursor([{"username": "amina-home"}], {"amina-home": row})
        found = portal_server.identify(cursor, "10.10.0.9")
        self.assertEqual(found["subscriber_id"], "sub-1")
        self.assertIsNone(found["price"])
        joined = " ".join(cursor.queries)
        self.assertIn("LEFT JOIN pppoe_subscriptions", joined)
        self.assertIn("LEFT JOIN isp_packages", joined)

    def test_identify_resolves_dialed_aliases(self):
        subscribers = {
            "amina-home": captive_row(pppoe_username="amina-home"),
            "0712345678": captive_row(subscriber_id="sub-2", pppoe_username="0712345678"),
        }
        for dialed, wanted in (
            ("amina-home@isp", "amina-home"),
            ("HOME\\amina-home", "amina-home"),
            ("254712345678", "0712345678"),
            ("712345678", "0712345678"),
        ):
            cursor = IdentifyCursor([{"username": dialed}], subscribers)
            found = portal_server.identify(cursor, "10.10.0.9")
            self.assertIsNotNone(found, dialed)
            self.assertEqual(found["pppoe_username"], wanted, dialed)

    def test_identify_returns_none_for_unknown_ip(self):
        cursor = IdentifyCursor([], {})
        self.assertIsNone(portal_server.identify(cursor, "10.10.9.9"))

    def test_identify_tries_recent_sessions_until_a_match(self):
        cursor = IdentifyCursor(
            [{"username": "ghost-user"}, {"username": "amina-home"}],
            {"amina-home": captive_row()},
        )
        found = portal_server.identify(cursor, "10.10.0.9")
        self.assertEqual(found["subscriber_id"], "sub-1")
        self.assertIn("amina-home", cursor.asked)


class PayPageImageTests(unittest.TestCase):
    def test_package_thumb_uses_versioned_pkg_img(self):
        offer = {"id": "pkg-img-1", "has_image": 1, "image_sig": "abcdef0123456789deadbeef"}
        html = portal_server.package_thumb(offer, eager=True)
        self.assertIn('src="/pkg-img?id=pkg-img-1&v=abcdef0123456789"', html)
        self.assertIn('loading="eager"', html)
        self.assertIn('fetchpriority="high"', html)
        self.assertIn('width="58"', html)
        lazy = portal_server.package_thumb(offer)
        self.assertIn('loading="lazy"', lazy)
        self.assertNotIn("fetchpriority", lazy)

    def test_pay_page_preloads_first_package_image(self):
        row = {
            "first_name": "Amina",
            "last_name": "Wanjiku",
            "phone": "0712345678",
            "package_id": "pkg-1",
            "package_name": "Home 10",
            "pppoe_username": "0712345678",
            "price": "500.00",
            "cycle_days": 30,
        }
        offers = [
            {
                "id": "pkg-1",
                "name": "Home 10",
                "price": "500.00",
                "download_mbps": 10,
                "upload_mbps": 5,
                "simultaneous_devices": 1,
                "has_image": 1,
                "image_sig": "feedface01234567",
                "period": "1 month",
            }
        ]
        html = portal_server.pay_page(row, offers, {"account_type": "paybill", "short_code": "123456"}).decode()
        self.assertIn('<link rel=preload as=image href="/pkg-img?id=pkg-1&v=feedface01234567">', html)
        self.assertIn('src="/pkg-img?id=pkg-1&v=feedface01234567"', html)
        self.assertNotIn("data:image/", html)


class PayPageMissingRowsTests(unittest.TestCase):
    def test_pay_page_renders_without_subscription_or_package(self):
        row = captive_row(price=None, cycle_days=None, package_name=None)
        offers = [
            {
                "id": "pkg-2",
                "name": "Home 20",
                "price": "800.00",
                "download_mbps": 20,
                "upload_mbps": 10,
                "simultaneous_devices": 3,
                "image_data_url": None,
                "period": "1 month",
            }
        ]
        html = portal_server.pay_page(row, offers, {"account_type": "paybill", "short_code": "123456"}).decode()
        self.assertIn("Pay with M-Pesa", html)
        self.assertIn("Home 20", html)
        self.assertIn("800", html)

    def test_pppoe_offers_keeps_own_package_when_row_is_gone(self):
        # The subscriber's stored package no longer resolves (deleted or never
        # existed) — it is still offered so the page has something to bill.
        row = captive_row(package_id="pkg-gone", package_name=None, price=None, cycle_days=None)
        offers = portal_server.pppoe_offers(FakeCursor([]), row)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["id"], "pkg-gone")
        self.assertEqual(offers[0]["name"], "Current package")
        self.assertEqual(offers[0]["period"], "30 days")


if __name__ == "__main__":
    unittest.main()


class BlockSharingApiTests(unittest.TestCase):
    def device(self, **extra):
        row = {
            "id": "router-1",
            "client_id": "client-1",
            "name": "Shop",
            "tunnel_ip": "10.88.0.5",
            "api_secret": "sealed",
            "pppoe_enforced": 0,
            "hotspot_enabled": 1,
            "hotspot_block_sharing": 1,
        }
        row.update(extra)
        return row

    def reconcile(self, device, state):
        with mock.patch.object(routeros_api, "open_password", return_value="pw"), mock.patch.object(
            routeros_api, "inspect_access", return_value=state
        ), mock.patch.object(api, "_mark_tunnel"), mock.patch.object(
            routeros_api, "apply_hotspot_sharing"
        ) as sharing, mock.patch.object(routeros_api, "apply_hotspot_access") as access:
            api.reconcile_device(None, device)
        return sharing, access

    def test_reconcile_restores_missing_sharing_block(self):
        sharing, access = self.reconcile(
            self.device(), {"pppoe": False, "hotspot": True, "sharing_blocked": False, "read_failed": False}
        )
        sharing.assert_called_once_with("10.88.0.5", "pw", True)
        access.assert_not_called()

    def test_reconcile_leaves_matching_sharing_alone(self):
        sharing, access = self.reconcile(
            self.device(), {"pppoe": False, "hotspot": True, "sharing_blocked": True, "read_failed": False}
        )
        sharing.assert_not_called()
        access.assert_not_called()

    def test_reconcile_unknown_sharing_is_not_touched(self):
        sharing, _access = self.reconcile(
            self.device(), {"pppoe": False, "hotspot": True, "sharing_blocked": None, "read_failed": False}
        )
        sharing.assert_not_called()

    def test_reconcile_rebuilds_hotspot_with_sharing_choice(self):
        _sharing, access = self.reconcile(
            self.device(), {"pppoe": False, "hotspot": False, "sharing_blocked": False, "read_failed": False}
        )
        access.assert_called_once_with("10.88.0.5", "pw", True, block_sharing=True)

    def test_save_switches_only_sharing_on_live_hotspot(self):
        handler = api.Handler.__new__(api.Handler)
        rows = iter([{"hotspotEnabled": True, "hotspotBlockSharing": False}, {"hotspotEnabled": True, "hotspotBlockSharing": True}])
        cursor = FakeCursor([])
        with mock.patch.object(handler, "require_client", return_value="client-1", create=True), mock.patch.object(
            handler, "mikrotik_row", side_effect=lambda *_args: next(rows), create=True
        ), mock.patch.object(handler, "push_hotspot_access", return_value={"message": "Updated on the router."}, create=True) as push:
            body = handler.save_hotspot_access(cursor, "router-1", "token", {"enabled": True, "blockSharing": True, "push": True})
        self.assertTrue(body["applied"])
        push.assert_called_once_with(cursor, "router-1", "client-1", True, True, True)

    def test_onboard_defaults_enable_pppoe_hotspot_and_block_sharing(self):
        handler = api.Handler.__new__(api.Handler)
        cursor = FakeCursor([])
        row = {"pppoe_enforced": 0, "hotspot_enabled": 0, "hotspot_block_sharing": 0}
        with mock.patch.object(handler, "push_pppoe_enforcement", create=True) as pppoe, mock.patch.object(
            handler, "push_hotspot_access", create=True
        ) as hotspot:
            handler.apply_onboard_access_defaults(cursor, "router-1", "client-1", "waiting", row)
        pppoe.assert_called_once_with(cursor, "router-1", "client-1", True)
        hotspot.assert_called_once_with(cursor, "router-1", "client-1", True, True, False)
        updates = [sql for sql, _args in cursor.queries if "pppoe_enforced = 1" in sql]
        self.assertEqual(len(updates), 1)
        self.assertIn("hotspot_enabled = 1", updates[0])
        self.assertIn("hotspot_block_sharing = 1", updates[0])

    def test_onboard_defaults_skip_when_already_configured(self):
        handler = api.Handler.__new__(api.Handler)
        cursor = FakeCursor([])
        row = {"pppoe_enforced": 1, "hotspot_enabled": 0, "hotspot_block_sharing": 0}
        with mock.patch.object(handler, "push_pppoe_enforcement", create=True) as pppoe, mock.patch.object(
            handler, "push_hotspot_access", create=True
        ) as hotspot:
            handler.apply_onboard_access_defaults(cursor, "router-1", "client-1", "active", row)
        pppoe.assert_not_called()
        hotspot.assert_not_called()
        self.assertEqual(cursor.queries, [])

    def test_link_active_packages_to_router(self):
        cursor = FakeCursor(
            [
                {"id": "pkg-1", "availability_routers": '["old-router"]'},
                {"id": "pkg-2", "availability_routers": '["router-1"]'},
                {"id": "pkg-3", "availability_routers": None},
            ]
        )
        linked = api.link_active_packages_to_router(cursor, "client-1", "router-1")
        self.assertEqual(linked, 2)
        updates = [(sql, args) for sql, args in cursor.queries if sql.startswith("UPDATE isp_packages")]
        self.assertEqual(len(updates), 2)
        self.assertEqual(json.loads(updates[0][1][0]), ["old-router", "router-1"])
        self.assertEqual(json.loads(updates[1][1][0]), ["router-1"])

    def test_save_rejects_non_boolean_sharing(self):
        handler = api.Handler.__new__(api.Handler)
        with mock.patch.object(handler, "require_client", return_value="client-1", create=True), mock.patch.object(
            handler, "mikrotik_row", return_value={"hotspotEnabled": True}, create=True
        ):
            with self.assertRaises(api.ApiError):
                handler.save_hotspot_access(FakeCursor([]), "router-1", "token", {"enabled": True, "blockSharing": "yes"})


class LimitCursor:
    """Enough SQL for the hotspot limit sweep: the two target queries, the
    per-limit window rows, and the stale-state cleanup."""

    def __init__(self, vouchers, purchases=None):
        self.vouchers = vouchers
        self.purchases = purchases or []
        self.state = {}
        self._result = []

    def execute(self, sql, args=None):
        args = list(args or [])
        flat = " ".join(sql.split())
        self._result = []
        if flat.startswith("SELECT NULL AS voucher_id"):
            self._result = list(self.purchases)
        elif flat.startswith("SELECT v.id AS voucher_id"):
            self._result = list(self.vouchers)
        elif flat.startswith("SELECT base_bytes"):
            row = self.state.get(tuple(args))
            self._result = [dict(row)] if row else []
        elif flat.startswith("INSERT IGNORE INTO hotspot_limit_state"):
            self.state.setdefault(tuple(args[:3]), {"base_bytes": 0, "window_start": args[3]})
        elif flat.startswith("UPDATE hotspot_limit_state"):
            row = self.state.get(tuple(args[2:5]))
            if row:
                row["base_bytes"], row["window_start"] = args[0], args[1]
        elif flat.startswith("SELECT device_id, username FROM hotspot_limit_state"):
            self._result = [{"device_id": key[0], "username": key[1]} for key in self.state]
        elif flat.startswith("DELETE FROM hotspot_limit_state"):
            for key in [key for key in self.state if key[:2] == tuple(args)]:
                del self.state[key]

    def fetchall(self):
        return list(self._result)

    def fetchone(self):
        return self._result[0] if self._result else None


class LimitDb:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False

    def cursor(self):
        db = self

        class _Ctx:
            def __enter__(self):
                return db._cursor

            def __exit__(self, *exc):
                return False

        return _Ctx()

    def commit(self):
        self.committed = True

    def close(self):
        pass


def limit_voucher_row(**extra):
    row = {
        "voucher_id": "v1",
        "username": "hs-u1",
        "started": datetime.now(),
        "seconds": 86400,
        "purchase_id": "pu-1",
        "client_id": "client-1",
        "device_id": "router-1",
        "package_id": "pkg-1",
        "tunnel_ip": "10.88.0.5",
        "api_secret": "sealed",
    }
    row.update(extra)
    return row


class HotspotLimitSweepTests(unittest.TestCase):
    def enforce(self, vouchers, counters, state=None):
        cursor = LimitCursor(vouchers)
        if state:
            cursor.state.update(state)
        db = LimitDb(cursor)
        with mock.patch.object(routeros_api, "open_password", return_value="pw"), mock.patch.object(
            routeros_api, "hotspot_user_counters", return_value=counters
        ), mock.patch.object(routeros_api, "limit_hotspot_user", return_value=True) as applied:
            portal_server.enforce_hotspot_limits(lambda: db)
        return applied, cursor

    def test_throttles_past_fup_threshold(self):
        row = limit_voucher_row(
            fair_use_amount="1.00", fair_use_unit="GB", fair_use_action="throttle",
            fair_throttle_download=1, fair_throttle_upload=2,
        )
        counters = {"hs-u1": {"bytesIn": 2 * 1024**3, "bytesOut": 0, "profile": "hs-pkg-1", "disabled": False}}
        applied, _cursor = self.enforce([row], counters)
        applied.assert_called_once()
        args, kwargs = applied.call_args
        self.assertEqual(args[2], "hs-u1")
        self.assertEqual(args[3], "hs-pkg-1-fup-2M-1M")
        self.assertEqual(kwargs["rate_limit"], "2M/1M")
        self.assertFalse(kwargs["blocked"])

    def test_blocks_past_disconnect_cap(self):
        row = limit_voucher_row(
            data_allowance_amount="1.00", data_allowance_unit="GB", data_allowance_action="disconnect",
            data_reset_amount=1, data_reset_unit="days",
        )
        counters = {"hs-u1": {"bytesIn": 3 * 1024**3, "bytesOut": 0, "profile": "hs-pkg-1", "disabled": False}}
        applied, _cursor = self.enforce([row], counters)
        applied.assert_called_once()
        _args, kwargs = applied.call_args
        self.assertTrue(kwargs["blocked"])
        self.assertIsNone(kwargs["rate_limit"])

    def test_reset_window_restores_speed(self):
        row = limit_voucher_row(
            fair_use_amount="1.00", fair_use_unit="GB", fair_use_action="throttle",
            fair_throttle_download=1, fair_throttle_upload=2, fair_reset_amount=1, fair_reset_unit="days",
        )
        counters = {"hs-u1": {"bytesIn": 5 * 1024**3, "bytesOut": 0, "profile": "hs-pkg-1-fup-2M-1M", "disabled": False}}
        state = {
            ("router-1", "hs-u1", "fair"): {
                "base_bytes": 4 * 1024**3,
                "window_start": datetime.now() - timedelta(days=2),
            }
        }
        applied, cursor = self.enforce([row], counters, state)
        applied.assert_called_once()
        args, kwargs = applied.call_args
        self.assertEqual(args[3], "hs-pkg-1")
        self.assertIsNone(kwargs["rate_limit"])
        self.assertFalse(kwargs["blocked"])
        self.assertEqual(cursor.state[("router-1", "hs-u1", "fair")]["base_bytes"], 5 * 1024**3)

    def test_expired_grant_is_ignored(self):
        row = limit_voucher_row(
            started=datetime.now() - timedelta(hours=3), seconds=3600,
            fair_use_amount="1.00", fair_use_unit="GB", fair_use_action="disconnect",
        )
        counters = {"hs-u1": {"bytesIn": 5 * 1024**3, "bytesOut": 0, "profile": "hs-pkg-1", "disabled": False}}
        applied, _cursor = self.enforce([row], counters)
        applied.assert_not_called()

    def test_under_threshold_is_left_alone(self):
        row = limit_voucher_row(
            fair_use_amount="10.00", fair_use_unit="GB", fair_use_action="throttle",
            fair_throttle_download=1, fair_throttle_upload=2,
        )
        counters = {"hs-u1": {"bytesIn": 1024**3, "bytesOut": 0, "profile": "hs-pkg-1", "disabled": False}}
        applied, cursor = self.enforce([row], counters)
        applied.assert_not_called()
        self.assertIn(("router-1", "hs-u1", "fair"), cursor.state)


class ExpiryCursor:
    """The hotspot clock's two grant queries plus the writes it makes."""

    def __init__(self, vouchers=(), purchases=()):
        self.vouchers = list(vouchers)
        self.purchases = list(purchases)
        self.writes = []
        self._result = []

    def execute(self, sql, args=None):
        flat = " ".join(sql.split())
        self._result = []
        if flat.startswith("SELECT 'purchase' AS kind"):
            self._result = [dict(row) for row in self.purchases]
        elif flat.startswith("SELECT 'voucher' AS kind"):
            self._result = [dict(row) for row in self.vouchers]
        else:
            self.writes.append((flat, tuple(args or ())))

    def fetchall(self):
        return list(self._result)

    def fetchone(self):
        return self._result[0] if self._result else None

    def updates(self, prefix):
        return [write for write in self.writes if write[0].startswith(prefix)]


def clock_grant(**extra):
    row = {
        "kind": "voucher", "grant_id": "v1", "username": "hs-u1", "password": "pw1",
        "started": datetime.now() - timedelta(hours=2), "seconds": 86400,
        "paused_at": None, "paused_seconds": 0, "seen_online": 0, "router_back_at": None,
        "mac": "AA:BB:CC:00:00:01",
        "purchase_id": "pu-1", "device_id": "router-1",
        "tunnel_ip": "10.88.0.5", "api_secret": "sealed",
    }
    row.update(extra)
    return row


class HotspotClockTests(unittest.TestCase):
    @staticmethod
    def events(cursor):
        return [write[1][3] for write in cursor.updates("INSERT INTO hotspot_events")]

    def sweep(self, cursor, online=(), offline=False):
        db = LimitDb(cursor)
        sessions = mock.Mock(
            side_effect=routeros_api.RouterError("down") if offline else None,
            return_value=[{"username": name} for name in online],
        )
        revoke = mock.Mock()
        with mock.patch.object(routeros_api, "hotspot_active_sessions", sessions), \
                mock.patch.object(routeros_api, "revoke_hotspot_client", revoke), \
                mock.patch.object(routeros_api, "open_password", return_value="pw"):
            portal_server.expire_hotspot_grants(lambda: db)
        return revoke, db

    def test_time_runs_out_by_the_clock(self):
        cursor = ExpiryCursor(vouchers=[
            clock_grant(started=datetime.now() - timedelta(hours=25)),
            clock_grant(grant_id="v2", username="hs-u2"),
        ])
        revoke, db = self.sweep(cursor)
        self.assertEqual(revoke.call_args[0][2], ["hs-u1"])
        expired = cursor.updates("UPDATE hotspot_vouchers SET status = 'used'")
        self.assertEqual(expired[0][1][1:], ("pu-1", "hs-u1"))
        self.assertIn("expired", self.events(cursor))
        self.assertEqual(cursor.updates("UPDATE hotspot_purchases pu")[0][1], ("pu-1",))
        self.assertTrue(db.committed)

    def test_offline_phone_still_counts(self):
        # A one-day package bought 25 hours ago ends even if the phone was
        # disconnected for most of it.
        cursor = ExpiryCursor(purchases=[{
            "kind": "purchase", "grant_id": "pu-9", "username": "hs-pay", "password": "x",
            "started": datetime.now() - timedelta(hours=25), "periods": 1,
            "paused_at": None, "paused_seconds": 0, "mac": "AA:BB:CC:00:00:09",
            "purchase_id": "pu-9", "device_id": "router-1",
            "tunnel_ip": "10.88.0.5", "api_secret": "sealed",
            "validity_amount": 1, "validity_unit": "days",
        }])
        revoke, _db = self.sweep(cursor)
        self.assertEqual(revoke.call_args[0][2], ["hs-pay"])

    def test_router_offline_pauses_the_clock(self):
        cursor = ExpiryCursor(vouchers=[clock_grant(started=datetime.now() - timedelta(days=2))])
        revoke, _db = self.sweep(cursor, offline=True)
        revoke.assert_not_called()
        paused = cursor.updates("UPDATE hotspot_vouchers SET paused_at = NOW()")
        self.assertEqual(paused[0][1], ("v1",))
        self.assertEqual(self.events(cursor), ["router_offline"])
        self.assertFalse(cursor.updates("UPDATE hotspot_purchases"))

    def test_paused_clock_waits_for_the_device_to_log_back_in(self):
        grant = clock_grant(
            started=datetime.now() - timedelta(days=3),
            paused_at=datetime.now() - timedelta(days=2),
        )
        cursor = ExpiryCursor(vouchers=[grant])
        revoke, _db = self.sweep(cursor, online=())
        revoke.assert_not_called()
        self.assertEqual(self.events(cursor), ["router_online"])
        self.assertFalse(cursor.updates("UPDATE hotspot_vouchers SET paused_seconds"))
        cursor = ExpiryCursor(vouchers=[dict(grant, router_back_at=datetime.now())])
        revoke, _db = self.sweep(cursor, online=("hs-u1",))
        revoke.assert_not_called()
        resumed = cursor.updates("UPDATE hotspot_vouchers SET paused_seconds")
        self.assertEqual(resumed[0][1], ("v1",))
        self.assertEqual(self.events(cursor), ["reconnected"])

    def test_connect_and_disconnect_are_logged(self):
        cursor = ExpiryCursor(vouchers=[clock_grant()])
        self.sweep(cursor, online=("hs-u1",))
        self.assertEqual(self.events(cursor), ["connected"])
        cursor = ExpiryCursor(vouchers=[clock_grant(seen_online=1)])
        self.sweep(cursor, online=())
        self.assertEqual(self.events(cursor), ["disconnected"])
        cursor = ExpiryCursor(vouchers=[clock_grant(seen_online=1)])
        self.sweep(cursor, online=("hs-u1",))
        self.assertEqual(self.events(cursor), [])

    def test_paused_time_is_added_back(self):
        # 25 hours since start with 2 hours paused: a one-day grant has 1 hour left.
        grant = clock_grant(started=datetime.now() - timedelta(hours=25), paused_seconds=7200)
        ends = portal_server.hotspot_grant_ends(grant)
        self.assertGreater(ends, datetime.now() + timedelta(minutes=50))
        cursor = ExpiryCursor(vouchers=[grant])
        revoke, _db = self.sweep(cursor)
        revoke.assert_not_called()

    def test_live_grant_found_for_returning_device(self):
        cursor = ExpiryCursor(vouchers=[
            clock_grant(started=datetime.now() - timedelta(days=3), paused_at=datetime.now() - timedelta(days=2)),
        ])
        found = portal_server.hotspot_live_grant(cursor, "router-1", "aa:bb:cc:00:00:01")
        self.assertEqual(found["username"], "hs-u1")
        self.assertIsNone(portal_server.hotspot_live_grant(cursor, "router-2", "aa:bb:cc:00:00:01"))
        cursor = ExpiryCursor(vouchers=[clock_grant(started=datetime.now() - timedelta(days=2))])
        self.assertIsNone(portal_server.hotspot_live_grant(cursor, "router-1", "AA:BB:CC:00:00:01"))

    def test_ended_purchase_is_not_reconnected_by_the_sweep(self):
        captured = {}

        def rows(_cursor, where, params):
            captured["where"] = where
            return []

        with mock.patch.object(portal_server, "_hotspot_pending_rows", rows):
            portal_server.hotspot_unauthorized(object(), 60)
        self.assertIn("pu.ended_at IS NULL", captured["where"])


class ByteLimitResolutionTests(unittest.TestCase):
    def test_byte_limits_resolve_package_rules(self):
        row = {
            "data_allowance_amount": "2.00", "data_allowance_unit": "GB", "data_allowance_action": "throttle",
            "data_throttle_download": 1, "data_throttle_upload": 2,
            "data_reset_amount": 1, "data_reset_unit": "days",
            "fair_use_amount": "500", "fair_use_unit": "MB", "fair_use_action": "disconnect",
        }
        limits = pppoe_store.hotspot_byte_limits(row)
        self.assertEqual(limits["data"]["bytes"], 2 * 1024**3)
        self.assertEqual(limits["data"]["rate"], "2M/1M")
        self.assertEqual(limits["data"]["reset"], 86400)
        self.assertEqual(limits["fair"]["bytes"], 500 * 1024**2)
        self.assertEqual(pppoe_store.hotspot_native_cap(limits), 500 * 1024**2)

    def test_native_cap_skips_resetting_limits(self):
        limits = {"data": {"bytes": 1024, "action": "disconnect", "reset": 86400}}
        self.assertIsNone(pppoe_store.hotspot_native_cap(limits))

    def test_pending_row_carries_limits(self):
        row = {
            "purchase_id": "pu-1", "client_id": "c1", "device_id": "d1", "package_id": "pkg-1",
            "mac": "AA:BB:CC:DD:EE:FF", "ip": "10.5.50.10", "periods": 1,
            "download_mbps": 10, "upload_mbps": 5, "devices": 1,
            "validity_amount": 1, "validity_unit": "days",
            "fair_use_amount": "1.00", "fair_use_unit": "GB", "fair_use_action": "throttle",
            "fair_throttle_download": 1, "fair_throttle_upload": 1,
        }
        pending = portal_server.hotspot_pending_from_row(row)
        self.assertEqual(pending["limits"]["fair"]["rate"], "1M/1M")

    def test_pending_row_carries_burst_and_grant_rate_doubles(self):
        row = {
            "purchase_id": "pu-1", "client_id": "c1", "device_id": "d1", "package_id": "pkg-1",
            "mac": "AA:BB:CC:DD:EE:FF", "ip": "10.5.50.10", "periods": 1,
            "download_mbps": 10, "upload_mbps": 5, "devices": 1,
            "validity_amount": 1, "validity_unit": "days",
            "burst_enabled": 1, "burst_time_seconds": 15,
        }
        pending = portal_server.hotspot_pending_from_row(row)
        self.assertEqual(pending["burst"], 1)
        self.assertEqual(pending["burst_seconds"], 15)

    def test_grant_rate_limit_uses_package_burst(self):
        pending = {
            "package_id": "pkg-12345678",
            "upload": 5,
            "download": 10,
            "burst": 1,
            "burst_seconds": 15,
            "api_secret": "sealed",
            "tunnel_ip": "10.88.0.5",
            "ip": "10.5.50.10",
            "mac": "AA:BB:CC:DD:EE:FF",
            "seconds": 86400,
            "limits": {},
        }
        captured = {}
        with mock.patch.object(routeros_api, "open_password", return_value="pw"), mock.patch.object(
            routeros_api, "authorize_hotspot_client", return_value={"online": True}
        ) as authorize:
            portal_server.authorize_hotspot_grant(pending)
        args, _kwargs = authorize.call_args
        self.assertEqual(args[7], "5M/10M 10M/20M 5M/10M 15/15")

    def test_package_fields_validate_the_burst_window(self):
        base = {
            "name": "Home 10", "serviceType": "pppoe", "price": "2500", "billingModel": "recurring",
            "downloadMbps": 10, "uploadMbps": 5, "validityAmount": 1, "validityUnit": "months",
            "status": "active",
        }
        fields = api.clean_package_fields({**base, "burstEnabled": True})
        self.assertEqual(fields["burst_enabled"], 1)
        self.assertEqual(fields["burst_seconds"], 8)
        fields = api.clean_package_fields({**base, "burstEnabled": True, "burstTimeSeconds": 30})
        self.assertEqual(fields["burst_seconds"], 30)
        fields = api.clean_package_fields({**base, "burstEnabled": False, "burstTimeSeconds": "junk"})
        self.assertEqual(fields["burst_enabled"], 0)
        with self.assertRaises(api.ApiError):
            api.clean_package_fields({**base, "burstEnabled": True, "burstTimeSeconds": 0})
        with self.assertRaises(api.ApiError):
            api.clean_package_fields({**base, "burstEnabled": True, "burstTimeSeconds": 301})
        with self.assertRaises(api.ApiError):
            api.clean_package_fields({**base, "burstEnabled": True, "burstTimeSeconds": "soon"})
