"""Server-side CPE remote access through the management tunnel.

The browser never talks to private PPPoE addresses directly from the public
internet. Staff open a short-lived proxy URL. Prefer a temporary WireGuard /32
to the CPE (local WG server); otherwise fall back to a high-port dst-nat on the
NAS. Surfing clients, portal NAT, and PPPoE profiles are never modified.
"""

from __future__ import annotations

import base64
import http.client
import ipaddress
import re
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import routeros_api
import wg_host

SESSION_SECONDS = max(300, int(__import__("os").environ.get("ISP_REMOTE_ACCESS_SECONDS") or 1800))
PORT_MIN = routeros_api.REMOTE_ACCESS_PORT_MIN
PORT_MAX = routeros_api.REMOTE_ACCESS_PORT_MAX
PREFIX = "/api/pppoe/remote/"
CPE_WEB_PORTS = (80, 8080, 8888, 8081, 8000)
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "expect",
    "content-encoding",
    "content-length",
    "host",
}

_LOCK = threading.RLock()
_SESSIONS: dict[str, dict] = {}
_BY_SUBSCRIBER: dict[str, str] = {}
_SWEEPER_STARTED = False


class RemoteAccessError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _start_sweeper():
    global _SWEEPER_STARTED
    with _LOCK:
        if _SWEEPER_STARTED:
            return
        _SWEEPER_STARTED = True
    thread = threading.Thread(target=_sweep_loop, name="remote-access-sweep", daemon=True)
    thread.start()


def clear_orphaned_on_router(tunnel_ip, api_password):
    """Drop leftover remote-access forwards after an API restart. Safe no-op on dead tunnels."""
    try:
        routeros_api.clear_remote_access(tunnel_ip, api_password)
        return True
    except routeros_api.RouterError as error:
        print(f"event=remote-access orphan-clear host={tunnel_ip} error={error}", flush=True)
        return False


def _sweep_loop():
    while True:
        time.sleep(30)
        try:
            expire_sessions()
        except Exception:
            pass


def expire_sessions(now=None):
    now = time.time() if now is None else now
    with _LOCK:
        expired = [token for token, row in _SESSIONS.items() if row["expires_at"] <= now]
    for token in expired:
        close_session(token, reason="expired")


def session_public(row):
    ident = row.get("ident") or {}
    return {
        "url": f"{PREFIX}{row['token']}/",
        "target": f"http://{row['cpe_ip']}:{row['cpe_port']}",
        "expiresAt": int(row["expires_at"]),
        "tunnelIp": row["tunnel_ip"],
        "listenPort": row["listen_port"],
        "mode": row["mode"],
        "brand": ident.get("brand") or "",
        "brandLabel": ident.get("brandLabel") or "",
        "loginKind": ident.get("loginKind") or "",
        "title": ident.get("title") or "",
        "loginHint": login_hint(ident),
    }


def get_session(token):
    with _LOCK:
        row = _SESSIONS.get(token)
        if not row:
            return None
        if row["expires_at"] <= time.time():
            return None
        return dict(row)


def active_for_subscriber(subscriber_id):
    with _LOCK:
        token = _BY_SUBSCRIBER.get(subscriber_id)
        if not token:
            return None
        row = _SESSIONS.get(token)
        if not row or row["expires_at"] <= time.time():
            return None
        return session_public(row)


def close_session(token, reason="closed"):
    with _LOCK:
        row = _SESSIONS.pop(token, None)
        if row and _BY_SUBSCRIBER.get(row["subscriber_id"]) == token:
            _BY_SUBSCRIBER.pop(row["subscriber_id"], None)
    if not row:
        return False
    if row.get("mode") == "direct":
        wg_host.remove_temporary_host(row["tunnel_ip"], row["cpe_ip"])
    try:
        routeros_api.clear_remote_access(row["tunnel_ip"], row["api_password"], row["comment"])
    except routeros_api.RouterError as error:
        print(f"event=remote-access close={reason} token={token[:8]} error={error}", flush=True)
        return False
    print(f"event=remote-access close={reason} token={token[:8]} cpe={row['cpe_ip']}", flush=True)
    return True


