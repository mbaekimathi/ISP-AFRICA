"""Captive portal for blocked PPPoE subscribers and hotspot guests.

Blocked sessions land in the pppoe-suspended or pppoe-expired firewall
address lists. The router dst-nats their plain HTTP traffic to this
listener, which identifies the visitor through the live radacct session
and shows either a "paused" notice or a self-service recharge page with
Daraja STK push plus Paybill/Till instructions.

Captive ports (hotspot use, or the PPPoE customer port while enforcement
is off so clients get DHCP) run a RouterOS hotspot whose login page was
fetched from /hotspot-page/login.html. That page forwards the guest to
/hotspot, where they pick a hotspot package and pay through STK push; an
approved payment creates a hotspot user on the router and logs the device
in through the API.

Daraja callbacks need a public URL, which this host does not have, so the
portal polls the stkpushquery endpoint until the customer approves or
declines the prompt, then renews the subscription or opens the session
directly.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import gateway_store
import pppoe_service
import pppoe_store
import routeros_api
import wg_host

PORTAL_PORT = int(os.environ.get("ISP_PORTAL_PORT") or 8790)
PORTAL_HOST = os.environ.get("ISP_PORTAL_HOST") or "0.0.0.0"
STATUS = {"portal": "pending"}
DARAJA_TIMEOUT = 8
HOTSPOT_PENDING = {}
HOTSPOT_LOCK = threading.Lock()
RATE = {}
RATE_LOCK = threading.Lock()
VALIDITY_SECONDS = {"hours": 3600, "days": 86400, "weeks": 604800, "months": 2592000}
ANDROID_PROBES = {"/generate_204", "/generate204", "/gen_204"}
PROBE_GRACE = int(os.environ.get("ISP_PROBE_GRACE") or 180)
# Seconds a paid hotspot purchase may sit unconnected before the sweep puts
# the device online itself — the fallback for a popup that closed before the
# buyer could tap Done.
HOTSPOT_CONNECT_GRACE = int(os.environ.get("ISP_HOTSPOT_CONNECT_GRACE") or 90)
# Seconds the receipt page waits before it fires the router grant. The wait
# only covers the render — the grant then runs in the background and the OS
# may close the captive window whenever it wants once the device is online.
HOTSPOT_CONNECT_DELAY = int(os.environ.get("ISP_HOTSPOT_CONNECT_DELAY") or 2)
PROBE_RESTART = int(os.environ.get("ISP_PROBE_RESTART") or 900)
PROBE_SEEN = {}
PROBE_LOCK = threading.Lock()
# Decoded package thumbs — captive clients pull several /pkg-img requests
# right after the HTML, and each used to open MySQL and base64-decode the
# same MEDIUMTEXT blob again. A short in-process cache keeps those hits
# off the database while the versioned URL still busts the browser cache
# when a package image is replaced.
PKG_IMG_CACHE = {}
PKG_IMG_LOCK = threading.Lock()
PKG_IMG_CACHE_MAX = 96
PKG_IMG_TTL = 600
# Presence + content fingerprint only — the offer list never pulls the
# full data-URL into Python, which is what made the pay HTML itself slow.
# %% so PyMySQL's param formatting leaves a single % for LIKE.
PACKAGE_IMAGE_META = (
    "CASE WHEN COALESCE(p.image_data_url, c.image_data_url) LIKE 'data:image/%%' "
    "THEN 1 ELSE 0 END AS has_image, "
    "MD5(COALESCE(p.image_data_url, c.image_data_url)) AS image_sig"
)
COMPANY_IMAGE_META = (
    "CASE WHEN image_data_url LIKE 'data:image/%%' THEN 1 ELSE 0 END AS has_image, "
    "MD5(image_data_url) AS image_sig"
)

def rate_ok(key, limit, window=60):
    now = time.time()
    cutoff = now - window
    with RATE_LOCK:
        hits = RATE.setdefault(key, [])
        while hits and hits[0] <= cutoff:
            hits.pop(0)
        if len(hits) >= limit:
            return False
        hits.append(now)
        if len(RATE) > 20000:
            for stale_key, stale_hits in list(RATE.items()):
                if not stale_hits or stale_hits[-1] <= cutoff:
                    del RATE[stale_key]
        return True


PAGE_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;color:#0b1220;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:18px;background:#0b1220;background-image:radial-gradient(900px 480px at 12% -8%,rgba(37,99,235,.42),transparent 62%),radial-gradient(760px 420px at 92% 4%,rgba(6,182,212,.26),transparent 60%),linear-gradient(180deg,#0b1220 0%,#101c38 55%,#0b1220 100%);-webkit-font-smoothing:antialiased}
.wrap{width:100%;max-width:432px}
.card{background:#fff;border-radius:22px;padding:26px 24px;box-shadow:0 24px 70px rgba(2,8,26,.55);animation:rise .28s cubic-bezier(.22,1,.36,1)}
@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.brand{display:flex;align-items:center;gap:11px;margin-bottom:20px}
.logo{width:38px;height:38px;flex-shrink:0;border-radius:12px;display:flex;align-items:center;justify-content:center;color:#fff;background:linear-gradient(135deg,#1d4ed8,#0891b2);box-shadow:0 6px 16px rgba(29,78,216,.35)}
.logo svg{width:20px;height:20px}
.bname{font-size:13px;font-weight:800;letter-spacing:.14em;color:#0b1220}
.bname small{display:block;font-size:10px;font-weight:600;letter-spacing:.06em;color:#64748b;margin-top:1px}
.ic{width:52px;height:52px;border-radius:16px;display:flex;align-items:center;justify-content:center;margin-bottom:14px}
.ic svg{width:26px;height:26px}
.ic.amber{background:#fef3c7;color:#b45309}
.ic.red{background:#fee2e2;color:#dc2626}
.ic.blue{background:#eff6ff;color:#1d4ed8}
.ic.green{background:#ecfdf5;color:#059669}
h1{font-size:21px;line-height:1.28;letter-spacing:-.01em;margin-bottom:6px}
.sub{color:#64748b;font-size:13.5px;line-height:1.55;margin-bottom:16px}
.badge{display:inline-flex;align-items:center;gap:6px;font-size:11px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;padding:5px 11px;border-radius:999px;margin-bottom:12px}
.badge:before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.badge.warn{background:#fef3c7;color:#92400e}
.badge.bad{background:#fee2e2;color:#b91c1c}
.badge.ok{background:#dcfce7;color:#166534}
.badge.blue{background:#eff6ff;color:#1d4ed8}
.sect{font-size:11.5px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:#64748b;margin:18px 0 8px}
.row{display:flex;justify-content:space-between;gap:14px;font-size:14px;padding:9px 0;border-bottom:1px solid #eef2f7}
.row:last-of-type{border-bottom:0}
.row span:first-child{color:#64748b}
.row span:last-child{font-weight:600;text-align:right}
label{display:block;font-size:13px;font-weight:600;color:#334155;margin:15px 0 6px}
input{width:100%;padding:12px 14px;border:1.5px solid #d5deea;border-radius:12px;font-size:16px;font-family:inherit;background:#fff;color:#0b1220;transition:border-color .15s,box-shadow .15s;-webkit-appearance:none;appearance:none}
input:focus{outline:none;border-color:#2563eb;box-shadow:0 0 0 4px rgba(37,99,235,.14)}
input::placeholder{color:#94a3b8}
input[type=number]{-moz-appearance:textfield}
input::-webkit-outer-spin-button,input::-webkit-inner-spin-button{-webkit-appearance:none;margin:0}
button{width:100%;margin-top:18px;padding:14px;border:0;border-radius:12px;background:linear-gradient(135deg,#1d4ed8,#1e40af);color:#fff;font-size:15.5px;font-weight:700;font-family:inherit;letter-spacing:.01em;cursor:pointer;box-shadow:0 10px 22px rgba(29,78,216,.32);transition:filter .15s,transform .15s,box-shadow .15s}
button:hover{filter:brightness(1.07)}
button:active{transform:translateY(1px)}
button:disabled{background:#c7d2e0;box-shadow:none;cursor:default;transform:none}
.hint{font-size:12.5px;color:#64748b;line-height:1.55;margin-top:10px}
#days{min-height:18px;color:#1d4ed8;font-weight:600}
.note{margin-top:16px;padding:12px 14px;background:#f1f5f9;border:1px solid #e2e8f0;border-radius:12px;font-size:12.5px;color:#475569;line-height:1.6}
.err{margin-top:14px;padding:11px 14px;background:#fef2f2;border:1px solid #fecaca;color:#b91c1c;border-radius:12px;font-size:13px;font-weight:500;line-height:1.5}
.ok{margin-top:14px;padding:11px 14px;background:#ecfdf5;border:1px solid #bbf7d0;color:#047857;border-radius:12px;font-size:13px;font-weight:600;line-height:1.5}
.okpage{text-align:center;padding:6px 0 2px}
.okpage .ic{margin-left:auto;margin-right:auto}
.done{width:66px;height:66px;margin:2px auto 16px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:#ecfdf5;color:#059669;box-shadow:0 0 0 9px rgba(16,185,129,.12)}
.done svg{width:30px;height:30px}
.spin{display:inline-block;width:26px;height:26px;border-radius:50%;border:3px solid #dbe7f6;border-top-color:#1d4ed8;animation:rot .8s linear infinite}
.spin.big{width:40px;height:40px;border-width:4px}
.spin.g{border-color:#d1fae5;border-top-color:#059669}
@keyframes rot{to{transform:rotate(360deg)}}
.voucher{margin-top:16px;padding:14px 16px;background:#f8fafc;border:1.5px dashed #cbd5e1;border-radius:12px;text-align:center}
.voucher small{display:block;font-size:11px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:#64748b;margin-bottom:6px}
.voucher code{display:inline-block;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:21px;font-weight:800;letter-spacing:.12em;color:#1d4ed8;background:#eef2f7;padding:4px 12px;border-radius:8px}
.vcode{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:14px;font-weight:700;letter-spacing:.08em;color:#1d4ed8}
.foot{margin-top:16px;text-align:center;font-size:11px;font-weight:600;letter-spacing:.08em;color:rgba(255,255,255,.5)}
.advs{display:flex;flex-wrap:wrap;justify-content:center;gap:12px}
.advgroup+.advgroup{margin-top:16px}
.advcat{margin:0 0 9px;font-size:10.5px;font-weight:800;letter-spacing:.14em;text-transform:uppercase;color:#94a3b8;text-align:center}
#partners.call .advcat{color:#1d4ed8}
.adv{width:78px;min-height:86px;padding:9px 6px 8px;border-radius:14px;border:1px solid #e2e8f0;background:#f8fafc;overflow:hidden;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;text-decoration:none;color:#1d4ed8;transition:border-color .15s,box-shadow .15s}
.adv:hover{border-color:#1d4ed8;box-shadow:0 0 0 3px rgba(37,99,235,.12)}
.adv img{display:block;width:52px;height:52px;border-radius:10px;object-fit:cover}
.adv i{display:block;width:100%;font-style:normal;font-size:9.5px;font-weight:700;line-height:1.25;text-align:center;word-break:break-word;color:#334155}
.adv span{display:block;padding:6px;font-size:9.5px;font-weight:700;line-height:1.25;text-align:center;word-break:break-word}
.advcta{text-align:center;font-size:11.5px;color:#94a3b8;margin-top:9px;transition:color .3s}
.thanks{margin-top:16px;padding:12px 14px;border-radius:14px;background:linear-gradient(135deg,#eff6ff,#f0fdf4);border:1px solid #dbeafe;text-align:center}
.thanks b{display:block;font-size:14.5px;color:#0b1220}
@keyframes advping{0%,100%{transform:translateY(0);box-shadow:0 0 0 0 rgba(37,99,235,.32)}50%{transform:translateY(-4px);box-shadow:0 0 0 7px rgba(37,99,235,.13)}}
#partners.call .adv{border-color:#1d4ed8;box-shadow:0 0 0 3px rgba(37,99,235,.12);animation:advping 1.1s ease-in-out 5}
#partners.call .adv:nth-child(2){animation-delay:.15s}
#partners.call .adv:nth-child(3){animation-delay:.3s}
#partners.call .adv:nth-child(4){animation-delay:.45s}
#partners.call .adv:nth-child(5){animation-delay:.6s}
#partners.call .adv:nth-child(n+6){animation-delay:.75s}
#partners.call .advcta{color:#1d4ed8;font-weight:700}
#partners.call .sect{color:#1d4ed8}
@media(max-width:420px){body{padding:14px}.card{padding:22px 18px;border-radius:20px}h1{font-size:19px}}
"""


def _icon(paths):
    return (
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round">{paths}</svg>'
    )


ICON_WIFI = _icon(
    '<path d="M5 13a10 10 0 0 1 14 0"/><path d="M8.5 16.5a5 5 0 0 1 7 0"/>'
    '<path d="M2 9a15 15 0 0 1 20 0"/><path d="M12 20h.01"/>'
)
ICON_WIFIOFF = _icon(
    '<line x1="2" y1="2" x2="22" y2="22"/><path d="M8.5 16.5a5 5 0 0 1 7 0"/>'
    '<path d="M2 8.82a15 15 0 0 1 4.17-2.65"/><path d="M10.66 5c4.01-.36 8.14.9 11.34 3.76"/>'
    '<path d="M16.85 11.25a10 10 0 0 1 2.22 1.68"/><path d="M5 13a10 10 0 0 1 5.24-2.76"/>'
    '<line x1="12" y1="20" x2="12.01" y2="20"/>'
)
ICON_PAUSE = _icon('<rect x="6" y="4" width="4" height="16" rx="1.5"/><rect x="14" y="4" width="4" height="16" rx="1.5"/>')
ICON_ALERT = _icon(
    '<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>'
    '<path d="M12 9v4"/><path d="M12 17h.01"/>'
)
ICON_CHECK = _icon('<path d="M20 6 9 17l-5-5"/>')

BRAND = (
    f'<div class=brand><span class=logo>{ICON_WIFI}</span>'
    '<span class=bname>ISP CENTRIC<small>Secure payment portal</small></span></div>'
)
DONE_ICON = f'<span class=done>{ICON_CHECK}</span>'
WARN_ICON = f'<span class="ic amber">{ICON_ALERT}</span>'


def page(title, body, head=""):
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"{head}<title>{title}</title><style>{PAGE_CSS}</style></head>"
        f"<body><div class=wrap><div class=card>{BRAND}{body}</div>"
        '<p class=foot>Powered by ISP CENTRIC</p></div></body></html>'
    ).encode()


