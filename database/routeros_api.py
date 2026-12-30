"""Read-only RouterOS API client and sealed API passwords.

The management user created by the WinBox script is isp-centric.
Passwords are sealed before they are stored. Live reads use the tunnel
address and never change router configuration.
"""

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import socket
import threading
import time
from datetime import datetime, timedelta

import wg_host

API_USER = "isp-centric"
API_PORT = 8728
DEV_PASSWORD = "Itsispcentric@001"


def sample_router(name):
    """Development stand-in used when no router is connected."""
    return {
        "reachable": True,
        "sample": True,
        "identity": name or "Sample router",
        "board": "hAP ax3",
        "version": "7.16.2",
        "uptime": "3d14h22m",
        "cpuLoad": "6",
        "cpu": "ARM64",
        "architecture": "arm64",
        "platform": "MikroTik",
        "freeMemory": "820 MB",
        "totalMemory": "1024 MB",
        "interfaces": [
            {"name": "ether1", "type": "ether", "running": True, "disabled": False, "comment": "WAN", "rxByte": "482334720", "txByte": "91234560"},
            {"name": "bridge", "type": "bridge", "running": True, "disabled": False, "comment": "LAN", "rxByte": "120448000", "txByte": "88442210"},
            {"name": "ether2", "type": "ether", "running": True, "disabled": False, "comment": "PPPoE", "rxByte": "2201100", "txByte": "884400"},
            {"name": "ether3", "type": "ether", "running": True, "disabled": False, "comment": "Hotspot", "rxByte": "5512000", "txByte": "2211000"},
            {"name": "isp-centric", "type": "wg", "running": False, "disabled": False, "comment": "Management tunnel", "rxByte": "0", "txByte": "0"},
        ],
        "interfaceCount": 5,
        "hotspotActive": 12,
        "pppoeActive": 48,
        "health": sample_health(),
    }


def duration_label(started, ended, now=None):
    now = now or datetime.now()
    finish = ended or now
    seconds = max(0, int((finish - started).total_seconds()))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m" if seconds == 0 else f"{minutes}m {seconds}s"
    return f"{seconds}s"


def health_event(subject, reason, started, ended, now=None):
    now = now or datetime.now()
    return {
        "subject": subject,
        "reason": reason,
        "startedAt": started.isoformat(sep=" ", timespec="seconds"),
        "endedAt": ended.isoformat(sep=" ", timespec="seconds") if ended else None,
        "duration": duration_label(started, ended, now),
        "open": ended is None,
    }


TREND_SCALES = ("live", "hours", "days", "weeks", "month", "year")


def trend_since(scale, now):
    if scale == "days":
        return now - timedelta(days=7)
    if scale == "hours":
        return now - timedelta(hours=3)
    if scale == "weeks":
        return now - timedelta(weeks=8)
    if scale == "month":
        return now - timedelta(days=30)
    if scale == "year":
        return now - timedelta(days=370)
    return now - timedelta(hours=1)