def _pick_listen_port(used):
    for _ in range(40):
        port = PORT_MIN + secrets.randbelow(PORT_MAX - PORT_MIN + 1)
        if port not in used:
            return port
    raise RemoteAccessError(503, "No free remote-access port is available right now.")


def reserve_listen_port():
    """A high NAS port outside the live remote-access sessions (dst-nat path)."""
    with _LOCK:
        used = {row["listen_port"] for row in _SESSIONS.values() if row.get("listen_port")}
    return _pick_listen_port(used)


def _probe_tcp(host, port, timeout=2.5):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _probe_with_retries(host, port, attempts=4, delay=0.35):
    for index in range(attempts):
        if _probe_tcp(host, port, timeout=2.0 + index):
            return True
        time.sleep(delay)
    return False


# Router fingerprints — first match wins. Keep patterns specific (short marks
# like "ont" or "avm" collide with ordinary page text).
_CPE_BRANDS = [
    ("mikrotik", "MikroTik", ("mikrotik", "routeros", "webfig", "winbox")),
    ("tenda", "Tenda", ("tenda", "reasy")),
    ("tp-link", "TP-Link", ("tp-link", "tplink", "archer", "tl-wr", "tl-mr", "tl-wa")),
    ("d-link", "D-Link", ("d-link", "dlink")),
    ("netgear", "NETGEAR", ("netgear",)),
    ("huawei", "Huawei", ("huawei", "echolife", "hg8")),
    ("zte", "ZTE", ("zte", "zxhn", "f660", "f670")),
    ("ubiquiti", "Ubiquiti", ("ubnt", "ubiquiti", "airmax", "edgeos", "unifi", "airos", "edgemax")),
    ("xiaomi", "Xiaomi", ("xiaomi", "miwifi", "mi router")),
    ("mercusys", "Mercusys", ("mercusys",)),
    ("asus", "ASUS", ("asuswrt", "asus", "rt-ac", "rt-ax")),
    ("linksys", "Linksys", ("linksys",)),
    ("openwrt", "OpenWrt", ("openwrt", "luci", "ubus")),
    ("zyxel", "Zyxel", ("zyxel",)),
    ("totolink", "TOTOLINK", ("totolink",)),
    ("netis", "Netis", ("netis",)),
    ("fritz", "FRITZ!Box", ("fritz!box", "fritzbox")),
    ("glinet", "GL.iNet", ("gl.inet", "gl-inet", "glinet")),
    ("cudy", "Cudy", ("cudy",)),
    ("genexis", "Genexis", ("genexis",)),
]

IDENTIFY_BODY_LIMIT = 65536