def esc(value):
    return str(value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def identify(cursor, ip):
    """The subscriber behind a captive request, via the session's framed IP.

    Netmapped visitors arrive on a shared portal address — the router's
    tunnel IP plus the client host octet identifies their session instead.
    radacct stores the username exactly as dialed, while RADIUS auth accepts
    'user@realm', 'DOMAIN\\user', and phone variants — resolve the same alias
    set here or those customers are told they have no account. Subscription
    and package rows stay optional: a customer missing either still needs the
    recharge page, not "no active subscription".

    A restricted session dies every RESTRICTED_SESSION_SECONDS and the CPE
    redials — during that gap no open radacct row exists yet, so recently
    stopped sessions on this framed IP are matched too."""
    mapped = routeros_api.portal_map_client(ip)
    if mapped:
        match, params = "r.nasipaddress = %s AND r.framedipaddress LIKE %s", (mapped[0], f"%.{mapped[1]}")
    else:
        match, params = "r.framedipaddress = %s", (ip,)
    cursor.execute(
        """
        SELECT r.username
        FROM radacct r
        WHERE {match}
          AND (r.acctstoptime IS NULL
               OR r.acctstoptime > DATE_SUB(NOW(), INTERVAL 15 MINUTE))
        ORDER BY (r.acctstoptime IS NULL) DESC,
                 COALESCE(r.acctstoptime, r.acctstarttime) DESC
        LIMIT 5
        """.format(match=match),
        params,
    )
    tried = set()
    for session in cursor.fetchall():
        for name in pppoe_service.username_aliases(session["username"] or ""):
            if name in tried:
                continue
            tried.add(name)
            cursor.execute(
                """
                SELECT s.id AS subscriber_id, s.client_id, s.first_name, s.last_name, s.phone,
                       s.pppoe_username, s.status, s.router_id, s.package_id,
                       COALESCE(p.link_kind, s.link_kind, 'retail') AS link_kind,
                       p.name AS package_name, p.download_mbps, p.upload_mbps,
                       p.simultaneous_devices AS package_devices,
                       sub.price, sub.billing_cycle, sub.cycle_days, sub.grace_days
                FROM pppoe_subscribers s
                LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
                LEFT JOIN isp_packages p ON p.id = s.package_id
                WHERE s.pppoe_username = %s AND s.deleted = 0 AND s.service = 'pppoe'
                LIMIT 1
                """,
                (name,),
            )
            row = cursor.fetchone()
            if row:
                return row
    return None


def normalize_phone(value):
    digits = re.sub(r"[\s\-+]", "", str(value or ""))
    if re.fullmatch(r"0[17]\d{8}", digits):
        return f"254{digits[1:]}"
    if re.fullmatch(r"254[17]\d{8}", digits):
        return digits
    return ""


def open_secret(value):
    """Secrets are sealed at rest — gcm1 envelope → legacy seal → raw.
    A gcm1 blob that fails integrity returns "" rather than the ciphertext."""
    import gateway_crypto

    if not value:
        return value
    if gateway_crypto.is_sealed(value):
        try:
            return gateway_crypto.open_secret(str(value))
        except gateway_crypto.GatewayCryptoError:
            return ""
    try:
        return routeros_api.open_password(str(value))
    except routeros_api.RouterError:
        return str(value)


def daraja_settings(cursor, client_id):
    cursor.execute(
        "SELECT gateway_mode FROM isp_payout_settings WHERE client_id = %s",
        (client_id,),
    )
    mode = ((cursor.fetchone() or {}).get("gateway_mode") or "").strip()
    if mode == "company_gateway":
        # Pooled collection: the company's own credentials, kept server-side —
        # never the ISP's company-scoped copy in isp_payment_settings.
        cursor.execute(
            "SELECT environment, account_type, short_code, consumer_key, consumer_secret, passkey FROM company_daraja_settings WHERE id = 1"
        )
        row = cursor.fetchone()
        if row and row["consumer_key"] and row["consumer_secret"]:
            row["consumer_secret"] = open_secret(row["consumer_secret"])
            row["passkey"] = open_secret(row["passkey"])
            row["scope"] = "company"
            row["gateway_pool"] = True
            row["callback_url"] = gateway_callback_url(cursor)
            return row
        return None
    if mode == "none":
        return None
    # own_daraja — and NULL before a row exists — keep the legacy selection so
    # saved credentials behave exactly as they did before the gateway switch.
    cursor.execute(
        "SELECT scope, environment, account_type, short_code, consumer_key, consumer_secret, passkey, callback_url FROM isp_payment_settings WHERE client_id = %s",
        (client_id,),
    )
    rows = {row["scope"]: row for row in cursor.fetchall()}
    for scope in ("own", "company"):
        row = rows.get(scope)
        if row and row["consumer_key"] and row["consumer_secret"]:
            row["consumer_secret"] = open_secret(row["consumer_secret"])
            row["passkey"] = open_secret(row["passkey"])
            return row
    return None


def gateway_callback_url(cursor):
    """Public STK callback for pooled pushes — the URL Safaricom must reach
    the API server on, with the company's callback secret in the path.
    Empty when the public base or the secret is not configured yet."""
    base = gateway_store.public_base(cursor)
    if not base:
        return ""
    secret = gateway_store.callback_secret(cursor)
    return f"{base}/api/daraja/{secret}/stk" if secret else ""


def daraja_host(row):
    return "https://api.safaricom.co.ke" if row["environment"] == "live" else "https://sandbox.safaricom.co.ke"


DARAJA_TOKENS = {}
DARAJA_TOKEN_LOCK = threading.Lock()


def daraja_token(row):
    """Cached OAuth token — Daraja tokens live ~1h, so reuse them instead of
    paying an extra auth round-trip on every STK push and status query."""
    cache_key = (row["environment"], row["consumer_key"])
    with DARAJA_TOKEN_LOCK:
        cached = DARAJA_TOKENS.get(cache_key)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    key = row["consumer_key"]
    secret = row["consumer_secret"]
    token_req = urllib.request.Request(
        f"{daraja_host(row)}/oauth/v1/generate?grant_type=client_credentials",
        headers={"Authorization": "Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode()},
    )
    with urllib.request.urlopen(token_req, timeout=DARAJA_TIMEOUT) as response:
        body = json.loads(response.read().decode() or "{}")
    token = body.get("access_token")
    if not token:
        raise RuntimeError("Daraja did not return an access token.")
    expires = int(body.get("expires_in") or 3600)
    with DARAJA_TOKEN_LOCK:
        DARAJA_TOKENS[cache_key] = (token, time.time() + expires)
    return token


def daraja_request(row, path, payload):
    token = daraja_token(row)
    request = urllib.request.Request(
        f"{daraja_host(row)}{path}",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=DARAJA_TIMEOUT) as response:
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            with DARAJA_TOKEN_LOCK:
                DARAJA_TOKENS.pop((row["environment"], row["consumer_key"]), None)
        try:
            body = json.loads(error.read().decode() or "{}")
        except ValueError:
            body = {}
        if body:
            return body
        raise RuntimeError(f"Daraja answered with an error ({error.code}).") from error


def whole_shillings(value):
    """M-Pesa only accepts whole-shilling amounts; never charge less than quoted."""
    return max(1, int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def stk_push(row, phone, amount, reference):
    stamp_now = datetime.now().strftime("%Y%m%d%H%M%S")
    shortcode = str(row["short_code"])
    payload = {
        "BusinessShortCode": shortcode,
        "Password": base64.b64encode(f"{shortcode}{row['passkey']}{stamp_now}".encode()).decode(),
        "Timestamp": stamp_now,
        "TransactionType": "CustomerPayBillOnline" if row["account_type"] == "paybill" else "CustomerBuyGoodsOnline",
        "Amount": whole_shillings(amount),
        "PartyA": phone,
        "PartyB": shortcode,
        "PhoneNumber": phone,
        "CallBackURL": str(row.get("callback_url") or "").strip()
        or os.environ.get("ISP_DARAJA_CALLBACK", "https://portal.ispcentric.local/callback"),
        "AccountReference": str(reference)[:12],
        "TransactionDesc": "Internet recharge",
    }
    return daraja_request(row, "/mpesa/stkpush/v1/processrequest", payload)


def stk_query(row, checkout_id):
    stamp_now = datetime.now().strftime("%Y%m%d%H%M%S")
    shortcode = str(row["short_code"])
    payload = {
        "BusinessShortCode": shortcode,
        "Password": base64.b64encode(f"{shortcode}{row['passkey']}{stamp_now}".encode()).decode(),
        "Timestamp": stamp_now,
        "CheckoutRequestID": checkout_id,
    }
    return daraja_request(row, "/mpesa/stkpushquery/v1/query", payload)


# stkpushquery is a blocking upstream call (up to ~16s with a token refresh).
# Phones poll every 2.5s, so without sharing, every poll stacked another
# blocking call on the limited worker pool and stalled the whole portal.
STK_TTL = 4.0
STK_BUSY_GRACE = 30.0
STK = {}
STK_LOCK = threading.Lock()


def stk_query_shared(row, checkout_id):
    """One live stkpushquery per checkout id at a time.

    Returns (result, queried): callers only apply their expiry logic when
    queried is True — an in-flight query owned by another poll just means
    "still waiting", and a result fetched moments ago is reused."""
    now = time.monotonic()
    with STK_LOCK:
        entry = STK.get(checkout_id)
        if entry is not None:
            busy, result, stamp = entry
            if busy:
                if now - stamp <= STK_BUSY_GRACE:
                    return None, False
            elif now - stamp <= STK_TTL:
                return result, True
        STK[checkout_id] = (True, None, now)
        if len(STK) > 8192:
            cutoff = now - 600
            for key, item in list(STK.items()):
                if not item[0] and item[2] <= cutoff:
                    STK.pop(key, None)
    try:
        result = stk_query(row, checkout_id)
    except Exception:
        result = None
    with STK_LOCK:
        STK[checkout_id] = (False, result, time.monotonic())
    return result, True


def stk_state(result):
    """Classify an stkpushquery reply as paid, still pending, or failed."""
    code = result.get("ResultCode")
    if code is not None:
        if str(code) == "0":
            return "paid", ""
        if str(code) in ("1032", "1037") and result.get("errorCode"):
            return "pending", ""
        return "failed", str(result.get("ResultDesc") or "Payment was declined.")
    error = str(result.get("errorCode") or "")
    if not error or error.startswith("500"):
        return "pending", ""
    return "failed", str(result.get("errorMessage") or "The payment could not be confirmed.")


def pppoe_packages(cursor, client_id, router_id):
    cursor.execute(
        f"""
        SELECT p.id, p.name, p.price, p.download_mbps, p.upload_mbps, p.availability_routers,
               p.simultaneous_devices, COALESCE(p.link_kind, 'retail') AS link_kind,
               COALESCE(p.service_type, c.service_type, 'pppoe') AS service_type,
               COALESCE(p.validity_amount, c.validity_amount, 1) AS validity_amount,
               COALESCE(p.validity_unit, c.validity_unit, 'months') AS validity_unit,
               {PACKAGE_IMAGE_META}
        FROM isp_packages p
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE p.client_id = %s AND p.status = 'active'
        ORDER BY p.price, p.name
        """,
        (client_id,),
    )
    offers = []
    for row in cursor.fetchall():
        if row["service_type"] != "pppoe":
            continue
        routers = json_list(row.get("availability_routers"))
        if routers and router_id not in routers:
            continue
        row["period"] = validity_label(row["validity_amount"], row["validity_unit"])
        offers.append(row)
    return offers


def pppoe_offers(cursor, row):
    """Active PPPoE packages for this router, with the subscriber's own
    package kept on the list even after it is suspended or archived.

    Prices always come from isp_packages so a package edit shows up here
    immediately; the subscription's frozen price is only used when the
    package itself is no longer on sale."""
    offers = pppoe_packages(cursor, row["client_id"], str(row.get("router_id") or ""))
    tier = str(row.get("link_kind") or "retail")
    same_tier = [offer for offer in offers if str(offer.get("link_kind") or "retail") == tier]
    if same_tier:
        offers = same_tier
    own = next((offer for offer in offers if str(offer["id"]) == str(row["package_id"])), None)
    if own is None and row.get("package_id"):
        cycle = max(1, int(row.get("cycle_days") or 30))
        offers.insert(
            0,
            {
                "id": row["package_id"],
                "name": row.get("package_name") or "Current package",
                "price": row["price"],
                "download_mbps": row["download_mbps"],
                "upload_mbps": row["upload_mbps"],
                "simultaneous_devices": row.get("package_devices"),
                "has_image": 0,
                "image_sig": None,
                "validity_amount": cycle,
                "validity_unit": "days",
                "period": f"{cycle} days",
            },
        )
    return offers


IMG_FALLBACK = (
    "this.replaceWith(Object.assign(document.createElement('span'),"
    "{className:'pi noimg',textContent:'Wi-Fi'}))"
)


def has_package_image(offer):
    if int(offer.get("has_image") or 0):
        return True
    return str(offer.get("image_data_url") or "").startswith("data:image/")


def package_img_src(offer):
    """Versioned /pkg-img URL so browsers can cache thumbs hard until the
    package image itself changes (image_sig is an MD5 of the stored blob)."""
    src = f'/pkg-img?id={esc(offer["id"])}'
    sig = str(offer.get("image_sig") or "").strip()
    if sig:
        src += f"&v={esc(sig[:16])}"
    return src


def package_preload(offers):
    """Hint the first package thumb early — captive HTML arrives first and
    thumbs used to wait until the parser reached each <img>."""
    for offer in offers:
        if has_package_image(offer):
            return f'<link rel=preload as=image href="{package_img_src(offer)}">'
    return ""


def package_thumb(offer, eager=False):
    """Package art is served by id from /pkg-img instead of being inlined —
    a few 60 KB+ data URLs made the captive page weigh hundreds of KB, which
    takes tens of seconds to pull over the throttled blocked-subscriber
    link and looked like the page never finished loading."""
    if not has_package_image(offer):
        return '<span class="pi noimg">Wi-Fi</span>'
    loading = "eager" if eager else "lazy"
    priority = ' fetchpriority="high"' if eager else ""
    return (
        f'<img class=pi src="{package_img_src(offer)}" alt="" width="58" height="44" '
        f'loading="{loading}" decoding="async"{priority} onerror="{IMG_FALLBACK}">'
    )


def pppoe_pick(offer, checked):
    price = Decimal(offer["price"] or 0)
    thumb = package_thumb(offer, eager=checked)
    devices = int(offer.get("simultaneous_devices") or 0)
    device_text = "Unlimited devices" if devices <= 0 else f"Up to {devices} device{'s' if devices != 1 else ''}"
    return f"""<label class="pick">
<input type="radio" name="pkg" value="{esc(offer['id'])}"{' checked' if checked else ''}>
<span class=tick></span>
{thumb}
<span class=pd><span class="nm">{esc(offer['name'])}</span>
<span class="sp">{int(offer['download_mbps'] or 0)} Mbps ↓ · {int(offer['upload_mbps'] or 0)} Mbps ↑ · {esc(offer['period'])}</span>
<span class="sp">{esc(device_text)}</span></span>
<span class="pr">KSh {esc(ksh(price))}</span></label>"""


def paused_page(row):
    name = esc(f"{row['first_name']} {row['last_name']}".strip()) or "Customer"
    return page(
        "Account paused",
        f"""<span class="ic amber">{ICON_PAUSE}</span>
<span class="badge warn">Paused</span>
<h1>Hi {name}, your internet is paused</h1>
<p class=sub>Your account was paused by the provider, so browsing is on hold for now.</p>
<div class=row><span>Package</span><span>{esc(row['package_name'])}</span></div>
<div class=row><span>Username</span><span>{esc(row['pppoe_username'])}</span></div>
<p class=note>If this looks wrong, contact support and quote your username above. Once the pause is lifted you will be back online automatically.</p>""",
    )


def offer_cycle_days(offer, fallback=30):
    """Days one full package payment covers — used by the live pay calculator."""
    unit = str(offer.get("validity_unit") or "").lower()
    if offer.get("validity_amount") is not None and unit:
        if unit in {"month", "months"}:
            # Billing runs on calendar months, so the quoted day count must too.
            today = date.today()
            months = max(1, int(offer["validity_amount"] or 1))
            return max(1, (pppoe_service.add_months(today, months) - today).days)
        return pppoe_service.validity_cycle_days(offer["validity_amount"], unit, fallback)
    period = str(offer.get("period") or "")
    match = re.match(r"^(\d+)\s*day", period, re.I)
    if match:
        return max(1, int(match.group(1)))
    return max(1, int(fallback or 30))


def pay_page(row, offers, payment, minimum=None):
    name = esc(f"{row['first_name']} {row['last_name']}".strip()) or "Customer"
    phone = esc(row["phone"])
    own = str(row["package_id"] or "")
    own_listed = any(str(offer["id"]) == own for offer in offers)
    picks = "".join(
        pppoe_pick(offer, str(offer["id"]) == own or (not own_listed and index == 0))
        for index, offer in enumerate(offers)
    )
    if not picks:
        picks = "<p class=note>No packages are on sale right now. Contact the provider to recharge your line.</p>"
    cycle = int(row["cycle_days"] or 30)
    pkg_js = {
        str(offer["id"]): {
            "cents": cents(offer["price"]),
            "days": offer_cycle_days(offer, cycle),
        }
        for offer in offers
    }
    chosen_offer = next(
        (offer for offer in offers if str(offer["id"]) == own or not own_listed), offers[0] if offers else None
    )
    default_price = ksh(chosen_offer["price"]) if chosen_offer else "0"
    minimum = Decimal(str(minimum or 0))
    min_hint = f"Smallest payment: KSh {esc(ksh(minimum))}. " if minimum > 0 else "Pay any amount — "
    stk = ""
    if payment:
        stk = f"""
<p class=sect>Pay with M-Pesa</p>
<label for=phone>M-Pesa phone number</label>
<input id=phone inputmode=tel autocomplete=tel placeholder="0712 345 678" value="{phone}">
<label for=amount>Amount (KSh)</label>
<input id=amount inputmode=decimal value="{esc(default_price)}">
<p class=hint id=days></p>
<button id=paybtn type=button onclick="pay()">Pay with M-Pesa</button>
<div id=msg aria-live=polite></div>
<p class=hint>{min_hint}Surfing days update as you type. You'll get a prompt on the phone to approve.</p>
<script>
const BRAND={json.dumps(BRAND)};
const PKG={json.dumps(pkg_js)};
const CYCLE={cycle};
const MIN={cents(minimum)};
const SIG={json.dumps(pay_signature(row, offers, payment))};
let cid=null;
let dirty=false;
let voucher='';
let tries=0;
let waits=0;
let paying=false;
function money(cents){{return 'KSh '+(cents%100?(cents/100).toFixed(2):String(cents/100));}}
function sel(){{const p=document.querySelector('input[name=pkg]:checked');return p?p.value:'';}}
function refresh(){{
 document.querySelectorAll('.pick').forEach(function(x){{const r=x.querySelector('input[name=pkg]');x.classList.toggle('on',!!(r&&r.checked));}});
 const pkg=PKG[sel()];
 const p=pkg?pkg.cents:0;
 const cycle=pkg&&pkg.days?pkg.days:CYCLE;
 const amt=document.getElementById('amount');
 const c=Math.round(parseFloat(String(amt.value||'0').replace(/,/g,''))*100)||0;
 const d=p&&c>0?Math.max(1,Math.ceil(c*cycle/p)):0;
 const dd=document.getElementById('days');
 if(dd)dd.textContent=p?(d>0?'Buys '+d+' day'+(d===1?'':'s')+' of internet.':''):'';
 const b=document.getElementById('paybtn');
 if(b&&!b.disabled)b.textContent=c>0?'Pay '+money(c)+' with M-Pesa':'Pay with M-Pesa';
}}
function pickpkg(){{
 const pkg=PKG[sel()];const amt=document.getElementById('amount');
 if(pkg&&amt)amt.value=String(pkg.cents/100);
 dirty=false;
 refresh();
}}
function stage(html){{document.querySelector('.card').innerHTML=BRAND+html;}}
function waitPin(){{
 stage('<div class=okpage><p style="margin:8px 0 14px"><span class="spin big"></span></p><span class="badge blue">M-Pesa</span><h1>Approve on your phone</h1><p class=sub>Enter your M-Pesa PIN on the prompt sent to your phone. This page updates itself — no need to refresh.</p><p class=hint id=later></p></div>');
}}
function connecting(){{
 stage('<div class=okpage><p style="margin:8px 0 14px"><span class="spin big g"></span></p><span class="badge ok">Paid</span><h1>Payment received</h1><p class=sub>Reconnecting you to the internet — hold on…</p><p class=hint id=later></p></div>');
}}
function fail(reason){{
 cid=null;
 stage('<div class=okpage><span class="badge bad">Not completed</span><h1>Payment not completed</h1><p class=sub>'+reason+'</p><button type=button onclick="retry()">Try again</button></div>');
}}
function retry(){{saveState();location.reload();}}
function thanks(){{
 const code=voucher;cid=null;
 location.href=code?'/thank-you?code='+encodeURIComponent(code):'/thank-you';
}}
async function poll(){{
 if(!cid)return;
 try{{
  const r=await fetch('/pay/status?id='+encodeURIComponent(cid));
  const b=await r.json();
  if(b.state==='paid'){{voucher=b.voucher||'';connecting();setTimeout(online,1500);return;}}
  if(b.state==='failed'){{fail(b.reason||'Payment was not completed.');return;}}
 }}catch(e){{}}
 waits+=1;
 if(waits===24){{const l=document.getElementById('later');if(l)l.textContent='Still waiting for M-Pesa — approval can take a couple of minutes. The page keeps checking on its own.';}}
 if(waits>120){{cid=null;saveState();location.reload();return;}}
 setTimeout(poll,2500);
}}
async function online(){{
 if(!cid)return;
 try{{
  const r=await fetch('/pay/online?id='+encodeURIComponent(cid));
  const b=await r.json();
  if(b.state==='online'){{thanks();return;}}
 }}catch(e){{}}
 tries+=1;
 if(tries>30){{cid=null;location.href='/help';return;}}
 if(tries===10){{const l=document.getElementById('later');if(l)l.textContent='Still working on it — reconnects can take a minute or two after payment.';}}
 setTimeout(online,3000);
}}
async function pay(){{
 const pkg=sel();
 if(!pkg){{document.getElementById('msg').innerHTML='<div class=err>Pick a package first.</div>';return;}}
 const paid=Math.round(parseFloat(String(document.getElementById('amount').value||'0').replace(/,/g,''))*100)||0;
 if(MIN&&paid<MIN){{document.getElementById('msg').innerHTML='<div class=err>The smallest payment is '+money(MIN)+'.</div>';return;}}
 if(paying)return;
 paying=true;
 const btn=document.getElementById('paybtn');
 if(btn){{btn.disabled=true;btn.textContent='Sending the M-Pesa prompt…';}}
 try{{
  const r=await fetch('/pay',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{phone:document.getElementById('phone').value,packageId:pkg,amount:document.getElementById('amount').value}})}});
  const b=await r.json();
  if(b.checkoutId){{cid=b.checkoutId;waitPin();poll();return;}}
  document.getElementById('msg').innerHTML='<div class=err>'+(b.error||'Could not start the payment.')+'</div>';
 }}catch(e){{
  document.getElementById('msg').innerHTML='<div class=err>Could not reach the payment service — check your connection and try again.</div>';
 }}
 paying=false;
 if(btn){{btn.disabled=false;}}
 refresh();
}}
document.querySelectorAll('input[name=pkg]').forEach(function(r){{r.addEventListener('change',pickpkg);}});
const amtbox=document.getElementById('amount');if(amtbox)amtbox.addEventListener('input',function(){{dirty=true;refresh();}});
function saveState(){{
 try{{
  sessionStorage.setItem('recharge',JSON.stringify({{p:sel(),ph:(document.getElementById('phone')||{{}}).value||'',am:dirty?amtbox.value:''}}));
 }}catch(e){{}}
}}
async function fresh(){{
 if(cid)return;
 try{{
  const r=await fetch('/pay/offers');const b=await r.json();
  if(!b.sig||b.state!=='sale'||b.sig!==SIG){{saveState();location.reload();}}
 }}catch(e){{}}
}}
try{{
 const s=JSON.parse(sessionStorage.getItem('recharge')||'null');
 if(s){{sessionStorage.removeItem('recharge');
  const inp=document.querySelector('input[name=pkg][value="'+s.p+'"]');if(inp)inp.checked=true;
  const ph=document.getElementById('phone');if(ph&&s.ph)ph.value=s.ph;
  if(amtbox&&s.am){{amtbox.value=s.am;dirty=true;}}
 }}
}}catch(e){{}}
setInterval(fresh,15000);
document.addEventListener('visibilitychange',function(){{if(!document.hidden)fresh();}});
refresh();
</script>"""
    manual = ""
    if payment:
        kind = "Paybill" if payment["account_type"] == "paybill" else "Till"
        manual = f"""<p class=note><b>Or pay manually:</b> Lipa na M-Pesa → {kind} <b>{esc(payment['short_code'])}</b> → Account <b>{esc(row['pppoe_username'])}</b>. Your line reconnects as soon as the payment is confirmed.</p>"""
    else:
        manual = "<p class=note>Online payment is not configured yet. Contact support to recharge your line.</p>"
    return page(
        "Recharge internet",
        f"""<span class="ic red">{ICON_WIFIOFF}</span>
<span class="badge bad">Offline</span>
<h1>Hi {name}, let's get you back online</h1>
<p class=sub>Pick a package and pay — your internet comes back on its own, no call needed.</p>
<p class=sect>Choose a package</p>
{picks}
{stk}{manual}""",
        head=package_preload(offers),
    ).replace(b"</style>", HOTSPOT_CSS.encode() + b"</style>")


def help_page(support_phone=""):
    phone = str(support_phone or "").strip()
    if phone:
        contact = (
            f'<div class=row><span>Customer care</span><span><a href="tel:{esc(phone)}" '
            f'style="color:#1d4ed8;font-weight:700">{esc(phone)}</a></span></div>'
            f"<p class=note>Still offline after a restart? Call customer care on {esc(phone)} and quote your M-Pesa receipt code — the payment is already on your account.</p>"
        )
    else:
        contact = "<p class=note>Still offline after a restart? Contact the provider and quote your M-Pesa receipt code — the payment is already on your account.</p>"
    return page(
        "Still offline",
        f"""{WARN_ICON}
<span class="badge warn">Paid · not connected</span>
<h1>Your payment went through, but the link has not come back yet</h1>
<p class=sub>Your payment is recorded already — this is only the reconnect taking too long. Try these in order:</p>
<p class=sect>Get back online</p>
<div class=row><span>Step 1</span><span>Turn Wi-Fi off and back on, on this device.</span></div>
<div class=row><span>Step 2</span><span>Restart the router — off for 30 seconds, then on. It re-dials by itself.</span></div>
<div class=row><span>Step 3</span><span>Give it five more minutes — reconnects can lag behind the payment.</span></div>
{contact}""",
    )


def unknown_page():
    return page(
        "Internet blocked",
        f"""<span class="ic amber">{ICON_ALERT}</span>
<span class="badge warn">Blocked</span>
<h1>This connection has no active subscription</h1>
<p class=sub>We could not match this session to an account.</p>
<p class=note>Reconnect your PPPoE link, then open this page again. If it keeps showing, contact support.</p>""",
    )


def advert_rows(cursor, client_id):
    """Enabled partner adverts for a client's pages — the client's own
    partners first, then the company partners. Empty unless advertising
    was enabled for the account."""
    cursor.execute("SELECT adverts_enabled FROM isp_clients WHERE id = %s", (client_id,))
    row = cursor.fetchone()
    if not row or not int(row["adverts_enabled"]):
        return []
    cursor.execute(
        """
        SELECT partner_name, category, website, image_data_url FROM isp_client_adverts
        WHERE client_id = %s AND enabled = 1
        ORDER BY category, partner_name
        """,
        (client_id,),
    )
    adverts = list(cursor.fetchall())
    cursor.execute(
        """
        SELECT c.partner_name, c.category, c.website, c.image_data_url FROM company_adverts c
        LEFT JOIN isp_client_advert_overrides o
          ON o.advert_id = c.id AND o.client_id = %s
        WHERE c.enabled = 1 AND (o.enabled IS NULL OR o.enabled = 1)
        ORDER BY c.category, c.partner_name
        """,
        (client_id,),
    )
    return adverts + cursor.fetchall()


def adverts_html(adverts):
    """Clickable partner icons grouped under their category — each row is a
    horizontal strip of adverts, each icon opens the partner's website. While
    a router grant is still pending the click finishes the connect first so
    the link actually resolves."""
    if not adverts:
        return ""
    groups = {}
    for advert in adverts:
        groups.setdefault(str(advert.get("category") or "").strip(), []).append(advert)

    def card(advert):
        return (
            f'<a class=adv href="{esc(advert["website"])}" target="_blank" rel="noopener" title="{esc(advert["partner_name"])}"'
            ' onclick="return advgo(event,this.href)">'
            + (
                f'<img src="{esc(advert["image_data_url"])}" alt="{esc(advert["partner_name"])}"><i>{esc(advert["partner_name"])}</i>'
                if advert.get("image_data_url")
                else f'<span>{esc(advert["partner_name"])}</span>'
            )
            + "</a>"
        )

    sections = "".join(
        f'<div class=advgroup>{f"<p class=advcat>{esc(category)}</p>" if category else ""}'
        f'<div class=advs>{"".join(card(advert) for advert in items)}</div></div>'
        for category, items in groups.items()
    )
    return (
        '<div id=partners>'
        '<p class=sect style="text-align:center;margin-top:22px">Our partners</p>'
        f'{sections}'
        '</div>'
        '<script>'
        'function advnudge(){var p=document.getElementById("partners");if(!p)return;'
        'try{p.scrollIntoView({behavior:"smooth",block:"center"});}catch(e){p.scrollIntoView();}'
        'setTimeout(function(){p.classList.add("call");},700);}'
        'function advgo(e,u){'
        'if(window.ispOnline||!window.link){return true;}'
        'e.preventDefault();'
        'link(function(){window.open(u,"_blank","noopener");});'
        'return false;}'
        '</script>'
    )


def thanks_html(company):
    """Closing appreciation block on the thank-you pages — sits under the
    partner links so the page ends on the ISP's brand."""
    name = str(company or "").strip()
    return (
        '<div class=thanks>'
        f'<b>Thank you for choosing {esc(name) if name else "us"}.</b>'
        '</div>'
    )


def client_company(cursor, client_id):
    """Trading name for the appreciation lines — the saved company name,
    else the account owner's name."""
    cursor.execute(
        "SELECT company_name FROM isp_company_settings WHERE client_id = %s",
        (client_id,),
    )
    name = str((cursor.fetchone() or {}).get("company_name") or "").strip()
    if not name:
        cursor.execute(
            "SELECT first_name, last_name FROM isp_clients WHERE id = %s",
            (client_id,),
        )
        owner = cursor.fetchone() or {}
        name = f"{owner.get('first_name') or ''} {owner.get('last_name') or ''}".strip()
    return name


def partners_nudge():
    """Scroll the partner strip into view and pulse it — for thank-you pages
    where the guest is already online when the page renders. Pages still
    waiting on the router grant fire advnudge() from the connect callback
    instead."""
    return '<script>setTimeout(function(){if(window.advnudge)advnudge();},1500);</script>'


def thankyou_page(voucher, adverts=None, company=""):
    if not voucher:
        return page(
            "Thank you",
            f"""<div class=okpage>{DONE_ICON}
<span class="badge ok">Paid</span>
<h1>Thank you for your payment</h1>
<p class=sub>Your payment was received and your internet is reconnecting now.</p></div>
{adverts_html(adverts)}{thanks_html(company)}{partners_nudge()}""",
        )
    name = esc(f"{voucher['first_name']} {voucher['last_name']}".strip()) or "Customer"
    used = voucher["status"] == "used"
    state = (
        "Already used — this voucher was spent once you started surfing and cannot be used again."
        if used
        else "Single use — the voucher is spent as soon as you start surfing and cannot be used again."
    )
    badge = '<span class="badge warn">Voucher used</span>' if used else '<span class="badge ok">Payment successful</span>'
    days = int(voucher.get("days_purchased") or 0)
    due = voucher.get("next_due_date")
    due_text = ""
    if hasattr(due, "isoformat"):
        due_text = due.isoformat()[:10]
    elif due:
        due_text = str(due)[:10]
    days_row = (
        f'<div class=row><span>Surfing days</span><span>{days} day{"s" if days != 1 else ""}</span></div>'
        if days > 0
        else ""
    )
    until_row = (
        f'<div class=row><span>Paid through</span><span>{esc(due_text)}</span></div>'
        if due_text
        else ""
    )
    return page(
        "Thank you",
        f"""<div class=okpage>{DONE_ICON}
{badge}
<h1>Thank you, {name}!</h1>
<p class=sub>Your subscription is active and your internet is reconnecting now.</p></div>
<div class=voucher><small>Voucher code</small><code>{esc(voucher['code'])}</code></div>
<p class=sect>Receipt</p>
<div class=row><span>Package</span><span>{esc(voucher['package_name'])}</span></div>
<div class=row><span>Amount paid</span><span>KSh {esc(ksh(voucher['amount']))}</span></div>
{days_row}{until_row}<div class=row><span>Account</span><span>{esc(voucher['pppoe_username'])}</span></div>
<p class=note>{state} Keep it as your receipt.</p>
{adverts_html(adverts)}
{thanks_html(company)}
{partners_nudge()}""",
    )


def connect_script(connect):
    """Delayed router grant fired from the thank-you page itself.

    The receipt page renders while the device is still captive, so the voucher
    codes are on screen before the grant flips the phone to 'connected' — the
    moment the OS may close the captive window on its own.
    """
    if not connect:
        return ""
    body = json.dumps(connect).replace("</", "<\\/")
    endpoint = "/hotspot/redeem" if connect.get("code") else "/hotspot/connect"
    delay = max(1, HOTSPOT_CONNECT_DELAY) * 1000
    return f"""<p class="hint" id="cstate" style="text-align:center"><span class=spin></span> Switching your internet on — keep this page open.</p>
<script>
const LINK={body};
const cs=document.getElementById('cstate');
function online(){{
 window.ispOnline=true;
 cs.textContent='You are online.';
 if(window.advnudge)advnudge();
}}
async function link(cb){{
 try{{
  const r=await fetch('{endpoint}',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(LINK)}});
  const b=await r.json();
  if(b.state==='connected'){{online();if(cb)cb();return;}}
  cs.innerHTML=(b.error||'Could not connect yet.')+' <a href="#" onclick="link();return false">Try again</a>';
 }}catch(e){{cs.innerHTML='Could not reach the router — <a href="#" onclick="link();return false">Try again</a>';}}
}}
setTimeout(link,{delay});
</script>"""


def thankyou_hotspot_page(receipt, adverts=None, connect=None, company=""):
    # A pending grant fires the partner nudge from its connect callback; an
    # already-online receipt view pulses the partners a beat after load.
    link = connect_script(connect) if connect else partners_nudge()
    if not receipt:
        return page(
            "Thank you",
            f"""<div class=okpage>
<span class="badge ok">Payment successful</span>
<h1>You're online</h1></div>
{adverts_html(adverts)}{thanks_html(company)}{link}""",
        )
    vouchers = receipt["vouchers"]
    listing = "".join(
        f'<div class=row><span><b class=vcode>{esc(voucher["code"])}</b></span>'
        f'<span>{"Used" if voucher["status"] == "used" else "Ready"}</span></div>'
        for voucher in vouchers
    ) or "<p class=note>No vouchers were issued for this purchase.</p>"
    note = (
        '<p class=hint style=text-align:center>Each code connects one more device — spent once it starts surfing.</p>'
        if len(vouchers) > 1
        else ""
    )
    return page(
        "Thank you",
        f"""<div class=okpage>
<span class="badge ok">Payment successful</span>
<h1>You're online</h1></div>
<p class=sect>Voucher{'' if len(vouchers) == 1 else 's'} for this purchase</p>
{listing}
{note}
{adverts_html(adverts)}
{thanks_html(company)}
{link}""",
    )


HOTSPOT_CSS = """
.tabs{display:flex;gap:4px;padding:4px;background:#eef2f7;border-radius:14px;margin-bottom:14px}
.tab{flex:1;margin-top:0;padding:9px 10px;border:0;border-radius:10px;background:transparent;color:#64748b;font-size:13.5px;font-weight:600;box-shadow:none;cursor:pointer}
.tab:hover{filter:none;color:#0f172a}
.tab:active{transform:none}
.tab.on{background:#fff;color:#1d4ed8;box-shadow:0 1px 4px rgba(15,23,42,.14)}
.tab.on:hover{color:#1d4ed8}
.pick{position:relative;display:flex;gap:12px;align-items:center;padding:12px 13px;margin:0 0 10px;border:1.5px solid #e2e8f0;border-radius:14px;background:#fff;font-weight:400;cursor:pointer;transition:border-color .15s ease,background .15s ease,box-shadow .15s ease}
.pick:hover{border-color:#bfdbfe}
.pick input{position:absolute;width:1px;height:1px;opacity:0;margin:0;padding:0;border:0}
.tick{width:20px;height:20px;flex-shrink:0;border-radius:50%;border:2px solid #cbd5e1;background:#fff;display:flex;align-items:center;justify-content:center;transition:border-color .15s}
.pick.on{border-color:#1d4ed8;background:#f5f9ff;box-shadow:0 0 0 3px rgba(37,99,235,.12)}
.pick.on .tick{border-color:#1d4ed8}
.pick.on .tick:after{content:"";width:8px;height:8px;border-radius:50%;background:#1d4ed8}
.pick .pi{width:58px;height:44px;border-radius:10px;object-fit:cover;flex-shrink:0}
.pick .noimg{display:flex;align-items:center;justify-content:center;background:linear-gradient(135deg,#eff6ff,#e0f2fe);color:#1d4ed8;font-size:10px;font-weight:800;letter-spacing:.05em;text-transform:uppercase}
.pick .pd{flex:1;min-width:0}
.pick .nm{display:block;font-size:14px;font-weight:700;color:#0b1220}
.pick .sp{display:block;font-size:12px;color:#64748b;line-height:1.55;margin-top:1px}
.pick .pr{margin-left:auto;font-size:15px;font-weight:800;color:#0b1220;white-space:nowrap}
.cust{display:none;margin:-4px 0 10px;padding:12px 14px 8px;border:1.5px solid #bfdbfe;border-top:0;border-radius:0 0 14px 14px;background:#f8fbff}
.crow{display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:13px;font-weight:500;color:#334155;padding:5px 0}
.crow input{width:84px;padding:8px 10px;font-size:15px;text-align:center}
.crow i{color:#94a3b8;font-style:normal;font-size:11px;font-weight:400}
.crow.total{border-top:1px dashed #cbd5e1;margin-top:6px;padding-top:10px;font-weight:700;color:#0b1220}
.crow.total b{font-size:15px;color:#1d4ed8}
.creds{margin-top:16px;padding:13px 15px;background:#f8fafc;border:1.5px dashed #cbd5e1;border-radius:12px;font-size:13px;line-height:1.7;text-align:left;color:#334155}
.creds b{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;background:#eef2f7;padding:1px 6px;border-radius:6px;user-select:all;-webkit-user-select:all;cursor:pointer}
.creds i{color:#94a3b8;font-style:normal;font-size:11px}
.redeem{display:flex;gap:8px}
.redeem input{flex:1;min-width:0;text-transform:uppercase;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:15px;letter-spacing:.08em}
.redeem button{width:auto;margin-top:0;padding:12px 18px;white-space:nowrap}
"""


def portal_base():
    host = os.environ.get("ISP_PORTAL_IP") or wg_host.HOST_IP
    return f"http://{host}:{PORTAL_PORT}"


def hotspot_resume_page(login_url):
    """A device that still has paid time skips the shop and logs back in."""
    url = esc(login_url)
    return page(
        "Reconnecting",
        f"""<span class="ic blue">{ICON_WIFI}</span>
<h1>Your package is still active</h1>
<p class=sub>Reconnecting you now…</p>
<p style="text-align:center;margin-top:8px"><span class=spin></span></p>
<p class=note><a href="{url}">Tap here if nothing happens.</a></p>""",
        f'<meta http-equiv="refresh" content="0; url={url}">',
    )


def router_page(name):
    """Pages fetched onto the router; $(...) tokens are filled by RouterOS."""
    if name == "login.html":
        return page(
            "Opening portal",
            f"""<span class="ic blue">{ICON_WIFI}</span>
<h1>Opening the payment page…</h1>
<p class=sub>Connecting you to the secure payment page.</p>
<p style="text-align:center;margin-top:8px"><span class=spin></span></p>""",
            f'<meta http-equiv="refresh" content="0; url={portal_base()}/hotspot?login=$(link-login-only)&orig=$(link-orig-esc)&ip=$(ip)&mac=$(mac-esc)">',
        )
    if name == "status.html":
        return page(
            "Connected",
            f"""<div class=okpage>{DONE_ICON}
<span class="badge ok">Online</span>
<h1>You are connected</h1>
<p class=sub>Your internet is on. Taking you back to where you were going…</p></div>""",
            '<meta http-equiv="refresh" content="3; url=$(link-orig)">',
        )
    if name == "error.html":
        return page(
            "Could not connect",
            f"""<span class="ic red">{ICON_ALERT}</span>
<span class="badge bad">Error</span>
<h1>Could not connect</h1>
<p class=err style="margin-top:0">$(error)</p>
<p class=note>Try again, or pay again if your session ran out.</p>""",
        )
    return None


def json_list(value):
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return [part.strip() for part in str(value).split(",") if part.strip()]
    return [str(item) for item in parsed] if isinstance(parsed, list) else []


def hotspot_device(cursor, source_ip, requested):
    columns = "id, client_id, name, site, tunnel_ip, api_secret, status"
    cursor.execute(f"SELECT {columns} FROM isp_mikrotik_devices WHERE tunnel_ip = %s", (source_ip,))
    row = cursor.fetchone()
    if row or not requested:
        return row
    cursor.execute(f"SELECT {columns} FROM isp_mikrotik_devices WHERE id = %s", (requested,))
    return cursor.fetchone()


def hotspot_packages(cursor, client_id, device_id):
    cursor.execute(
        f"""
        SELECT p.id, p.name, p.price, p.download_mbps, p.upload_mbps, p.availability_routers,
               COALESCE(p.service_type, c.service_type, 'pppoe') AS service_type,
               COALESCE(p.validity_amount, c.validity_amount, 1) AS validity_amount,
               COALESCE(p.validity_unit, c.validity_unit, 'days') AS validity_unit,
               COALESCE(p.simultaneous_devices, c.simultaneous_devices, 1) AS devices,
               COALESCE(p.extra_device_price, c.extra_device_price) AS extra_device_price,
               COALESCE(p.extra_period_price, c.extra_period_price) AS extra_period_price,
               {PACKAGE_IMAGE_META},
               {pppoe_store.HOTSPOT_LIMIT_COLUMNS}
        FROM isp_packages p
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE p.client_id = %s AND p.status = 'active'
        ORDER BY p.name
        """,
        (client_id,),
    )
    offers = []
    for row in cursor.fetchall():
        if row["service_type"] != "hotspot":
            continue
        routers = json_list(row.get("availability_routers"))
        if routers and device_id not in routers:
            continue
        offers.append(row)
    return offers


def _company_offer_for(row, client_id, router_id):
    """A company package reaches a client when it applies to all clients or
    lists theirs, and lists the router when routers are restricted."""
    clients = json_list(row.get("availability_clients"))
    if not int(row.get("applies_to_all") or 0) and client_id not in clients:
        return False
    routers = json_list(row.get("availability_routers"))
    if routers and router_id not in routers:
        return False
    return True


def company_hotspot_packages(cursor, client_id, device_id):
    """Active hotspot packages from the system catalog (employee side)."""
    cursor.execute(
        f"""
        SELECT id, name, price, download_mbps, upload_mbps, availability_routers,
               validity_amount, validity_unit,
               simultaneous_devices AS devices,
               extra_device_price, extra_period_price,
               {COMPANY_IMAGE_META},
               availability_clients, applies_to_all
        FROM company_packages
        WHERE status = 'active' AND service_type = 'hotspot'
        ORDER BY name
        """
    )
    return [row for row in cursor.fetchall() if _company_offer_for(row, client_id, device_id)]


def company_pppoe_packages(cursor, client_id, router_id):
    """Active PPPoE packages from the system catalog (employee side)."""
    cursor.execute(
        f"""
        SELECT id, name, price, download_mbps, upload_mbps, availability_routers,
               validity_amount, validity_unit, simultaneous_devices,
               extra_device_price, extra_period_price,
               {COMPANY_IMAGE_META},
               availability_clients, applies_to_all
        FROM company_packages
        WHERE status = 'active' AND service_type = 'pppoe'
        ORDER BY price, name
        """
    )
    offers = []
    for row in cursor.fetchall():
        if not _company_offer_for(row, client_id, router_id):
            continue
        row["period"] = validity_label(row["validity_amount"], row["validity_unit"])
        offers.append(row)
    return offers


def offers_signature(offers, extra=""):
    """Fingerprint of everything the pay pages render — when it changes an
    open page reloads once instead of showing a stale price or package."""
    parts = [str(extra)]
    for offer in offers:
        parts.append(
            "|".join(
                str(offer.get(key) or "")
                for key in (
                    "id", "name", "price", "download_mbps", "upload_mbps", "period",
                    "simultaneous_devices", "devices", "validity_amount", "validity_unit",
                    "extra_device_price", "extra_period_price", "has_image", "image_sig",
                )
            )
        )
    return hashlib.sha1("\x00".join(parts).encode()).hexdigest()


def package_image_map(cursor, package_ids):
    """Stored data-URLs keyed by package id — used by admin portal previews
    that cannot fetch /pkg-img from the captive origin."""
    ids = []
    seen = set()
    for package_id in package_ids:
        key = str(package_id or "")
        if not key or key in seen:
            continue
        seen.add(key)
        ids.append(key)
    if not ids:
        return {}
    out = {}
    placeholders = ",".join(["%s"] * len(ids))
    cursor.execute(
        f"SELECT id, image_data_url FROM isp_packages WHERE id IN ({placeholders})",
        ids,
    )
    for row in cursor.fetchall():
        if row.get("image_data_url"):
            out[str(row["id"])] = str(row["image_data_url"])
    missing = [package_id for package_id in ids if package_id not in out]
    if missing:
        placeholders = ",".join(["%s"] * len(missing))
        cursor.execute(
            f"SELECT id, image_data_url FROM company_packages WHERE id IN ({placeholders})",
            missing,
        )
        for row in cursor.fetchall():
            if row.get("image_data_url"):
                out[str(row["id"])] = str(row["image_data_url"])
    return out


def pay_signature(row, offers, payment):
    return offers_signature(
        offers,
        f"{int(bool(payment))}|{row['package_id']}|{row['price']}|{row['cycle_days']}",
    )


def hotspot_signature(offers, payment):
    return offers_signature(offers, str(int(bool(payment))))


def validity_label(amount, unit):
    amount = int(amount or 0)
    unit = str(unit or "days")
    if amount == 1 and unit.endswith("s"):
        unit = unit[:-1]
    return f"{amount} {unit}"


def validity_seconds(amount, unit):
    return int(amount or 1) * VALIDITY_SECONDS.get(str(unit or "days"), 86400)


def ksh(value):
    return format(Decimal(str(value or "0")).quantize(Decimal("0.01")).normalize(), "f")


def cents(value):
    return int((Decimal(str(value or "0")) * 100).quantize(Decimal("1")))


def unit_label(amount, unit):
    unit = str(unit or "days")
    if int(amount or 1) == 1 and unit.endswith("s"):
        return unit[:-1]
    return f"{int(amount or 1)} {unit}"


def support_phone(cursor, client_id):
    """Customer care line shown on the pay page — the company phone when one
    is saved, otherwise the account phone."""
    cursor.execute(
        "SELECT phone FROM isp_company_settings WHERE client_id = %s",
        (client_id,),
    )
    phone = str((cursor.fetchone() or {}).get("phone") or "").strip()
    if not phone:
        cursor.execute("SELECT phone FROM isp_clients WHERE id = %s", (client_id,))
        phone = str((cursor.fetchone() or {}).get("phone") or "").strip()
    return phone


def min_stk_amount(cursor, client_id):
    """Lowest payment the client's self-service pages accept per M-Pesa
    prompt — set on Billings → Client settings; zero means no floor."""
    try:
        cursor.execute(
            "SELECT min_stk_amount FROM isp_company_settings WHERE client_id = %s",
            (client_id,),
        )
        return Decimal(str((cursor.fetchone() or {}).get("min_stk_amount") or 0))
    except Exception:
        return Decimal("0")


def hotspot_pick(offer, checked, customize):
    price = Decimal(offer["price"] or 0)
    thumb = package_thumb(offer, eager=checked)
    row = f"""<label class="pick">
<input type="radio" name="pkg" value="{esc(offer['id'])}"{' checked' if checked else ''}>
<span class=tick></span>
{thumb}
<span class=pd><span class="nm">{esc(offer['name'])}</span></span>
<span class="pr">KSh {esc(ksh(price))}</span></label>"""
    if customize:
        each = unit_label(offer["validity_amount"], offer["validity_unit"])
        row += f"""<div class="cust" id="cust-{esc(offer['id'])}">
<div class=crow><span>Devices</span><input id="dev-{esc(offer['id'])}" type=number min=1 max=50 value=2 inputmode=numeric></div>
<div class=crow><span>Periods <i>(1 = {esc(each)})</i></span><input id="per-{esc(offer['id'])}" type=number min=1 max=60 value=1 inputmode=numeric></div>
<div class="crow total"><span>Total</span><b id="tot-{esc(offer['id'])}"></b></div>
</div>"""
    return row


def bounded_int(value, minimum, maximum):
    try:
        number = int(str(value or "").strip())
    except (TypeError, ValueError):
        return None
    if number < minimum or number > maximum:
        return None
    return number


def hotspot_quote(package, payload):
    """Resolve the devices, periods, and amount a purchase covers."""
    base = Decimal(package["price"] or 0)
    seconds = validity_seconds(package["validity_amount"], package["validity_unit"])
    fixed = int(package["devices"] or 0)
    if fixed:
        return {"devices": fixed, "periods": 1, "amount": base, "seconds": seconds}
    devices = bounded_int(payload.get("devices"), 1, 50)
    periods = bounded_int(payload.get("periods"), 1, 60)
    if not devices or not periods:
        return None
    amount = base + (devices - 1) * Decimal(package["extra_device_price"] or 0) + (periods - 1) * Decimal(
        package["extra_period_price"] or 0
    )
    return {"devices": devices, "periods": periods, "amount": amount, "seconds": periods * seconds}


def hotspot_page(device, offers, ctx, payment, support=""):
    single = [offer for offer in offers if int(offer["devices"] or 0) == 1]
    multi = [offer for offer in offers if int(offer["devices"] or 0) != 1]
    mode = "one" if single else "multi"
    pkg_js = {}
    for offer in offers:
        custom = not int(offer["devices"] or 0)
        pkg_js[str(offer["id"])] = {
            "b": cents(offer["price"]),
            "d": cents(offer["extra_device_price"]),
            "p": cents(offer["extra_period_price"]),
            "c": 1 if custom else 0,
            "def": int(offer["devices"] or 0) or 1,
        }
    single_rows = "".join(
        hotspot_pick(offer, mode == "one" and index == 0, False) for index, offer in enumerate(single)
    )
    multi_rows = "".join(
        hotspot_pick(offer, mode == "multi" and index == 0, not int(offer["devices"] or 0))
        for index, offer in enumerate(multi)
    )
    if not offers:
        picker = """<p class=note>No hotspot packages are on sale for this router yet. The provider adds them under Packages → Hotspot.</p>"""
    else:
        tabs = f"""<div class=tabs>
<button type=button id=tabone class="tab{' on' if mode == 'one' else ''}" onclick="pick_mode('one')">One device</button>
<button type=button id=tabmulti class="tab{' on' if mode == 'multi' else ''}" onclick="pick_mode('multi')">Multiple devices</button>
</div>"""
        picker = f"""{tabs}
<div id="list-one"{'' if mode == 'one' else ' style="display:none"'}>{single_rows or '<p class=note>No single-device packages are on sale — try a multiple-device option.</p>'}</div>
<div id="list-multi"{'' if mode == 'multi' else ' style="display:none"'}>{multi_rows or '<p class=note>No multiple-device packages are on sale — pick a single-device bundle.</p>'}</div>"""
    stk = ""
    if payment:
        stk = """
<label for=phone>M-Pesa phone number</label>
<input id=phone inputmode=tel autocomplete=tel placeholder="0712 345 678">
<button id=paybtn type=button onclick="pay()">Pay with M-Pesa</button>
<div id=msg aria-live=polite></div>"""
    else:
        stk = """<p class=note>Online payment is not configured on this network yet. Ask the provider to save M-Pesa details under payment settings.</p>"""
    ctx_json = json.dumps(
        {
            "device": device["id"],
            "ip": ctx.get("ip") or "",
            "mac": ctx.get("mac") or "",
            "login": ctx.get("login") or "",
            "orig": ctx.get("orig") or "",
        }
    )
    script = f"""<script>
const CTX={ctx_json};
const BRAND={json.dumps(BRAND)};
const DONE={json.dumps(DONE_ICON)};
const WARNI={json.dumps(WARN_ICON)};
const PKG={json.dumps(pkg_js)};
const SIG={json.dumps(hotspot_signature(offers, payment))};
let MODE='{mode}';
let cid=null;
function money(cents){{return 'KSh '+(cents%100?(cents/100).toFixed(2):String(cents/100));}}
function msg(html,ok){{document.getElementById('msg').innerHTML='<div class='+(ok?'ok':'note')+'>'+html+'</div>';}}
function err(text){{document.getElementById('msg').innerHTML='<div class=err>'+text+'</div>';}}
function sel(){{const list=document.getElementById(MODE==='one'?'list-one':'list-multi');const p=list?list.querySelector('input[name=pkg]:checked'):null;return p?p.value:'';}}
function num(id){{const e=document.getElementById(id);return e?e.value:'';}}
function quote(){{
 const id=sel();const p=PKG[id];
 if(!p)return{{devices:1,periods:1,total:0}};
 if(MODE==='one')return{{devices:1,periods:1,total:p.b}};
 if(!p.c)return{{devices:p.def,periods:1,total:p.b}};
 const dv=parseInt(num('dev-'+id),10);const pr=parseInt(num('per-'+id),10);
 const d=isNaN(dv)?1:Math.min(50,Math.max(1,dv));
 const n=isNaN(pr)?1:Math.min(60,Math.max(1,pr));
 return{{devices:d,periods:n,total:p.b+(d-1)*p.d+(n-1)*p.p}};
}}
function refresh(){{
 document.querySelectorAll('.cust').forEach(function(c){{c.style.display='none';}});
 const id=sel();const q=quote();
 if(id&&MODE==='multi'){{const c=document.getElementById('cust-'+id);if(c)c.style.display='block';}}
 if(id){{const t=document.getElementById('tot-'+id);if(t)t.textContent=money(q.total);}}
 const b=document.getElementById('paybtn');if(b)b.textContent='Pay '+money(q.total)+' with M-Pesa';
 document.querySelectorAll('.pick').forEach(function(x){{const r=x.querySelector('input[name=pkg]');x.classList.toggle('on',!!(r&&r.checked));}});
}}
function pick_mode(m){{
 MODE=m;
 const one=document.getElementById('list-one');const multi=document.getElementById('list-multi');
 if(one)one.style.display=m==='one'?'':'none';
 if(multi)multi.style.display=m==='one'?'none':'';
 const t1=document.getElementById('tabone');const t2=document.getElementById('tabmulti');
 if(t1)t1.className='tab'+(m==='one'?' on':'');
 if(t2)t2.className='tab'+(m==='one'?'':' on');
 const list=document.getElementById(m==='one'?'list-one':'list-multi');
 if(list&&!list.querySelector('input[name=pkg]:checked')){{const r=list.querySelector('input[name=pkg]');if(r)r.checked=true;}}
 refresh();
}}
async function poll(){{
 if(!cid)return;
 try{{
  const r=await fetch('/hotspot/status?id='+encodeURIComponent(cid));
  const b=await r.json();
  if(b.state==='paid'){{cid=null;paid(b);return;}}
  if(b.state==='failed'){{cid=null;paying=false;err(b.reason||'Payment was not completed.');const btn=document.getElementById('paybtn');if(btn)btn.disabled=false;refresh();return;}}
 }}catch(e){{}}
 setTimeout(poll,2500);
}}
let paidBody=null;
function vlist(b){{
 if(!b.vouchers||!b.vouchers.length)return '';
 let h='<div class=creds>Voucher'+(b.vouchers.length>1?'s':'')+' for this purchase — enter a code under "Have a voucher?" to connect another device:<br>';
 b.vouchers.forEach(function(v){{h+='<b>'+v.code+'</b> <i>('+(v.status==='used'?'used':'ready')+')</i><br>';}});
 return h+'</div>';
}}
function copycodes(){{
 const codes=[].map.call(document.querySelectorAll('.creds b'),function(x){{return x.textContent;}}).join('  ');
 const done=function(){{const c=document.getElementById('copied');if(c)c.textContent='Copied — paste them somewhere safe.';}};
 if(navigator.clipboard&&navigator.clipboard.writeText){{navigator.clipboard.writeText(codes).then(done,function(){{legacy(codes);done();}});return;}}
 legacy(codes);done();
}}
function legacy(t){{
 const ta=document.createElement('textarea');ta.value=t;ta.style.position='fixed';ta.style.opacity='0';
 document.body.appendChild(ta);ta.select();
 try{{document.execCommand('copy');}}catch(e){{}}
 document.body.removeChild(ta);
}}
let connecting=false;
let connStarted=false;
async function bgconnect(){{
 // The router grant fires in the background while the receipt is already on
 // screen — no navigation; the page stays until the OS dismisses the window
 // itself once the device is online.
 if(connStarted||!paidBody||!paidBody.purchase)return;
 connStarted=true;
 const st=document.getElementById('cmsg');
 if(st)st.innerHTML='<span class=spin></span> Switching your internet on…';
 try{{
  const r=await fetch('/hotspot/connect',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{purchase:paidBody.purchase}})}});
  const b=await r.json();
  if(b.state==='connected'){{
   window.ispOnline=true;
   if(st)st.textContent='You are online.';
   const btn=document.getElementById('donebtn');
   if(btn){{btn.disabled=false;btn.textContent='Receipt and voucher codes';}}
   return;
  }}
  connStarted=false;
  if(st)st.innerHTML=(b.error||'Could not connect yet.')+' <a href="#" onclick="bgconnect();return false">Try again</a>';
 }}catch(e){{
  connStarted=false;
  if(st)st.innerHTML='Could not reach the router — <a href="#" onclick="bgconnect();return false">Try again</a>';
 }}
}}
function go(){{
 if(connecting)return;
 const b=paidBody||{{}};
 if(!b.purchase)return;
 connecting=true;
 const btn=document.getElementById('donebtn');
 if(btn){{btn.disabled=true;btn.textContent='Opening your receipt…';}}
 // The thank-you page re-arms the connect — idempotent, it returns at once
 // when the background grant already put the device online.
 location.href='/thank-you?purchase='+encodeURIComponent(b.purchase)+'&connect=1';
}}
function paid(b){{
 paidBody=b;
 const card=document.querySelector('.card');
 let html='<div class=okpage>';
 if(b.warning)html+=WARNI+'<span class="badge warn">Received</span><h1>Payment received</h1><p class=sub>'+b.warning+'</p>';
 else html+=DONE+'<span class="badge ok">Paid</span><h1>Payment received</h1><p class=sub>Copy your voucher codes, then tap Done — connect to go online.</p>';
 html+=vlist(b);
 if(b.vouchers&&b.vouchers.length){{
  html+='<p class=note>Copy these codes before leaving — each connects one device and cannot be used twice.</p>';
  html+='<button type=button onclick="copycodes()">Copy voucher code'+(b.vouchers.length>1?'s':'')+'</button>';
  html+='<p class=hint id=copied></p>';
 }}
 html+='<button type=button id=donebtn onclick="go()">Done — connect</button><p class=hint id=cmsg></p></div>';
 card.innerHTML=BRAND+html;
 if(b.connect)setTimeout(bgconnect,2000);
}}
async function redeem(){{
 const code=document.getElementById('vcode').value.trim();
 const rmsg=document.getElementById('rmsg');
 if(!code){{rmsg.innerHTML='<div class=err>Enter the voucher code.</div>';return;}}
 const btn=document.getElementById('redeembtn');
 btn.disabled=true;btn.textContent='Checking…';
 rmsg.innerHTML='<div class=note>Checking the voucher…</div>';
 try{{
  const r=await fetch('/hotspot/redeem',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{device:CTX.device,ip:CTX.ip,mac:CTX.mac,code:code,check:1}})}});
  const b=await r.json();
  if(b.state==='redeemed'&&b.purchase){{
   location.href='/thank-you?purchase='+encodeURIComponent(b.purchase)+'&connect=1&vcode='+encodeURIComponent(code)+'&ip='+encodeURIComponent(CTX.ip)+'&mac='+encodeURIComponent(CTX.mac);
   return;
  }}
  rmsg.innerHTML='<div class=err>'+(b.error||'That voucher could not be used.')+'</div>';
 }}catch(e){{rmsg.innerHTML='<div class=err>Could not reach the router — try again.</div>';}}
 btn.disabled=false;btn.textContent='Connect';
}}
let paying=false;
async function pay(){{
 const pkg=sel();
 if(!pkg){{err('Pick a package first.');return;}}
 const phone=document.getElementById('phone').value.trim();
 if(!phone){{err('Enter the M-Pesa number that should approve the payment.');return;}}
 if(paying)return;
 paying=true;
 const btn=document.getElementById('paybtn');
 if(btn){{btn.disabled=true;btn.textContent='Sending the M-Pesa prompt…';}}
 const q=quote();
 try{{
  const r=await fetch('/hotspot/pay',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{device:CTX.device,ip:CTX.ip,mac:CTX.mac,login:CTX.login,orig:CTX.orig,packageId:pkg,phone:phone,devices:q.devices,periods:q.periods}})}});
  const b=await r.json();
  if(b.checkoutId){{cid=b.checkoutId;if(btn)btn.textContent='Waiting for M-Pesa approval…';msg('Check the phone and approve the M-Pesa prompt…');poll();return;}}
  err(b.error||'Could not start the payment.');
 }}catch(e){{
  err('Could not reach the payment service — check your connection and try again.');
 }}
 paying=false;
 if(btn){{btn.disabled=false;}}
 refresh();
}}
document.querySelectorAll('input[name=pkg]').forEach(function(r){{r.addEventListener('change',refresh);}});
document.querySelectorAll('.cust input').forEach(function(i){{i.addEventListener('input',refresh);}});
function saveState(){{
 try{{
  sessionStorage.setItem('hsForm',JSON.stringify({{m:MODE,p:sel(),ph:(document.getElementById('phone')||{{}}).value||''}}));
 }}catch(e){{}}
}}
async function fresh(){{
 if(cid)return;
 try{{
  const r=await fetch('/hotspot/offers?d='+encodeURIComponent(CTX.device));const b=await r.json();
  if(!b.sig||b.state!=='sale'||b.sig!==SIG){{saveState();location.reload();}}
 }}catch(e){{}}
}}
try{{
 const s=JSON.parse(sessionStorage.getItem('hsForm')||'null');
 if(s){{sessionStorage.removeItem('hsForm');
  if(s.m&&s.m!==MODE)pick_mode(s.m);
  const inp=document.querySelector('input[name=pkg][value="'+s.p+'"]');if(inp)inp.checked=true;
  const ph=document.getElementById('phone');if(ph&&s.ph)ph.value=s.ph;
 }}
}}catch(e){{}}
setInterval(fresh,15000);
document.addEventListener('visibilitychange',function(){{if(!document.hidden)fresh();}});
refresh();
</script>"""
    redeem = """
<p class=sect>Have a voucher?</p>
<div class=redeem>
<input id=vcode placeholder="e.g. 4821K" autocomplete=off spellcheck=false maxlength=14>
<button id=redeembtn type=button onclick="redeem()">Connect</button>
</div>
<div id=rmsg aria-live=polite></div>"""
    phone = str(support or "").strip()
    care = ""
    if phone:
        care = (
            f'<p class=hint style="text-align:center">Need help? Call '
            f'<a href="tel:{esc(phone)}" style="color:#1d4ed8;font-weight:700">{esc(phone)}</a></p>'
        )
    body = f"""<h1>Choose a bundle</h1>
{picker}
{stk}
{redeem}
{care}
{script}"""
    return page("Get online", body, head=package_preload(offers)).replace(
        b"</style>", HOTSPOT_CSS.encode() + b"</style>"
    )


def _hotspot_pending_rows(cursor, where, params):
    cursor.execute(
        f"""
        SELECT pu.id AS purchase_id, pu.client_id, pu.device_id, pu.mac, pu.ip, pu.devices, pu.periods,
               pu.status, pu.username, pu.password, pu.authorized, pu.login_url, pu.orig_url,
               pu.paid_at, pu.created_at, pu.mpesa_code, pu.phone, pu.amount, pu.ended_at, pu.deleted,
               d.tunnel_ip, d.api_secret,
               COALESCE(p.download_mbps, c.download_mbps, 0) AS download_mbps,
               COALESCE(p.upload_mbps, c.upload_mbps, 0) AS upload_mbps,
               COALESCE(p.validity_amount, c.validity_amount, 1) AS validity_amount,
               COALESCE(p.validity_unit, c.validity_unit, 'days') AS validity_unit,
               COALESCE(p.name, c.name, '') AS package_name,
               {pppoe_store.HOTSPOT_LIMIT_COLUMNS},
               pu.package_id
        FROM hotspot_purchases pu
        LEFT JOIN isp_mikrotik_devices d ON d.id = pu.device_id
        LEFT JOIN isp_packages p ON p.id = pu.package_id
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE {where}
        """,
        params,
    )
    return cursor.fetchall()


def hotspot_pending_for(cursor, checkout_id):
    """Load a purchase with the router and package details needed to finish it."""
    rows = _hotspot_pending_rows(cursor, "pu.checkout_id = %s", (checkout_id,))
    return rows[0] if rows else None


def hotspot_pending_purchase(cursor, purchase_id):
    """Same load keyed by the purchase id — the Done-click connect step."""
    rows = _hotspot_pending_rows(cursor, "pu.id = %s", (str(purchase_id or "")[:36],))
    return rows[0] if rows else None


def hotspot_unauthorized(cursor, seconds):
    """Paid purchases still waiting for the buyer's Done click — after the
    grace window the sweep connects them anyway, so a closed popup can never
    strand a paid bundle on the captive side."""
    return _hotspot_pending_rows(
        cursor,
        "pu.status = 'paid' AND pu.authorized = 0 AND pu.ended_at IS NULL AND pu.deleted = 0"
        " AND pu.paid_at < NOW() - INTERVAL %s SECOND",
        (max(15, int(seconds)),),
    )


def hotspot_pending_from_row(row):
    """Rebuild the in-memory pending entry so a restart cannot strand a payment."""
    return {
        "purchase_id": row["purchase_id"],
        "client_id": row["client_id"],
        "device_id": row.get("device_id") or "",
        "tunnel_ip": row.get("tunnel_ip") or "",
        "api_secret": row.get("api_secret") or "",
        "package_id": row["package_id"],
        "package_name": row.get("package_name") or "",
        "phone": row.get("phone") or "",
        "amount": row.get("amount"),
        "download": int(row["download_mbps"] or 0),
        "upload": int(row["upload_mbps"] or 0),
        "burst": int(row.get("burst_enabled") or 0),
        "burst_seconds": int(row.get("burst_time_seconds") or pppoe_service.DEFAULT_BURST_SECONDS),
        "seconds": int(row["periods"] or 1) * validity_seconds(row["validity_amount"], row["validity_unit"]),
        "devices": int(row["devices"] or 1),
        "limits": pppoe_store.hotspot_byte_limits(row),
        "ip": row["ip"],
        "mac": row["mac"],
        "login": row.get("login_url") or "",
        "orig": row.get("orig_url") or "",
        "at": row.get("created_at") or datetime.now(),
    }


def hotspot_payment_sms_text(pending, vouchers, template=None, adverts=None, company="", link=""):
    """Payment-received SMS body — vouchers first, then the partner links,
    then the thank-you. Every issued voucher code is always included."""
    codes = [str(voucher.get("code") or "").strip() for voucher in (vouchers or []) if str(voucher.get("code") or "").strip()]
    package = str(pending.get("package_name") or "").strip() or "hotspot package"
    try:
        amount = format(Decimal(pending.get("amount") or 0), ".2f")
    except (InvalidOperation, TypeError, ValueError):
        amount = str(pending.get("amount") or "").strip() or "0.00"
    if len(codes) == 1:
        voucher = codes[0]
        vouchers_text = codes[0]
        voucher_line = f"Voucher: {codes[0]}"
    elif codes:
        voucher = codes[0]
        vouchers_text = ", ".join(codes)
        voucher_line = "Vouchers: " + vouchers_text
    else:
        voucher = ""
        vouchers_text = ""
        voucher_line = "Your hotspot access is ready."
    partner_lines = []
    for advert in adverts or []:
        site = str(advert.get("website") or "").strip()
        if not site:
            continue
        label = str(advert.get("partner_name") or "").strip()
        partner_lines.append(f"{label}: {site}" if label else site)
    partner_lines = partner_lines[:4]
    company = str(company or "").strip()
    url = str(link or "").strip()
    values = {
        "package": package,
        "amount": amount,
        "voucher": voucher or vouchers_text or "ready",
        "vouchers": vouchers_text or voucher or "ready",
        "name": str(pending.get("customer_name") or pending.get("name") or "").strip() or "customer",
        "phone": str(pending.get("phone") or "").strip(),
        "company": company,
        "link": url,
        "receipt": f"Receipt: {url}" if url else "",
        "partners": ("Our partners:\n" + "\n".join(partner_lines)) if partner_lines else "",
        "thanks": f"Thank you for choosing {company}." if company else "Thank you for choosing us.",
    }
    if template:
        try:
            import api as api_mod

            filled = api_mod.fill_notification_message(template, values)
            # Sections that resolved empty leave runs of blank lines — collapse them.
            filled = re.sub(r"(\n[ \t]*){3,}", "\n\n", filled).strip()
            if filled:
                # Keep voucher codes in the SMS even if the custom template omitted them.
                if codes and not any(code in filled for code in codes):
                    return f"{filled}\n\n{voucher_line}."
                return filled
        except Exception:
            pass
    lines = [
        f"Payment received for {package} (KSh {amount}).",
        "",
        f"{voucher_line}.",
    ]
    if url:
        lines.append(f"Receipt: {url}")
    if partner_lines:
        lines += ["", "Our partners:", *partner_lines]
    lines += ["", values["thanks"]]
    return "\n".join(lines)


def notify_hotspot_payment_received(cursor, pending, vouchers):
    """SMS the payer when paymentReceived is enabled — includes voucher codes.

    Claims sms_payment_notified so the portal poll and gateway callback can
    never text the same purchase twice.
    """
    client_id = str((pending or {}).get("client_id") or "")
    purchase_id = str((pending or {}).get("purchase_id") or "")
    phone = str((pending or {}).get("phone") or "").strip()
    if not client_id or not purchase_id or not phone or not vouchers:
        return False
    cursor.execute(
        "SELECT payment_received FROM isp_hotspot_notification_settings WHERE client_id = %s",
        (client_id,),
    )
    pref = cursor.fetchone()
    if pref is not None and not int(pref.get("payment_received") or 0):
        cursor.execute(
            "UPDATE hotspot_purchases SET sms_payment_notified = 1 WHERE id = %s",
            (purchase_id,),
        )
        return False
    cursor.execute(
        """
        UPDATE hotspot_purchases
        SET sms_payment_notified = 1
        WHERE id = %s AND client_id = %s AND sms_payment_notified = 0
        """,
        (purchase_id, client_id),
    )
    if cursor.rowcount == 0:
        return False
    try:
        import api as api_mod
    except Exception:
        return False
    mode, sms = api_mod.load_active_sms(cursor, client_id)
    if not sms:
        return False
    details = api_mod.communication_details(sms.get("details"))
    if details.get("enabled") is False:
        return False
    template = api_mod.resolve_notification_message(
        cursor,
        api_mod.ISP_HOTSPOT_NOTIFICATION_DEFAULT_MESSAGES,
        "paymentReceived",
        client_id=client_id,
        audience="hotspot",
    )
    try:
        adverts = advert_rows(cursor, client_id)
        company = client_company(cursor, client_id)
    except Exception:
        adverts, company = [], ""
    message = hotspot_payment_sms_text(
        pending,
        vouchers,
        template=template,
        adverts=adverts,
        company=company,
        link=thankyou_url(purchase_id),
    )
    result = api_mod.send_sms(sms, phone, message)
    api_mod.log_communication_dispatch(
        cursor, client_id, "sms", mode, phone, "Payment received", message, result
    )
    return bool(result.get("ok"))


def _limit_target(row, started):
    return {
        "username": str(row["username"]),
        "device_id": str(row.get("device_id") or ""),
        "client_id": str(row.get("client_id") or ""),
        "purchase_id": str(row.get("purchase_id") or ""),
        "voucher_id": str(row.get("voucher_id") or ""),
        "tunnel_ip": str(row.get("tunnel_ip") or ""),
        "api_secret": str(row.get("api_secret") or ""),
        "profile": f"hs-{str(row.get('package_id') or '')[:8]}",
        "started": started,
        "limits": pppoe_store.hotspot_byte_limits(row),
    }


def hotspot_limit_targets(cursor):
    """Every live hotspot grant joined to the byte rules its package sets.

    Used vouchers and the payer's own grant row each carry one authorized
    username. The sweep re-reads the package fields every pass, so editing a
    package mid-grant still lands on the sessions it already opened.
    """
    cursor.execute(
        f"""
        SELECT v.id AS voucher_id, v.username, v.used_at AS started, v.seconds,
               pu.id AS purchase_id, pu.client_id, pu.device_id, v.package_id,
               d.tunnel_ip, d.api_secret,
               {pppoe_store.HOTSPOT_LIMIT_COLUMNS}
        FROM hotspot_vouchers v
        JOIN hotspot_purchases pu ON pu.id = v.purchase_id
        JOIN isp_mikrotik_devices d ON d.id = v.device_id
        LEFT JOIN isp_packages p ON p.id = v.package_id
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE v.status = 'used' AND v.username <> '' AND v.expired_at IS NULL
          AND pu.status = 'paid' AND pu.deleted = 0 AND pu.ended_at IS NULL
        """
    )
    now = datetime.now()
    targets = {}
    for row in cursor.fetchall():
        started = row.get("started")
        seconds = int(row.get("seconds") or 0)
        if isinstance(started, datetime) and started + timedelta(seconds=seconds + 3600) < now:
            continue
        key = (str(row["device_id"]), str(row["username"]))
        targets.setdefault(key, _limit_target(row, started))
    # The paying device grants through pu.username — its first voucher covers
    # it, but a grant made before the voucher rows landed has none.
    cursor.execute(
        f"""
        SELECT NULL AS voucher_id, pu.username, COALESCE(pu.paid_at, pu.created_at) AS started,
               pu.periods, pu.id AS purchase_id, pu.client_id, pu.device_id, pu.package_id,
               d.tunnel_ip, d.api_secret,
               COALESCE(p.validity_amount, c.validity_amount, 1) AS validity_amount,
               COALESCE(p.validity_unit, c.validity_unit, 'days') AS validity_unit,
               {pppoe_store.HOTSPOT_LIMIT_COLUMNS}
        FROM hotspot_purchases pu
        JOIN isp_mikrotik_devices d ON d.id = pu.device_id
        LEFT JOIN isp_packages p ON p.id = pu.package_id
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE pu.status = 'paid' AND pu.authorized = 1 AND pu.username <> ''
          AND pu.deleted = 0 AND pu.ended_at IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM hotspot_vouchers v
              WHERE v.purchase_id = pu.id AND v.username = pu.username AND v.status = 'used'
          )
        """
    )
    for row in cursor.fetchall():
        started = row.get("started")
        seconds = int(row.get("periods") or 1) * validity_seconds(row["validity_amount"], row["validity_unit"])
        if isinstance(started, datetime) and started + timedelta(seconds=seconds + 3600) < now:
            continue
        key = (str(row["device_id"]), str(row["username"]))
        targets.setdefault(key, _limit_target(row, started))
    return list(targets.values())


def _throttle_profile(base, rate):
    """The FUP tier profile name — the rate is baked in so an edited throttle
    speed reads as a different profile and converges on the next pass."""
    return f"{base}-fup-{str(rate).replace('/', '-')}"


def _rate_total(rate):
    try:
        up, down = str(rate).split("/", 1)
        return int(up.rstrip("M")) + int(down.rstrip("M"))
    except (AttributeError, ValueError):
        return 0


def _limit_state(cursor, device_id, username, key, start):
    cursor.execute(
        "SELECT base_bytes, window_start FROM hotspot_limit_state WHERE device_id = %s AND username = %s AND limit_key = %s",
        (device_id, username, key),
    )
    row = cursor.fetchone()
    if row:
        return row
    # The router's counters started at zero with the grant, so the window
    # baseline is zero — not whatever the counters happen to read on the
    # first pass the sweep sees this user.
    cursor.execute(
        """
        INSERT IGNORE INTO hotspot_limit_state (device_id, username, limit_key, base_bytes, window_start)
        VALUES (%s, %s, %s, 0, %s)
        """,
        (device_id, username, key, start),
    )
    return {"base_bytes": 0, "window_start": start}


def _enforce_device_limits(cursor, targets):
    device = targets[0]
    try:
        password = routeros_api.open_password(device["api_secret"])
        counters = routeros_api.hotspot_user_counters(
            device["tunnel_ip"], password, usernames=[t["username"] for t in targets]
        )
    except (routeros_api.RouterError, OSError):
        return
    now = datetime.now()
    for target in targets:
        name = target["username"]
        user = counters.get(name)
        if user is None:
            continue
        total = user["bytesIn"] + user["bytesOut"]
        blocked = False
        rates = []
        for key, limit in (target["limits"] or {}).items():
            start = target["started"] if isinstance(target["started"], datetime) else now
            state = _limit_state(cursor, device["device_id"], name, key, start)
            base = int(state["base_bytes"] or 0)
            window = state["window_start"] or start
            if limit["reset"] and (now - window).total_seconds() >= limit["reset"]:
                base, window = total, now
                cursor.execute(
                    """
                    UPDATE hotspot_limit_state
                    SET base_bytes = %s, window_start = %s
                    WHERE device_id = %s AND username = %s AND limit_key = %s
                    """,
                    (total, window, device["device_id"], name, key),
                )
            if total - base >= limit["bytes"]:
                if limit["action"] == "disconnect":
                    blocked = True
                else:
                    rates.append(limit["rate"])
        want_profile = target["profile"]
        want_rate = None
        if not blocked and rates:
            # Crossed throttle tiers stack — the strictest rate wins.
            want_rate = min(rates, key=_rate_total)
            want_profile = _throttle_profile(target["profile"], want_rate)
        if user["profile"] == want_profile and user["disabled"] == blocked:
            continue
        try:
            applied = routeros_api.limit_hotspot_user(
                device["tunnel_ip"], password, name, want_profile, rate_limit=want_rate, blocked=blocked
            )
        except (routeros_api.RouterError, OSError):
            continue
        if applied:
            print(
                f"event=hotspot-limit user={name} profile={want_profile} blocked={int(blocked)}",
                flush=True,
            )


def _drop_limit_state(cursor, live):
    """State rows whose grant expired or was revoked are dead weight."""
    cursor.execute("SELECT device_id, username FROM hotspot_limit_state")
    for row in cursor.fetchall():
        if (str(row["device_id"]), str(row["username"])) in live:
            continue
        cursor.execute(
            "DELETE FROM hotspot_limit_state WHERE device_id = %s AND username = %s",
            (row["device_id"], row["username"]),
        )


def enforce_hotspot_limits(connect):
    """Apply the packages' byte rules to live hotspot sessions.

    Speed and session time are written on the grant itself; byte rules cannot
    all be — a throttle action, or any limit with a reset window, has no
    RouterOS property. The router keeps cumulative per-user counters, so each
    pass measures the window's usage and converges the account to what the
    package says: the FUP throttle profile past its threshold, disabled past
    a hard cap, back to full speed when the window resets.
    """
    db = connect()
    try:
        with db.cursor() as cursor:
            targets = hotspot_limit_targets(cursor)
            devices = {}
            for target in targets:
                if target["tunnel_ip"] and target["api_secret"]:
                    devices.setdefault(target["device_id"], []).append(target)
            live = {(target["device_id"], target["username"]) for target in targets}
            for rows in devices.values():
                _enforce_device_limits(cursor, rows)
            _drop_limit_state(cursor, live)
        db.commit()
    finally:
        db.close()


def _paused_for(row, now):
    total = int(row.get("paused_seconds") or 0)
    if isinstance(row.get("paused_at"), datetime):
        total += max(0, int((now - row["paused_at"]).total_seconds()))
    return total


def hotspot_clock_grants(cursor):
    """Every login still counting down by the clock, online or not.

    RouterOS limit-uptime only counts time spent logged in, so the clock is
    kept here: it starts when a voucher is used (at payment for the payer's
    own grant) and stands still while the router is unreachable.
    """
    cursor.execute(
        """
        SELECT 'voucher' AS kind, v.id AS grant_id, v.username, v.password, v.used_at AS started,
               v.seconds, v.paused_at, v.paused_seconds, v.seen_online, v.router_back_at,
               v.redeemed_mac AS mac,
               v.purchase_id, v.device_id, d.tunnel_ip, d.api_secret
        FROM hotspot_vouchers v
        LEFT JOIN isp_mikrotik_devices d ON d.id = v.device_id
        WHERE v.status = 'used' AND v.expired_at IS NULL AND v.username <> ''
          AND v.used_at IS NOT NULL AND v.seconds > 0
        """
    )
    grants = list(cursor.fetchall())
    cursor.execute(
        """
        SELECT 'purchase' AS kind, pu.id AS grant_id, pu.username, pu.password,
               COALESCE(pu.paid_at, pu.created_at) AS started,
               pu.periods, pu.paused_at, pu.paused_seconds, pu.seen_online, pu.router_back_at, pu.mac,
               pu.id AS purchase_id, pu.device_id, d.tunnel_ip, d.api_secret,
               COALESCE(p.validity_amount, c.validity_amount, 1) AS validity_amount,
               COALESCE(p.validity_unit, c.validity_unit, 'days') AS validity_unit
        FROM hotspot_purchases pu
        LEFT JOIN isp_mikrotik_devices d ON d.id = pu.device_id
        LEFT JOIN isp_packages p ON p.id = pu.package_id
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE pu.status = 'paid' AND pu.authorized = 1 AND pu.username <> ''
          AND pu.ended_at IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM hotspot_vouchers v
              WHERE v.purchase_id = pu.id AND v.username = pu.username AND v.status = 'used'
          )
        """
    )
    for row in cursor.fetchall():
        row["seconds"] = int(row.get("periods") or 1) * validity_seconds(row["validity_amount"], row["validity_unit"])
        grants.append(row)
    return [grant for grant in grants if isinstance(grant.get("started"), datetime)]


def hotspot_grant_ends(grant, now=None):
    """When the login runs out — None while its clock is paused."""
    if grant.get("paused_at"):
        return None
    now = now or datetime.now()
    return grant["started"] + timedelta(seconds=int(grant.get("seconds") or 0) + _paused_for(grant, now))


def _grant_table(grant):
    return "hotspot_vouchers" if grant["kind"] == "voucher" else "hotspot_purchases"


HOTSPOT_EVENTS = {
    "paid": "Paid",
    "connected": "Connected",
    "disconnected": "Disconnected",
    "router_offline": "Router went offline",
    "router_online": "Router back online",
    "reconnected": "Reconnected",
    "expired": "Package expired",
}


def log_hotspot_event(cursor, grant, event, detail=""):
    """One line on the guest's connection log."""
    cursor.execute(
        """
        INSERT INTO hotspot_events (id, purchase_id, username, event, detail)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (str(uuid.uuid4()), str(grant["purchase_id"]), str(grant["username"])[:40], event, str(detail)[:255]),
    )
    print(f"event=hotspot-{event.replace('_', '-')} user={grant['username']}", flush=True)


def _set_grant(cursor, grant, assignments):
    cursor.execute(f"UPDATE {_grant_table(grant)} SET {assignments} WHERE id = %s", (grant["grant_id"],))


def _pause_grants(cursor, grants):
    for grant in grants:
        if not grant.get("paused_at"):
            _set_grant(cursor, grant, "paused_at = NOW(), router_back_at = NULL, seen_online = 0")
            log_hotspot_event(cursor, grant, "router_offline", "Time paused until the device reconnects.")


def _resume_grant(cursor, grant):
    _set_grant(
        cursor,
        grant,
        "paused_seconds = paused_seconds + GREATEST(0, TIMESTAMPDIFF(SECOND, paused_at, NOW())),"
        " paused_at = NULL, router_back_at = NULL, seen_online = 1",
    )
    log_hotspot_event(cursor, grant, "reconnected", "Time is counting again.")


def _close_finished_purchases(cursor, purchase_ids):
    """A purchase ends once none of its logins or unused vouchers are left."""
    for purchase_id in sorted(purchase_ids):
        cursor.execute(
            """
            UPDATE hotspot_purchases pu
            SET pu.authorized = 0, pu.ended_at = NOW()
            WHERE pu.id = %s AND pu.ended_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM hotspot_vouchers v
                  WHERE v.purchase_id = pu.id
                    AND (v.status = 'issued' OR (v.status = 'used' AND v.expired_at IS NULL))
              )
            """,
            (purchase_id,),
        )


def _expire_grants(cursor, grants):
    finished = set()
    for grant in grants:
        name = grant["username"]
        for table in ("radcheck", "radreply", "radusergroup"):
            cursor.execute(f"DELETE FROM {table} WHERE username = %s", (name,))
        # The payer's login often shares its username with the first
        # voucher, which then must not be redeemable again.
        cursor.execute(
            """
            UPDATE hotspot_vouchers
            SET status = 'used', used_at = COALESCE(used_at, %s), expired_at = NOW()
            WHERE purchase_id = %s AND username = %s AND status IN ('issued', 'used')
            """,
            (grant["started"], grant["purchase_id"], name),
        )
        finished.add(str(grant["purchase_id"]))
        log_hotspot_event(cursor, grant, "expired", "Paid time is over; the device was logged out.")
    _close_finished_purchases(cursor, finished)


def _sweep_router_clock(cursor, grants, now):
    """One router's pass: pause on outage, resume on the first login back,
    log out whatever has run out."""
    router = grants[0]
    if not (router.get("tunnel_ip") and router.get("api_secret")):
        return
    try:
        password = routeros_api.open_password(router["api_secret"])
        active = routeros_api.hotspot_active_sessions(
            router["tunnel_ip"], password, usernames=[grant["username"] for grant in grants]
        )
    except (routeros_api.RouterError, OSError):
        # The router is offline: nobody can surf, so nobody's time runs.
        _pause_grants(cursor, grants)
        return
    online = {str(row.get("username") or "") for row in active}
    due = []
    for grant in grants:
        is_online = grant["username"] in online
        if grant.get("paused_at"):
            # Back from an outage: the clock waits for the device to log in
            # again, then keeps running even if it disconnects later.
            if not grant.get("router_back_at"):
                _set_grant(cursor, grant, "router_back_at = NOW()")
                log_hotspot_event(cursor, grant, "router_online", "Waiting for the device to reconnect.")
            if is_online:
                _resume_grant(cursor, grant)
            continue
        if is_online and not grant.get("seen_online"):
            _set_grant(cursor, grant, "seen_online = 1")
            log_hotspot_event(cursor, grant, "connected", "Started surfing.")
        elif not is_online and grant.get("seen_online"):
            _set_grant(cursor, grant, "seen_online = 0")
            log_hotspot_event(cursor, grant, "disconnected", "Left before the package ran out; time keeps counting.")
        ends = hotspot_grant_ends(grant, now)
        if ends and ends <= now:
            due.append(grant)
    if not due:
        return
    try:
        routeros_api.revoke_hotspot_client(router["tunnel_ip"], password, [grant["username"] for grant in due])
    except (routeros_api.RouterError, OSError) as error:
        print(f"event=hotspot-expire router={router['device_id']} error={error}", flush=True)
        return
    _expire_grants(cursor, due)


def expire_hotspot_grants(connect):
    """Run the hotspot clock against every router.

    An expired device stays on the Wi-Fi unauthorized, so its next page
    opens the payment portal and a recharge or voucher brings it back.
    """
    db = connect()
    try:
        with db.cursor() as cursor:
            routers = {}
            for grant in hotspot_clock_grants(cursor):
                routers.setdefault(str(grant.get("device_id") or ""), []).append(grant)
            now = datetime.now()
            for grants in routers.values():
                _sweep_router_clock(cursor, grants, now)
        db.commit()
    finally:
        db.close()


def hotspot_live_grant(cursor, device_id, mac):
    """The unexpired login this device already paid for on this router."""
    mac = str(mac or "").strip().upper()
    if not mac:
        return None
    now = datetime.now()
    for grant in hotspot_clock_grants(cursor):
        if str(grant.get("device_id") or "") != str(device_id) or str(grant.get("mac") or "").upper() != mac:
            continue
        ends = hotspot_grant_ends(grant, now)
        if ends is None or ends > now:
            return grant
    return None


def hotspot_login_url(pending, username, password, dst=""):
    login = str(pending.get("login") or "")
    if not login.startswith("http"):
        return ""
    separator = "&" if "?" in login else "?"
    url = f"{login}{separator}username={quote(username, safe='')}&password={quote(password, safe='')}"
    orig = str(dst or pending.get("orig") or "")
    if orig.startswith("http"):
        url += f"&dst={quote(orig, safe='')}"
    return url


def thankyou_url(purchase_id):
    return f"{portal_base()}/thank-you?purchase={quote(str(purchase_id), safe='')}"


def normalize_voucher_code(value):
    """Accept a voucher code typed in any case, with or without dashes.

    New codes are four digits and a letter (4821K). Older
    XXXX-XXXX-XXXX codes are still recognised so they stay redeemable.
    """
    raw = re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()
    if len(raw) != 12:
        return raw
    return "-".join((raw[:4], raw[4:8], raw[8:12]))


def issue_hotspot_vouchers(cursor, pending):
    """One single-use voucher per paid device slot; idempotent per purchase."""
    cursor.execute(
        "SELECT id, code, username, password, status FROM hotspot_vouchers WHERE purchase_id = %s ORDER BY issued_at, id",
        (pending["purchase_id"],),
    )
    existing = cursor.fetchall()
    if existing:
        return existing
    rows = []
    for _slot in range(max(1, int(pending.get("devices") or 1))):
        code = pppoe_store.voucher_code()
        for _attempt in range(10):
            cursor.execute("SELECT id FROM hotspot_vouchers WHERE code = %s", (code,))
            if not cursor.fetchone():
                break
            code = pppoe_store.voucher_code()
        voucher_id = str(uuid.uuid4())
        username = f"hs-{secrets.token_hex(4)}"
        secret = secrets.token_hex(4)
        cursor.execute(
            """
            INSERT INTO hotspot_vouchers
              (id, client_id, purchase_id, device_id, package_id, code, username, password, seconds)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                voucher_id,
                pending["client_id"],
                pending["purchase_id"],
                str(pending.get("device_id") or "")[:36],
                str(pending.get("package_id") or "")[:36],
                code,
                username,
                secret,
                int(pending.get("seconds") or 0),
            ),
        )
        rows.append({"id": voucher_id, "code": code, "username": username, "password": secret, "status": "issued"})
    return rows


def authorize_hotspot_grant(pending, voucher=None):
    """Create the router login for a paid hotspot purchase. Runs outside the
    payment transaction — the portal poll, the gateway callback processor,
    and the sweep all call the same grant."""
    if not pending.get("api_secret"):
        raise RuntimeError("the router has no saved API access")
    password = routeros_api.open_password(pending["api_secret"])
    username = (voucher or {}).get("username") or f"hs-{secrets.token_hex(4)}"
    secret = (voucher or {}).get("password") or secrets.token_hex(4)
    profile = f"hs-{pending['package_id'][:8]}"
    rate = pppoe_service.burst_limit(
        pending["upload"], pending["download"], pending.get("burst"), pending.get("burst_seconds")
    )
    cap = pppoe_store.hotspot_native_cap(pending.get("limits") or {})
    report = routeros_api.authorize_hotspot_client(
        pending["tunnel_ip"],
        password,
        pending["ip"],
        pending["mac"],
        username,
        secret,
        profile,
        rate,
        1,
        f"{pending['seconds']}s",
        limit_bytes=cap or 0,
    )
    return {"username": username, "password": secret, "authorized": True, "online": bool(report.get("online"))}


def hotspot_voucher_list(cursor, purchase_id):
    cursor.execute(
        "SELECT code, status FROM hotspot_vouchers WHERE purchase_id = %s ORDER BY issued_at, id",
        (purchase_id,),
    )
    return cursor.fetchall()


def hotspot_receipt(cursor, purchase_id, client_id=None):
    """Thank-you receipt for a hotspot purchase with all of its vouchers."""
    scope = " AND pu.client_id = %s" if client_id else ""
    params = (str(purchase_id or "")[:36], client_id) if client_id else (str(purchase_id or "")[:36],)
    cursor.execute(
        f"""
        SELECT pu.id, pu.client_id, pu.amount, pu.devices,
               COALESCE(p.name, c.name, 'Wi-Fi bundle') AS package_name
        FROM hotspot_purchases pu
        LEFT JOIN isp_packages p ON p.id = pu.package_id
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE pu.id = %s{scope}
        """,
        params,
    )
    row = cursor.fetchone()
    if not row:
        return None
    row["vouchers"] = hotspot_voucher_list(cursor, row["id"])
    return row


def hotspot_paid_result(cursor, row):
    """Receipt for a paid purchase — 'connect' while it waits for the Done
    click, credentials once the device was authorized."""
    vouchers = [{"code": voucher["code"], "status": voucher["status"]} for voucher in hotspot_voucher_list(cursor, row["purchase_id"])]
    if not row["username"]:
        return {
            "state": "paid",
            "purchase": row["purchase_id"],
            "connect": True,
            "vouchers": vouchers,
        }
    body = {
        "state": "paid",
        "purchase": row["purchase_id"],
        "vouchers": vouchers,
        "username": row["username"],
        "password": row["password"] or "",
    }
    login_url = hotspot_login_url(
        {"login": row.get("login_url"), "orig": row.get("orig_url")},
        body["username"],
        body["password"],
        thankyou_url(row["purchase_id"]),
    )
    if login_url:
        body["loginUrl"] = login_url
    return body


class PortalHandler(BaseHTTPRequestHandler):
    server_version = "ISPCentricPortal/1.0"

    # HTTP/1.1 keep-alive: captive phones poll the pay/status endpoints every
    # few seconds — reusing one connection stops a thread+handshake per poll.
    protocol_version = "HTTP/1.1"
    keepalive_seconds = max(2, int(os.environ.get("ISP_HTTP_KEEPALIVE") or 15))

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def handle(self):
        self.close_connection = True
        try:
            self.handle_one_request()
            self.connection.settimeout(self.keepalive_seconds)
            while not self.close_connection:
                self.handle_one_request()
        except OSError:
            pass

    def throttled(self, bucket, limit):
        return not rate_ok((bucket, self.client_address[0]), limit)

    def _subscriber(self):
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                return identify(cursor, self.client_address[0])
        finally:
            db.close()

    def _send(self, body, status=200, kind="text/html"):
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def package_image(self, package_id):
        """Serve a package's stored data-URL image by id so the pay pages stay
        light. The package catalog is already public to captive users, and only
        rows whose stored value parses as a data:image/* URL ever produce a
        body, so this cannot read arbitrary database content."""
        package_id = str(package_id or "")
        if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z-]{0,63}", package_id):
            return self._send(b"not found", 404, "text/plain")
        query = parse_qs(urlparse(self.path).query)
        version = str((query.get("v") or [""])[0] or "")[:32]
        now = time.time()
        cached = None
        with PKG_IMG_LOCK:
            entry = PKG_IMG_CACHE.get(package_id)
            if entry and entry[0] > now:
                cached = entry
        if cached is None:
            db = self.server.connect()
            try:
                with db.cursor() as cursor:
                    cursor.execute("SELECT image_data_url FROM isp_packages WHERE id = %s", (package_id,))
                    row = cursor.fetchone()
                    if row is None:
                        cursor.execute(
                            "SELECT image_data_url FROM company_packages WHERE id = %s",
                            (package_id,),
                        )
                        row = cursor.fetchone()
            finally:
                db.close()
            match = re.match(
                r"^data:(image/(?:png|jpe?g|gif|webp|svg\+xml|x-icon));base64,(.*)$",
                str((row or {}).get("image_data_url") or ""),
                re.S,
            )
            if not match:
                return self._send(b"not found", 404, "text/plain")
            try:
                raw = base64.b64decode(match.group(2), validate=True)
            except ValueError:
                return self._send(b"not found", 404, "text/plain")
            if not raw or len(raw) > 4_000_000:
                return self._send(b"not found", 404, "text/plain")
            kind = match.group(1)
            etag = '"' + hashlib.sha1(raw).hexdigest()[:24] + '"'
            cached = (now + PKG_IMG_TTL, kind, raw, etag)
            with PKG_IMG_LOCK:
                PKG_IMG_CACHE[package_id] = cached
                if len(PKG_IMG_CACHE) > PKG_IMG_CACHE_MAX:
                    # Drop the oldest entries — captive traffic is bursty and
                    # we only need the packages currently on sale.
                    for stale in sorted(PKG_IMG_CACHE, key=lambda key: PKG_IMG_CACHE[key][0])[
                        : max(1, len(PKG_IMG_CACHE) - PKG_IMG_CACHE_MAX)
                    ]:
                        PKG_IMG_CACHE.pop(stale, None)
        _, kind, raw, etag = cached
        inm = self.headers.get("If-None-Match")
        if inm and inm == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header(
                "Cache-Control",
                "public, max-age=604800, immutable" if version else "private, max-age=600",
            )
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("ETag", etag)
        # Versioned URLs (image_sig in ?v=) are immutable — browsers keep them
        # across portal reloads. Unversioned hits still get a short private
        # cache so a package edit shows up within a few minutes.
        self.send_header(
            "Cache-Control",
            "public, max-age=604800, immutable" if version else "private, max-age=600",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.throttled("portal", 600):
            return self._send(b'{"error":"Too many requests."}', 429, "application/json")
        path = urlparse(self.path).path
        if path in ANDROID_PROBES:
            # Android's connectivity check expects a bare 204. Serving the
            # portal page first makes the phone flag a captive portal and
            # raise the "Sign in" popup; after PROBE_GRACE we answer 204 so
            # the network validates and the "limited connection" label clears.
            # The window reopens once a device goes quiet for PROBE_RESTART.
            now = time.time()
            ip = self.client_address[0]
            with PROBE_LOCK:
                first, last = PROBE_SEEN.get(ip, (now, 0.0))
                if now - last > PROBE_RESTART:
                    first = now
                PROBE_SEEN[ip] = (first, now)
                if len(PROBE_SEEN) > 8192:
                    PROBE_SEEN.clear()
            if now - first >= PROBE_GRACE:
                return self._send(b"", 204)
        if path == "/favicon.ico":
            return self._send(b"", 204)
        if path == "/pkg-img":
            return self.package_image(parse_qs(urlparse(self.path).query).get("id", [""])[0])
        if path == "/pay/offers":
            return self.pay_offers()
        if path == "/pay/status":
            return self.pay_status(parse_qs(urlparse(self.path).query).get("id", [""])[0])
        if path == "/pay/online":
            return self.pay_online(parse_qs(urlparse(self.path).query).get("id", [""])[0])
        if path == "/help":
            return self._send(help_page())
        if path == "/thank-you":
            return self.thank_you(parse_qs(urlparse(self.path).query))
        if path.startswith("/hotspot"):
            return self.hotspot_get(path, parse_qs(urlparse(self.path).query))
        row = self._subscriber()
        if not row:
            return self._send(unknown_page())
        if row["status"] == "suspended":
            return self._send(paused_page(row))
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                payment = daraja_settings(cursor, row["client_id"])
                offers = pppoe_offers(cursor, row)
                minimum = min_stk_amount(cursor, row["client_id"])
        finally:
            db.close()
        self._send(pay_page(row, offers, payment, minimum))

    def hotspot_get(self, path, query):
        if path.startswith("/hotspot-page/"):
            body = router_page(path.removeprefix("/hotspot-page/"))
            if body is None:
                return self._send(b"not found", 404, "text/plain")
            return self._send(body)
        if path == "/hotspot/status":
            return self.hotspot_status(query.get("id", [""])[0])
        if path == "/hotspot/offers":
            return self.hotspot_offers(query)
        if path != "/hotspot":
            return self._send(b"not found", 404, "text/plain")
        ctx = {key: query.get(key, [""])[0] for key in ("ip", "mac", "login", "orig")}
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                device = hotspot_device(cursor, self.client_address[0], query.get("d", [""])[0])
                if not device:
                    return self._send(
                        page(
                            "Hotspot not registered",
                            f"""<span class="ic amber">{ICON_ALERT}</span>
<span class="badge warn">Wi-Fi</span>
<h1>This hotspot is not set up yet</h1>
<p class=sub>The router that sent you here is not linked to an account.</p>
<p class=note>Reconnect and try again, or contact the provider.</p>""",
                        )
                    )
                grant = hotspot_live_grant(cursor, device["id"], ctx["mac"])
                if grant:
                    login_url = hotspot_login_url(ctx, grant["username"], grant["password"] or "")
                    if login_url:
                        return self._send(hotspot_resume_page(login_url))
                offers = hotspot_packages(cursor, device["client_id"], device["id"])
                payment = daraja_settings(cursor, device["client_id"])
                phone = support_phone(cursor, device["client_id"])
        finally:
            db.close()
        self._send(hotspot_page(device, offers, ctx, payment, phone))

    def do_POST(self):
        if self.throttled("portal-pay", 20):
            return self._send(b'{"error":"Too many requests."}', 429, "application/json")
        if urlparse(self.path).path == "/hotspot/connect":
            return self.hotspot_connect()
        if urlparse(self.path).path == "/hotspot/redeem":
            return self.hotspot_redeem()
        if urlparse(self.path).path == "/hotspot/pay":
            return self.hotspot_pay()
        if urlparse(self.path).path != "/pay":
            return self._send(b'{"error":"Not found."}', 404, "application/json")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(min(length, 8192)) or b"{}")
        except (ValueError, OSError):
            return self._send(b'{"error":"Bad request."}', 400, "application/json")
        row = self._subscriber()
        if not row:
            return self._send(b'{"error":"Session not recognized. Reconnect and try again."}', 400, "application/json")
        if row["status"] == "suspended":
            return self._send(b'{"error":"This account is paused by the provider."}', 400, "application/json")
        phone = normalize_phone(payload.get("phone"))
        if not phone:
            return self._send(b'{"error":"Enter a valid Safaricom number, like 0712345678."}', 400, "application/json")
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                offers = pppoe_offers(cursor, row)
                offer = next(
                    (item for item in offers if str(item["id"]) == str(payload.get("packageId") or "")),
                    None,
                )
                settings = daraja_settings(cursor, row["client_id"])
                minimum = min_stk_amount(cursor, row["client_id"])
        finally:
            db.close()
        if not offer:
            return self._send(b'{"error":"Pick a package that is on sale."}', 400, "application/json")
        price = Decimal(offer["price"] or 0)
        if price <= 0:
            return self._send(b'{"error":"That package has no price set."}', 400, "application/json")
        try:
            amount = Decimal(str(payload.get("amount") or "")).quantize(Decimal("0.01"))
        except InvalidOperation:
            return self._send(b'{"error":"Enter the amount to recharge."}', 400, "application/json")
        if amount <= 0 or amount > Decimal("99999999.99"):
            return self._send(b'{"error":"Enter the amount to recharge."}', 400, "application/json")
        if minimum and amount < minimum:
            return self._send(
                json.dumps({"error": f"The smallest payment is KSh {ksh(minimum)}."}).encode(),
                400,
                "application/json",
            )
        if not settings or not settings["passkey"]:
            return self._send(b'{"error":"M-Pesa prompts are not configured yet."}', 503, "application/json")
        amount = whole_shillings(amount)
        try:
            result = stk_push(settings, phone, amount, row["pppoe_username"])
        except Exception as error:
            return self._send(json.dumps({"error": f"M-Pesa could not start the payment: {error}"}).encode(), 502, "application/json")
        checkout = result.get("CheckoutRequestID")
        if str(result.get("ResponseCode")) != "0" or not checkout:
            return self._send(json.dumps({"error": result.get("errorMessage") or result.get("CustomerMessage") or "M-Pesa rejected the request."}).encode(), 502, "application/json")
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO pppoe_stk_requests
                      (id, client_id, subscriber_id, package_id, package_price, amount, phone, checkout_id, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending')
                    """,
                    (
                        str(uuid.uuid4()),
                        row["client_id"],
                        row["subscriber_id"],
                        str(offer["id"]),
                        format(price, ".2f"),
                        format(Decimal(amount), ".2f"),
                        phone,
                        checkout,
                    ),
                )
                if settings.get("gateway_pool"):
                    gateway_store.record_stk_initiated(
                        cursor,
                        checkout,
                        row["client_id"],
                        "pppoe",
                        format(Decimal(amount), ".2f"),
                        phone,
                        subscriber_id=row["subscriber_id"],
                    )
            try:
                import pppoe_notify

                pppoe_notify.notify_stk_pushed(
                    cursor,
                    {
                        "id": row["subscriber_id"],
                        "client_id": row["client_id"],
                        "first_name": row.get("first_name"),
                        "last_name": row.get("last_name"),
                        "phone": phone,
                        "pppoe_username": row.get("pppoe_username"),
                        "package_name": offer.get("name") or row.get("package_name"),
                        "price": price,
                    },
                    amount,
                )
            except Exception as error:
                print(f"event=pppoe-stk-sms checkout={checkout} error={error}", flush=True)
            db.commit()
        except Exception:
            db.rollback()
            return self._send(b'{"error":"The payment started but could not be tracked. Check M-Pesa before retrying."}', 502, "application/json")
        finally:
            db.close()
        self._send(json.dumps({"checkoutId": checkout}).encode(), 200, "application/json")

    def paid_body(self, cursor, db, request, days=None):
        """Paid-state response carrying the single-use voucher for this payment."""
        body = {"state": "paid"}
        try:
            voucher = pppoe_store.issue_voucher(
                cursor,
                request["client_id"],
                request["subscriber_id"],
                {
                    "checkoutId": request["checkout_id"],
                    "stkRequestId": request["id"],
                    "packageId": request["package_id"],
                    "packageName": request.get("package_name") or "",
                    "amount": format(request["amount"], ".2f"),
                    "days": days,
                },
            )
            db.commit()
            body["voucher"] = voucher["code"]
        except Exception:
            db.rollback()
        return json.dumps(body).encode()

    def thank_you(self, query):
        code = query.get("code", [""])[0]
        purchase = query.get("purchase", [""])[0]
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                receipt = hotspot_receipt(cursor, purchase) if purchase else None
                voucher = pppoe_store.voucher_detail(cursor, code) if code else None
                client_id = (receipt or {}).get("client_id") or (voucher or {}).get("client_id")
                adverts = advert_rows(cursor, client_id) if client_id else []
                company = client_company(cursor, client_id) if client_id else ""
        finally:
            db.close()
        if purchase:
            connect = None
            if query.get("connect", [""])[0] in ("1", "true"):
                vcode = normalize_voucher_code(query.get("vcode", [""])[0])
                if vcode:
                    connect = {
                        "code": vcode,
                        "ip": str(query.get("ip", [""])[0])[:45],
                        "mac": str(query.get("mac", [""])[0]).upper()[:20],
                    }
                else:
                    connect = {"purchase": purchase}
            return self._send(thankyou_hotspot_page(receipt, adverts, connect, company))
        return self._send(thankyou_page(voucher, adverts, company))

    def pay_offers(self):
        """Fresh offer fingerprint for an open pay page — the page reloads
        itself when this differs from what it rendered."""
        row = self._subscriber()
        if not row:
            return self._send(b'{"state":"unknown"}', 200, "application/json")
        if row["status"] == "suspended":
            return self._send(b'{"state":"paused"}', 200, "application/json")
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                payment = daraja_settings(cursor, row["client_id"])
                offers = pppoe_offers(cursor, row)
        finally:
            db.close()
        body = json.dumps({"state": "sale", "sig": pay_signature(row, offers, payment)}).encode()
        return self._send(body, 200, "application/json")

    def pay_status(self, checkout_id):
        """Poll Daraja, then credit the subscriber exactly once per paid request."""
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT r.id, r.client_id, r.subscriber_id, r.package_id, r.package_price,
                           r.amount, r.checkout_id, r.mpesa_code, r.status, r.last_error, r.created_at,
                           p.name AS package_name
                    FROM pppoe_stk_requests r
                    LEFT JOIN isp_packages p ON p.id = r.package_id
                    WHERE r.checkout_id = %s
                    """,
                    (checkout_id,),
                )
                request = cursor.fetchone()
                if not request:
                    return self._send(b'{"state":"failed","reason":"Unknown or expired payment request."}', 200, "application/json")
                if request["status"] == "paid":
                    return self._send(self.paid_body(cursor, db, request), 200, "application/json")
                if request["status"] == "processing":
                    return self._send(b'{"state":"pending"}', 200, "application/json")
                confirmed = bool(str(request.get("mpesa_code") or "").strip())
                # A failed row with no receipt is not answered blind: the
                # callback that marked it can be premature — stkpushquery gets
                # the deciding vote below, and 'paid' revives the request.
                failed = request["status"] == "failed" and not confirmed
                # The callback is unauthenticated, so its receipt is never proof of
                # payment: always confirm with stkpushquery before crediting. The
                # stored mpesa_code only lets a callback-failed row be re-claimed
                # once Daraja says the payment actually landed.
                settings = daraja_settings(cursor, request["client_id"])
                result = None
                queried = False
                if settings:
                    result, queried = stk_query_shared(settings, checkout_id)
                stale = (datetime.now() - request["created_at"]).total_seconds() > 180
                if result is None:
                    # Another poll owns the live query — keep waiting on it.
                    if not queried:
                        return self._send(b'{"state":"pending"}', 200, "application/json")
                    if failed:
                        reason = request["last_error"] or "Payment was declined."
                        return self._send(json.dumps({"state": "failed", "reason": reason}).encode(), 200, "application/json")
                    if stale:
                        return self._send(b'{"state":"failed","reason":"The prompt expired. Try again."}', 200, "application/json")
                    return self._send(b'{"state":"pending"}', 200, "application/json")
                state, reason = stk_state(result)
                if state != "paid":
                    # stkpushquery reports interim codes like 1037 while the
                    # prompt is still open — only the callback (or the expiry
                    # window) may fail the request, never the query alone.
                    if failed and state == "failed":
                        reason = reason or request["last_error"] or "Payment was declined."
                        return self._send(json.dumps({"state": "failed", "reason": reason}).encode(), 200, "application/json")
                    if stale:
                        reason = reason or "The prompt expired. Try again."
                        cursor.execute(
                            "UPDATE pppoe_stk_requests SET status = 'failed', last_error = %s WHERE checkout_id = %s AND status = 'pending'",
                            (reason[:255], checkout_id),
                        )
                        db.commit()
                        return self._send(json.dumps({"state": "failed", "reason": reason}).encode(), 200, "application/json")
                    return self._send(b'{"state":"pending"}', 200, "application/json")
                cursor.execute(
                    "UPDATE pppoe_stk_requests SET status = 'processing' WHERE checkout_id = %s AND status IN ('pending', 'failed')",
                    (checkout_id,),
                )
                db.commit()
                if cursor.rowcount == 0:
                    cursor.execute("SELECT status FROM pppoe_stk_requests WHERE checkout_id = %s", (checkout_id,))
                    claimed = (cursor.fetchone() or {}).get("status")
                    if claimed == "paid":
                        return self._send(self.paid_body(cursor, db, request), 200, "application/json")
                    return self._send(b'{"state":"pending"}', 200, "application/json")
                try:
                    pppoe_store.sync_paid_package(
                        cursor,
                        request["client_id"],
                        request["subscriber_id"],
                        request.get("package_id"),
                        request.get("package_price"),
                    )
                    # Pooled collection: the ledger entry and the renewal live
                    # in this one transaction — whoever confirms first (poll,
                    # callback, sweep) wins, and the unique keys make a second
                    # attempt a no-op instead of a double credit.
                    gateway_store.confirm_collection(
                        cursor, checkout_id, receipt=request.get("mpesa_code")
                    )
                    cursor.execute(
                        "SELECT mpesa_receipt FROM gateway_payments WHERE checkout_id = %s",
                        (checkout_id,),
                    )
                    receipt = ((cursor.fetchone() or {}).get("mpesa_receipt")
                               or request.get("mpesa_code"))
                    renewed = pppoe_store.renew(
                        cursor,
                        request["client_id"],
                        request["subscriber_id"],
                        {
                            "amount": format(request["amount"], ".2f"),
                            "mpesaReference": (receipt or checkout_id)[:40],
                            "packageId": request.get("package_id"),
                            "packagePrice": format(request["package_price"], ".2f") if request.get("package_price") is not None else None,
                        },
                    )
                    cursor.execute(
                        """
                        UPDATE pppoe_stk_requests
                        SET status = 'paid', paid_at = NOW(), mpesa_code = COALESCE(%s, mpesa_code)
                        WHERE checkout_id = %s
                        """,
                        (receipt, checkout_id),
                    )
                    db.commit()
                except pppoe_store.PppoeError as error:
                    # A validation failure (amount too small, no package price)
                    # never succeeds on retry — end the request instead of
                    # bouncing it back to pending forever.
                    db.rollback()
                    reason = str(error)
                    if confirmed:
                        reason += " The payment was received — contact the provider to apply it."
                    try:
                        cursor.execute(
                            "UPDATE pppoe_stk_requests SET status = 'failed', last_error = %s WHERE checkout_id = %s",
                            (reason[:255], checkout_id),
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                    return self._send(json.dumps({"state": "failed", "reason": reason}).encode(), 200, "application/json")
                except Exception as error:
                    db.rollback()
                    try:
                        cursor.execute(
                            "UPDATE pppoe_stk_requests SET status = 'pending', last_error = %s WHERE checkout_id = %s",
                            (str(error)[:255], checkout_id),
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                    return self._send(b'{"state":"pending"}', 200, "application/json")
                return self._send(self.paid_body(cursor, db, request, renewed.get("daysPurchased")), 200, "application/json")
        finally:
            db.close()

    def pay_online(self, checkout_id):
        """Whether the paid subscriber has re-dialed since the payment landed.

        renewal sends a Disconnect-Request, so the old session closes and a fresh
        radacct session opens with acctstarttime after paid_at — only that counts
        as back online; a pre-payment session would still be in redirect."""
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT r.status, r.paid_at, r.created_at, s.pppoe_username
                    FROM pppoe_stk_requests r
                    JOIN pppoe_subscribers s ON s.id = r.subscriber_id
                    WHERE r.checkout_id = %s
                    """,
                    (checkout_id,),
                )
                request = cursor.fetchone()
                if not request or request["status"] != "paid":
                    return self._send(b'{"state":"connecting"}', 200, "application/json")
                cursor.execute(
                    """
                    SELECT 1 FROM radacct
                    WHERE username = %s AND acctstoptime IS NULL
                      AND acctstarttime >= %s - INTERVAL 5 SECOND
                    LIMIT 1
                    """,
                    (request["pppoe_username"], request["paid_at"] or request["created_at"]),
                )
                state = "online" if cursor.fetchone() else "connecting"
                return self._send(json.dumps({"state": state}).encode(), 200, "application/json")
        finally:
            db.close()

    def hotspot_pay(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(min(length, 8192)) or b"{}")
        except (ValueError, OSError):
            return self._send(b'{"error":"Bad request."}', 400, "application/json")
        ip = str(payload.get("ip") or "").strip()[:45]
        mac = str(payload.get("mac") or "").strip().upper()[:20]
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                device = hotspot_device(cursor, self.client_address[0], str(payload.get("device") or ""))
                if not device:
                    return self._send(b'{"error":"This hotspot is not registered."}', 400, "application/json")
                package = next(
                    (row for row in hotspot_packages(cursor, device["client_id"], device["id"]) if row["id"] == str(payload.get("packageId") or "")),
                    None,
                )
                if not package:
                    return self._send(b'{"error":"Pick a package that is on sale."}', 400, "application/json")
                quote_result = hotspot_quote(package, payload)
                if not quote_result:
                    return self._send(
                        b'{"error":"Choose between 1 and 50 devices and 1 and 60 periods."}',
                        400,
                        "application/json",
                    )
                settings = daraja_settings(cursor, device["client_id"])
        finally:
            db.close()
        if not settings or not settings["passkey"]:
            return self._send(b'{"error":"M-Pesa prompts are not configured yet."}', 503, "application/json")
        phone = normalize_phone(payload.get("phone"))
        if not phone:
            return self._send(b'{"error":"Enter a valid Safaricom number, like 0712345678."}', 400, "application/json")
        charged = whole_shillings(quote_result["amount"])
        try:
            result = stk_push(settings, phone, charged, str(package["name"] or "Hotspot")[:12])
        except Exception as error:
            return self._send(json.dumps({"error": f"M-Pesa could not start the payment: {error}"}).encode(), 502, "application/json")
        checkout = result.get("CheckoutRequestID")
        if str(result.get("ResponseCode")) != "0" or not checkout:
            return self._send(
                json.dumps({"error": result.get("errorMessage") or result.get("CustomerMessage") or "M-Pesa rejected the request."}).encode(),
                502,
                "application/json",
            )
        purchase_id = str(uuid.uuid4())
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO hotspot_purchases (id, client_id, device_id, package_id, phone, amount, checkout_id, mac, ip, devices, periods, login_url, orig_url, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')
                    """,
                    (
                        purchase_id,
                        device["client_id"],
                        device["id"],
                        package["id"],
                        phone,
                        format(Decimal(charged), ".2f"),
                        checkout,
                        mac,
                        ip,
                        quote_result["devices"],
                        quote_result["periods"],
                        str(payload.get("login") or "")[:255],
                        str(payload.get("orig") or "")[:255],
                    ),
                )
                if settings.get("gateway_pool"):
                    gateway_store.record_stk_initiated(
                        cursor,
                        checkout,
                        device["client_id"],
                        "hotspot",
                        format(Decimal(charged), ".2f"),
                        phone,
                        hotspot_purchase_id=purchase_id,
                    )
            db.commit()
        finally:
            db.close()
        with HOTSPOT_LOCK:
            if len(HOTSPOT_PENDING) >= 8192:
                cutoff = datetime.now() - timedelta(seconds=180)
                for key, item in list(HOTSPOT_PENDING.items()):
                    if item.get("at") and item["at"] < cutoff:
                        HOTSPOT_PENDING.pop(key, None)
                if len(HOTSPOT_PENDING) >= 8192:
                    oldest = min(HOTSPOT_PENDING, key=lambda key: HOTSPOT_PENDING[key].get("at") or datetime.min)
                    HOTSPOT_PENDING.pop(oldest, None)
            HOTSPOT_PENDING[checkout] = {
                "purchase_id": purchase_id,
                "client_id": device["client_id"],
                "device_id": device["id"],
                "tunnel_ip": device["tunnel_ip"],
                "api_secret": device["api_secret"],
                "package_id": package["id"],
                "package_name": str(package.get("name") or ""),
                "phone": phone,
                "amount": format(Decimal(charged), ".2f"),
                "download": int(package["download_mbps"]),
                "upload": int(package["upload_mbps"]),
                "burst": int(package.get("burst_enabled") or 0),
                "burst_seconds": int(package.get("burst_time_seconds") or pppoe_service.DEFAULT_BURST_SECONDS),
                "seconds": quote_result["seconds"],
                "devices": quote_result["devices"],
                "limits": pppoe_store.hotspot_byte_limits(package),
                "ip": ip,
                "mac": mac,
                "login": str(payload.get("login") or "")[:200],
                "orig": str(payload.get("orig") or "")[:200],
                "at": datetime.now(),
            }
        self._send(json.dumps({"checkoutId": checkout}).encode(), 200, "application/json")

    def hotspot_authorize(self, pending, voucher=None):
        return authorize_hotspot_grant(pending, voucher)

    def hotspot_offers(self, query):
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                device = hotspot_device(cursor, self.client_address[0], query.get("d", [""])[0])
                if not device:
                    return self._send(b'{"state":"unknown"}', 200, "application/json")
                offers = hotspot_packages(cursor, device["client_id"], device["id"])
                payment = daraja_settings(cursor, device["client_id"])
        finally:
            db.close()
        body = json.dumps({"state": "sale", "sig": hotspot_signature(offers, payment)}).encode()
        return self._send(body, 200, "application/json")

    def hotspot_status(self, checkout_id):
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                # Read the row on every poll so a Daraja callback that already
                # landed resolves immediately instead of waiting on stkpushquery.
                row = hotspot_pending_for(cursor, checkout_id)
                if not row:
                    return self._send(b'{"state":"failed","reason":"Unknown or expired payment request."}', 200, "application/json")
                if row["status"] == "paid":
                    try:
                        paid_pending = hotspot_pending_from_row(row)
                        late = issue_hotspot_vouchers(cursor, paid_pending)
                        if late:
                            notify_hotspot_payment_received(cursor, paid_pending, late)
                        if late and row["username"]:
                            cursor.execute(
                                "UPDATE hotspot_vouchers SET status = 'used', used_at = NOW() WHERE id = %s AND status = 'issued'",
                                (late[0]["id"],),
                            )
                        db.commit()
                    except Exception:
                        db.rollback()
                    return self._send(json.dumps(hotspot_paid_result(cursor, row)).encode(), 200, "application/json")
                confirmed = bool(str(row.get("mpesa_code") or "").strip())
                # A failed row with no receipt still gets the query below —
                # the failure callback can be premature, and 'paid' revives it.
                failed = row["status"] == "failed" and not confirmed
                with HOTSPOT_LOCK:
                    pending = HOTSPOT_PENDING.get(checkout_id)
                if not pending:
                    pending = hotspot_pending_from_row(row)
                    with HOTSPOT_LOCK:
                        HOTSPOT_PENDING[checkout_id] = pending
                stale = (datetime.now() - pending["at"]).total_seconds() > 180
                # The callback is unauthenticated, so its receipt is never proof
                # of payment: always confirm with stkpushquery before issuing
                # vouchers or authorizing a device on the router.
                settings = daraja_settings(cursor, pending["client_id"])
                result = None
                queried = False
                if settings:
                    result, queried = stk_query_shared(settings, checkout_id)
                if result is None:
                    # Another poll owns the live query — keep waiting on it.
                    if not queried:
                        return self._send(b'{"state":"pending"}', 200, "application/json")
                    if failed:
                        with HOTSPOT_LOCK:
                            HOTSPOT_PENDING.pop(checkout_id, None)
                        return self._send(b'{"state":"failed","reason":"Payment was declined."}', 200, "application/json")
                    if stale:
                        with HOTSPOT_LOCK:
                            HOTSPOT_PENDING.pop(checkout_id, None)
                        return self._send(b'{"state":"failed","reason":"The prompt expired. Try again."}', 200, "application/json")
                    return self._send(b'{"state":"pending"}', 200, "application/json")
                state, reason = stk_state(result)
                if state != "paid":
                    # Interim query results (premature 1037 etc.) are not final —
                    # the Daraja callback decides failure. Keep waiting until the
                    # prompt expires rather than stranding a still-open prompt.
                    if failed and state == "failed":
                        with HOTSPOT_LOCK:
                            HOTSPOT_PENDING.pop(checkout_id, None)
                        body = {"state": "failed", "reason": reason or "Payment was declined."}
                        return self._send(json.dumps(body).encode(), 200, "application/json")
                    if stale:
                        with HOTSPOT_LOCK:
                            HOTSPOT_PENDING.pop(checkout_id, None)
                        return self._send(b'{"state":"failed","reason":"The prompt expired. Try again."}', 200, "application/json")
                    return self._send(b'{"state":"pending"}', 200, "application/json")
                cursor.execute(
                    "SELECT mpesa_receipt FROM gateway_payments WHERE checkout_id = %s",
                    (checkout_id,),
                )
                receipt = (cursor.fetchone() or {}).get("mpesa_receipt")
                cursor.execute(
                    "UPDATE hotspot_purchases SET status = 'paid', paid_at = NOW(), mpesa_code = COALESCE(%s, mpesa_code) WHERE checkout_id = %s AND status IN ('pending', 'failed')",
                    (receipt, checkout_id),
                )
                db.commit()
                if cursor.rowcount == 0:
                    row = hotspot_pending_for(cursor, checkout_id)
                    if row and row["status"] == "paid":
                        return self._send(json.dumps(hotspot_paid_result(cursor, row)).encode(), 200, "application/json")
                    return self._send(b'{"state":"pending"}', 200, "application/json")
                vouchers = []
                try:
                    vouchers = issue_hotspot_vouchers(cursor, pending)
                    gateway_store.confirm_collection(cursor, checkout_id)
                    if vouchers:
                        notify_hotspot_payment_received(cursor, pending, vouchers)
                    db.commit()
                except Exception:
                    db.rollback()
                with HOTSPOT_LOCK:
                    HOTSPOT_PENDING.pop(checkout_id, None)
                # The router grant waits for the Done click on the receipt
                # screen (/hotspot/connect): authorizing here flips the phone
                # to 'connected' and the OS closes the captive window before
                # the voucher codes are ever seen. The sweep connects anyone
                # whose window died first.
                body = {
                    "state": "paid",
                    "purchase": pending["purchase_id"],
                    "connect": True,
                    "vouchers": [{"code": voucher["code"], "status": voucher["status"]} for voucher in vouchers],
                }
                return self._send(json.dumps(body).encode(), 200, "application/json")
        finally:
            db.close()

    def hotspot_connect(self):
        """Authorize the buying device — called from the thank-you page a few
        seconds after it renders. Holding the grant until the receipt is on
        screen keeps the OS from closing the captive window first."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(min(length, 8192)) or b"{}")
        except (ValueError, OSError):
            return self._send(b'{"error":"Bad request."}', 400, "application/json")
        purchase_id = str(payload.get("purchase") or "").strip()[:36]
        if not purchase_id:
            return self._send(b'{"error":"Which purchase?"}', 400, "application/json")
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                row = hotspot_pending_purchase(cursor, purchase_id)
                if not row or row["status"] != "paid":
                    return self._send(b'{"error":"That purchase is not ready to connect."}', 404, "application/json")
                if row.get("ended_at") or row.get("deleted"):
                    return self._send(b'{"error":"This package has ended. Buy a new one to get back online."}', 410, "application/json")
                if row["username"] and row["authorized"]:
                    login_url = hotspot_login_url(
                        {"login": row.get("login_url"), "orig": row.get("orig_url")},
                        row["username"],
                        row["password"] or "",
                        thankyou_url(purchase_id),
                    )
                    body = {"state": "connected", "purchase": purchase_id}
                    if login_url:
                        body["loginUrl"] = login_url
                    return self._send(json.dumps(body).encode(), 200, "application/json")
                pending = hotspot_pending_from_row(row)
                cursor.execute(
                    """
                    SELECT id, code, username, password, status FROM hotspot_vouchers
                    WHERE purchase_id = %s ORDER BY issued_at, id
                    """,
                    (purchase_id,),
                )
                vouchers = cursor.fetchall()
                try:
                    grant = self.hotspot_authorize(pending, vouchers[0] if vouchers else None)
                except Exception:
                    grant = {"username": "", "password": "", "authorized": False}
                if vouchers and grant.get("online"):
                    cursor.execute(
                        """
                        UPDATE hotspot_vouchers
                        SET status = 'used', used_at = NOW(), redeemed_ip = %s, redeemed_mac = %s
                        WHERE id = %s AND status = 'issued'
                        """,
                        (pending["ip"], pending["mac"], vouchers[0]["id"]),
                    )
                if grant.get("authorized"):
                    cursor.execute(
                        """
                        UPDATE hotspot_purchases
                        SET username = %s, password = %s, authorized = 1
                        WHERE id = %s
                        """,
                        (grant["username"], grant["password"], purchase_id),
                    )
                db.commit()
                if not grant.get("authorized"):
                    return self._send(
                        b'{"state":"failed","error":"Payment was received but the router did not answer - try again, or show this screen to the provider."}',
                        200,
                        "application/json",
                    )
                body = {"state": "connected", "purchase": purchase_id}
                login_url = hotspot_login_url(
                    pending, grant["username"], grant["password"], thankyou_url(purchase_id)
                )
                if login_url:
                    body["loginUrl"] = login_url
                return self._send(json.dumps(body).encode(), 200, "application/json")
        finally:
            db.close()

    def hotspot_redeem(self):
        """Spend an issued hotspot voucher: create its login and connect this device."""
        # Short codes are guessable, so redeem gets a tighter limit than pay.
        if self.throttled("portal-redeem", 6):
            return self._send(b'{"error":"Too many tries - wait a minute."}', 429, "application/json")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(min(length, 8192)) or b"{}")
        except (ValueError, OSError):
            return self._send(b'{"error":"Bad request."}', 400, "application/json")
        code = normalize_voucher_code(payload.get("code"))
        if not code:
            return self._send(b'{"error":"Enter the voucher code."}', 400, "application/json")
        ip = str(payload.get("ip") or "").strip()[:45]
        mac = str(payload.get("mac") or "").strip().upper()[:20]
        db = self.server.connect()
        try:
            with db.cursor() as cursor:
                cursor.execute(
                    f"""
                    SELECT v.id, v.client_id, v.purchase_id, v.device_id, v.package_id, v.code,
                           v.username, v.password, v.seconds, v.status,
                           d.tunnel_ip, d.api_secret,
                           COALESCE(p.download_mbps, c.download_mbps, 0) AS download_mbps,
                           COALESCE(p.upload_mbps, c.upload_mbps, 0) AS upload_mbps,
                           {pppoe_store.HOTSPOT_LIMIT_COLUMNS}
                    FROM hotspot_vouchers v
                    JOIN isp_mikrotik_devices d ON d.id = v.device_id
                    LEFT JOIN isp_packages p ON p.id = v.package_id
                    LEFT JOIN company_packages c ON c.id = p.company_package_id
                    WHERE v.code = %s
                    """,
                    (code,),
                )
                voucher = cursor.fetchone()
                if not voucher:
                    return self._send(b'{"error":"That voucher code was not recognised."}', 404, "application/json")
                if voucher["status"] != "issued":
                    return self._send(b'{"error":"That voucher was already used."}', 400, "application/json")
                if payload.get("check"):
                    # Validation only — the thank-you page lands first, then a
                    # bare call (no 'check') spends the code and connects. The
                    # delay keeps the captive window open for the receipt.
                    return self._send(
                        json.dumps({"state": "redeemed", "purchase": voucher["purchase_id"]}).encode(),
                        200,
                        "application/json",
                    )
                cursor.execute(
                    """
                    UPDATE hotspot_vouchers
                    SET status = 'used', used_at = NOW(), redeemed_ip = %s, redeemed_mac = %s
                    WHERE id = %s AND status = 'issued'
                    """,
                    (ip, mac, voucher["id"]),
                )
                db.commit()
                if cursor.rowcount == 0:
                    return self._send(b'{"error":"That voucher was already used."}', 400, "application/json")
                try:
                    secret = routeros_api.open_password(voucher["api_secret"] or "")
                    profile = f"hs-{str(voucher['package_id'])[:8]}"
                    rate = pppoe_service.burst_limit(
                        voucher["upload_mbps"], voucher["download_mbps"],
                        voucher.get("burst_enabled"), voucher.get("burst_time_seconds"),
                    )
                    cap = pppoe_store.hotspot_native_cap(pppoe_store.hotspot_byte_limits(voucher)) or 0
                    routeros_api.authorize_hotspot_client(
                        voucher["tunnel_ip"],
                        secret,
                        ip,
                        mac,
                        voucher["username"],
                        voucher["password"],
                        profile,
                        rate,
                        1,
                        f"{max(1, int(voucher['seconds'] or 0))}s",
                        limit_bytes=cap,
                    )
                except Exception:
                    cursor.execute(
                        """
                        UPDATE hotspot_vouchers
                        SET status = 'issued', used_at = NULL, redeemed_ip = '', redeemed_mac = ''
                        WHERE id = %s
                        """,
                        (voucher["id"],),
                    )
                    db.commit()
                    return self._send(
                        b'{"error":"The router did not answer - try again in a moment."}',
                        502,
                        "application/json",
                    )
                return self._send(
                    json.dumps({"state": "connected", "purchase": voucher["purchase_id"]}).encode(),
                    200,
                    "application/json",
                )
        finally:
            db.close()


class PortalServer(ThreadingHTTPServer):
    """Refuses to share its port on Windows so a duplicate api.py instance
    fails loudly instead of splitting HTTP and RADIUS across processes. On
    POSIX, SO_REUSEADDR only permits rebinding over TIME_WAIT connections,
    never a second live listener, so restarts do not hit EADDRINUSE."""

    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    request_queue_size = 128
    max_workers = int(os.environ.get("ISP_PORTAL_WORKERS") or 32)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._slots = threading.BoundedSemaphore(self.max_workers)

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address):
        self._slots.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def start(connect):
    if os.name != "nt":
        import radius_server

        radius_server._allow_posix_port(PORTAL_PORT, "tcp")
    server = PortalServer((PORTAL_HOST, PORTAL_PORT), PortalHandler)
    server.connect = connect
    thread = threading.Thread(target=server.serve_forever, name="portal", daemon=True)
    thread.start()
    STATUS["portal"] = "listening"
    print(f"event=portal host={PORTAL_HOST} port={PORTAL_PORT} status=listening", flush=True)
    return server