def trend_buckets(scale, now):
    now = now.replace(microsecond=0)
    if scale == "days":
        start = now.replace(hour=0, minute=0, second=0) - timedelta(days=6)
        return [(start + timedelta(days=i), start + timedelta(days=i + 1), (start + timedelta(days=i)).strftime("%a")) for i in range(7)]
    if scale == "weeks":
        start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0) - timedelta(weeks=7)
        return [(start + timedelta(weeks=i), start + timedelta(weeks=i + 1), (start + timedelta(weeks=i)).strftime("%d %b")) for i in range(8)]
    if scale == "month":
        start = now.replace(hour=0, minute=0, second=0) - timedelta(days=29)
        return [(start + timedelta(days=i), start + timedelta(days=i + 1), (start + timedelta(days=i)).strftime("%d")) for i in range(30)]
    if scale == "year":
        month = now.replace(day=1, hour=0, minute=0, second=0)
        for _ in range(11):
            month = (month - timedelta(days=1)).replace(day=1)
        buckets = []
        for _ in range(12):
            nxt = month.replace(year=month.year + 1, month=1) if month.month == 12 else month.replace(month=month.month + 1)
            buckets.append((month, nxt, month.strftime("%b")))
            month = nxt
        return buckets
    if scale == "hours":
        end = now.replace(second=0)
        end = end.replace(minute=(end.minute // 15) * 15) + timedelta(minutes=15)
        return [
            (end - timedelta(minutes=15 * (12 - i)), end - timedelta(minutes=15 * (11 - i)), (end - timedelta(minutes=15 * (12 - i))).strftime("%H:%M"))
            for i in range(12)
        ]
    end = now.replace(second=0)
    end = end.replace(minute=(end.minute // 5) * 5) + timedelta(minutes=5)
    return [
        (end - timedelta(minutes=5 * (12 - i)), end - timedelta(minutes=5 * (11 - i)), (end - timedelta(minutes=5 * (12 - i))).strftime("%H:%M"))
        for i in range(12)
    ]


def trend_series(spans, now=None, scale="live"):
    now = now or datetime.now().replace(microsecond=0)
    if scale not in TREND_SCALES:
        scale = "live"
    points = []
    for start, end, label in trend_buckets(scale, now):
        minutes = 0
        count = 0
        window_end = min(end, now)
        for started, ended in spans:
            finish = ended or now
            overlap_start = max(started, start)
            overlap_end = min(finish, window_end)
            if overlap_end > overlap_start:
                seconds = int((overlap_end - overlap_start).total_seconds())
                minutes += seconds // 60 if seconds >= 60 else 1
            if start <= started < end:
                count += 1
        points.append({"label": label, "date": start.isoformat(sep=" ", timespec="minutes"), "minutes": minutes, "drops": count})
    return points


def sample_setup(name):
    """Development stand-in used when no router is connected."""
    return {
        "reachable": True,
        "sample": True,
        "identity": name or "Sample router",
        "dns": "1.1.1.1,8.8.8.8",
        "ntpEnabled": True,
        "services": [
            {"name": "winbox", "port": "8291", "disabled": False, "address": ""},
            {"name": "api", "port": "8728", "disabled": False, "address": ""},
            {"name": "ssh", "port": "22", "disabled": True, "address": ""},
            {"name": "www", "port": "80", "disabled": True, "address": ""},
        ],
        "users": [
            {"name": "admin", "group": "full", "disabled": False},
            {"name": API_USER, "group": "isp-centric-api", "disabled": False},
        ],
        "wifi": [
            {
                "name": "wifi1",
                "ssid": "Sample",
                "password": "",
                "passwordVisible": False,
                "disabled": False,
                "security": "default",
                "kind": "wifi",
            },
            {
                "name": "wifi2",
                "ssid": "Guest",
                "password": "",
                "passwordVisible": False,
                "disabled": True,
                "security": "guest",
                "kind": "wifi",
            },
        ],
    }


def sample_health(now=None):
    now = now or datetime.now().replace(microsecond=0)
    spans = [
        (now - timedelta(days=6, hours=2), now - timedelta(days=6, hours=2) + timedelta(minutes=22)),
        (now - timedelta(days=4, hours=3), now - timedelta(days=4, hours=3) + timedelta(minutes=41)),
        (now - timedelta(days=3, hours=1), now - timedelta(days=3, hours=1) + timedelta(minutes=9)),
        (now - timedelta(days=2, hours=6), now - timedelta(days=2, hours=6) + timedelta(minutes=12)),
        (now - timedelta(hours=26, minutes=18), now - timedelta(hours=26)),
        (now - timedelta(hours=5, minutes=6), now - timedelta(hours=5)),
        (now - timedelta(minutes=50), now - timedelta(minutes=46)),
        (now - timedelta(minutes=42), None),
        (now - timedelta(days=40), now - timedelta(days=40) + timedelta(minutes=35)),
        (now - timedelta(days=200), now - timedelta(days=200) + timedelta(minutes=28)),
    ]
    reasons = [
        ("ether1", "No carrier on the WAN port"),
        ("ether1", "No carrier on the WAN port"),
        ("ether3", "Hotspot interface stopped running"),
        ("ether2", "PPPoE interface stopped running"),
        ("ether1", "No carrier on the WAN port"),
        ("ether2", "PPPoE interface stopped running"),
        ("ether1", "No carrier on the WAN port"),
        ("isp-centric", "Management tunnel did not answer"),
        ("ether1", "No carrier on the WAN port"),
        ("ether2", "PPPoE interface stopped running"),
    ]
    drops = [health_event(subject, reason, started, ended, now) for (subject, reason), (started, ended) in zip(reasons, spans)]
    drops.sort(key=lambda item: item["startedAt"], reverse=True)
    trends = {scale: trend_series(spans, now, scale) for scale in TREND_SCALES}
    return {"drops": drops[:8], "trend": trends["live"], "trends": trends}


class RouterError(Exception):
    pass


def script_is_allowed(source):
    """Only the selection scripts from this app may be sent to a router."""
    text = str(source or "")
    if len(text) < 8 or len(text) > 20000 or "ISP CENTRIC" not in text:
        return False
    lowered = text.lower()
    blocked = (
        "reboot",
        "reset-configuration",
        "/system backup",
        "/system/backup",
        "/user",
        "/tool",
        "/file",
        "/export",
        "/import",
        "password=",
        "/system script",
        "/system/script",
        "/ip firewall nat",
        "/ip route",
    )
    return not any(item in lowered for item in blocked)


def run_script(host, password, source, timeout=8, port=API_PORT, opener=None):
    """Run one checked selection. The temporary script is removed afterward."""
    if not script_is_allowed(source):
        raise RouterError("That choice cannot be applied.")
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    name = "isp-centric-apply"
    script_id = ""
    reader = None
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        existing = talk(sock, reader, ["/system/script/print"])
        for row in existing:
            if row.get("name") == name and _row_id(row):
                talk(sock, reader, ["/system/script/remove", f"=.id={_row_id(row)}"])
        added = talk(sock, reader, ["/system/script/add", f"=name={name}", f"=source={source}"])
        script_id = next((row.get("ret") for row in added if row.get("ret")), "")
        if not script_id:
            listed = talk(sock, reader, ["/system/script/print"])
            script_id = next((_row_id(row) for row in listed if row.get("name") == name), "")
        if not script_id:
            raise RouterError("The router did not accept this choice.")
        talk(sock, reader, ["/system/script/run", f"=.id={script_id}"])
    finally:
        if script_id and reader is not None:
            try:
                talk(sock, reader, ["/system/script/remove", f"=.id={script_id}"])
            except Exception:
                pass
        sock.close()
    return {"applied": True, "message": "The router matches this choice."}


def seal_key():
    secret = os.environ.get("ISP_ROUTER_SECRET") or os.environ.get("ISP_ACCOUNT_CODE_SECRET") or "isp-centric-router"
    return hashlib.sha256(secret.encode()).digest()


def seal_password(password):
    if not isinstance(password, str) or not password:
        raise RouterError("Enter the API password from the WinBox script.")
    if password == DEV_PASSWORD and os.environ.get("ISP_ENV") == "production":
        raise RouterError("That example password cannot be used in production. Run the onboarding script to set a unique one.")
    nonce = os.urandom(16)
    raw = password.encode()
    body = bytes(left ^ right for left, right in zip(raw, keystream(seal_key(), nonce, len(raw))))
    mac = hmac.new(seal_key(), nonce + body, hashlib.sha256).digest()
    return base64.b64encode(nonce + mac + body).decode()


def open_password(sealed):
    try:
        packed = base64.b64decode(sealed.encode(), validate=True)
        nonce, mac, body = packed[:16], packed[16:48], packed[48:]
        expected = hmac.new(seal_key(), nonce + body, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            raise RouterError("saved")
        return bytes(left ^ right for left, right in zip(body, keystream(seal_key(), nonce, len(body)))).decode()
    except RouterError:
        raise RouterError("The saved API password could not be read. Enter it again.") from None
    except Exception as error:
        raise RouterError("The saved API password could not be read. Enter it again.") from error


def keystream(key, nonce, size):
    stream = b""
    counter = 0
    while len(stream) < size:
        stream += hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return stream[:size]


def encode_length(length):
    if length < 0x80:
        return bytes([length])
    if length < 0x4000:
        return (length | 0x8000).to_bytes(2, "big")
    if length < 0x200000:
        return (length | 0xC00000).to_bytes(3, "big")
    if length < 0x10000000:
        return (length | 0xE0000000).to_bytes(4, "big")
    return b"\xf0" + length.to_bytes(4, "big")


def encode_sentence(words):
    payload = b""
    for word in words:
        raw = word.encode()
        payload += encode_length(len(raw)) + raw
    return payload + b"\x00"


class ByteReader:
    def __init__(self, sock):
        self.sock = sock
        self.buffer = b""

    def read(self, size):
        while len(self.buffer) < size:
            try:
                chunk = self.sock.recv(4096)
            except OSError as error:
                # Connect already succeeded — the tunnel is up; the session
                # dropped or timed out. Never report this as a dead tunnel.
                raise RouterError("The management session was interrupted.") from error
            if not chunk:
                raise RouterError("The router closed the API connection.")
            self.buffer += chunk
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def read_length(self):
        first = self.read(1)[0]
        if first < 0x80:
            return first
        if first < 0xC0:
            return ((first & 0x3F) << 8) + self.read(1)[0]
        if first < 0xE0:
            rest = self.read(2)
            return ((first & 0x1F) << 16) + (rest[0] << 8) + rest[1]
        if first < 0xF0:
            rest = self.read(3)
            return ((first & 0x0F) << 24) + (rest[0] << 16) + (rest[1] << 8) + rest[2]
        rest = self.read(4)
        return int.from_bytes(rest, "big")

    def read_sentence(self):
        words = []
        while True:
            length = self.read_length()
            if length == 0:
                return words
            words.append(self.read(length).decode(errors="replace"))


def attributes(words):
    values = {}
    for word in words:
        if word.startswith("="):
            key, _, value = word[1:].partition("=")
            values[key] = value
    return values


def talk(sock, reader, words):
    try:
        sock.sendall(encode_sentence(words))
    except OSError as error:
        raise RouterError("The management session was interrupted.") from error
    rows = []
    trap = None
    while True:
        sentence = reader.read_sentence()
        if not sentence:
            continue
        kind = sentence[0]
        if kind == "!re":
            rows.append(attributes(sentence[1:]))
        elif kind == "!trap":
            trap = attributes(sentence[1:]).get("message") or "The router refused that read."
        elif kind == "!empty":
            continue
        elif kind == "!done":
            if trap:
                raise RouterError(trap)
            done = attributes(sentence[1:])
            if done:
                rows.append(done)
            return rows
        elif kind == "!fatal":
            raise RouterError("The router closed the API session.")
        else:
            raise RouterError("The router sent a reply this service could not read.")


def optional_count(sock, reader, command):
    try:
        return len(talk(sock, reader, [command]))
    except RouterError:
        return None


def optional_rows(sock, reader, command):
    try:
        return talk(sock, reader, [command])
    except RouterError:
        return []


# A management tunnel that just timed out stays marked down briefly so page
# loads fail fast instead of every read paying the full connect timeout.
_DOWN_TTL = 20.0
_down_hosts = {}
_down_lock = threading.Lock()


def dial(host, port, timeout, opener=None):
    """TCP connect for live reads; negative-caches dead tunnels for _DOWN_TTL."""
    if opener is not None:
        return opener((host, port), timeout)
    key = (host, port)
    with _down_lock:
        if _down_hosts.get(key, 0) > time.monotonic():
            raise RouterError("The management tunnel did not answer.")
    try:
        sock = socket.create_connection((host, port), timeout)
    except OSError as error:
        with _down_lock:
            _down_hosts[key] = time.monotonic() + _DOWN_TTL
        raise RouterError("The management tunnel did not answer.") from error
    with _down_lock:
        _down_hosts.pop(key, None)
    return sock


def login(sock, reader, password):
    rows = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
    if any(row.get("ret") for row in rows):
        raise RouterError("This router still uses the old API login. RouterOS 7 is required.")


def memory_label(value):
    try:
        amount = int(value)
    except (TypeError, ValueError):
        return None
    mb = amount / (1024 * 1024)
    if abs(mb - round(mb)) < 0.05:
        return f"{round(mb):.0f} MB"
    return f"{mb:.1f} MB"


def interface_outage(item):
    """A down bridge port with nothing plugged in is not an outage."""
    if not isinstance(item, dict) or item.get("disabled") or item.get("running"):
        return None
    if item.get("slave") or item.get("type") == "loopback":
        return None
    name = item.get("name") or "Interface"
    return f"{name} link down"


ROLE_LABELS = {
    "wan": "WAN",
    "lan": "LAN",
    "hotspot": "Hotspot",
    "pppoe": "PPPoE",
    "static": "Static",
    "dhcp": "DHCP",
}


def label_port_roles(interfaces, plan):
    if not isinstance(plan, dict):
        return interfaces
    for item in interfaces or []:
        if item.get("comment"):
            continue
        uses = plan.get(item.get("name")) or []
        if not isinstance(uses, list):
            continue
        label = ", ".join(ROLE_LABELS[use] for use in uses if use in ROLE_LABELS)
        if label:
            item["comment"] = label
    return interfaces


def _interface_rows(interfaces):
    running = []
    for row in interfaces:
        name = row.get("name") or ""
        if row.get("dynamic") == "true" or (name.startswith("<") and name.endswith(">")):
            continue
        running.append(
            {
                "name": name,
                "type": row.get("type") or "",
                "running": row.get("running") == "true",
                "disabled": row.get("disabled") == "true",
                "comment": row.get("comment") or "",
                "slave": row.get("slave") == "true",
                "rxByte": row.get("rx-byte") or "0",
                "txByte": row.get("tx-byte") or "0",
            }
        )
    return running[:40]


def read_router_ports(host, password, timeout=4, port=API_PORT, opener=None):
    """Fast port list for setup pages — login + interfaces only."""
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        interfaces = talk(sock, reader, ["/interface/print"])
    finally:
        sock.close()
    running = _interface_rows(interfaces)
    return {
        "reachable": True,
        "interfaces": running,
        "interfaceCount": len(running),
    }


def read_router(host, password, timeout=4, port=API_PORT, opener=None):
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        identity = talk(sock, reader, ["/system/identity/print"])
        resource = talk(sock, reader, ["/system/resource/print"])
        interfaces = talk(sock, reader, ["/interface/print"])
        hotspot = optional_count(sock, reader, "/ip/hotspot/active/print")
        pppoe = optional_count(sock, reader, "/ppp/active/print")
    finally:
        sock.close()
    info = resource[0] if resource else {}
    names = identity[0] if identity else {}
    running = _interface_rows(interfaces)
    return {
        "reachable": True,
        "identity": names.get("name") or "",
        "board": info.get("board-name") or "",
        "version": info.get("version") or "",
        "uptime": info.get("uptime") or "",
        "cpuLoad": info.get("cpu-load") or "",
        "cpu": info.get("cpu") or "",
        "architecture": info.get("architecture-name") or "",
        "platform": info.get("platform") or "",
        "freeMemory": memory_label(info.get("free-memory")),
        "totalMemory": memory_label(info.get("total-memory")),
        "interfaces": running,
        "interfaceCount": len(running),
        "hotspotActive": hotspot,
        "pppoeActive": pppoe,
    }


def _rate_snapshot(row):
    def rate(key):
        try:
            return int(float(row.get(key) or 0))
        except (TypeError, ValueError):
            return 0

    return {"rxBps": rate("rx-bits-per-second"), "txBps": rate("tx-bits-per-second")}


def _monitor_rates(sock, reader, username):
    try:
        rows = talk(sock, reader, ["/interface/monitor-traffic", f"=interface=<pppoe-{username}>", "=once="])
    except RouterError:
        return None
    return _rate_snapshot(rows[0] if rows else {})


def subscriber_rates(host, password, username, timeout=4, port=API_PORT, opener=None):
    """Instantaneous rx/tx rates for the subscriber's dynamic <pppoe-username> interface."""
    sock = dial(host, port, timeout, opener)
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login(sock, reader, password)
        return _monitor_rates(sock, reader, username)
    finally:
        sock.close()


def norm_mac(value):
    return "".join(ch for ch in (value or "") if ch.isalnum()).upper()


def uptime_seconds(value):
    """RouterOS uptime strings like '1w2d3h4m5s' or '18m29s' → seconds."""
    scale = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(amount) * scale[unit] for amount, unit in re.findall(r"(\d+)([wdhms])", value or ""))


def byte_count(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _session_rows(servers, actives, counters, username):
    sessions = []
    for server in servers:
        if server.get("user") != username or server.get("dynamic") != "true":
            continue
        mac = server.get("remote-address") or ""
        active = next((row for row in actives if norm_mac(row.get("caller-id")) == norm_mac(mac)), {})
        iface = counters.get(server.get("name")) or {}
        uptime = server.get("uptime") or active.get("uptime") or ""
        sessions.append(
            {
                "mac": mac or active.get("caller-id") or "",
                "ip": active.get("address") or "",
                "interface": server.get("interface") or "",
                "uptime": uptime,
                "seconds": uptime_seconds(uptime),
                "bytesIn": byte_count(iface.get("rx-byte")),
                "bytesOut": byte_count(iface.get("tx-byte")),
            }
        )
    if not sessions:
        for active in actives:
            iface = counters.get(f"<pppoe-{username}>") or {}
            uptime = active.get("uptime") or ""
            sessions.append(
                {
                    "mac": active.get("caller-id") or "",
                    "ip": active.get("address") or "",
                    "interface": "",
                    "uptime": uptime,
                    "seconds": uptime_seconds(uptime),
                    "bytesIn": byte_count(iface.get("rx-byte")),
                    "bytesOut": byte_count(iface.get("tx-byte")),
                }
            )
    return sessions


def live_sessions(host, password, username, timeout=4, port=API_PORT, opener=None):
    """Live PPPoE sessions for a subscriber, read straight from the router.

    Returns one entry per dialed-in device: {mac, ip, uptime, seconds,
    bytesIn, bytesOut}. Raises RouterError when the router can't be read.
    """
    sock = dial(host, port, timeout, opener)
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login(sock, reader, password)
        servers = talk(sock, reader, ["/interface/pppoe-server/print"])
        actives = [row for row in talk(sock, reader, ["/ppp/active/print"]) if row.get("name") == username]
        counters = {row.get("name"): row for row in talk(sock, reader, ["/interface/print"])}
    finally:
        sock.close()
    return _session_rows(servers, actives, counters, username)


def is_bridge_interface(name):
    """True for bridge / bridge1-style names that cover the whole LAN."""
    text = str(name or "").strip().lower()
    return text == "bridge" or text.startswith("bridge")


def subscriber_access_port(bridge_hosts, peer_mac="", hint=""):
    """Narrow a PPPoE access hint to the port the dialing CPE is learned on.

    PPPoE servers often listen on a bridge, so the live session's interface is
    the bridge itself. Using that as a LAN scope would attribute every host on
    the bridge (hotspot guests, other customers) to one subscriber. Prefer the
    bridge-host on-interface for the dialing MAC; refuse a bare bridge hint.
    """
    hint = str(hint or "").strip()
    peer = norm_mac(peer_mac)
    if peer:
        for row in bridge_hosts or []:
            if norm_mac(row.get("mac-address")) != peer:
                continue
            port_name = str(row.get("on-interface") or "").strip()
            if port_name:
                return port_name
    if hint and not is_bridge_interface(hint):
        return hint
    return ""


def rate_bps(value):
    """'12.4Mbps' / '500kbps' / a raw number → bits per second."""
    text = str(value if value is not None else "").strip().lower()
    for tail in ("bps", "bit/s", "bit"):
        if text.endswith(tail):
            text = text[: -len(tail)]
            break
    for suffix, scale in (("g", 1_000_000_000), ("m", 1_000_000), ("k", 1_000)):
        if text.endswith(suffix):
            try:
                return int(float(text[:-1]) * scale)
            except (TypeError, ValueError):
                return 0
    try:
        return int(float(text or 0))
    except (TypeError, ValueError):
        return 0


def connection_host(value):
    """'10.10.0.5:4043' → '10.10.0.5'."""
    text = str(value or "").strip()
    return text.rsplit(":", 1)[0] if ":" in text else text


def _collect_gadgets(arp, leases, bridge_hosts, hotspot_hosts, hotspot_active, interface, peer_mac):
    """Merge the LAN tables into per-MAC gadget entries. None = scope refused."""
    interface = str(interface or "").strip()
    if peer_mac or is_bridge_interface(interface):
        interface = subscriber_access_port(bridge_hosts, peer_mac, interface)
        if not interface:
            return None

    scoped = set()
    if interface:
        for row in arp:
            if row.get("interface") == interface:
                scoped.add(norm_mac(row.get("mac-address")))
        for row in bridge_hosts:
            if row.get("on-interface") == interface:
                scoped.add(norm_mac(row.get("mac-address")))
        scoped.discard("")

    def allowed(mac):
        return bool(norm_mac(mac)) and (not interface or norm_mac(mac) in scoped)

    gadgets = {}

    def entry(mac):
        key = norm_mac(mac)
        if not key:
            return None
        return gadgets.setdefault(
            key,
            {
                "mac": mac,
                "ip": "",
                "name": "",
                "interface": "",
                "online": False,
                "authorized": False,
                "uptime": "",
                "seconds": 0,
                "bytesIn": 0,
                "bytesOut": 0,
                "downBps": 0,
                "upBps": 0,
                "lastSeen": "",
                "via": "lan",
            },
        )

    for row in bridge_hosts:
        if not allowed(row.get("mac-address")) or row.get("local") == "true":
            continue
        item = entry(row.get("mac-address"))
        if item:
            item["interface"] = row.get("on-interface") or item["interface"]
            item["online"] = True
    for row in arp:
        if not allowed(row.get("mac-address")):
            continue
        item = entry(row.get("mac-address"))
        if item:
            item["ip"] = row.get("address") or item["ip"]
            item["interface"] = row.get("interface") or item["interface"]
            if row.get("complete") == "true" and row.get("invalid") != "true":
                item["online"] = True
    for row in leases:
        if not allowed(row.get("mac-address")):
            continue
        item = entry(row.get("mac-address"))
        if item:
            item["ip"] = row.get("address") or item["ip"]
            item["name"] = row.get("host-name") or item["name"]
            item["lastSeen"] = row.get("last-seen") or item["lastSeen"]
            item["via"] = "dhcp"
    for row in hotspot_hosts:
        if not allowed(row.get("mac-address")):
            continue
        item = entry(row.get("mac-address"))
        if item:
            item["ip"] = row.get("to-address") or row.get("address") or item["ip"]
            item["online"] = True
            item["authorized"] = item["authorized"] or row.get("authorized") == "true"
            uptime = row.get("uptime") or ""
            item["uptime"] = item["uptime"] or uptime
            item["seconds"] = max(item["seconds"], uptime_seconds(uptime))
            item["bytesIn"] += byte_count(row.get("bytes-in"))
            item["bytesOut"] += byte_count(row.get("bytes-out"))
            item["via"] = "hotspot"
    for row in hotspot_active:
        if not allowed(row.get("mac-address")):
            continue
        item = entry(row.get("mac-address"))
        if item:
            item["ip"] = row.get("address") or item["ip"]
            item["name"] = row.get("user") or item["name"]
            item["online"] = True
            item["authorized"] = True
            uptime = row.get("uptime") or ""
            item["uptime"] = uptime or item["uptime"]
            item["seconds"] = max(item["seconds"], uptime_seconds(uptime))
            item["bytesIn"] += byte_count(row.get("bytes-in"))
            item["bytesOut"] += byte_count(row.get("bytes-out"))
            item["via"] = "hotspot"
    return list(gadgets.values())


def _merge_registrations(gadgets, rows):
    """Fold wireless/CAPsMAN registration stats into already-scoped gadgets.

    Rows only enrich gadgets the port scope already admitted — a shared CAP
    serving other customers must not leak their MACs in. 'bytes' is the AP's
    'tx,rx' counter pair: tx toward the client (out of the router), rx from
    it (in). rx/tx-rate are negotiated PHY rates, not live throughput, so
    they stay out of downBps/upBps. last-ip can surface a client address the
    NAS never ARP'd for — useful on its own, and it lets the connection table
    match the gadget when the address is one the NAS routes.
    """
    by_mac = {norm_mac(item["mac"]): item for item in gadgets}
    for row in rows or []:
        item = by_mac.get(norm_mac(row.get("mac-address")))
        if item is None:
            continue
        sent, _, received = str(row.get("bytes") or "").partition(",")
        item["bytesOut"] += byte_count(sent)
        item["bytesIn"] += byte_count(received)
        item["ip"] = item["ip"] or str(row.get("last-ip") or "").strip()
        item["online"] = True
        uptime = str(row.get("uptime") or "")
        item["uptime"] = uptime or item["uptime"]
        item["seconds"] = max(item["seconds"], uptime_seconds(uptime))
        if item["via"] in ("lan", "dhcp"):
            item["via"] = "wifi"


def _proven_gadget(item):
    """Keep only LAN entries an actual endpoint sighting backs.

    A bare bridge-host MAC is not a gadget — a CPE's own secondary
    interfaces (LAN ports, radios, relay MACs) and other on-port network
    equipment show up exactly the same way and are indistinguishable from
    end devices at L2. An IP, a DHCP lease, a hotspot or wireless
    registration, or tracked traffic proves an endpoint; MAC-only entries
    are infrastructure and drop out of the list.
    """
    return bool(
        item["ip"]
        or item["via"] != "lan"
        or item["seconds"]
        or item["bytesIn"]
        or item["bytesOut"]
        or item["authorized"]
    )


def lan_gadgets(host, password, interface="", peer_mac="", timeout=4, port=API_PORT, opener=None):
    """End devices the router can see on its LAN.

    Sources: ARP, DHCP leases, bridge hosts, and hotspot hosts/actives.
    When interface is set (the subscriber's access VLAN or port) only
    gadgets learned on that interface are kept — they sit behind that
    subscriber's router. A router doing its own NAT hides its LAN, so
    only bridged devices ever appear here.

    Entries seen only as a MAC in the bridge host table are dropped —
    the CPE's own secondary interfaces and other on-port equipment look
    identical at L2. A gadget needs an IP or a DHCP / hotspot / wireless
    / connection sighting to be listed.

    peer_mac (the dialing CPE) narrows a bridge-wide PPPoE service interface
    down to that CPE's bridge port so one session never absorbs the LAN.

    Gadgets with an IP the NAS routes for get real traffic: tracked
    connections are summed into per-device bytes and live down/up rates.
    The connection table is only read when at least one gadget has an IP —
    behind a NAT'd CPE no per-device traffic is knowable, so the read is
    skipped. DNS static entries name gadgets without a DHCP host-name.

    Wireless clients registered on the NAS's own interfaces or on CAPsMAN
    CAPs get byte counters, uptime and a last-seen IP even when the LAN is
    NAT'd — registration rows only ever enrich gadgets the port scope
    already admitted.
    """
    sock = dial(host, port, timeout, opener)
    dns_static = []
    connections = []
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login(sock, reader, password)
        arp = optional_rows(sock, reader, "/ip/arp/print")
        leases = optional_rows(sock, reader, "/ip/dhcp-server/lease/print")
        bridge_hosts = optional_rows(sock, reader, "/interface/bridge/host/print")
        hotspot_hosts = optional_rows(sock, reader, "/ip/hotspot/host/print")
        hotspot_active = optional_rows(sock, reader, "/ip/hotspot/active/print")
        gadgets = _collect_gadgets(arp, leases, bridge_hosts, hotspot_hosts, hotspot_active, interface, peer_mac)
        if gadgets is None:
            return []
        _merge_registrations(
            gadgets,
            optional_rows(sock, reader, "/caps-man/registration-table/print")
            + optional_rows(sock, reader, "/interface/wireless/registration-table/print"),
        )
        gadgets = [item for item in gadgets if _proven_gadget(item)]
        if any(item["ip"] for item in gadgets):
            dns_static = optional_rows(sock, reader, "/ip/dns/static/print")
            connections = optional_rows(sock, reader, "/ip/firewall/connection/print")
    finally:
        sock.close()
    return _finish_gadgets(gadgets, dns_static, connections)


def _finish_gadgets(gadgets, dns_static, connections):
    """Name gadgets from DNS static entries, fold connection-table bytes and
    live rates into IP-bearing gadgets, and order the list for display."""
    by_ip = {}
    for item in gadgets:
        if item["ip"]:
            by_ip.setdefault(item["ip"], item)
    for row in dns_static:
        name = str(row.get("name") or "").strip()
        item = by_ip.get(str(row.get("address") or "").strip())
        if name and item is not None and not item["name"]:
            item["name"] = name
    for row in connections:
        src = by_ip.get(connection_host(row.get("src-address")))
        dst = by_ip.get(connection_host(row.get("dst-address")))
        orig = byte_count(row.get("orig-bytes"))
        repl = byte_count(row.get("repl-bytes"))
        orig_rate = rate_bps(row.get("orig-rate"))
        repl_rate = rate_bps(row.get("repl-rate"))
        if src is not None:
            src["bytesIn"] += orig
            src["bytesOut"] += repl
            src["upBps"] += orig_rate
            src["downBps"] += repl_rate
            src["online"] = True
        if dst is not None:
            dst["bytesOut"] += orig
            dst["bytesIn"] += repl
            dst["downBps"] += orig_rate
            dst["upBps"] += repl_rate
            dst["online"] = True
    return sorted(gadgets, key=lambda item: (not item["online"], -(item["downBps"] + item["upBps"]), item["name"] or item["mac"]))[:40]


def subscriber_live(host, password, username, saved_access="", timeout=4, port=API_PORT, opener=None):
    """Everything the PPPoE client page polls, in one API session.

    One connect + login replaces the three separate live_sessions /
    subscriber_rates / lan_gadgets reads, and the LAN tables are only read
    once the session rows prove a safe scope (saved access port, learned
    session interface, or the dialing CPE's MAC). Returns
    {"sessions", "rates", "gadgets"}; raises RouterError when the router
    can't be read.
    """
    sock = dial(host, port, timeout, opener)
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login(sock, reader, password)
        servers = talk(sock, reader, ["/interface/pppoe-server/print"])
        actives = [row for row in talk(sock, reader, ["/ppp/active/print"]) if row.get("name") == username]
        counters = {row.get("name"): row for row in talk(sock, reader, ["/interface/print"])}
        sessions = _session_rows(servers, actives, counters, username)
        rates = _monitor_rates(sock, reader, username) if sessions else None
        peer_mac = next((row.get("mac") or "" for row in sessions if row.get("mac")), "")
        access_hint = str(saved_access or "").strip()
        if not access_hint:
            access_hint = next((str(row.get("interface") or "").strip() for row in sessions if row.get("interface")), "")
        gadgets = []
        if access_hint or peer_mac:
            arp = optional_rows(sock, reader, "/ip/arp/print")
            leases = optional_rows(sock, reader, "/ip/dhcp-server/lease/print")
            bridge_hosts = optional_rows(sock, reader, "/interface/bridge/host/print")
            hotspot_hosts = optional_rows(sock, reader, "/ip/hotspot/host/print")
            hotspot_active = optional_rows(sock, reader, "/ip/hotspot/active/print")
            collected = _collect_gadgets(
                arp,
                leases,
                bridge_hosts,
                hotspot_hosts,
                hotspot_active,
                access_hint,
                "" if saved_access else peer_mac,
            )
            if collected is not None:
                _merge_registrations(
                    collected,
                    optional_rows(sock, reader, "/caps-man/registration-table/print")
                    + optional_rows(sock, reader, "/interface/wireless/registration-table/print"),
                )
                collected = [item for item in collected if _proven_gadget(item)]
                dns_static = []
                connections = []
                if any(item["ip"] for item in collected):
                    dns_static = optional_rows(sock, reader, "/ip/dns/static/print")
                    connections = optional_rows(sock, reader, "/ip/firewall/connection/print")
                gadgets = _finish_gadgets(collected, dns_static, connections)
        return {"sessions": sessions, "rates": rates, "gadgets": gadgets}
    finally:
        sock.close()


def disabled_flag(row):
    return row.get("disabled") == "true"


def wifi_radios(wifi_rows, wifi_security, wireless_rows, profiles):
    phrases = {}
    for row in wifi_security:
        phrases[row.get("name") or ""] = row.get("passphrase") or ""
    radios = []
    for row in wifi_rows:
        name = row.get("name") or ""
        if not name:
            continue
        security = row.get("security") or row.get("configuration.security") or ""
        password = phrases.get(security) or ""
        radios.append(
            {
                "name": name,
                "ssid": row.get("configuration.ssid") or row.get("ssid") or "",
                "password": password,
                "passwordVisible": bool(password),
                "disabled": disabled_flag(row),
                "security": security,
                "kind": "wifi",
            }
        )
    keys = {}
    for row in profiles:
        keys[row.get("name") or ""] = row.get("wpa2-pre-shared-key") or row.get("wpa-pre-shared-key") or ""
    for row in wireless_rows:
        name = row.get("name") or ""
        if not name:
            continue
        security = row.get("security-profile") or ""
        password = keys.get(security) or ""
        radios.append(
            {
                "name": name,
                "ssid": row.get("ssid") or "",
                "password": password,
                "passwordVisible": bool(password),
                "disabled": disabled_flag(row),
                "security": security,
                "kind": "wireless",
            }
        )
    return radios[:20]


def read_setup(host, password, timeout=4, port=API_PORT, opener=None):
    """Read identity, DNS, services, users, and WiFi. This does not change the router."""
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        identity = talk(sock, reader, ["/system/identity/print"])
        dns = talk(sock, reader, ["/ip/dns/print"])
        services = optional_rows(sock, reader, "/ip/service/print")
        users = optional_rows(sock, reader, "/user/print")
        wifi_rows = optional_rows(sock, reader, "/interface/wifi/print")
        wifi_security = optional_rows(sock, reader, "/interface/wifi/security/print")
        wireless_rows = optional_rows(sock, reader, "/interface/wireless/print")
        profiles = optional_rows(sock, reader, "/interface/wireless/security-profiles/print")
        ntp = optional_rows(sock, reader, "/system/ntp/client/print")
    finally:
        sock.close()
    names = identity[0] if identity else {}
    dns_row = dns[0] if dns else {}
    ntp_row = ntp[0] if ntp else {}
    return {
        "reachable": True,
        "identity": names.get("name") or "",
        "dns": dns_row.get("servers") or "",
        "ntpEnabled": ntp_row.get("enabled") == "true" if ntp else None,
        "services": [
            {
                "name": row.get("name") or "",
                "port": row.get("port") or "",
                "disabled": disabled_flag(row),
                "address": row.get("address") or "",
            }
            for row in services
            if row.get("name")
        ][:12],
        "users": [
            {
                "name": row.get("name") or "",
                "group": row.get("group") or "",
                "disabled": disabled_flag(row),
            }
            for row in users
            if row.get("name")
        ][:20],
        "wifi": wifi_radios(wifi_rows, wifi_security, wireless_rows, profiles),
    }


def _row_id(row):
    return row.get(".id") or ""


def _find_interface(rows, interface):
    return [row for row in rows if row.get("interface") == interface or row.get("out-interface") == interface]


def ping_reaches(rows):
    for row in rows or []:
        try:
            if int(row.get("received") or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def classify_uplink(row, ping_rows):
    """Link down is unreachable. Link up without a reply is unhealthy."""
    if not row:
        return "unknown"
    disabled = row.get("disabled") in {True, "true"}
    running = row.get("running") in {True, "true"}
    if disabled or not running:
        return "unreachable"
    if ping_rows is None:
        return "unknown"
    return "healthy" if ping_reaches(ping_rows) else "unhealthy"


def default_route_ok(routes, active_name):
    """A distance-1 default route must exist on the router for the active uplink."""
    preferred = []
    for row in routes or []:
        if (row.get("dst-address") or "") not in {"0.0.0.0/0", ""}:
            continue
        if str(row.get("distance") or "1") != "1":
            continue
        if row.get("active") == "false":
            continue
        gateway = row.get("gateway") or ""
        immediate = row.get("immediate-gw") or ""
        if not gateway and not immediate:
            continue
        preferred.append(row)
    if not preferred or not active_name:
        return False
    marked = []
    tied = []
    for row in preferred:
        blob = f"{row.get('gateway') or ''} {row.get('immediate-gw') or ''}"
        if "%" in blob:
            marked.append(row)
            if f"%{active_name}" in blob:
                tied.append(row)
    if marked:
        return bool(tied)
    return True


def probe_wan(host, password, names, timeout=4, port=API_PORT, opener=None):
    """Check link state and one internet ping through each named uplink."""
    wanted = []
    for name in names:
        text = str(name or "").strip()
        if text and text not in wanted:
            wanted.append(text)
    wanted = wanted[:4]
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    health = {name: "unknown" for name in wanted}
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        interfaces = {row.get("name"): row for row in talk(sock, reader, ["/interface/print"])}
        for name in wanted:
            row = interfaces.get(name)
            if not row or row.get("disabled") in {True, "true"} or row.get("running") not in {True, "true"}:
                health[name] = classify_uplink(row, None if not row else [])
                if not row:
                    health[name] = "unknown"
                continue
            try:
                ping_rows = talk(sock, reader, ["/ping", "=address=1.1.1.1", "=count=1", f"=interface={name}"])
            except RouterError:
                health[name] = "unknown"
                continue
            health[name] = classify_uplink(row, ping_rows)
    finally:
        sock.close()
    return health


PPPOE_POOL = "pppoe-pool"
PPPOE_PROFILE = "pppoe-pool-profile"
PPPOE_SERVICE = "pppoe"
PPPOE_LOCAL = "10.10.0.1"
PPPOE_RANGE = "10.10.0.2-10.10.0.254"
PPPOE_ADDRESS = "10.10.0.1/24"
PPPOE_NETWORK = "10.10.0.0/24"
# RouterOS defaults to 10s: a CPE on a lossy radio link that misses a few
# LCP echoes is hung up. 60s rides out short fades.
PPPOE_KEEPALIVE = "60"
PPPOE_ALLOW = "isp-centric-pppoe-allow"
PPPOE_ALLOW_BACK = "isp-centric-pppoe-allow-back"
PPPOE_PORTAL_SUS_UP = "isp-centric-pppoe-portal-sus-up"
PPPOE_PORTAL_SUS_DOWN = "isp-centric-pppoe-portal-sus-down"
PPPOE_PORTAL_EXP_UP = "isp-centric-pppoe-portal-exp-up"
PPPOE_PORTAL_EXP_DOWN = "isp-centric-pppoe-portal-exp-down"
PPPOE_SUSPEND = "isp-centric-pppoe-suspended"
PPPOE_SUSPEND_BACK = "isp-centric-pppoe-suspended-back"
PPPOE_EXPIRED_DROP = "isp-centric-pppoe-expired"
PPPOE_EXPIRED_DROP_BACK = "isp-centric-pppoe-expired-back"
PPPOE_DROP_PPP = "isp-centric-pppoe-drop-ppp"
PPPOE_DROP_PPP_BACK = "isp-centric-pppoe-drop-ppp-back"
PPPOE_DROP = "isp-centric-pppoe-drop"
PPPOE_DROP_PPP_V6 = "isp-centric-pppoe-drop-ppp-v6"
PPPOE_DROP_V6 = "isp-centric-pppoe-drop-v6"
PPPOE_SUBSCRIBED = "pppoe-subscribed"
PPPOE_SUSPENDED = "pppoe-suspended"
PPPOE_EXPIRED = "pppoe-expired"
PPPOE_COA = "isp-centric-coa"
PPPOE_DNS_UDP = "isp-centric-pppoe-dns-udp"
PPPOE_DNS_TCP = "isp-centric-pppoe-dns-tcp"
PPPOE_PORTAL_NAT_SUS = "isp-centric-pppoe-portal-sus"
PPPOE_PORTAL_NAT_EXP = "isp-centric-pppoe-portal-exp"
PPPOE_FILTERS = (
    PPPOE_DNS_UDP,
    PPPOE_DNS_TCP,
    PPPOE_ALLOW,
    PPPOE_ALLOW_BACK,
    PPPOE_PORTAL_SUS_UP,
    PPPOE_PORTAL_SUS_DOWN,
    PPPOE_PORTAL_EXP_UP,
    PPPOE_PORTAL_EXP_DOWN,
    PPPOE_SUSPEND,
    PPPOE_SUSPEND_BACK,
    PPPOE_EXPIRED_DROP,
    PPPOE_EXPIRED_DROP_BACK,
    PPPOE_DROP_PPP,
    PPPOE_DROP_PPP_BACK,
    PPPOE_DROP,
)
PPPOE_V6_FILTERS = (PPPOE_DROP_PPP_V6, PPPOE_DROP_V6)
PPPOE_NATS = (PPPOE_PORTAL_NAT_SUS, PPPOE_PORTAL_NAT_EXP)


def _portal_target(radius):
    host = str((radius or {}).get("address") or os.environ.get("ISP_PORTAL_IP") or wg_host.HOST_IP)
    port = int(os.environ.get("ISP_PORTAL_PORT") or 8790)
    return host, port
IFACE_NAME = r"^[A-Za-z0-9_.:-]{1,32}$"


def router_change_message(error):
    message = str(error)
    if "not enough permissions" in message.lower():
        return "This router user can read settings but cannot change them."
    if message == "The management tunnel did not answer.":
        return "The router did not answer, so enforcement was not changed."
    return message


def _safe_iface(name):
    return bool(re.fullmatch(IFACE_NAME, name or ""))


def _physical_port(row):
    name = row.get("name") or ""
    if name == "isp-centric" or not _safe_iface(name):
        return False
    if row.get("type") == "ether":
        return True
    lowered = name.lower()
    return lowered.startswith(("ether", "sfp", "combo", "qsfp"))


def _pppoe_port(interfaces, servers, preferred="", avoid=None):
    if preferred and _safe_iface(preferred):
        return preferred
    avoid = set(avoid or ())
    for row in servers:
        name = row.get("interface") or ""
        if _safe_iface(name) and name not in avoid:
            return name
    for row in interfaces:
        if _physical_port(row) and "pppoe" in (row.get("comment") or "").lower() and (row.get("name") or "") not in avoid:
            return row.get("name") or ""
    for row in interfaces:
        if _physical_port(row) and (row.get("name") or "") not in avoid:
            return row.get("name") or ""
    for row in interfaces:
        if _physical_port(row):
            return row.get("name") or ""
    return ""


def _named(rows, name):
    return [row for row in rows if row.get("name") == name and _row_id(row)]


def _radius_secret_ok(secret):
    return isinstance(secret, str) and 8 <= len(secret) <= 64 and all(character.isalnum() or character in "-_" for character in secret)


def _configure_subscriber_radius(sock, reader, radius):
    if not radius:
        return
    address = str(radius.get("address") or "")
    secret = str(radius.get("secret") or "")
    source = str(radius.get("source") or "")
    if not re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", address) or not _radius_secret_ok(secret):
        raise RouterError("RADIUS for this router is not ready, so enforcement was not changed.")
    fields = [f"=address={address}", f"=secret={secret}", "=service=ppp", "=timeout=3s"]
    if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", source):
        fields.append(f"=src-address={source}")
    rows = talk(sock, reader, ["/radius/print"])
    matched = [
        row
        for row in rows
        if _row_id(row) and (row.get("address") == address or "ppp" in (row.get("service") or "").split(","))
    ]
    if matched:
        for row in matched:
            talk(sock, reader, ["/radius/set", f"=.id={_row_id(row)}", *fields])
    else:
        talk(sock, reader, ["/radius/add", *fields])
    talk(sock, reader, ["/radius/incoming/set", "=accept=yes"])
    filters = talk(sock, reader, ["/ip/firewall/filter/print"])
    if not any(row.get("comment") == PPPOE_COA and _row_id(row) for row in filters):
        _add_placed(
            sock,
            reader,
            [
                "/ip/firewall/filter/add",
                "=chain=input",
                "=action=accept",
                "=protocol=udp",
                "=dst-port=3799",
                "=in-interface=isp-centric",
                f"=comment={PPPOE_COA}",
                "=place-before=0",
            ],
        )
    talk(sock, reader, ["/ppp/aaa/set", "=use-radius=yes", "=accounting=yes", "=interim-update=5m"])


def _drop_open_sessions(sock, reader):
    for row in talk(sock, reader, ["/ppp/active/print"]):
        if _row_id(row):
            talk(sock, reader, ["/ppp/active/remove", f"=.id={_row_id(row)}"])


def _move_filter(sock, reader, rule_id, destination):
    """Best-effort ordering. Rules are added at the top already, and RouterOS refuses to move builtin entries."""
    try:
        talk(sock, reader, ["/ip/firewall/filter/move", f"=numbers={rule_id}", f"=destination={destination}"])
    except RouterError:
        pass


def _add_placed(sock, reader, words):
    """Add a rule near the top, falling back to a plain add when placement before a builtin entry is refused."""
    try:
        talk(sock, reader, words)
    except RouterError:
        talk(sock, reader, [word for word in words if not word.startswith("=place-before=")])


def _enable_pppoe(sock, reader, iface, servers, radius=None, shared=False, heal=False):
    pools = talk(sock, reader, ["/ip/pool/print"])
    if not _named(pools, PPPOE_POOL):
        talk(sock, reader, ["/ip/pool/add", f"=name={PPPOE_POOL}", f"=ranges={PPPOE_RANGE}"])
    profiles = talk(sock, reader, ["/ppp/profile/print"])
    matched_profiles = _named(profiles, PPPOE_PROFILE)
    if matched_profiles:
        for row in matched_profiles:
            talk(
                sock,
                reader,
                [
                    "/ppp/profile/set",
                    f"=.id={_row_id(row)}",
                    f"=local-address={PPPOE_LOCAL}",
                    f"=dns-server={PPPOE_LOCAL}",
                    "=change-tcp-mss=yes",
                ],
            )
    else:
        talk(
            sock,
            reader,
            [
                "/ppp/profile/add",
                f"=name={PPPOE_PROFILE}",
                f"=local-address={PPPOE_LOCAL}",
                f"=remote-address={PPPOE_POOL}",
                f"=dns-server={PPPOE_LOCAL}",
                "=only-one=yes",
                "=change-tcp-mss=yes",
            ],
        )
    talk(sock, reader, ["/ip/dns/set", "=allow-remote-requests=yes"])
    matched = [row for row in servers if row.get("service-name") == PPPOE_SERVICE and _row_id(row)]
    if matched and heal:
        # Re-pointing a live server (interface/profile) restarts it and drops
        # every session, so a heal only switches a disabled server back on.
        for row in matched:
            if row.get("disabled") == "true":
                talk(sock, reader, ["/interface/pppoe-server/server/set", f"=.id={_row_id(row)}", "=disabled=no"])
    elif matched:
        for row in matched:
            talk(
                sock,
                reader,
                [
                    "/interface/pppoe-server/server/set",
                    f"=.id={_row_id(row)}",
                    "=disabled=no",
                    f"=interface={iface}",
                    f"=default-profile={PPPOE_PROFILE}",
                    f"=keepalive-timeout={PPPOE_KEEPALIVE}",
                ],
            )
    else:
        talk(
            sock,
            reader,
            [
                "/interface/pppoe-server/server/add",
                f"=service-name={PPPOE_SERVICE}",
                f"=interface={iface}",
                f"=default-profile={PPPOE_PROFILE}",
                f"=keepalive-timeout={PPPOE_KEEPALIVE}",
                "=disabled=no",
            ],
        )
    # Configure RADIUS before any firewall change: if the secret is rejected we
    # abort here, while subscribers can still dial — not after drop rules are
    # already live and the API rolls the enforcement flag back.
    _configure_subscriber_radius(sock, reader, radius)
    present = set()
    for row in talk(sock, reader, ["/ip/firewall/filter/print"]):
        if row.get("comment") in PPPOE_FILTERS and _row_id(row):
            if heal:
                present.add(row.get("comment"))
            else:
                talk(sock, reader, ["/ip/firewall/filter/remove", f"=.id={_row_id(row)}"])

    def add_rule(words):
        # A heal keeps the rules that are still there and appends only the
        # missing ones; the ordering pass below then moves them into place.
        # Re-adding a drop rule on top would black-hole subscribed traffic
        # until its accept rule caught up.
        comment = next((word[len("=comment="):] for word in words if word.startswith("=comment=")), "")
        if heal:
            if comment not in present:
                talk(sock, reader, [word for word in words if not word.startswith("=place-before=")])
            return
        _add_placed(sock, reader, words)

    for protocol, comment in (("udp", PPPOE_DNS_UDP), ("tcp", PPPOE_DNS_TCP)):
        add_rule(
            [
                "/ip/firewall/filter/add",
                "=chain=input",
                "=action=accept",
                f"=protocol={protocol}",
                "=dst-port=53",
                "=in-interface=all-ppp",
                f"=comment={comment}",
                "=place-before=0",
            ]
        )
    _portal_nat(sock, reader)
    portal_ip, portal_port = _portal_target(radius)
    rules = []
    if not shared:
        rules.append(
            ["/ip/firewall/filter/add", "=chain=forward", "=action=drop", f"=in-interface={iface}", f"=comment={PPPOE_DROP}", "=place-before=0"]
        )
    rules += [
        ["/ip/firewall/filter/add", "=chain=forward", "=action=drop", "=out-interface=all-ppp", f"=comment={PPPOE_DROP_PPP_BACK}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=drop", "=in-interface=all-ppp", f"=comment={PPPOE_DROP_PPP}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=drop", f"=dst-address-list={PPPOE_EXPIRED}", f"=comment={PPPOE_EXPIRED_DROP_BACK}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=drop", f"=src-address-list={PPPOE_EXPIRED}", f"=comment={PPPOE_EXPIRED_DROP}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=drop", f"=dst-address-list={PPPOE_SUSPENDED}", f"=comment={PPPOE_SUSPEND_BACK}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=drop", f"=src-address-list={PPPOE_SUSPENDED}", f"=comment={PPPOE_SUSPEND}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=accept", f"=dst-address-list={PPPOE_EXPIRED}", f"=src-address={portal_ip}", "=out-interface=all-ppp", f"=comment={PPPOE_PORTAL_EXP_DOWN}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=accept", f"=src-address-list={PPPOE_EXPIRED}", f"=dst-address={portal_ip}", "=in-interface=all-ppp", f"=comment={PPPOE_PORTAL_EXP_UP}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=accept", f"=dst-address-list={PPPOE_SUSPENDED}", f"=src-address={portal_ip}", "=out-interface=all-ppp", f"=comment={PPPOE_PORTAL_SUS_DOWN}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=accept", f"=src-address-list={PPPOE_SUSPENDED}", f"=dst-address={portal_ip}", "=in-interface=all-ppp", f"=comment={PPPOE_PORTAL_SUS_UP}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=accept", f"=dst-address-list={PPPOE_SUBSCRIBED}", "=out-interface=all-ppp", f"=comment={PPPOE_ALLOW_BACK}", "=place-before=0"],
        ["/ip/firewall/filter/add", "=chain=forward", "=action=accept", f"=src-address-list={PPPOE_SUBSCRIBED}", "=in-interface=all-ppp", f"=comment={PPPOE_ALLOW}", "=place-before=0"],
    ]
    for rule in rules:
        add_rule(rule)
    rows = talk(sock, reader, ["/ip/firewall/filter/print"])
    ours = {row.get("comment"): _row_id(row) for row in rows if row.get("comment") in PPPOE_FILTERS}
    anchor = next(
        (
            _row_id(row)
            for row in rows
            if row.get("chain") == "forward"
            and row.get("comment") not in PPPOE_FILTERS
            and row.get("dynamic") != "true"
            and row.get("builtin") != "true"
            and _row_id(row)
        ),
        "",
    )
    order = [
        PPPOE_ALLOW,
        PPPOE_ALLOW_BACK,
        PPPOE_PORTAL_SUS_UP,
        PPPOE_PORTAL_SUS_DOWN,
        PPPOE_PORTAL_EXP_UP,
        PPPOE_PORTAL_EXP_DOWN,
        PPPOE_SUSPEND,
        PPPOE_SUSPEND_BACK,
        PPPOE_EXPIRED_DROP,
        PPPOE_EXPIRED_DROP_BACK,
        PPPOE_DROP_PPP,
        PPPOE_DROP_PPP_BACK,
    ]
    if not shared:
        order.append(PPPOE_DROP)
    if anchor:
        for comment in order:
            if ours.get(comment):
                _move_filter(sock, reader, ours[comment], anchor)
    else:
        for index in range(len(order) - 2, -1, -1):
            if ours.get(order[index]) and ours.get(order[index + 1]):
                _move_filter(sock, reader, ours[order[index]], ours[order[index + 1]])
    prefix = PPPOE_LOCAL.rsplit(".", 1)[0] + "."
    # A self-heal re-asserts missing rules on a router whose subscribers are
    # already surfing: flushing conntrack or PPP sessions there would knock
    # every paid client offline each time the reconcile loop runs.
    connections = []
    if not heal:
        try:
            connections = talk(sock, reader, ["/ip/firewall/connection/print"])
        except RouterError:
            connections = []
    for row in connections:
        touched = any(
            (row.get(key) or "").startswith(prefix)
            for key in ("src-address", "dst-address", "reply-src-address", "reply-dst-address")
        )
        if touched and _row_id(row):
            try:
                talk(sock, reader, ["/ip/firewall/connection/remove", f"=.id={_row_id(row)}"])
            except RouterError:
                pass
    try:
        v6_present = set()
        for row in talk(sock, reader, ["/ipv6/firewall/filter/print"]):
            if row.get("comment") in PPPOE_V6_FILTERS and _row_id(row):
                if heal:
                    v6_present.add(row.get("comment"))
                else:
                    talk(sock, reader, ["/ipv6/firewall/filter/remove", f"=.id={_row_id(row)}"])
        v6_targets = [("all-ppp", PPPOE_DROP_PPP_V6)] if shared else [("all-ppp", PPPOE_DROP_PPP_V6), (iface, PPPOE_DROP_V6)]
        for target, comment in v6_targets:
            if comment in v6_present:
                continue
            talk(
                sock,
                reader,
                [
                    "/ipv6/firewall/filter/add",
                    "=chain=forward",
                    "=action=drop",
                    f"=in-interface={target}",
                    f"=comment={comment}",
                ],
            )
    except RouterError:
        pass
    nats = talk(sock, reader, ["/ip/firewall/nat/print"])
    for comment, address_list in ((PPPOE_PORTAL_NAT_SUS, PPPOE_SUSPENDED), (PPPOE_PORTAL_NAT_EXP, PPPOE_EXPIRED)):
        matched = [row for row in nats if row.get("comment") == comment and _row_id(row)]
        if matched:
            for row in matched:
                talk(
                    sock,
                    reader,
                    [
                        "/ip/firewall/nat/set",
                        f"=.id={_row_id(row)}",
                        f"=to-addresses={portal_ip}",
                        f"=to-ports={portal_port}",
                    ],
                )
        else:
            talk(
                sock,
                reader,
                [
                    "/ip/firewall/nat/add",
                    "=chain=dstnat",
                    "=action=dst-nat",
                    "=protocol=tcp",
                    "=dst-port=80",
                    f"=src-address-list={address_list}",
                    f"=to-addresses={portal_ip}",
                    f"=to-ports={portal_port}",
                    f"=comment={comment}",
                ],
            )
    if heal:
        return
    if not shared:
        for row in talk(sock, reader, ["/ip/dhcp-server/print"]):
            if row.get("interface") == iface and row.get("disabled") != "true" and _row_id(row):
                talk(sock, reader, ["/ip/dhcp-server/set", f"=.id={_row_id(row)}", "=disabled=yes"])
    for row in talk(sock, reader, ["/ip/hotspot/print"]):
        ours = row.get("name") == DHCP_PORTAL_NAME or (row.get("interface") == iface and row.get("profile") == DHCP_PORTAL_PROFILE)
        if ours and row.get("disabled") != "true" and _row_id(row):
            talk(sock, reader, ["/ip/hotspot/set", f"=.id={_row_id(row)}", "=disabled=yes"])
    _drop_open_sessions(sock, reader)


def _disable_pppoe(sock, reader, iface, shared=False):
    for row in talk(sock, reader, ["/interface/pppoe-server/server/print"]):
        if row.get("service-name") == PPPOE_SERVICE and row.get("disabled") != "true" and _row_id(row):
            talk(sock, reader, ["/interface/pppoe-server/server/set", f"=.id={_row_id(row)}", "=disabled=yes"])
    for row in talk(sock, reader, ["/ip/firewall/filter/print"]):
        if row.get("comment") in PPPOE_FILTERS and _row_id(row):
            talk(sock, reader, ["/ip/firewall/filter/remove", f"=.id={_row_id(row)}"])
    try:
        for row in talk(sock, reader, ["/ipv6/firewall/filter/print"]):
            if row.get("comment") in PPPOE_V6_FILTERS and _row_id(row):
                talk(sock, reader, ["/ipv6/firewall/filter/remove", f"=.id={_row_id(row)}"])
    except RouterError:
        pass
    for row in talk(sock, reader, ["/ip/firewall/nat/print"]):
        if row.get("comment") in PPPOE_NATS and _row_id(row):
            talk(sock, reader, ["/ip/firewall/nat/remove", f"=.id={_row_id(row)}"])
    if shared:
        return
    addresses = talk(sock, reader, ["/ip/address/print"])
    if not any(row.get("interface") == iface and row.get("address") == PPPOE_ADDRESS for row in addresses):
        talk(
            sock,
            reader,
            [
                "/ip/address/add",
                f"=address={PPPOE_ADDRESS}",
                f"=interface={iface}",
                "=comment=isp-centric-dhcp",
            ],
        )
    pools = talk(sock, reader, ["/ip/pool/print"])
    if not _named(pools, PPPOE_POOL):
        talk(sock, reader, ["/ip/pool/add", f"=name={PPPOE_POOL}", f"=ranges={PPPOE_RANGE}"])
    dhcp = talk(sock, reader, ["/ip/dhcp-server/print"])
    matched = _named(dhcp, PPPOE_POOL)
    if matched:
        for row in matched:
            if row.get("disabled") == "true":
                talk(sock, reader, ["/ip/dhcp-server/set", f"=.id={_row_id(row)}", "=disabled=no"])
    else:
        talk(
            sock,
            reader,
            [
                "/ip/dhcp-server/add",
                f"=name={PPPOE_POOL}",
                f"=interface={iface}",
                f"=address-pool={PPPOE_POOL}",
                "=disabled=no",
            ],
        )
    networks = talk(sock, reader, ["/ip/dhcp-server/network/print"])
    if not any(row.get("address") == PPPOE_NETWORK for row in networks):
        talk(
            sock,
            reader,
            [
                "/ip/dhcp-server/network/add",
                f"=address={PPPOE_NETWORK}",
                f"=gateway={PPPOE_LOCAL}",
                f"=dns-server={PPPOE_LOCAL}",
            ],
        )
    _hotspot_profile(sock, reader, DHCP_PORTAL_PROFILE, PPPOE_LOCAL, DHCP_PORTAL_DNS)
    _hotspot_server(sock, reader, DHCP_PORTAL_NAME, iface, PPPOE_POOL, DHCP_PORTAL_PROFILE)
    try:
        _harden_hotspot_gate(sock, reader)
    except RouterError:
        pass
    _hotspot_v6_drop(sock, reader, iface)
    _captive_portal(sock, reader)


def _wan_ports(sock, reader):
    """Interfaces that carry upstream traffic: WAN-listed ports and dhcp-client ports."""
    avoid = set()
    lan = set()
    try:
        for row in talk(sock, reader, ["/interface/list/member/print"]):
            name = row.get("interface") or ""
            if row.get("list") == "WAN":
                avoid.add(name)
            elif row.get("list") == "LAN":
                lan.add(name)
    except RouterError:
        pass
    try:
        for row in talk(sock, reader, ["/ip/dhcp-client/print"]):
            name = row.get("interface") or ""
            if row.get("disabled") != "true":
                avoid.add(name)
    except RouterError:
        pass
    return avoid, lan


def apply_pppoe_enforcement(host, password, enforced, timeout=12, port=API_PORT, opener=None, radius=None, access=None, heal=False):
    """Turn PPPoE enforcement on or off with direct API writes. This does not create a system script.

    heal=True re-asserts drifted rules without dropping live PPP sessions or
    connection tracking — used by the background reconcile loop."""
    if not isinstance(enforced, bool):
        raise RouterError("Choose whether PPPoE enforcement is on or off.")
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        interfaces = talk(sock, reader, ["/interface/print"])
        servers = talk(sock, reader, ["/interface/pppoe-server/server/print"])
        avoid, lan = _wan_ports(sock, reader)
        iface = _pppoe_port(interfaces, servers, preferred=access or "", avoid=avoid)
        if not _safe_iface(iface):
            raise RouterError("This router has no port for PPPoE, so nothing was changed.")
        try:
            bridges = talk(sock, reader, ["/interface/bridge/port/print"])
        except RouterError:
            bridges = []
        iface = _bridge_target(bridges, iface)
        kinds = {row.get("name") or "": row.get("type") or "" for row in interfaces}
        shared = kinds.get(iface) == "bridge" or iface in lan
        blocked = []
        if not enforced and not shared:
            # Disabling PPPoE stands up the dhcp-portal hotspot — it needs the
            # device-mode hotspot and fetch permissions just like the hotspot
            # toggle does, or clients hit RouterOS's own login page instead of
            # the pay page.
            blocked = _device_mode_gate(sock, reader)
            if "hotspot" in blocked:
                raise RouterError(
                    "RouterOS device-mode does not allow hotspot. The change was queued — "
                    "press the router's reset button (or power-cycle it) to confirm, then push again."
                )
        if enforced:
            _enable_pppoe(sock, reader, iface, servers, radius, shared=shared, heal=heal)
        else:
            _disable_pppoe(sock, reader, iface, shared=shared)
        if not enforced and "fetch" in blocked:
            return {
                "applied": True,
                "message": "Updated on the router. Press the reset button or power-cycle it once "
                           "to finish enabling 'fetch' — until then the pay pages cannot be downloaded.",
            }
    finally:
        sock.close()
    return {"applied": True, "message": "Updated on the router."}


PORT_ORDER = ("wan", "lan", "hotspot", "pppoe", "static", "dhcp")
PORT_LABELS = {
    "wan": "WAN",
    "lan": "LAN",
    "hotspot": "Hotspot",
    "pppoe": "PPPoE",
    "static": "Static IP",
    "dhcp": "DHCP",
}


def port_defaults(iface, use):
    digits = re.findall(r"\d+", iface)
    index = min(254, max(1, int(digits[0]) if digits else 1))
    offset = PORT_ORDER.index(use) + 1
    gateway = f"10.{index}.{offset}.1"
    slug = re.sub(r"[^A-Za-z0-9_-]", "", f"{use}-{iface}")[:20] or use
    return {
        "address": f"{gateway}/24",
        "pool": f"{slug}-pool"[:32],
        "local": gateway,
        "range": f"10.{index}.{offset}.2-10.{index}.{offset}.254",
        "service": slug,
        "dns": f"{slug}.local"[:64],
        "network": f"10.{index}.{offset}.0/24",
    }


def _bridge_target(rows, iface):
    for row in rows:
        bridge = row.get("bridge") or ""
        if row.get("interface") == iface and _safe_iface(bridge):
            return bridge
    return iface


def _missing_name(rows, name):
    return not any(row.get("name") == name for row in rows)


def _missing_address(rows, address):
    return not any(row.get("address") == address for row in rows)


def _configure_port(sock, reader, target, uses):
    if "wan" in uses:
        clients = talk(sock, reader, ["/ip/dhcp-client/print"])
        if not any(row.get("interface") == target for row in clients):
            talk(
                sock,
                reader,
                [
                    "/ip/dhcp-client/add",
                    f"=interface={target}",
                    "=add-default-route=yes",
                    "=use-peer-dns=yes",
                    "=disabled=no",
                    "=comment=isp-centric-wan",
                ],
            )
    hotspot = port_defaults(target, "hotspot") if "hotspot" in uses else None
    if "static" in uses or "lan" in uses:
        use = "lan" if "lan" in uses else "static"
        details = port_defaults(target, use)
        if not hotspot or details["address"] != hotspot["address"]:
            addresses = talk(sock, reader, ["/ip/address/print"])
            if _missing_address(addresses, details["address"]):
                comment = "isp-centric-lan" if use == "lan" else "isp-centric-static"
                talk(
                    sock,
                    reader,
                    ["/ip/address/add", f"=address={details['address']}", f"=interface={target}", f"=comment={comment}"],
                )
    if "dhcp" in uses:
        details = port_defaults(target, "dhcp")
        pools = talk(sock, reader, ["/ip/pool/print"])
        if _missing_name(pools, details["pool"]):
            talk(sock, reader, ["/ip/pool/add", f"=name={details['pool']}", f"=ranges={details['range']}"])
        addresses = talk(sock, reader, ["/ip/address/print"])
        if _missing_address(addresses, details["address"]):
            talk(
                sock,
                reader,
                ["/ip/address/add", f"=address={details['address']}", f"=interface={target}", "=comment=isp-centric-dhcp"],
            )
        servers = talk(sock, reader, ["/ip/dhcp-server/print"])
        if not any(row.get("interface") == target for row in servers):
            talk(
                sock,
                reader,
                [
                    "/ip/dhcp-server/add",
                    f"=name={details['pool']}",
                    f"=interface={target}",
                    f"=address-pool={details['pool']}",
                    "=disabled=no",
                ],
            )
        networks = talk(sock, reader, ["/ip/dhcp-server/network/print"])
        if _missing_address(networks, details["network"]):
            talk(
                sock,
                reader,
                [
                    "/ip/dhcp-server/network/add",
                    f"=address={details['network']}",
                    f"=gateway={details['local']}",
                    f"=dns-server={details['local']}",
                ],
            )
    if "pppoe" in uses:
        details = port_defaults(target, "pppoe")
        pools = talk(sock, reader, ["/ip/pool/print"])
        if _missing_name(pools, details["pool"]):
            talk(sock, reader, ["/ip/pool/add", f"=name={details['pool']}", f"=ranges={details['range']}"])
        if not hotspot or details["local"] != hotspot["local"]:
            addresses = talk(sock, reader, ["/ip/address/print"])
            if _missing_address(addresses, f"{details['local']}/32") and _missing_address(addresses, details["address"]):
                talk(
                    sock,
                    reader,
                    ["/ip/address/add", f"=address={details['local']}/32", f"=interface={target}", "=comment=isp-centric-pppoe"],
                )
        profile = f"{details['pool']}-profile"
        profiles = talk(sock, reader, ["/ppp/profile/print"])
        if _missing_name(profiles, profile):
            talk(
                sock,
                reader,
                [
                    "/ppp/profile/add",
                    f"=name={profile}",
                    f"=local-address={details['local']}",
                    f"=remote-address={details['pool']}",
                    "=only-one=yes",
                ],
            )
        servers = talk(sock, reader, ["/interface/pppoe-server/server/print"])
        if not any(row.get("service-name") == details["service"] for row in servers):
            talk(
                sock,
                reader,
                [
                    "/interface/pppoe-server/server/add",
                    f"=service-name={details['service']}",
                    f"=interface={target}",
                    f"=default-profile={profile}",
                    f"=keepalive-timeout={PPPOE_KEEPALIVE}",
                    "=disabled=no",
                ],
            )
    if hotspot:
        pools = talk(sock, reader, ["/ip/pool/print"])
        if _missing_name(pools, hotspot["pool"]):
            talk(sock, reader, ["/ip/pool/add", f"=name={hotspot['pool']}", f"=ranges={hotspot['range']}"])
        addresses = talk(sock, reader, ["/ip/address/print"])
        if _missing_address(addresses, hotspot["address"]):
            talk(
                sock,
                reader,
                ["/ip/address/add", f"=address={hotspot['address']}", f"=interface={target}", "=comment=isp-centric-hotspot"],
            )
        profile = f"{hotspot['service']}-profile"
        _hotspot_profile(sock, reader, profile, hotspot["local"], hotspot["dns"])
        spots = talk(sock, reader, ["/ip/hotspot/print"])
        if not any(row.get("interface") == target for row in spots):
            _hotspot_server(sock, reader, hotspot["service"], target, hotspot["pool"], profile)
        servers = talk(sock, reader, ["/ip/dhcp-server/print"])
        if not any(row.get("interface") == target for row in servers):
            talk(
                sock,
                reader,
                [
                    "/ip/dhcp-server/add",
                    f"=name={hotspot['service']}-dhcp",
                    f"=interface={target}",
                    f"=address-pool={hotspot['pool']}",
                    "=disabled=no",
                ],
            )
        networks = talk(sock, reader, ["/ip/dhcp-server/network/print"])
        if _missing_address(networks, hotspot["network"]):
            talk(
                sock,
                reader,
                [
                    "/ip/dhcp-server/network/add",
                    f"=address={hotspot['network']}",
                    f"=gateway={hotspot['local']}",
                    f"=dns-server={hotspot['local']}",
                ],
            )
        try:
            _harden_hotspot_gate(sock, reader)
        except RouterError:
            pass
        _hotspot_v6_drop(sock, reader, target)
        _captive_portal(sock, reader)
    else:
        # The port no longer serves a hotspot — drop our captive v6 block so a
        # repurposed interface is not left filtering traffic it should pass.
        _hotspot_v6_drop(sock, reader, target, present=False)


def apply_port_uses(host, password, plan, timeout=12, port=API_PORT, opener=None):
    """Apply each port's selected use with generated addresses. This does not create a system script."""
    if not isinstance(plan, dict):
        raise RouterError("Choose what at least one port will do.")
    chosen = {}
    for iface, uses in plan.items():
        if not _safe_iface(str(iface)) or not isinstance(uses, list):
            raise RouterError("Choose a port that exists on this router.")
        cleaned = []
        for use in uses:
            if use not in PORT_ORDER or use in cleaned:
                raise RouterError("Choose what that port will do.")
            cleaned.append(use)
        if cleaned:
            chosen[str(iface)] = cleaned
    if not chosen:
        raise RouterError("Choose what at least one port will do.")
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        interfaces = talk(sock, reader, ["/interface/print"])
        known = {row.get("name"): row for row in interfaces if row.get("name")}
        bridges = talk(sock, reader, ["/interface/bridge/port/print"])
        blocked = []
        if any("hotspot" in uses for uses in chosen.values()):
            blocked = _device_mode_gate(sock, reader)
            if "hotspot" in blocked:
                raise RouterError(
                    "RouterOS device-mode does not allow hotspot. The change was queued — "
                    "press the router's reset button (or power-cycle it) to confirm, then push again."
                )
        for iface, uses in chosen.items():
            row = known.get(iface)
            if not row:
                raise RouterError("That interface was not found. No changes were made.")
            target = _bridge_target(bridges, iface)
            comment = ", ".join(PORT_LABELS[use] for use in PORT_ORDER if use in uses)
            if _row_id(row):
                talk(sock, reader, ["/interface/set", f"=.id={_row_id(row)}", f"=comment={comment}"])
            _configure_port(sock, reader, target, uses)
        if "fetch" in blocked:
            return {
                "applied": True,
                "message": "Updated on the router. Press the reset button or power-cycle it once "
                           "to finish enabling 'fetch' — until then the pay pages cannot be downloaded.",
            }
    finally:
        sock.close()
    return {"applied": True, "message": "Updated on the router."}


HOTSPOT_NAME = "hotspot"
HOTSPOT_ADDRESS = "10.5.50.1/24"
HOTSPOT_GATEWAY = "10.5.50.1"
HOTSPOT_NETWORK = "10.5.50.0/24"
HOTSPOT_POOL = "hotspot-pool"
HOTSPOT_RANGE = "10.5.50.2-10.5.50.254"
HOTSPOT_DNS = "hotspot.local"
HOTSPOT_BLOCK = "isp-centric-hotspot-block"
HOTSPOT_BLOCK_INPUT = "isp-centric-hotspot-block-input"
HOTSPOT_NO_SHARE = "isp-centric-hotspot-no-share"
API_GROUP = "isp-centric-api"
NO_NAT = "isp-centric-no-nat"
PORTAL_NAT = "isp-centric-portal-nat"
PORTAL_NAT_SKIP = "isp-centric-portal-nat-skip"
# Every router hands out the same client ranges, so blocked PPPoE clients are
# netmapped toward the portal into a per-router block: router 10.88.0.N maps
# 10.10.0.H to 10.89.N.H. The portal reads the router from N and the client
# from H, and each WireGuard peer owns only its own block.
PORTAL_MAP_PREFIX = os.environ.get("ISP_PORTAL_MAP_PREFIX") or "10.89"
TUNNEL_PREFIX = ".".join(wg_host.HOST_IP.split(".")[:3])


def portal_map_network(router):
    parts = str(router or "").split(".")
    if len(parts) == 4 and ".".join(parts[:3]) == TUNNEL_PREFIX and parts[3].isdigit() and 2 <= int(parts[3]) <= 254:
        return f"{PORTAL_MAP_PREFIX}.{int(parts[3])}.0/24"
    return None


def portal_map_client(ip):
    """(router tunnel IP, client host octet) for a netmapped portal visitor."""
    parts = str(ip or "").split(".")
    if len(parts) != 4 or ".".join(parts[:2]) != PORTAL_MAP_PREFIX or not all(part.isdigit() for part in parts[2:]):
        return None
    router = f"{TUNNEL_PREFIX}.{int(parts[2])}"
    return (router, int(parts[3])) if portal_map_network(router) else None


def _router_address(sock):
    try:
        return sock.getpeername()[0]
    except (AttributeError, OSError, IndexError, TypeError):
        return ""
PORTAL_WALLED = "isp-centric-portal-walled"
PORTAL_PAGES = "isp-portal"
PORTAL_PAGE_NAMES = ("login.html", "status.html", "error.html")
DHCP_PORTAL_NAME = "dhcp-portal"
DHCP_PORTAL_PROFILE = "dhcp-portal-profile"
DHCP_PORTAL_DNS = "portal.local"
HOTSPOT_V6_DROP = "isp-centric-hotspot-drop-v6"


def _hotspot_v6_drop(sock, reader, iface, present=True):
    """The RouterOS hotspot only intercepts IPv4 — without a forward drop an
    IPv6-capable uplink lets unpaid gadgets bypass the paywall entirely.
    Best-effort: routers without the IPv6 package just skip it."""
    try:
        rows = talk(sock, reader, ["/ipv6/firewall/filter/print"])
    except RouterError:
        return
    ours = [
        row
        for row in rows
        if row.get("comment") == HOTSPOT_V6_DROP and row.get("in-interface") == iface and _row_id(row)
    ]
    if not present:
        for row in ours:
            try:
                talk(sock, reader, ["/ipv6/firewall/filter/remove", f"=.id={_row_id(row)}"])
            except RouterError:
                pass
        return
    if ours:
        return
    try:
        talk(
            sock,
            reader,
            [
                "/ipv6/firewall/filter/add",
                "=chain=forward",
                "=action=drop",
                f"=in-interface={iface}",
                f"=comment={HOTSPOT_V6_DROP}",
            ],
        )
    except RouterError:
        pass


def _hotspot_profile(sock, reader, name, address, dns):
    """The profile points the servlet at the pay portal pages."""
    profiles = talk(sock, reader, ["/ip/hotspot/profile/print"])
    matched = [row for row in profiles if row.get("name") == name and _row_id(row)]
    words = [
        f"=hotspot-address={address}",
        f"=dns-name={dns}",
        f"=html-directory={PORTAL_PAGES}",
        "=login-by=http-pap,http-chap,cookie",
    ]
    if matched:
        for row in matched:
            talk(sock, reader, ["/ip/hotspot/profile/set", f"=.id={_row_id(row)}"] + words)
    else:
        talk(sock, reader, ["/ip/hotspot/profile/add", f"=name={name}"] + words)


def _hotspot_server(sock, reader, name, iface, pool, profile):
    """Exactly one enabled hotspot server on the chosen interface.

    A server with our name sitting on another interface (e.g. an uplink port)
    is rebound here instead of merely re-enabled, and duplicates on the target
    interface are parked so two servers never fight over the same clients.
    """
    spots = talk(sock, reader, ["/ip/hotspot/print"])
    candidates = [
        row
        for row in spots
        if _row_id(row) and (row.get("name") == name or row.get("interface") == iface)
    ]
    keep = next((row for row in candidates if row.get("interface") == iface), None)
    if keep is None:
        keep = next((row for row in candidates if row.get("name") == name), None)
    words = [
        f"=interface={iface}",
        f"=profile={profile}",
        f"=address-pool={pool}",
        "=disabled=no",
    ]
    if keep is None:
        talk(sock, reader, ["/ip/hotspot/add", f"=name={name}", *words])
    else:
        talk(sock, reader, ["/ip/hotspot/set", f"=.id={_row_id(keep)}", *words])
    for row in candidates:
        if row is not keep and row.get("disabled") != "true":
            talk(sock, reader, ["/ip/hotspot/set", f"=.id={_row_id(row)}", "=disabled=yes"])


def _ensure_group_policy(sock, reader, wanted):
    groups = talk(sock, reader, ["/user/group/print"])
    matched = [row for row in groups if row.get("name") == API_GROUP and _row_id(row)]
    if not matched:
        return
    policy = {part for part in (matched[0].get("policy") or "").split(",") if part}
    if wanted <= policy:
        return
    talk(
        sock,
        reader,
        ["/user/group/set", f"=.id={_row_id(matched[0])}", f"=policy={','.join(sorted(policy | wanted))}"],
    )


def _portal_group(sock, reader):
    """The fetch tool needs the ftp policy to save the portal pages."""
    _ensure_group_policy(sock, reader, {"read", "write", "api", "test", "ftp"})


def reboot_router(host, password, timeout=6, port=API_PORT, opener=None):
    """Restart the router. RouterOS answers !done, then drops the API session as it reboots."""
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        try:
            _ensure_group_policy(sock, reader, {"reboot"})
        except RouterError:
            pass
        try:
            talk(sock, reader, ["/system/reboot"])
        except RouterError as error:
            message = str(error)
            if "closed" in message:
                return {"rebooting": True}
            if "not enough permissions" in message.lower():
                raise RouterError("The API user cannot restart this router. Grant the reboot policy to the isp-centric-api group.") from error
            raise
    finally:
        sock.close()
    return {"rebooting": True}


def _portal_nat(sock, reader):
    """Captive clients reach the portal through the tunnel.

    Traffic toward the portal is masqueraded to the router's tunnel address so
    it passes the server peer's allowed addresses, and the portal can tell which
    router the visitor came through. The walled garden entry lets unauthorized
    hotspot users fetch the pay page.
    """
    host, port = _portal_target(None)
    try:
        walled = talk(sock, reader, ["/ip/hotspot/walled-garden/ip/print"])
    except RouterError:
        walled = []
    if not any(row.get("dst-address") == host and _row_id(row) for row in walled):
        try:
            talk(
                sock,
                reader,
                [
                    "/ip/hotspot/walled-garden/ip/add",
                    f"=dst-address={host}",
                    "=action=accept",
                    f"=comment={PORTAL_WALLED}",
                ],
            )
        except RouterError:
            pass
    nats = talk(sock, reader, ["/ip/firewall/nat/print"])
    for row in nats:
        if row.get("comment") in {PORTAL_NAT, PORTAL_NAT_SKIP} and _row_id(row):
            talk(sock, reader, ["/ip/firewall/nat/remove", f"=.id={_row_id(row)}"])
    anchor = next((_row_id(row) for row in nats if row.get("comment") == NO_NAT and _row_id(row)), "0")
    _add_placed(
        sock,
        reader,
        [
            "/ip/firewall/nat/add",
            "=chain=srcnat",
            "=action=masquerade",
            "=protocol=tcp",
            f"=dst-address={host}",
            f"=dst-port={port}",
            f"=comment={PORTAL_NAT}",
            f"=place-before={anchor}",
        ],
    )
    # Anchor the skips on the masquerade rule itself, not on NO_NAT: when that
    # onboarding-script rule is absent the fallback anchor "0" would land the
    # masquerade on top and hide blocked clients behind the tunnel address.
    nats = talk(sock, reader, ["/ip/firewall/nat/print"])
    anchor = next((_row_id(row) for row in nats if row.get("comment") == PORTAL_NAT and _row_id(row)), anchor)
    mapped = portal_map_network(_router_address(sock))
    action = ["=action=netmap", f"=to-addresses={mapped}"] if mapped else ["=action=accept"]
    for address_list in (PPPOE_EXPIRED, PPPOE_SUSPENDED):
        _add_placed(
            sock,
            reader,
            [
                "/ip/firewall/nat/add",
                "=chain=srcnat",
                *action,
                "=protocol=tcp",
                f"=dst-address={host}",
                f"=dst-port={port}",
                f"=src-address-list={address_list}",
                f"=comment={PORTAL_NAT_SKIP}",
                f"=place-before={anchor}",
            ],
        )


def _portal_pages(sock, reader):
    """Pull the pay pages from the portal so the servlet can redirect to them."""
    host, port = _portal_target(None)
    _portal_group(sock, reader)
    for name in PORTAL_PAGE_NAMES:
        try:
            talk(
                sock,
                reader,
                [
                    "/tool/fetch",
                    f"=url=http://{host}:{port}/hotspot-page/{name}",
                    f"=dst-path={PORTAL_PAGES}/{name}",
                    "=mode=http",
                ],
            )
        except RouterError:
            pass


def _captive_portal(sock, reader):
    _portal_nat(sock, reader)
    _portal_pages(sock, reader)


def _hotspot_port(interfaces, spots, avoid=None):
    """Pick the client-side interface for the hotspot. WAN-listed ports and
    dhcp-client ports are skipped so the hotspot can never capture the uplink."""
    avoid = set(avoid or ())
    for row in spots:
        name = row.get("interface") or ""
        if _safe_iface(name) and name not in avoid:
            return name
    for row in interfaces:
        if _physical_port(row) and "hotspot" in (row.get("comment") or "").lower() and (row.get("name") or "") not in avoid:
            return row.get("name") or ""
    for row in interfaces:
        if _physical_port(row) and (row.get("name") or "") not in avoid:
            return row.get("name") or ""
    return ""


def _harden_hotspot_gate(sock, reader):
    """Remove every path onto the internet that skips payment.

    None of these rows are created by the portal, so they survive every config
    push and quietly let unpaid devices surf. Every step is best-effort — a
    system row the router refuses to change (e.g. the built-in default-trial
    user) must not abort the whole enable.
    """

    def attempt(words):
        try:
            talk(sock, reader, words)
        except RouterError:
            pass

    for profile in talk(sock, reader, ["/ip/hotspot/profile/print"]):
        methods = [m for m in (profile.get("login-by") or "").split(",") if m]
        kept = [m for m in methods if m not in {"trial", "mac", "mac-auth"}]
        if kept != methods and _row_id(profile):
            attempt(
                ["/ip/hotspot/profile/set", f"=.id={_row_id(profile)}", f"=login-by={','.join(kept) or 'http-pap'}"]
            )
    # The RouterOS default 'admin' hotspot user ships with an empty password —
    # hitting /login?username=admin&password= logs anyone in for free.
    # Any other user row with an empty password is just as open. System users
    # like default-trial cannot be removed, so neuter them instead: disable
    # and set a random password.
    for user in talk(sock, reader, ["/ip/hotspot/user/print"]):
        if not user.get("password") and _row_id(user):
            try:
                talk(sock, reader, ["/ip/hotspot/user/remove", f"=.id={_row_id(user)}"])
            except RouterError:
                attempt(["/ip/hotspot/user/set", f"=.id={_row_id(user)}", "=disabled=yes"])
                attempt(["/ip/hotspot/user/set", f"=.id={_row_id(user)}", f"=password={secrets.token_hex(8)}"])
    # A bypassed ip-binding puts the client straight online without logging in.
    for binding in talk(sock, reader, ["/ip/hotspot/ip-binding/print"]):
        if (binding.get("type") or "regular") == "bypassed" and _row_id(binding):
            attempt(["/ip/hotspot/ip-binding/remove", f"=.id={_row_id(binding)}"])
    # A walled-garden entry that accepts the whole web is a free-for-all.
    for row in talk(sock, reader, ["/ip/hotspot/walled-garden/ip/print"]):
        dst = row.get("dst-address") or ""
        if row.get("action") == "accept" and dst in {"", "0.0.0.0/0", "::/0"} and _row_id(row):
            attempt(["/ip/hotspot/walled-garden/ip/remove", f"=.id={_row_id(row)}"])
    for row in talk(sock, reader, ["/ip/hotspot/walled-garden/print"]):
        opens_web = (
            row.get("action") == "accept"
            and not row.get("dst-host")
            and not row.get("dst-address")
            and str(row.get("dst-port") or "") in {"80", "443", "8080"}
        )
        if opens_web and _row_id(row):
            attempt(["/ip/hotspot/walled-garden/remove", f"=.id={_row_id(row)}"])


def _enable_hotspot(sock, reader, iface, spots):
    pools = talk(sock, reader, ["/ip/pool/print"])
    if _missing_name(pools, HOTSPOT_POOL):
        talk(sock, reader, ["/ip/pool/add", f"=name={HOTSPOT_POOL}", f"=ranges={HOTSPOT_RANGE}"])
    addresses = talk(sock, reader, ["/ip/address/print"])
    for row in addresses:
        if row.get("address") == HOTSPOT_ADDRESS and row.get("interface") != iface and _row_id(row):
            talk(sock, reader, ["/ip/address/remove", f"=.id={_row_id(row)}"])
            addresses.remove(row)
    if _missing_address(addresses, HOTSPOT_ADDRESS):
        talk(
            sock,
            reader,
            ["/ip/address/add", f"=address={HOTSPOT_ADDRESS}", f"=interface={iface}", "=comment=isp-centric-hotspot"],
        )
    profile = f"{HOTSPOT_NAME}-profile"
    _hotspot_profile(sock, reader, profile, HOTSPOT_GATEWAY, HOTSPOT_DNS)
    _hotspot_server(sock, reader, HOTSPOT_NAME, iface, HOTSPOT_POOL, profile)
    dhcp_name = f"{HOTSPOT_NAME}-dhcp"
    servers = talk(sock, reader, ["/ip/dhcp-server/print"])
    named = [row for row in servers if row.get("name") == dhcp_name and _row_id(row)]
    on_iface = [row for row in servers if row.get("interface") == iface and _row_id(row)]
    for row in named:
        if row.get("interface") == iface:
            if row.get("disabled") == "true":
                talk(sock, reader, ["/ip/dhcp-server/set", f"=.id={_row_id(row)}", "=disabled=no"])
        elif on_iface:
            if row.get("disabled") != "true":
                talk(sock, reader, ["/ip/dhcp-server/set", f"=.id={_row_id(row)}", "=disabled=yes"])
        else:
            talk(
                sock,
                reader,
                ["/ip/dhcp-server/set", f"=.id={_row_id(row)}", f"=interface={iface}", "=disabled=no"],
            )
            on_iface.append(row)
    if not on_iface:
        talk(
            sock,
            reader,
            [
                "/ip/dhcp-server/add",
                f"=name={dhcp_name}",
                f"=interface={iface}",
                f"=address-pool={HOTSPOT_POOL}",
                "=disabled=no",
            ],
        )
    networks = talk(sock, reader, ["/ip/dhcp-server/network/print"])
    if _missing_address(networks, HOTSPOT_NETWORK):
        talk(
            sock,
            reader,
            [
                "/ip/dhcp-server/network/add",
                f"=address={HOTSPOT_NETWORK}",
                f"=gateway={HOTSPOT_GATEWAY}",
                f"=dns-server={HOTSPOT_GATEWAY}",
            ],
        )
    for row in talk(sock, reader, ["/ip/firewall/filter/print"]):
        if row.get("comment") in {HOTSPOT_BLOCK, HOTSPOT_BLOCK_INPUT} and _row_id(row):
            talk(sock, reader, ["/ip/firewall/filter/remove", f"=.id={_row_id(row)}"])
    try:
        _harden_hotspot_gate(sock, reader)
    except RouterError:
        pass
    _hotspot_v6_drop(sock, reader, iface)
    _captive_portal(sock, reader)


def _disable_hotspot(sock, reader, iface):
    for row in talk(sock, reader, ["/ip/hotspot/print"]):
        if _row_id(row) and row.get("disabled") != "true" and (row.get("interface") == iface or row.get("name") == HOTSPOT_NAME):
            talk(sock, reader, ["/ip/hotspot/set", f"=.id={_row_id(row)}", "=disabled=yes"])
    dhcp_name = f"{HOTSPOT_NAME}-dhcp"
    for row in talk(sock, reader, ["/ip/dhcp-server/print"]):
        if row.get("name") == dhcp_name and row.get("disabled") != "true" and _row_id(row):
            talk(sock, reader, ["/ip/dhcp-server/set", f"=.id={_row_id(row)}", "=disabled=yes"])
    filters = talk(sock, reader, ["/ip/firewall/filter/print"])
    if not any(row.get("comment") == HOTSPOT_BLOCK for row in filters):
        talk(
            sock,
            reader,
            [
                "/ip/firewall/filter/add",
                "=chain=forward",
                "=action=drop",
                f"=in-interface={iface}",
                f"=comment={HOTSPOT_BLOCK}",
            ],
        )
    if not any(row.get("comment") == HOTSPOT_BLOCK_INPUT for row in filters):
        talk(
            sock,
            reader,
            [
                "/ip/firewall/filter/add",
                "=chain=input",
                "=action=drop",
                f"=in-interface={iface}",
                f"=comment={HOTSPOT_BLOCK_INPUT}",
            ],
        )
    # The v4 drops above close the port — v6 must close too or a disabled
    # hotspot would still pass traffic on an IPv6-capable uplink.
    _hotspot_v6_drop(sock, reader, iface)


def _device_mode_gate(sock, reader):
    """RouterOS 7.6+ can forbid features like hotspot and fetch in device-mode;
    lifting the flag needs a physical confirmation on the device. Request the
    change, then report which features are still blocked."""
    try:
        rows = talk(sock, reader, ["/system/device-mode/print"])
    except RouterError:
        return []
    blocked = [name for name in ("hotspot", "fetch") if rows and rows[0].get(name) == "no"]
    for name in blocked:
        try:
            talk(sock, reader, ["/system/device-mode/update", f"={name}=yes"])
        except RouterError:
            pass
    return blocked


def _hotspot_sharing(sock, reader, iface, block):
    """Stop a paid device from passing its connection on to other devices.

    Packets leaving toward hotspot clients get TTL 1: a phone or laptop on the
    hotspot accepts them, but a customer's own Wi-Fi router or a tethering
    phone has to forward them one more hop, which drops them. That way the
    devices hiding behind one paid device cannot surf on its login.
    """
    rows = talk(sock, reader, ["/ip/firewall/mangle/print"])
    ours = [row for row in rows if row.get("comment") == HOTSPOT_NO_SHARE and _row_id(row)]
    keep = None
    if block:
        keep = next(
            (
                row
                for row in ours
                if row.get("out-interface") == iface
                and row.get("new-ttl") == "set:1"
                and row.get("disabled") not in {"true", "yes"}
            ),
            None,
        )
    for row in ours:
        if row is not keep:
            talk(sock, reader, ["/ip/firewall/mangle/remove", f"=.id={_row_id(row)}"])
    if block and keep is None:
        talk(
            sock,
            reader,
            [
                "/ip/firewall/mangle/add",
                "=chain=postrouting",
                "=action=change-ttl",
                "=new-ttl=set:1",
                f"=out-interface={iface}",
                "=passthrough=yes",
                f"=comment={HOTSPOT_NO_SHARE}",
            ],
        )


def _hotspot_target(sock, reader):
    interfaces = talk(sock, reader, ["/interface/print"])
    spots = talk(sock, reader, ["/ip/hotspot/print"])
    avoid, _lan = _wan_ports(sock, reader)
    iface = _hotspot_port(interfaces, spots, avoid=avoid)
    if not _safe_iface(iface):
        raise RouterError("This router has no port for the hotspot, so nothing was changed.")
    try:
        bridges = talk(sock, reader, ["/interface/bridge/port/print"])
    except RouterError:
        bridges = []
    return _bridge_target(bridges, iface), spots


def _open_api(host, password, timeout, port, opener):
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
    except Exception:
        sock.close()
        raise
    return sock, reader


def apply_hotspot_sharing(host, password, block, timeout=12, port=API_PORT, opener=None):
    """Turn hotspot connection sharing on or off without touching the hotspot itself."""
    if not isinstance(block, bool):
        raise RouterError("Choose whether sharing is blocked.")
    sock, reader = _open_api(host, password, timeout, port, opener)
    try:
        iface, _spots = _hotspot_target(sock, reader)
        _hotspot_sharing(sock, reader, iface, block)
    finally:
        sock.close()
    return {"applied": True, "message": "Updated on the router."}


def apply_hotspot_access(host, password, enabled, timeout=12, port=API_PORT, opener=None, block_sharing=None):
    """Turn hotspot access on or off with direct API writes. This does not create a system script.

    block_sharing=None leaves the sharing rule as it is on the router."""
    if not isinstance(enabled, bool):
        raise RouterError("Choose whether the hotspot is on or off.")
    sock, reader = _open_api(host, password, timeout, port, opener)
    sharing_failed = False
    try:
        iface, spots = _hotspot_target(sock, reader)
        if enabled:
            blocked = _device_mode_gate(sock, reader)
            if "hotspot" in blocked:
                raise RouterError(
                    "RouterOS device-mode does not allow hotspot. The change was queued — "
                    "press the router's reset button (or power-cycle it) to confirm, then push again."
                )
            _enable_hotspot(sock, reader, iface, spots)
        else:
            _disable_hotspot(sock, reader, iface)
        if block_sharing is not None:
            try:
                _hotspot_sharing(sock, reader, iface, bool(block_sharing) and enabled)
            except RouterError:
                sharing_failed = True
        if enabled and "fetch" in blocked:
            return {
                "applied": True,
                "message": "Updated on the router. Press the reset button or power-cycle it once "
                           "to finish enabling 'fetch' — until then the pay pages cannot be downloaded.",
            }
    finally:
        sock.close()
    if sharing_failed:
        return {"applied": True, "message": "The hotspot was updated, but the router refused the sharing block. Try again."}
    return {"applied": True, "message": "Updated on the router."}


def inspect_access(host, password, radius_address="", timeout=4, port=API_PORT, opener=None):
    """Read-only check used by the reconcile loop: are PPPoE enforcement and
    the hotspot actually live on the router right now?"""
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        # Past this point the tunnel is proven up — a failed /print (device-mode
        # gating, a mid-boot router, a transient API drop) must not mark the
        # tunnel down. But it also cannot be read as "feature absent": acting on
        # a misread would re-apply enforcement and kill every live PPP session.
        # Callers must check read_failed before pushing anything.
        failed_reads = [0]

        def read(words):
            try:
                return talk(sock, reader, words)
            except RouterError:
                failed_reads[0] += 1
                return []

        servers = read(["/interface/pppoe-server/server/print"])
        filters = read(["/ip/firewall/filter/print"])
        nats = read(["/ip/firewall/nat/print"])
        spots = read(["/ip/hotspot/print"])
        radius_rows = read(["/radius/print"])
        incoming = read(["/radius/incoming/print"])
        # Unknown (None) rather than a failed read: a router that cannot list
        # mangle rules must not stop the rest of the self-heal.
        try:
            mangles = talk(sock, reader, ["/ip/firewall/mangle/print"])
            sharing_blocked = any(
                row.get("comment") == HOTSPOT_NO_SHARE and row.get("disabled") not in {"true", "yes"}
                for row in mangles
            )
        except RouterError:
            sharing_blocked = None
        try:
            avoid, _lan = _wan_ports(sock, reader)
        except RouterError:
            failed_reads[0] += 1
            avoid = set()
    finally:
        sock.close()
    comments = {row.get("comment") for row in filters}
    nat_redirects = {
        row.get("comment")
        for row in nats
        if row.get("chain") == "dstnat" and row.get("action") == "dst-nat" and row.get("disabled") != "true"
    }
    pppoe_server = any(
        row.get("service-name") == PPPOE_SERVICE and row.get("disabled") != "true" and _row_id(row)
        for row in servers
    )
    radius_ok = not radius_address or any(
        row.get("address") == radius_address and "ppp" in (row.get("service") or "").split(",")
        for row in radius_rows
    )
    # Without accept=yes on /radius/incoming the router refuses Disconnect-
    # Requests, so paused/expired subscribers keep their subscribed session
    # and are never moved into the portal address lists.
    # RouterOS 7's API reports yes/no properties as "true"/"false".
    incoming_ok = any(str(row.get("accept") or "").lower() in {"true", "yes"} for row in incoming)
    checks = {
        "pppoe-server": pppoe_server,
        "firewall": PPPOE_DROP_PPP in comments and PPPOE_ALLOW in comments,
        "portal-nat": {PPPOE_PORTAL_NAT_SUS, PPPOE_PORTAL_NAT_EXP} <= nat_redirects,
        "radius": radius_ok,
        "radius-incoming": incoming_ok,
    }
    mapped = portal_map_network(host)
    if mapped:
        checks["portal-map"] = any(
            row.get("comment") == PORTAL_NAT_SKIP
            and row.get("action") == "netmap"
            and row.get("to-addresses") == mapped
            and row.get("disabled") != "true"
            for row in nats
        )
    pppoe = all(checks.values())
    hotspot = any(
        _row_id(row)
        and row.get("disabled") != "true"
        and (row.get("interface") or "") not in avoid
        for row in spots
    )
    return {
        "pppoe": pppoe,
        "hotspot": hotspot,
        "sharing_blocked": sharing_blocked,
        "read_failed": bool(failed_reads[0]),
        "pppoe_missing": [name for name, ok in checks.items() if not ok],
    }


WATCHDOG_NAME = "isp-centric-watch"


def watchdog_source(server_tunnel, endpoint, endpoint_port):
    """Body of the on-router tunnel watchdog. Mirrors the source embedded in
    frontend/src/lib/winboxScript.ts — keep both in sync. The peer bounce is
    gated on a stale WireGuard handshake so a missed ping can never reset a
    cryptographically-live session."""
    return (
        ":do { /interface enable [find where name=isp-centric] } on-error={} ;"
        " :local stale true ;"
        " :do {"
        " :local hs [/interface wireguard peers get [find where interface=isp-centric] last-handshake] ;"
        ' :if ([:typeof $hs] = "time") do={ :if (($hs > 0s) and ($hs < 00:04:00)) do={ :set stale false } }'
        " } on-error={} ;"
        f" :local ok [/ping {server_tunnel} count=3 interval=1s] ;"
        " :if (($ok < 1) and $stale) do={"
        " :do { /interface wireguard peers disable [find where interface=isp-centric] } on-error={} ;"
        " :delay 1s ;"
        " :do { /interface wireguard peers enable [find where interface=isp-centric] } on-error={} ;"
        f' :do {{ /interface wireguard peers set [find where interface=isp-centric] endpoint-address="{endpoint}" endpoint-port={endpoint_port} }} on-error={{}}'
        " }"
    )


def ensure_tunnel_watchdog(host, password, endpoint, endpoint_port, server_tunnel, timeout=8, port=API_PORT, opener=None):
    """Install or refresh the on-router tunnel watchdog.

    Only ever touches the /system script and /system scheduler rows named
    isp-centric-watch — interfaces, PPPoE, hotspot, and subscriber config are
    never modified, so this is safe to run on a live router."""
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    changed = False
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login(sock, reader, password)
        scripts = talk(sock, reader, ["/system/script/print"])
        current = next((row for row in scripts if row.get("name") == WATCHDOG_NAME), None)
        want = watchdog_source(server_tunnel, endpoint, endpoint_port)
        # Freshness is detected by the handshake gate token, not by string
        # equality — RouterOS may normalize the stored source (braces, spacing).
        if current is None or "last-handshake" not in (current.get("source") or ""):
            if _row_id(current or {}):
                talk(sock, reader, ["/system/script/remove", f"=.id={_row_id(current)}"])
            talk(
                sock,
                reader,
                [
                    "/system/script/add",
                    f"=name={WATCHDOG_NAME}",
                    "=policy=read,write,test",
                    f"=source={want}",
                ],
            )
            changed = True
        schedulers = talk(sock, reader, ["/system/scheduler/print"])
        entry = next((row for row in schedulers if row.get("name") == WATCHDOG_NAME), None)
        if entry is None:
            talk(
                sock,
                reader,
                ["/system/scheduler/add", f"=name={WATCHDOG_NAME}", "=interval=2m", f"=on-event={WATCHDOG_NAME}"],
            )
            changed = True
        else:
            fixes = []
            if (entry.get("on-event") or "") != WATCHDOG_NAME:
                fixes.append(f"=on-event={WATCHDOG_NAME}")
            if (entry.get("interval") or "") not in {"2m", "00:02:00"}:
                fixes.append("=interval=2m")
            if (entry.get("disabled") or "").lower() in {"true", "yes"}:
                fixes.append("=disabled=no")
            if fixes and _row_id(entry):
                talk(sock, reader, ["/system/scheduler/set", f"=.id={_row_id(entry)}", *fixes])
                changed = True
    finally:
        sock.close()
    return changed


MAC_ADDRESS = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){5}$")


def _hotspot_mac(value):
    mac = str(value or "").strip().upper().replace("-", ":")
    return mac if MAC_ADDRESS.match(mac) and mac != "00:00:00:00:00:00" else ""


def authorize_hotspot_client(host, password, ip, mac, username, secret, profile, rate_limit, shared_users, uptime, limit_bytes=0, timeout=12, port=API_PORT, opener=None):
    """Create a paid hotspot account on the router and log the waiting client in."""
    if not (_safe_iface(str(username)) and _safe_iface(str(secret))):
        raise RouterError("The hotspot account could not be prepared.")
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        try:
            _harden_hotspot_gate(sock, reader)
        except RouterError:
            pass
        # Always write shared-users: a profile left at a higher value by an
        # older push would let one paid login be reused on other devices.
        profile_words = [f"=shared-users={max(1, int(shared_users or 1))}"]
        if rate_limit:
            profile_words.append(f"=rate-limit={rate_limit}")
        profiles = talk(sock, reader, ["/ip/hotspot/user/profile/print", f"?name={profile}"])
        matched = [row for row in profiles if row.get("name") == profile and _row_id(row)]
        if matched:
            for row in matched:
                talk(sock, reader, ["/ip/hotspot/user/profile/set", f"=.id={_row_id(row)}"] + profile_words)
        else:
            talk(sock, reader, ["/ip/hotspot/user/profile/add", f"=name={profile}"] + profile_words)
        # Lock the login to the device that paid or redeemed it, so the
        # username/password cannot put any other device online.
        lock = _hotspot_mac(mac)
        user_words = [
            f"=password={secret}",
            f"=profile={profile}",
            f"=limit-uptime={uptime}",
            f"=mac-address={lock or '00:00:00:00:00:00'}",
        ]
        if int(limit_bytes or 0) > 0:
            user_words.append(f"=limit-bytes-total={int(limit_bytes)}")
        users = talk(sock, reader, ["/ip/hotspot/user/print", f"?name={username}"])
        matched = [row for row in users if row.get("name") == username and _row_id(row)]
        if matched:
            for row in matched:
                talk(sock, reader, ["/ip/hotspot/user/set", f"=.id={_row_id(row)}"] + user_words)
        else:
            talk(sock, reader, ["/ip/hotspot/user/add", f"=name={username}"] + user_words)
        try:
            for row in talk(sock, reader, ["/ip/hotspot/active/print", f"?user={username}"]):
                other = str(row.get("mac-address") or "").upper()
                if row.get("user") == username and other != lock and _row_id(row):
                    talk(sock, reader, ["/ip/hotspot/active/remove", f"=.id={_row_id(row)}"])
        except RouterError:
            pass
        online = False
        if ip and lock:
            try:
                talk(
                    sock,
                    reader,
                    [
                        "/ip/hotspot/active/login",
                        f"=user={username}",
                        f"=password={secret}",
                        f"=ip={ip}",
                        f"=mac-address={lock}",
                    ],
                )
                online = True
            except RouterError:
                online = False
    finally:
        sock.close()
    return {"applied": True, "online": online}


def revoke_hotspot_client(host, password, usernames, timeout=12, port=API_PORT, opener=None):
    """Delete paid hotspot users and kick any live sessions they still hold."""
    names = {str(name) for name in usernames if str(name or "").strip()}
    if not names:
        raise RouterError("No hotspot usernames were provided.")
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    removed = 0
    dropped = 0
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        for row in talk(sock, reader, ["/ip/hotspot/active/print"]):
            if row.get("user") in names and _row_id(row):
                talk(sock, reader, ["/ip/hotspot/active/remove", f"=.id={_row_id(row)}"])
                dropped += 1
        for row in talk(sock, reader, ["/ip/hotspot/user/print"]):
            if row.get("name") in names and _row_id(row):
                talk(sock, reader, ["/ip/hotspot/user/remove", f"=.id={_row_id(row)}"])
                removed += 1
    finally:
        sock.close()
    return {"removed": removed, "dropped": dropped}


def _count(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def hotspot_active_sessions(host, password, usernames=None, macs=None, timeout=8, port=API_PORT, opener=None):
    """Live /ip/hotspot/active rows matching the guest's usernames or MACs."""
    wanted_users = {str(name) for name in (usernames or []) if str(name or "").strip()}
    wanted_macs = {str(mac).strip().upper() for mac in (macs or []) if str(mac or "").strip()}
    if not wanted_users and not wanted_macs:
        return []
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        rows = talk(sock, reader, ["/ip/hotspot/active/print"])
    finally:
        sock.close()
    live = []
    for row in rows:
        user = str(row.get("user") or "")
        mac = str(row.get("mac-address") or "").upper()
        if user not in wanted_users and mac not in wanted_macs:
            continue
        live.append(
            {
                "username": user,
                "ip": row.get("address") or "",
                "mac": mac,
                "uptime": row.get("uptime") or "",
                "idleTime": row.get("idle-time") or "",
                "sessionTimeLeft": row.get("session-time-left") or "",
                "bytesIn": _count(row.get("bytes-in")),
                "bytesOut": _count(row.get("bytes-out")),
            }
        )
    return live


def hotspot_user_counters(host, password, usernames=None, timeout=8, port=API_PORT, opener=None):
    """Cumulative per-user counters and flags from /ip/hotspot/user.

    bytes-in/bytes-out on the user record count everything the account moved
    since it was created — the numbers the data-allowance and fair-use
    thresholds compare against.
    """
    wanted = {str(name) for name in (usernames or []) if str(name or "").strip()}
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        rows = talk(sock, reader, ["/ip/hotspot/user/print"])
    finally:
        sock.close()
    counters = {}
    for row in rows:
        name = str(row.get("name") or "")
        if wanted and name not in wanted:
            continue
        counters[name] = {
            "bytesIn": _count(row.get("bytes-in")),
            "bytesOut": _count(row.get("bytes-out")),
            "profile": str(row.get("profile") or ""),
            "disabled": str(row.get("disabled") or "").lower() in {"true", "yes"},
        }
    return counters


def limit_hotspot_user(host, password, username, profile, rate_limit=None, blocked=None, timeout=12, port=API_PORT, opener=None):
    """Re-profile or block one hotspot user while its grant still stands.

    rate_limit rewrites the named profile's speed so a FUP throttle tier is
    created on demand; blocked disables the record so a capped account stays
    on the captive side. The live session is then dropped — the mac cookie
    logs the device back in under the new profile on its next request.
    Returns False when the user record is gone.
    """
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        if profile and rate_limit:
            profile_words = ["=shared-users=1", f"=rate-limit={rate_limit}"]
            profiles = talk(sock, reader, ["/ip/hotspot/user/profile/print"])
            matched = [row for row in profiles if row.get("name") == profile and _row_id(row)]
            if matched:
                for row in matched:
                    talk(sock, reader, ["/ip/hotspot/user/profile/set", f"=.id={_row_id(row)}"] + profile_words)
            else:
                talk(sock, reader, ["/ip/hotspot/user/profile/add", f"=name={profile}"] + profile_words)
        user_words = []
        if profile:
            user_words.append(f"=profile={profile}")
        if blocked is not None:
            user_words.append(f"=disabled={'yes' if blocked else 'no'}")
        users = talk(sock, reader, ["/ip/hotspot/user/print"])
        matched = [row for row in users if row.get("name") == username and _row_id(row)]
        if not matched:
            return False
        for row in matched:
            talk(sock, reader, ["/ip/hotspot/user/set", f"=.id={_row_id(row)}"] + user_words)
        for row in talk(sock, reader, ["/ip/hotspot/active/print"]):
            if row.get("user") == username and _row_id(row):
                talk(sock, reader, ["/ip/hotspot/active/remove", f"=.id={_row_id(row)}"])
    finally:
        sock.close()
    return True


def hotspot_hosts(host, password, macs=None, timeout=8, port=API_PORT, opener=None):
    """Live /ip/hotspot/host rows — every device associated to the hotspot.

    Unlike /ip/hotspot/active this table also lists devices that are on the
    network but have not logged in, which is how a registered-but-unpaid
    device shows as connected-but-not-surfing.
    """
    wanted_macs = {str(mac).strip().upper() for mac in (macs or []) if str(mac or "").strip()}
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        rows = talk(sock, reader, ["/ip/hotspot/host/print"])
    finally:
        sock.close()
    hosts = []
    for row in rows:
        mac = str(row.get("mac-address") or "").upper()
        if wanted_macs and mac not in wanted_macs:
            continue
        hosts.append(
            {
                "mac": mac,
                "ip": row.get("address") or "",
                "authorized": str(row.get("authorized") or "").lower() in {"true", "yes"},
                "bypassed": str(row.get("bypassed") or "").lower() in {"true", "yes"},
                "uptime": row.get("uptime") or "",
                "idleTime": row.get("idle-time") or "",
                "bytesIn": _count(row.get("bytes-in")),
                "bytesOut": _count(row.get("bytes-out")),
            }
        )
    return hosts


def apply_uplink_plan(host, password, commands, timeout=4, port=API_PORT, opener=None):
    """Move ordinary default-route and source NAT preference. Nothing else."""
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        for command in commands:
            kind = command.get("kind")
            interface = command.get("interface") or ""
            if kind == "preserve-management":
                continue
            if kind == "dhcp-distance":
                rows = talk(sock, reader, ["/ip/dhcp-client/print"])
                for row in _find_interface(rows, interface):
                    talk(
                        sock,
                        reader,
                        [
                            "/ip/dhcp-client/set",
                            f"=.id={_row_id(row)}",
                            f"=default-route-distance={command['distance']}",
                            f"=add-default-route={'yes' if command['addDefaultRoute'] else 'no'}",
                        ],
                    )
            elif kind == "pppoe-distance":
                rows = talk(sock, reader, ["/interface/pppoe-client/print"])
                for row in _find_interface(rows, interface):
                    talk(
                        sock,
                        reader,
                        [
                            "/interface/pppoe-client/set",
                            f"=.id={_row_id(row)}",
                            f"=default-route-distance={command['distance']}",
                            f"=add-default-route={'yes' if command['addDefaultRoute'] else 'no'}",
                        ],
                    )
            elif kind == "static-distance":
                comment = f"isp-centric-wan-{interface}"
                rows = talk(sock, reader, ["/ip/route/print"])
                matched = [row for row in rows if row.get("comment") == comment]
                if matched:
                    for row in matched:
                        talk(sock, reader, ["/ip/route/set", f"=.id={_row_id(row)}", f"=distance={command['distance']}"])
                elif command.get("gateway") and command["distance"] == 1:
                    talk(
                        sock,
                        reader,
                        [
                            "/ip/route/add",
                            "=dst-address=0.0.0.0/0",
                            f"=gateway={command['gateway']}",
                            "=distance=1",
                            f"=comment={comment}",
                        ],
                    )
            elif kind == "nat":
                comment = f"isp-centric-wan-nat-{interface}"
                rows = talk(sock, reader, ["/ip/firewall/nat/print"])
                matched = [row for row in rows if row.get("comment") == comment]
                disabled = "no" if command.get("enabled") else "yes"
                if matched:
                    for row in matched:
                        talk(sock, reader, ["/ip/firewall/nat/set", f"=.id={_row_id(row)}", f"=disabled={disabled}"])
                elif command.get("enabled"):
                    talk(
                        sock,
                        reader,
                        [
                            "/ip/firewall/nat/add",
                            "=chain=srcnat",
                            "=action=masquerade",
                            f"=out-interface={interface}",
                            f"=comment={comment}",
                        ],
                    )
        active = [item["interface"] for item in commands if item.get("kind") == "nat" and item.get("enabled")]
        active_name = active[0] if active else ""
        identity = talk(sock, reader, ["/system/identity/print"])
        interfaces = talk(sock, reader, ["/interface/print"])
        routes = talk(sock, reader, ["/ip/route/print"])
        nat_rows = talk(sock, reader, ["/ip/firewall/nat/print"])
        ping_rows = []
        if active_name:
            try:
                ping_rows = talk(sock, reader, ["/ping", "=address=1.1.1.1", "=count=1", f"=interface={active_name}"])
            except RouterError:
                ping_rows = []
    finally:
        sock.close()
    active = [item["interface"] for item in commands if item.get("kind") == "nat" and item.get("enabled")]
    active_name = active[0] if active else ""
    running = {row.get("name"): row.get("running") == "true" for row in interfaces}
    nat_on = [
        row
        for row in nat_rows
        if row.get("comment") == f"isp-centric-wan-nat-{active_name}" and row.get("disabled") != "true"
    ]
    return {
        "applied": True,
        "managementOk": bool(identity),
        "gatewayOk": bool(active_name) and running.get(active_name, False),
        "routeOk": default_route_ok(routes, active_name),
        "natOk": bool(nat_on),
        "internetOk": ping_reaches(ping_rows),
    }


# Temporary CPE remote-access forwards. Comment-scoped only — never touches
# PPPoE profiles, portal NAT, address lists, WireGuard, or subscriber surfing.
REMOTE_ACCESS_PREFIX = "isp-centric-remote-access"
REMOTE_ACCESS_PORT_MIN = 41000
REMOTE_ACCESS_PORT_MAX = 41999


def remote_access_comment(token):
    clean = re.sub(r"[^A-Za-z0-9_-]", "", str(token or ""))[:24]
    if not clean:
        raise RouterError("Remote access token is missing.")
    return f"{REMOTE_ACCESS_PREFIX}:{clean}"


def _remove_remote_comments(sock, reader, path, comment=None):
    rows = talk(sock, reader, [f"{path}/print"])
    for row in rows:
        mark = row.get("comment") or ""
        if comment is not None and mark != comment:
            continue
        if comment is None and not mark.startswith(f"{REMOTE_ACCESS_PREFIX}:"):
            continue
        if _row_id(row):
            talk(sock, reader, [f"{path}/remove", f"=.id={_row_id(row)}"])


def clear_remote_access(host, password, comment=None, timeout=8, port=API_PORT, opener=None):
    """Remove temporary remote-access rules. Exact comment, or every isp-centric-remote-access:* rule."""
    if comment is not None and not str(comment or "").startswith(f"{REMOTE_ACCESS_PREFIX}:"):
        raise RouterError("That remote-access comment is not valid.")
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        _remove_remote_comments(sock, reader, "/ip/firewall/nat", comment)
        _remove_remote_comments(sock, reader, "/ip/firewall/filter", comment)
    finally:
        sock.close()
    return {"removed": True}


def diagnose_cpe_web(host, password, cpe_ip, cpe_port=80, timeout=8, port=API_PORT, opener=None):
    """Check the CPE from the NAS itself (ping + optional HTTP fetch). No config changes."""
    try:
        cpe = ipaddress.ip_address(str(cpe_ip))
        if cpe.version != 4 or not cpe.is_private:
            raise ValueError
    except ValueError as error:
        raise RouterError("The client router address is not a private IPv4.") from error
    cpe_port = int(cpe_port)
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        active = False
        try:
            for row in talk(sock, reader, ["/ppp/active/print"]):
                if (row.get("address") or "") == str(cpe):
                    active = True
                    break
        except RouterError:
            active = False
        reachable = False
        try:
            reachable = ping_reaches(talk(sock, reader, ["/ping", f"=address={cpe}", "=count=2", "=interval=300ms"]))
        except RouterError:
            reachable = False
        web = False
        try:
            talk(
                sock,
                reader,
                [
                    "/tool/fetch",
                    f"=url=http://{cpe}:{cpe_port}/",
                    "=mode=http",
                    "=keep-result=no",
                ],
            )
            web = True
        except RouterError as error:
            # Auth challenges and HTTP errors still prove the web UI is listening.
            tip = str(error).lower()
            web = any(mark in tip for mark in ("401", "403", "404", "302", "301", "http", "status"))
    finally:
        sock.close()
    return {"pppActive": active, "pingOk": reachable, "webOk": web, "cpeIp": str(cpe), "cpePort": cpe_port}


def install_remote_access(
    host,
    password,
    cpe_ip,
    listen_port,
    comment,
    cpe_port=80,
    server_ip=None,
    timeout=8,
    port=API_PORT,
    opener=None,
):
    """Allow the management server to reach one CPE web port via the NAS.

    Always installs a narrow masquerade + forward accepts so PPPoE drop rules
    and CPE WAN ACLs do not block the session. When listen_port is set, also
    adds a dst-nat high-port forward (hosted WG path). Surfing clients, portal
    NAT, WireGuard peers, and PPPoE profiles stay untouched.
    """
    try:
        cpe = ipaddress.ip_address(str(cpe_ip))
        if cpe.version != 4 or not cpe.is_private:
            raise ValueError
    except ValueError as error:
        raise RouterError("The client router address is not a private IPv4.") from error
    cpe_port = int(cpe_port)
    if not (1 <= cpe_port <= 65535):
        raise RouterError("The CPE web port is not valid.")
    if not str(comment or "").startswith(f"{REMOTE_ACCESS_PREFIX}:"):
        raise RouterError("That remote-access comment is not valid.")
    source = str(server_ip or wg_host.HOST_IP).strip()
    try:
        ipaddress.ip_address(source)
    except ValueError as error:
        raise RouterError("The management server address is not valid.") from error
    try:
        nas = ipaddress.ip_address(str(host))
    except ValueError as error:
        raise RouterError("The management tunnel address is not valid.") from error
    forward_port = None
    if listen_port is not None:
        forward_port = int(listen_port)
        if not (REMOTE_ACCESS_PORT_MIN <= forward_port <= REMOTE_ACCESS_PORT_MAX):
            raise RouterError("The remote-access listen port is out of range.")

    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except OSError as error:
        raise RouterError("The management tunnel did not answer.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        login = talk(sock, reader, ["/login", f"=name={API_USER}", f"=password={password}"])
        if any(row.get("ret") for row in login):
            raise RouterError("This router still uses the old API login. RouterOS 7 is required.")
        # Replace only our own prior rules for this session comment.
        _remove_remote_comments(sock, reader, "/ip/firewall/nat", comment)
        _remove_remote_comments(sock, reader, "/ip/firewall/filter", comment)
        if forward_port is not None:
            # Hosted path: high port on the NAS tunnel address → CPE web port.
            _add_placed(
                sock,
                reader,
                [
                    "/ip/firewall/nat/add",
                    "=chain=dstnat",
                    "=action=dst-nat",
                    "=protocol=tcp",
                    f"=dst-address={nas}",
                    f"=dst-port={forward_port}",
                    f"=to-addresses={cpe}",
                    f"=to-ports={cpe_port}",
                    f"=comment={comment}",
                    "=place-before=0",
                ],
            )
            _add_placed(
                sock,
                reader,
                [
                    "/ip/firewall/filter/add",
                    "=chain=forward",
                    "=action=accept",
                    "=connection-nat-state=dstnat",
                    f"=comment={comment}",
                    "=place-before=0",
                ],
            )
        # Appear as the PPPoE local gateway so CPE WAN ACLs that allow the
        # ISP side keep working; scoped to this one CPE:port from the server.
        masquerade = [
            "/ip/firewall/nat/add",
            "=chain=srcnat",
            "=action=masquerade",
            "=protocol=tcp",
            f"=src-address={source}",
            f"=dst-address={cpe}",
            f"=dst-port={cpe_port}",
            "=out-interface=all-ppp",
            f"=comment={comment}",
            "=place-before=0",
        ]
        try:
            _add_placed(sock, reader, masquerade)
        except RouterError:
            _add_placed(
                sock,
                reader,
                [word for word in masquerade if not word.startswith("=out-interface=")],
            )
        # Sit above PPPoE drop-out-all-ppp so management can reach subscribed
        # and non-list CPE addresses without opening general client traffic.
        _add_placed(
            sock,
            reader,
            [
                "/ip/firewall/filter/add",
                "=chain=forward",
                "=action=accept",
                "=protocol=tcp",
                f"=src-address={source}",
                f"=dst-address={cpe}",
                f"=dst-port={cpe_port}",
                f"=comment={comment}",
                "=place-before=0",
            ],
        )
        _add_placed(
            sock,
            reader,
            [
                "/ip/firewall/filter/add",
                "=chain=forward",
                "=action=accept",
                "=protocol=tcp",
                f"=src-address={cpe}",
                f"=src-port={cpe_port}",
                f"=dst-address={source}",
                f"=comment={comment}",
                "=place-before=0",
            ],
        )
    finally:
        sock.close()
    return {
        "installed": True,
        "listenPort": forward_port,
        "cpeIp": str(cpe),
        "cpePort": cpe_port,
        "comment": comment,
    }


# Client CPE WiFi reads. Same management path as remote access, but the login
# is the CPE's own admin user — client routers are MikroTik-only here.


class CpeUnreachableError(RouterError):
    """The TCP connection to the CPE's RouterOS API could not be opened."""


def _api_login(sock, reader, username, password):
    """Log in with the router's own credentials.

    RouterOS >= 6.43 answers a plain =name/=password login directly; older
    releases return a =ret challenge that needs the MD5 response round.
    """
    reply = talk(sock, reader, ["/login", f"=name={username}", f"=password={password}"])
    for row in reply:
        challenge = row.get("ret")
        if challenge:
            digest = hashlib.md5(b"\x00" + password.encode() + bytes.fromhex(challenge)).hexdigest()
            talk(sock, reader, ["/login", f"=name={username}", f"=response=00{digest}"])
            return
    return


def _wifi_legacy(sock, reader):
    """RouterOS wireless package: /interface wireless + security-profiles."""
    try:
        rows = talk(sock, reader, ["/interface wireless print"])
    except RouterError:
        return None
    pick = next((row for row in rows if row.get("disabled") != "true"), None) or (rows[0] if rows else None)
    if not pick:
        return None
    ssid = (pick.get("ssid") or "").strip()
    if not ssid:
        return None
    password = ""
    profile = (pick.get("security-profile") or "").strip()
    if profile:
        try:
            for row in talk(sock, reader, ["/interface wireless security-profiles print"]):
                if (row.get("name") or "") != profile:
                    continue
                password = (
                    row.get("wpa2-pre-shared-key")
                    or row.get("wpa-pre-shared-key")
                    or row.get("static-key-0")
                    or ""
                )
                break
        except RouterError:
            pass
    return {"ssid": ssid, "password": password}


def _wifi_wave2(sock, reader):
    """wifiwave2 (RouterOS 7.13+): /interface wifi + configuration + security."""
    try:
        rows = talk(sock, reader, ["/interface wifi print"])
    except RouterError:
        return None
    pick = next((row for row in rows if row.get("disabled") != "true"), None) or (rows[0] if rows else None)
    if not pick:
        return None
    ssid = (pick.get("configuration.ssid") or pick.get("ssid") or "").strip()
    config = (pick.get("configuration") or "").strip()
    security = (pick.get("configuration.security") or pick.get("security") or "").strip()
    password = (pick.get("configuration.security.passphrase") or pick.get("security.passphrase") or "").strip()
    try:
        for row in talk(sock, reader, ["/interface wifi configuration print"]):
            if config and (row.get("name") or "") != config:
                continue
            ssid = ssid or (row.get("ssid") or "").strip()
            security = security or (row.get("security") or "").strip()
            break
    except RouterError:
        pass
    if not ssid:
        return None
    if not password:
        try:
            for row in talk(sock, reader, ["/interface wifi security print"]):
                if security and (row.get("name") or "") != security:
                    continue
                password = (row.get("passphrase") or "").strip()
                break
        except RouterError:
            pass
    return {"ssid": ssid, "password": password}


def read_cpe_wifi(host, username, password, timeout=8, port=API_PORT, opener=None):
    """Read a client router's WiFi name and passphrase over the RouterOS API.

    MikroTik CPEs only — the router's api service must be enabled and the
    supplied admin login must work. Read-only: no configuration is changed.
    """
    connect = opener or socket.create_connection
    try:
        sock = connect((host, port), timeout)
    except ConnectionRefusedError as error:
        raise CpeUnreachableError(
            f"The client router refused the API connection on port {port} — its api service is off or blocked."
        ) from error
    except (TimeoutError, socket.timeout) as error:
        raise CpeUnreachableError(
            f"The client router did not answer on its API port ({port}) — its firewall may be blocking the ISP side."
        ) from error
    except OSError as error:
        raise CpeUnreachableError("The management path did not reach the client router.") from error
    try:
        sock.settimeout(timeout)
        reader = ByteReader(sock)
        try:
            _api_login(sock, reader, str(username or "admin"), str(password or ""))
        except RouterError as error:
            raise RouterError("The client router refused those admin credentials.") from error
        found = _wifi_legacy(sock, reader) or _wifi_wave2(sock, reader)
    except OSError as error:
        raise CpeUnreachableError("The client router closed the API session mid-read.") from error
    finally:
        sock.close()
    if not found:
        raise RouterError(
            "No WiFi details were found on that router — it may not be a MikroTik, "
            "have no wireless interface, or be managed by CAPsMAN."
        )
    return found