def identify_cpe(cpe_ip, cpe_port, proxy_host, proxy_port, timeout=6):
    """Fetch the CPE landing page through the forward and fingerprint it.

    Returns {brand, brandLabel, loginKind, title, status} — drives the auth
    strategy (basic vs form) and the router card on the remote-access page.
    Best-effort: any transport error returns an empty fingerprint.
    """
    result = {"brand": "", "brandLabel": "", "loginKind": "", "title": "", "status": 0}
    path = "/"
    for _hop in range(3):
        conn = http.client.HTTPConnection(proxy_host, proxy_port, timeout=timeout)
        try:
            conn.request(
                "GET",
                path,
                headers={
                    "Host": f"{cpe_ip}:{cpe_port}",
                    "User-Agent": "ISP-Centric-Remote-Access/1.0",
                    "Accept": "text/html,application/xhtml+xml,*/*",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            response = conn.getresponse()
            body = response.read(IDENTIFY_BODY_LIMIT + 1)[:IDENTIFY_BODY_LIMIT]
        except (OSError, http.client.HTTPException):
            return result
        finally:
            conn.close()
        headers = {key.lower(): value for key, value in response.getheaders()}
        result["status"] = response.status
        if response.status in {301, 302, 303, 307, 308}:
            target = urlsplit(headers.get("location") or "")
            if target.scheme and target.scheme not in {"http", "https"}:
                return result
            path = (target.path or "/") + (f"?{target.query}" if target.query else "")
            continue
        realm = headers.get("www-authenticate") or ""
        server = headers.get("server") or ""
        content_type = headers.get("content-type") or ""
        text = ""
        if "html" in content_type or "text" in content_type:
            for encoding in ("utf-8", "latin-1"):
                try:
                    text = body.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
        match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        if match:
            result["title"] = re.sub(r"\s+", " ", match.group(1)).strip()[:80]
        haystack = f"{server} {realm} {result['title']} {text[:40000]}".lower()
        for brand, label, marks in _CPE_BRANDS:
            if any(mark in haystack for mark in marks):
                result["brand"] = brand
                result["brandLabel"] = label
                break
        if response.status == 401 or realm:
            result["loginKind"] = "basic"
        elif re.search(r"type\s*=\s*[\"']?password", text, re.I) or "login" in text.lower():
            result["loginKind"] = "form"
        elif text:
            result["loginKind"] = "unknown"
        return result
    return result


def login_hint(ident):
    """Staff-facing guidance for the detected router's sign-in."""
    ident = ident or {}
    brand = ident.get("brand") or ""
    kind = ident.get("loginKind") or ""
    hints = {
        "mikrotik": "RouterOS WebFig — sign in as admin with the router password.",
        "tenda": "Tenda sign-in — enter the router login password (not the WiFi password).",
        "tp-link": "TP-Link sign-in — newer firmware asks for the admin password; older models use admin/admin.",
        "huawei": "Huawei ONT — commonly user telecomadmin with the saved router password.",
        "zte": "ZTE ONT — sign in with the router admin user and password.",
        "ubiquiti": "Ubiquiti — sign in with the device admin login (often ubnt).",
        "openwrt": "OpenWrt LuCI — sign in as root with the router password.",
    }
    if brand in hints:
        return hints[brand]
    if kind == "basic":
        return (
            "This router uses a browser login prompt — the saved router password is tried first; "
            "if it fails, whatever you type into the prompt is used."
        )
    if kind == "form":
        return "This router uses its own sign-in page — enter the router admin password."
    return "Sign in on the router page with this router's admin login."


def _pick_cpe_port(tunnel_ip, api_password, cpe_ip, requested_port):
    ports = [int(requested_port)]
    for candidate in CPE_WEB_PORTS:
        if candidate not in ports:
            ports.append(candidate)
    last = None
    for port in ports:
        try:
            last = routeros_api.diagnose_cpe_web(tunnel_ip, api_password, cpe_ip, cpe_port=port)
        except routeros_api.RouterError as error:
            raise RemoteAccessError(502, str(error)) from error
        if last.get("webOk"):
            return port, last
        if not last.get("pingOk") and not last.get("pppActive"):
            break
    return int(requested_port), last or {}


def _failure_message(diag, cpe_ip):
    if not diag.get("pppActive") and not diag.get("pingOk"):
        return (
            f"The MikroTik cannot reach {cpe_ip}. Confirm the PPPoE session is still online "
            "and the framed IP matches this client."
        )
    if diag.get("pingOk") and not diag.get("webOk"):
        ports = ", ".join(str(item) for item in CPE_WEB_PORTS)
        return (
            f"{cpe_ip} answers ping but its web UI did not answer on ports {ports}. "
            "Enable WAN/remote HTTP on the CPE."
        )
    return (
        f"The management path to {cpe_ip} did not open. "
        "Confirm the CPE is online and its web UI allows the ISP side."
    )


def open_session(
    *,
    client_id,
    subscriber_id,
    tunnel_ip,
    api_password,
    cpe_ip,
    cpe_user="admin",
    cpe_password="",
    cpe_port=80,
):
    _start_sweeper()
    try:
        cpe = ipaddress.ip_address(str(cpe_ip))
        if cpe.version != 4 or not cpe.is_private:
            raise ValueError
    except ValueError as error:
        raise RemoteAccessError(400, "This client has no reachable private router address.") from error
    try:
        nas = ipaddress.ip_address(str(tunnel_ip))
        if nas.version != 4 or not str(nas).startswith(".".join(wg_host.HOST_IP.split(".")[:3]) + "."):
            raise ValueError
    except ValueError as error:
        raise RemoteAccessError(400, "The client's MikroTik tunnel address is not valid.") from error
    cpe_port = int(cpe_port or 80)
    if not (1 <= cpe_port <= 65535):
        raise RemoteAccessError(400, "Enter a valid CPE web port.")
    cpe_user = (cpe_user or "admin").strip()[:64] or "admin"
    cpe_password = str(cpe_password or "")
    if not cpe_password.strip():
        raise RemoteAccessError(400, "Enter the router password.")
    if not api_password:
        raise RemoteAccessError(503, "This MikroTik has no management API password saved.")

    with _LOCK:
        previous = _BY_SUBSCRIBER.get(subscriber_id)
        used = {row["listen_port"] for row in _SESSIONS.values() if row["tunnel_ip"] == tunnel_ip and row.get("listen_port")}
    if previous:
        close_session(previous, reason="replaced")

    cpe_port, diag = _pick_cpe_port(str(nas), api_password, str(cpe), cpe_port)
    token = secrets.token_urlsafe(18)
    comment_key = secrets.token_hex(6)
    comment = routeros_api.remote_access_comment(comment_key)

    # Prefer a temporary WG /32 to the CPE (local server). Fall back to dst-nat.
    direct = wg_host.add_temporary_host(str(nas), str(cpe))
    listen_port = None if direct else _pick_listen_port(used)
    mode = "direct" if direct else "forward"
    try:
        routeros_api.install_remote_access(
            str(nas),
            api_password,
            str(cpe),
            listen_port,
            comment,
            cpe_port=cpe_port,
            server_ip=wg_host.HOST_IP,
        )
    except routeros_api.RouterError as error:
        if direct:
            wg_host.remove_temporary_host(str(nas), str(cpe))
        raise RemoteAccessError(502, str(error)) from error

    if mode == "direct":
        proxy_host, proxy_port = str(cpe), cpe_port
    else:
        proxy_host, proxy_port = str(nas), listen_port

    if not _probe_with_retries(proxy_host, proxy_port):
        try:
            routeros_api.clear_remote_access(str(nas), api_password, comment)
        except routeros_api.RouterError:
            pass
        if direct:
            wg_host.remove_temporary_host(str(nas), str(cpe))
        print(
            f"event=remote-access probe-failed mode={mode} cpe={cpe}:{cpe_port} "
            f"diag={diag} via={proxy_host}:{proxy_port}",
            flush=True,
        )
        raise RemoteAccessError(502, _failure_message(diag, str(cpe)))

    ident = {}
    try:
        ident = identify_cpe(str(cpe), cpe_port, proxy_host, proxy_port)
    except Exception:
        ident = {}

    now = time.time()
    row = {
        "token": token,
        "client_id": client_id,
        "subscriber_id": subscriber_id,
        "tunnel_ip": str(nas),
        "api_password": api_password,
        "cpe_ip": str(cpe),
        "cpe_port": cpe_port,
        "cpe_user": cpe_user,
        "cpe_password": cpe_password,
        "listen_port": listen_port,
        "proxy_host": proxy_host,
        "proxy_port": proxy_port,
        "mode": mode,
        "comment": comment,
        "ident": ident,
        "basic_auth": ident.get("loginKind") == "basic",
        "cpe_cookies": {},
        "created_at": now,
        "expires_at": now + SESSION_SECONDS,
        "last_used": now,
    }
    with _LOCK:
        _SESSIONS[token] = row
        _BY_SUBSCRIBER[subscriber_id] = token
    print(
        f"event=remote-access open mode={mode} token={token[:8]} cpe={cpe}:{cpe_port} via={proxy_host}:{proxy_port} "
        f"brand={ident.get('brand') or 'unknown'} login={ident.get('loginKind') or 'unknown'}",
        flush=True,
    )
    return session_public(row)


def _rewrite_location(value, prefix):
    parts = urlsplit(value)
    if parts.scheme and parts.scheme not in {"http", "https"}:
        return value
    if parts.netloc:
        path = parts.path or "/"
        return urlunsplit(("", "", prefix.rstrip("/") + path, parts.query, parts.fragment))
    if value.startswith("/"):
        return prefix.rstrip("/") + value
    return value


def _rewrite_cookie(value, prefix):
    bits = []
    for part in value.split(";"):
        item = part.strip()
        lower = item.lower()
        if lower.startswith("path="):
            # Path=/ so CPE session cookies also ride on absolute-path
            # requests that escape the proxy prefix (Referer-routed below).
            bits.append("Path=/")
        elif lower.startswith("domain="):
            continue
        elif lower.startswith("secure") or lower.startswith("samesite="):
            continue
        else:
            bits.append(item)
    return "; ".join(bits)


def _rewrite_self_refs(text, prefix, cpe_ip, cpe_port):
    """Absolute http(s)://<cpe-ip> links in the page still resolve through the proxy."""
    if not cpe_ip:
        return text
    root = prefix.rstrip("/")
    ip = re.escape(str(cpe_ip))
    if int(cpe_port or 0) == 80:
        pattern = rf"https?://{ip}(?::80)?(?![0-9.:])"
    else:
        pattern = rf"https?://{ip}:{int(cpe_port)}(?![0-9.:])"
    return re.sub(pattern, root, text)


# Router JS sets login/session cookies client-side; without a path they are
# scoped to the page directory (the proxy prefix) and never ride absolute-path
# requests like /login/Auth — the firmware then sees an anonymous login POST.
# The transport patch upgrades http://<page-host> and http://<cpe-ip> request
# URLs to same-origin https — firmware JS that builds URLs as
# "http://" + location.hostname is mixed-content-blocked on an https page and
# its error callback shows up as a failed login.
_HEAD_PATCH = (
    "<script>(function(){try{"
    "var d=Object.getOwnPropertyDescriptor(Document.prototype,'cookie')"
    "||Object.getOwnPropertyDescriptor(HTMLDocument.prototype,'cookie');"
    "if(d&&d.set)Object.defineProperty(document,'cookie',{configurable:true,"
    "set:function(v){if(!/;\\s*path\\s*=/i.test(v))v+='; path=/';return d.set.call(document,v)},"
    "get:function(){return d.get.call(document)}});"
    "var CPE='%s';"
    "function fix(u){try{"
    "var s=(u&&typeof u==='object'&&u.url)?u.url:String(u);"
    "if(!/^http:\\/\\//i.test(s))return u;"
    "var m=s.match(/^http:\\/\\/([^\\/]+)(.*)$/i);"
    "if(!m)return u;"
    "if(m[1]===location.host||m[1]===CPE||m[1]===CPE+':80')return location.origin+m[2];"
    "}catch(e){}return u}"
    "var f=window.fetch;"
    "if(f)window.fetch=function(u,o){var v=fix(u);return f.call(this,v===u?u:v,o)};"
    "var o=XMLHttpRequest.prototype.open;"
    "XMLHttpRequest.prototype.open=function(){arguments[1]=fix(arguments[1]);return o.apply(this,arguments)};"
    "}catch(e){}})();</script>"
)


def _inject_base(body, content_type, prefix, cpe_ip="", cpe_port=0):
    kind = (content_type or "").lower()
    is_html = "text/html" in kind
    is_script = any(
        mark in kind
        for mark in ("javascript", "ecmascript", "text/css", "json")
    )
    if not is_html and not is_script:
        return body
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = body.decode("latin-1")
        except UnicodeDecodeError:
            return body
    # Absolute http://<cpe-ip> links inside the page AND inside its JS/CSS/JSON
    # (router UIs hard-code the LAN address in scripts) still route via proxy.
    text = _rewrite_self_refs(text, prefix, cpe_ip, cpe_port)
    if not is_html:
        return text.encode("utf-8")
    injected = f'<base href="{prefix}">' + (_HEAD_PATCH % str(cpe_ip))
    if re.search(r"<base\s", text, flags=re.I):
        text = re.sub(r"<base\s[^>]*>", lambda _m: injected, text, count=1, flags=re.I)
    elif re.search(r"<head[^>]*>", text, flags=re.I):
        text = re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + injected, text, count=1, flags=re.I)
    else:
        text = injected + text
    return text.encode("utf-8")


def _upstream_cookie(header, jar=None):
    """Browser cookies + the server-side CPE jar → the upstream Cookie header.

    The dashboard's isp_*_session cookies never reach a client-controlled
    CPE. The jar covers firmwares whose JS sets cookies path-scoped to the
    page directory — those never ride absolute-path requests (Tenda's
    login/Auth POST, for example), which silently breaks the sign-in.
    """
    seen = set()
    keep = []
    for part in (header or "").split(";"):
        item = part.strip()
        name = item.split("=", 1)[0].strip().lower()
        if not item or (name.startswith("isp_") and name.endswith("_session")):
            continue
        seen.add(item.split("=", 1)[0].strip())
        keep.append(item)
    for name, pair in (jar or {}).items():
        if name not in seen:
            keep.append(pair)
    return "; ".join(keep)


def _jar_update(set_cookie_headers):
    """Name → name=value pairs from upstream Set-Cookie headers (or None to clear)."""
    updates = {}
    for raw in set_cookie_headers or []:
        first = (raw or "").split(";", 1)[0].strip()
        name, _, value = first.partition("=")
        name = name.strip()
        if not name:
            continue
        dead = (
            not value.strip()
            or re.search(r"max-age=0(?:\s|;|$)", raw, re.I)
            or "1970" in raw[:80]
        )
        updates[name] = None if dead else f"{name}={value.strip()}"
    return updates


def _request_token(handler, path):
    """Session token + upstream path for this browser request.

    Requests under the proxy prefix map directly. Router pages also fire
    absolute-path requests (form posts like /login, JS fetches) that escape
    the prefix — those still carry the session URL as Referer, so route them
    to that CPE instead of letting them hit the dashboard API (which would
    fail them as unreadable JSON).
    """
    if path.startswith(PREFIX):
        token, _, suffix = path[len(PREFIX) :].partition("/")
        return token or None, "/" + suffix
    referer = urlsplit(handler.headers.get("Referer") or "").path
    if referer.startswith(PREFIX):
        token, _, _ = referer[len(PREFIX) :].partition("/")
        return token or None, path
    return None, None


def proxy_request(handler):
    """Stream one browser request through an open remote-access session."""
    parsed = urlsplit(handler.path)
    path = parsed.path or "/"
    token, upstream_path = _request_token(handler, path)
    if not token:
        return False
    row = get_session(token)
    if not row:
        handler.send_error(410, "That remote access session has expired. Open it again from the dashboard.")
        return True
    with _LOCK:
        live = _SESSIONS.get(token)
        if live:
            live["last_used"] = time.time()
            live["expires_at"] = min(live["created_at"] + SESSION_SECONDS * 2, time.time() + SESSION_SECONDS)

    prefix = f"{PREFIX}{token}/"
    if parsed.query:
        upstream_path += "?" + parsed.query

    length = int(handler.headers.get("Content-Length") or 0)
    if length > 2_000_000:
        handler.send_error(413, "That upload is too large for remote access.")
        return True
    body = handler.rfile.read(length) if length else b""

    # Look byte-identical to a direct browser: no explicit port when the web
    # UI sits on 80. Firmware does naive header compares (Referer/Host/Origin
    # vs its own address) and :80 fails them — surfacing as a bad login.
    host_header = str(row["cpe_ip"]) if int(row["cpe_port"]) == 80 else f"{row['cpe_ip']}:{row['cpe_port']}"
    cpe_origin = f"http://{host_header}"
    headers = {}
    for key, value in handler.headers.items():
        lower = key.lower()
        if lower in HOP_BY_HOP:
            continue
        if lower in {"authorization", "referer", "origin", "cookie", "accept-encoding"}:
            continue
        if lower == "forwarded" or lower == "via" or lower == "x-real-ip" or lower.startswith("x-forwarded-"):
            continue
        headers[key] = value
    headers["Host"] = host_header
    headers["Connection"] = "close"
    # Content-Encoding is stripped from upstream replies, so ask for a plain
    # body — a gzip reply would otherwise reach the browser unreadable.
    headers["Accept-Encoding"] = "identity"
    with _LOCK:
        live = _SESSIONS.get(token)
        jar = dict((live or {}).get("cpe_cookies") or {})
    cookie = _upstream_cookie(handler.headers.get("Cookie"), jar)
    if cookie:
        headers["Cookie"] = cookie
    # Re-anchor Referer/Origin on the CPE itself: firmware CSRF checks reject
    # logins whose Referer carries the public proxy URL, and the router
    # expects to see its own address.
    referer = urlsplit(handler.headers.get("Referer") or "")
    if referer.path.startswith(prefix):
        suffix = referer.path[len(prefix) :]
        headers["Referer"] = f"{cpe_origin}/{suffix}" + (f"?{referer.query}" if referer.query else "")
    if handler.headers.get("Origin"):
        headers["Origin"] = cpe_origin

    browser_auth = (handler.headers.get("Authorization") or "").strip()
    saved_basic = "Basic " + base64.b64encode(
        f"{row['cpe_user']}:{row['cpe_password']}".encode()
    ).decode()
    # The credential the browser sent wins — that is the password typed into
    # the router's own auth prompt. The saved login is only a fallback after
    # the router itself answers 401: a wrong Basic header riding on a
    # form-login POST (Tenda and similar) counts as a failed login and
    # shadows the correct page password.
    if browser_auth:
        auth_chain = [browser_auth]
    elif row.get("basic_auth"):
        auth_chain = [saved_basic]
    else:
        auth_chain = [None, saved_basic]

    upstream = None
    payload = b""
    for index, auth in enumerate(auth_chain):
        attempt_headers = dict(headers)
        if auth:
            attempt_headers["Authorization"] = auth
        conn = http.client.HTTPConnection(row["proxy_host"], row["proxy_port"], timeout=20)
        try:
            conn.request(handler.command, upstream_path, body=body or None, headers=attempt_headers)
            upstream = conn.getresponse()
            payload = upstream.read()
        except (OSError, http.client.HTTPException) as error:
            conn.close()
            handler.send_error(502, f"The client router page did not answer ({error}).")
            return True
        finally:
            conn.close()
        if upstream.status == 401 and index + 1 < len(auth_chain):
            continue
        if auth == saved_basic and upstream.status != 401:
            # Saved login worked once — send it upfront on later requests so
            # Basic-auth CPEs stop paying a challenge round-trip per asset.
            with _LOCK:
                live = _SESSIONS.get(token)
                if live:
                    live["basic_auth"] = True
        break

    # Access trail — method, path and status only. Never the query string or
    # body: firmwares pass credentials in GET params (e.g. /login/Auth?pwd=).
    print(
        f"event=remote-access proxy token={token[:8]} method={handler.command} "
        f"path={upstream_path.split('?', 1)[0] or '/'} status={upstream.status}",
        flush=True,
    )

    try:
        content_type = upstream.getheader("Content-Type") or ""
        payload = _inject_base(payload, content_type, prefix, row["cpe_ip"], row["cpe_port"])
        handler.send_response(upstream.status, upstream.reason)
        cookie_updates = {}
        for key, value in upstream.getheaders():
            lower = key.lower()
            if lower in HOP_BY_HOP:
                continue
            if lower == "location":
                value = _rewrite_location(value, prefix)
            elif lower == "set-cookie":
                cookie_updates.update(_jar_update([value]))
                value = _rewrite_cookie(value, prefix)
            handler.send_header(key, value)
        if cookie_updates:
            # CPE login/session cookies are kept server-side too — page JS that
            # path-scopes them (or absolute-path fetches that drop them) can
            # not starve the next upstream request.
            with _LOCK:
                live = _SESSIONS.get(token)
                if live is not None:
                    jar = live.setdefault("cpe_cookies", {})
                    for name, pair in cookie_updates.items():
                        if pair is None:
                            jar.pop(name, None)
                        else:
                            jar[name] = pair
        handler.send_header("Content-Length", str(len(payload)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        if handler.command != "HEAD":
            handler.wfile.write(payload)
    except (OSError, http.client.HTTPException) as error:
        handler.send_error(502, f"The client router page did not answer ({error}).")
    return True
