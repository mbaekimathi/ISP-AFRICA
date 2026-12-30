import base64
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import socket
import threading
import time
import traceback
import uuid
from collections import deque
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse, urlunparse

import envfile

envfile.load()

import gateway_api
import gateway_callbacks
import gateway_crypto
import gateway_notify
import gateway_settle
import gateway_store
import isp_c2b
import pppoe_service
import pppoe_store
import portal_server
import radius_server
import remote_access
import router_jobs
import routeros_api
import webpush
import wg_host

import pymysql
from pymysql.cursors import DictCursor

HOST = os.environ.get("ISP_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("ISP_API_PORT", "8765"))
DB_NAME = os.environ.get("ISP_DB_NAME", "ISP-DB")
WEB_ROOT = Path(
    os.environ.get("ISP_WEB_ROOT", "").strip()
    or Path(__file__).resolve().parent.parent / "frontend" / "dist"
)
ITERATIONS = 210_000
MAX_BODY = 300_000
SESSION_SECONDS = 12 * 60 * 60
LOCK_SECONDS = 15 * 60
MAX_FAILURES = 5
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
ROLES = {
    "director",
    "supervisor",
    "customer-care",
    "technician",
    "it-support",
    "dispatcher",
    "sales",
}
CLIENT_STAFF_ROLES = {"isp-technician", "isp-customercare", "isp-manager", "isp-sales"}
CLIENT_STAFF_ROLE_LABELS = {
    "isp-technician": "ISP Technician",
    "isp-customercare": "ISP Customer Care",
    "isp-manager": "ISP Manager",
    "isp-sales": "ISP Sales Agent",
}
LOCKS = {}
RATE_HITS = {}
RATE_LOCK = threading.Lock()
TRUSTED_PROXIES = {"127.0.0.1", "::1"}
# Public DNS names only — at least one dot, valid labels, no port. Learned
# callback bases never come from IPs, localhost, or intranet names.
PUBLIC_HOSTNAME = re.compile(
    r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+"
)
RATE_RULES = {
    "auth": (30, 60),
    "api": (240, 60),
    "callback": (120, 60),
    "router-read": (60, 60),
}
AUTH_PATHS = {
    "/api/client/login",
    "/api/employee/login",
    "/api/client/register",
    "/api/employee/register",
}
STARTED_AT = time.time()
REQUEST_TIMES = deque(maxlen=2000)
REQUEST_LOCK = threading.Lock()


def rate_ok(key, limit, window):
    now = time.time()
    cutoff = now - window
    with RATE_LOCK:
        hits = RATE_HITS.setdefault(key, [])
        while hits and hits[0] <= cutoff:
            hits.pop(0)
        if len(hits) >= limit:
            return False
        hits.append(now)
        if len(RATE_HITS) > 20000:
            for stale_key, stale_hits in list(RATE_HITS.items()):
                if not stale_hits or stale_hits[-1] <= cutoff:
                    del RATE_HITS[stale_key]
        return True


def request_ip(handler):
    peer = handler.client_address[0]
    if peer in TRUSTED_PROXIES:
        forwarded = (
            (handler.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            or (handler.headers.get("X-Real-IP") or "").strip()
        )
        if forwarded:
            return forwarded[:45]
    return peer


def clean_package_fields(payload):
    name = str(payload.get("name", "")).strip()
    if not name or len(name) > 80 or any(ord(character) < 32 for character in name):
        raise ApiError(400, "Enter a package name.")
    try:
        price = Decimal(str(payload.get("price", "")).strip())
    except InvalidOperation as error:
        raise ApiError(400, "Enter the price in KSh.") from error
    if price < 0 or price > Decimal("99999999.99") or price.as_tuple().exponent < -2:
        raise ApiError(400, "Enter the price in KSh with up to two decimal places.")
    service_type = package_choice(payload.get("serviceType"), SERVICE_TYPES, "Choose PPPoE or Hotspot.")
    devices = 1
    extra_device = None
    extra_period = None
    if service_type == "hotspot":
        device_mode = str(payload.get("deviceMode") or "").strip()
        if device_mode == "one":
            devices = 1
        elif device_mode == "multiple":
            devices = 0
            extra_device = package_money(
                payload.get("extraDevicePrice"), "Enter the amount charged for each extra device."
            )
            extra_period = package_money(
                payload.get("extraPeriodPrice"), "Enter the amount charged for each extra period."
            )
        else:
            raise ApiError(400, "Choose whether the hotspot package is for one device or multiple devices.")
    else:
        raw_devices = payload.get("simultaneousDevices", payload.get("devices"))
        if raw_devices in (None, ""):
            devices = 0
        else:
            try:
                devices = int(raw_devices)
            except (TypeError, ValueError):
                devices = -1
            if not 0 <= devices <= 50 or (isinstance(raw_devices, float) and devices != raw_devices):
                raise ApiError(400, "Enter a device limit from 1 to 50, or leave devices unlimited.")
    validity_amount, validity_unit = optional_duration(
        payload.get("validityAmount"),
        payload.get("validityUnit"),
        "Enter how long the package stays valid, and choose hours, days, weeks, or months.",
    )
    if validity_amount is None:
        raise ApiError(400, "Enter how long the package stays valid, and choose hours, days, weeks, or months.")
    if devices == 0:
        validity_amount = 1
    download = package_speed(payload.get("downloadMbps"), "download")
    upload = package_speed(payload.get("uploadMbps"), "upload")
    burst_enabled = bool(payload.get("burstEnabled")) and not isinstance(payload.get("burstEnabled"), str)
    burst_seconds = pppoe_service.DEFAULT_BURST_SECONDS
    if burst_enabled:
        raw_seconds = payload.get("burstTimeSeconds")
        if raw_seconds in (None, ""):
            raw_seconds = pppoe_service.DEFAULT_BURST_SECONDS
        try:
            burst_seconds = int(raw_seconds)
        except (TypeError, ValueError):
            burst_seconds = -1
        if not 1 <= burst_seconds <= pppoe_service.MAX_BURST_SECONDS or (
            isinstance(raw_seconds, float) and burst_seconds != raw_seconds
        ):
            raise ApiError(400, "Enter a burst window from 1 to 300 seconds.")
    data_amount, data_unit = optional_data_amount(
        payload.get("dataAllowanceAmount"),
        payload.get("dataAllowanceUnit"),
        "Enter the data allowance and choose MB or GB, or leave both empty.",
    )
    data_action, data_down, data_up = limit_reaction(
        data_amount,
        payload.get("dataAllowanceAction"),
        payload.get("dataThrottleDownloadMbps"),
        payload.get("dataThrottleUploadMbps"),
        download,
        upload,
        "data allowance",
    )
    data_reset_amount, data_reset_unit = limit_reset(
        data_amount,
        payload.get("dataResetAmount"),
        payload.get("dataResetUnit"),
        "data allowance",
    )
    fair_amount, fair_unit = optional_data_amount(
        payload.get("fairUseAmount"),
        payload.get("fairUseUnit"),
        "Enter the fair-use threshold and choose MB or GB.",
    )
    fair_action, fair_down, fair_up = limit_reaction(
        fair_amount,
        payload.get("fairUseAction"),
        payload.get("fairThrottleDownloadMbps"),
        payload.get("fairThrottleUploadMbps"),
        download,
        upload,
        "fair-use threshold",
    )
    fair_reset_amount, fair_reset_unit = limit_reset(
        fair_amount,
        payload.get("fairResetAmount"),
        payload.get("fairResetUnit"),
        "fair-use threshold",
    )
    if fair_action == "throttle":
        policy = f"Throttle to {fair_down}/{fair_up} Mbps"
    elif fair_action == "disconnect":
        policy = "Disconnect"
    else:
        policy = ""
    grace_amount, grace_unit = optional_duration(
        payload.get("graceAmount"),
        payload.get("graceUnit"),
        "Enter the grace period and choose hours, days, weeks, or months, or leave both empty.",
    )
    return {
        "name": name,
        "service_type": service_type,
        "link_kind": package_choice(
            payload.get("linkKind") or "retail",
            LINK_KINDS,
            "Choose a retail or wholesale package.",
        ),
        "price": format(price, ".2f"),
        "billing_model": package_choice(
            payload.get("billingModel"),
            BILLING_MODELS,
            "Choose recurring, prepaid, voucher, or usage-based billing.",
        ),
        "download": download,
        "upload": upload,
        "burst_enabled": 1 if burst_enabled else 0,
        "burst_seconds": burst_seconds,
        "validity_amount": validity_amount,
        "validity_unit": validity_unit,
        "data_amount": data_amount,
        "data_unit": data_unit,
        "data_action": data_action,
        "data_down": data_down,
        "data_up": data_up,
        "data_reset_amount": data_reset_amount,
        "data_reset_unit": data_reset_unit,
        "fair_amount": fair_amount,
        "fair_unit": fair_unit,
        "fair_policy": policy,
        "fair_action": fair_action or None,
        "fair_down": fair_down,
        "fair_up": fair_up,
        "fair_reset_amount": fair_reset_amount,
        "fair_reset_unit": fair_reset_unit,
        "devices": devices,
        "extra_device": extra_device,
        "extra_period": extra_period,
        "grace_amount": grace_amount,
        "grace_unit": grace_unit,
        "status": package_choice(
            payload.get("status"),
            PACKAGE_STATUSES,
            "Choose draft, active, or archived.",
        ),
    }


def limit_reaction(amount, action_value, download, upload, cap_down, cap_up, label):
    action = str(action_value or "").strip()
    if amount:
        if action not in {"throttle", "disconnect"}:
            raise ApiError(400, f"Choose whether to throttle speeds or disconnect the user when they hit the {label}.")
    elif action:
        raise ApiError(400, f"Enter the {label}, or leave what happens empty.")
    else:
        action = ""
    download_speed, upload_speed = throttle_pair(
        download,
        upload,
        cap_down,
        cap_up,
        action == "throttle",
        f"Enter the download and upload speeds to throttle to when the user hits the {label}."
        if action == "throttle"
        else f"Leave the throttle speeds empty unless the {label} throttles the user.",
    )
    return (action or None), download_speed, upload_speed


def throttle_pair(download, upload, cap_down, cap_up, required, message):
    download_text = "" if download is None else str(download).strip()
    upload_text = "" if upload is None else str(upload).strip()
    if not download_text and not upload_text:
        if required:
            raise ApiError(400, message)
        return None, None
    if not required:
        raise ApiError(400, message)
    download_speed = package_speed(download, "throttle download")
    upload_speed = package_speed(upload, "throttle upload")
    if download_speed > cap_down or upload_speed > cap_up:
        raise ApiError(400, "Enter throttle speeds that are no faster than the package speeds.")
    return download_speed, upload_speed


def clean_package_image(value):
    image = str(value or "")
    # New uploads are compressed to ~320×180 on the client; keep the higher
    # ceiling so older 640×360 package art can still be saved on edit.
    if not image.startswith("data:image/jpeg") or ";base64," not in image or len(image) > 200_000:
        raise ApiError(400, "Upload a package image.")
    return image


def optional_package_image(value):
    image = str(value or "").strip()
    if not image:
        return ""
    return clean_package_image(image)


def package_speed(value, label):
    if isinstance(value, bool):
        raise ApiError(400, f"Enter the {label} speed in Mbps.")
    if isinstance(value, float):
        if not value.is_integer():
            raise ApiError(400, f"Enter the {label} speed in Mbps.")
        value = int(value)
    text = str(value).strip()
    if not text.isdigit():
        raise ApiError(400, f"Enter the {label} speed in Mbps.")
    speed = int(text)
    if speed < 1 or speed > 100000:
        raise ApiError(400, f"Enter the {label} speed in Mbps.")
    return speed


def masked_secret(value):
    if not value:
        return ""
    if len(value) <= 4:
        return "••••"
    return "••••" + value[-4:]


def saved_flag(value):
    """Write-only secrets are never returned — only a truthy "Saved" marker."""
    return "••••" if value else ""


def seal_secret(value):
    """New writes use the versioned AES-GCM envelope; older legacy-sealed
    rows keep reading through open_secret below."""
    if not value:
        return value
    return gateway_crypto.seal(str(value))


def open_secret(value):
    """Dual-read for stored secrets: gcm1 envelope → legacy seal → raw.
    A gcm1 blob that fails its integrity check returns "" — never the
    ciphertext — so a tampered value fails loudly instead of authenticating."""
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


def stamp(value):
    if value is None:
        return None
    return value.isoformat(sep=" ") if hasattr(value, "isoformat") else str(value)


def usage_byte_count(value):
    try:
        return max(0, int(str(value or "0").replace(" ", "").split(".")[0] or 0))
    except (TypeError, ValueError):
        return 0


def usage_since_reset(row):
    baseline_rx = int((row or {}).get("baseline_rx") or 0)
    baseline_tx = int((row or {}).get("baseline_tx") or 0)
    last_rx = int((row or {}).get("last_rx") or 0)
    last_tx = int((row or {}).get("last_tx") or 0)
    carried_rx = int((row or {}).get("carried_rx") or 0)
    carried_tx = int((row or {}).get("carried_tx") or 0)
    return {
        "downloadBytes": carried_rx + max(0, last_rx - baseline_rx),
        "uploadBytes": carried_tx + max(0, last_tx - baseline_tx),
    }


def usage_alert_unit_bytes(amount, unit):
    try:
        value = float(amount)
    except (TypeError, ValueError) as error:
        raise ApiError(400, "Enter a usage alert amount.") from error
    if value < 0:
        raise ApiError(400, "Enter a usage alert amount of zero or more.")
    label = str(unit or "GB").strip().upper()
    if label == "TB":
        return int(value * 1024 * 1024 * 1024 * 1024)
    if label == "GB":
        return int(value * 1024 * 1024 * 1024)
    raise ApiError(400, "Choose GB or TB for the usage alert.")


def usage_alert_public(bytes_value):
    amount = int(bytes_value or 0)
    if amount <= 0:
        return None
    tb = 1024 * 1024 * 1024 * 1024
    gb = 1024 * 1024 * 1024
    if amount % tb == 0:
        return {"amount": amount // tb, "unit": "TB", "bytes": amount}
    if amount % gb == 0:
        return {"amount": amount // gb, "unit": "GB", "bytes": amount}
    return {"amount": round(amount / gb, 3), "unit": "GB", "bytes": amount}


def human_usage_bytes(value):
    amount = max(0, int(value or 0))
    if amount < 1024:
        return f"{amount} B"
    if amount < 1024 * 1024:
        return f"{amount / 1024:.1f} KB"
    if amount < 1024 * 1024 * 1024:
        return f"{amount / (1024 * 1024):.1f} MB"
    if amount < 1024 * 1024 * 1024 * 1024:
        return f"{amount / (1024 * 1024 * 1024):.2f} GB"
    return f"{amount / (1024 * 1024 * 1024 * 1024):.2f} TB"


def uplink_cycle_end(started_on, days):
    if not started_on or not days:
        return None
    started = started_on
    if isinstance(started, str):
        try:
            started = datetime.strptime(started[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    if hasattr(started, "date") and not isinstance(started, date):
        started = started.date()
    try:
        return started + timedelta(days=int(days))
    except (TypeError, ValueError, OverflowError):
        return None


def public_usage_row(row):
    totals = usage_since_reset(row)
    return {
        "downloadBytes": totals["downloadBytes"],
        "uploadBytes": totals["uploadBytes"],
        "totalBytes": totals["downloadBytes"] + totals["uploadBytes"],
        "dayDownloadBytes": int((row or {}).get("day_rx") or 0),
        "dayUploadBytes": int((row or {}).get("day_tx") or 0),
        "monthDownloadBytes": int((row or {}).get("month_rx") or 0),
        "monthUploadBytes": int((row or {}).get("month_tx") or 0),
        "dailyAlert": usage_alert_public((row or {}).get("daily_alert_bytes")),
        "monthlyAlert": usage_alert_public((row or {}).get("monthly_alert_bytes")),
        "resetAt": stamp((row or {}).get("reset_at")),
        "updatedAt": stamp((row or {}).get("updated_at")),
    }


def jsonable(value):
    """json.dumps fallback for DB-native types — datetimes get the same
    'YYYY-MM-DD HH:MM:SS' stamp the hand-rolled serializers emit, and
    Decimals keep their plain decimal string form."""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def keep_or_clean(value, existing, message, minimum, maximum):
    text = str(value or "").strip()
    if not text or text.startswith("••••"):
        if existing:
            return existing
        raise ApiError(400, message)
    if any(ord(character) < 32 for character in text) or len(text) < minimum or len(text) > maximum:
        raise ApiError(400, message)
    return text


def keep_optional_secret(value, existing, message, minimum, maximum):
    text = str(value or "").strip()
    if not text or text.startswith("••••"):
        return existing or ""
    if any(ord(character) < 32 for character in text) or len(text) < minimum or len(text) > maximum:
        raise ApiError(400, message)
    return text


def optional_url(value, message):
    text = str(value or "").strip()
    if not text:
        return ""
    if (
        len(text) > 255
        or any(ord(character) < 32 or character.isspace() for character in text)
        or not (text.startswith("https://") or text.startswith("http://"))
    ):
        raise ApiError(400, message)
    return text


def optional_text(value, message, maximum=128):
    text = str(value or "").strip()
    if len(text) > maximum or any(ord(character) < 32 for character in text):
        raise ApiError(400, message)
    return text


def clean_certificate(value, existing):
    """The Safaricom public cert is a PEM block — newlines are required, so
    the usual no-control-char secret rule does not apply. Blank keeps the
    saved one; it is a public key, so it is stored as plain text."""
    text = str(value or "").strip()
    if not text or text.startswith("••••"):
        return existing or ""
    if len(text) > 16384 or "-----BEGIN CERTIFICATE-----" not in text:
        raise ApiError(400, "Paste the Safaricom public certificate PEM for this environment.")
    try:
        from cryptography import x509

        x509.load_pem_x509_certificate(text.encode())
    except (ValueError, TypeError) as error:
        raise ApiError(400, "That file is not a valid PEM X.509 certificate.") from error
    return text


def env_certificate(environment):
    """Server-level cert fallback for an environment — a PEM path or inline
    PEM in ISP_DARAJA_CERT_SANDBOX / ISP_DARAJA_CERT_LIVE."""
    env = "LIVE" if environment == "live" else "SANDBOX"
    return (os.environ.get(f"ISP_DARAJA_CERT_{env}") or "").strip()


def certificate_available(environment):
    """True when daraja_client can resolve a Safaricom cert for payouts at
    call time — env var (path or inline PEM), else the built-in PEM shipped
    under database/certs/ that _cert_pem falls back to."""
    if env_certificate(environment):
        return True
    import daraja_client

    path = daraja_client.BUILTIN_CERT_FILES.get(str(environment or ""))
    return bool(path and os.path.isfile(path))


def daraja_checklist(row, callback_base=""):
    """Everything the pooled gateway still needs — presence only, never
    values. 'ok' flags let the page list what is missing."""
    return [
        {"key": "environment", "label": "Environment (sandbox/live)", "ok": bool(row.get("environment"))},
        {"key": "accountType", "label": "Account type (paybill/till)", "ok": bool(row.get("account_type"))},
        {"key": "shortCode", "label": "Business short code", "ok": bool(row.get("short_code"))},
        {"key": "consumerKey", "label": "Consumer key", "ok": bool(row.get("consumer_key"))},
        {"key": "consumerSecret", "label": "Consumer secret", "ok": bool(open_secret(row.get("consumer_secret")))},
        {"key": "passkey", "label": "Passkey", "ok": bool(open_secret(row.get("passkey")))},
        {"key": "initiatorName", "label": "Initiator name — for payouts", "ok": bool(row.get("initiator_name"))},
        {"key": "initiatorPassword", "label": "Initiator password — for payouts", "ok": bool(row.get("initiator_password_enc"))},
        {
            "key": "certificate",
            "label": "Safaricom certificate — for payouts",
            "ok": bool(row.get("certificate") or certificate_available(row.get("environment"))),
        },
        {"key": "callbackBase", "label": "Public callback address", "ok": bool(callback_base)},
    ]


def clean_daraja(payload, existing):
    environment = str(payload.get("environment", "")).strip()
    account_type = str(payload.get("accountType", "")).strip()
    if environment not in {"sandbox", "live"}:
        raise ApiError(400, "Choose the Daraja environment.")
    if account_type not in {"paybill", "till"}:
        raise ApiError(400, "Choose a Paybill or Till number.")
    short_code = str(payload.get("shortCode", "")).strip()
    if not short_code.isdigit() or not 5 <= len(short_code) <= 10:
        raise ApiError(400, "Enter the business short code.")
    previous = existing or {}
    return {
        "environment": environment,
        "account_type": account_type,
        "short_code": short_code,
        "consumer_key": keep_or_clean(
            payload.get("consumerKey"),
            previous.get("consumer_key"),
            "Enter the Daraja consumer key.",
            8,
            128,
        ),
        "consumer_secret": keep_or_clean(
            payload.get("consumerSecret"),
            previous.get("consumer_secret"),
            "Enter the Daraja consumer secret.",
            8,
            128,
        ),
        "passkey": keep_or_clean(
            payload.get("passkey"),
            previous.get("passkey"),
            "Enter the Daraja passkey.",
            8,
            255,
        ),
        "callback_url": optional_url(
            payload.get("callbackUrl"), "Enter a callback URL that starts with http:// or https://."
        ),
        "confirmation_url": optional_url(
            payload.get("confirmationUrl"), "Enter a confirmation URL that starts with http:// or https://."
        ),
        "validation_url": optional_url(
            payload.get("validationUrl"), "Enter a validation URL that starts with http:// or https://."
        ),
        "initiator_name": optional_text(payload.get("initiatorName"), "Enter the Daraja initiator name."),
        "security_credential": keep_optional_secret(
            payload.get("securityCredential"),
            previous.get("security_credential"),
            "Enter the Daraja security credential.",
            8,
            2048,
        ),
    }


def clean_endpoint(value):
    text = str(value or "").strip()
    if (
        len(text) < 12
        or len(text) > 255
        or any(ord(character) < 32 or character.isspace() for character in text)
        or not (text.startswith("https://") or text.startswith("http://"))
    ):
        raise ApiError(400, "Enter an API endpoint that starts with http:// or https://.")
    return text


def daraja_oauth_probe(environment, consumer_key, consumer_secret):
    """Cheapest proof Daraja credentials work — one OAuth round-trip."""
    import base64
    import http.client
    import urllib.error
    import urllib.request

    host = "https://api.safaricom.co.ke" if environment == "live" else "https://sandbox.safaricom.co.ke"
    request = urllib.request.Request(
        f"{host}/oauth/v1/generate?grant_type=client_credentials",
        headers={"Authorization": "Basic " + base64.b64encode(f"{consumer_key}:{consumer_secret}".encode()).decode()},
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            body = json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = str(json.loads(error.read().decode() or "{}").get("errorMessage") or "").strip()
        except (ValueError, OSError, http.client.HTTPException):
            detail = ""
        suffix = f": {detail}" if detail else ""
        if error.code in (400, 401, 403):
            return {"connected": False, "reason": f"Daraja rejected the credentials ({error.code}{suffix}). Check the consumer key, secret, and environment."}
        return {"connected": False, "reason": f"Daraja answered with an error ({error.code}{suffix}). Try again shortly."}
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as error:
        return {"connected": False, "reason": f"Daraja could not be reached: {getattr(error, 'reason', error)}."}
    if body.get("access_token"):
        return {"connected": True, "reason": ""}
    return {"connected": False, "reason": "Daraja answered but returned no access token."}


def gateway_precheck(cursor):
    """Client-facing preflight before opting into the company gateway —
    booleans and plain-language reasons only, never secrets."""
    cursor.execute(
        """
        SELECT environment, consumer_key, consumer_secret, passkey,
               initiator_name, initiator_password_enc, certificate, kill_switch
        FROM company_daraja_settings WHERE id = 1
        """
    )
    row = cursor.fetchone() or {}
    checks = []

    configured = bool(row.get("consumer_key") and row.get("consumer_secret"))
    checks.append({
        "key": "credentials",
        "ok": configured,
        "detail": "Company M-Pesa credentials are saved."
        if configured else "The company has not saved its M-Pesa credentials yet.",
    })

    if configured:
        probe = daraja_oauth_probe(
            row.get("environment") or "sandbox",
            row["consumer_key"],
            open_secret(row["consumer_secret"]),
        )
        checks.append({
            "key": "daraja",
            "ok": probe["connected"],
            "detail": "Daraja accepts the company credentials." if probe["connected"] else probe["reason"],
        })
    else:
        checks.append({"key": "daraja", "ok": False, "detail": "Skipped — no credentials to test."})

    callbacks_ready = bool(
        gateway_store.public_base(cursor)
        and gateway_store.callback_secret(cursor)
    )
    checks.append({
        "key": "callbacks",
        "ok": callbacks_ready,
        "detail": "Payment callbacks are registered."
        if callbacks_ready else "The callback address is not configured on the server yet.",
    })

    payouts_ready = bool(
        row.get("initiator_name")
        and row.get("initiator_password_enc")
        and (row.get("certificate") or certificate_available(row.get("environment")))
    )
    checks.append({
        "key": "payouts",
        "ok": payouts_ready,
        "detail": "Payout credentials are set — money can be disbursed to you."
        if payouts_ready else "The company has not set up payout credentials (initiator and certificate) yet.",
    })

    checks.append({
        "key": "gateway",
        "ok": not row.get("kill_switch"),
        "detail": "The gateway is accepting payments."
        if not row.get("kill_switch") else "The company gateway is paused — try again later.",
    })

    return {"ok": all(check["ok"] for check in checks), "checks": checks}


# Cloudflare fronts several SMS gateways and bans script clients outright
# (Error 1010) — every outbound call needs a real browser signature.
HTTP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

SMS_PROVIDERS = ("africastalking", "twilio", "blessedtexts", "custom")

SMS_PROVIDER_ENDPOINTS = {
    "africastalking": "https://api.africastalking.com/version1/messaging",
    "twilio": "https://api.twilio.com",
    "blessedtexts": "https://api.blessedtexts.com/api/sms/v1/sendsms",
}

SMS_PROVIDER_LABELS = {
    "africastalking": "Africa's Talking",
    "twilio": "Twilio",
    "blessedtexts": "BlessedTexts",
    "custom": "Custom HTTP",
}


def clean_sms_provider(value, endpoint=""):
    compact = "".join(character for character in str(value or "").strip().lower() if character.isalnum())
    aliases = {
        "africastalking": "africastalking",
        "twilio": "twilio",
        "blessedtexts": "blessedtexts",
        "blessedtext": "blessedtexts",
        "custom": "custom",
        "customhttp": "custom",
    }
    provider = aliases.get(compact)
    if provider in SMS_PROVIDERS:
        return provider
    host = (endpoint or "").lower()
    if "africastalking" in host:
        return "africastalking"
    if "twilio.com" in host:
        return "twilio"
    if "blessedtexts" in host:
        return "blessedtexts"
    return "custom"


def clean_communication_sender(channel, value):
    text = str(value or "").strip()
    if channel == "sms":
        if not 3 <= len(text) <= 32 or not all(
            character.isalnum() or character in "-_" for character in text
        ):
            raise ApiError(400, "Enter an SMS sender ID.")
        return text
    if channel == "whatsapp":
        if not text.isdigit() or not 6 <= len(text) <= 32:
            raise ApiError(400, "Enter the WhatsApp phone number ID.")
        return text
    if len(text) > 120 or any(character.isspace() or ord(character) < 32 for character in text):
        raise ApiError(400, "Enter the from email address.")
    local, separator, domain = text.partition("@")
    if not separator or not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        raise ApiError(400, "Enter the from email address.")
    return text


def clean_smtp_host(value):
    text = str(value or "").strip().lower()
    if (
        not text
        or len(text) > 253
        or "." not in text
        or any(ord(character) < 32 or character.isspace() for character in text)
        or not all(character.isalnum() or character in ".-_" for character in text)
    ):
        raise ApiError(400, "Enter the SMTP host, e.g. mail.example.com.")
    return text


def clean_smtp_port(value, fallback):
    text = str(value or "").strip()
    if not text:
        return fallback or 587
    if not text.isdigit() or not 1 <= int(text) <= 65535:
        raise ApiError(400, "Enter the SMTP port — 587 for TLS or 465 for SSL.")
    return int(text)


def clean_optional_digits(value, message):
    text = str(value or "").strip()
    if text and (not text.isdigit() or not 6 <= len(text) <= 32):
        raise ApiError(400, message)
    return text


def communication_details(raw):
    try:
        parsed = json.loads(raw or "")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def clean_communication(payload, existing):
    channel = str(payload.get("channel", "")).strip()
    if channel not in {"sms", "whatsapp", "email"}:
        raise ApiError(400, "Choose the SMS, WhatsApp, or email API.")
    previous = existing or {}
    previous_details = communication_details(previous.get("details"))
    secret_label = {
        "sms": "Enter the API key / username.",
        "whatsapp": "Enter the WhatsApp access token.",
        "email": "Enter the SMTP password.",
    }[channel]
    fields = {
        "channel": channel,
        "api_key": keep_or_clean(
            payload.get("apiKey"),
            previous.get("api_key"),
            secret_label,
            3 if channel == "sms" else 8,
            255,
        ),
    }
    details = {"enabled": bool(payload.get("enabled", previous_details.get("enabled", True)))}
    if channel == "email":
        fields["endpoint"] = clean_smtp_host(payload.get("endpoint"))
        details["port"] = clean_smtp_port(payload.get("port"), previous_details.get("port"))
        details["username"] = optional_text(payload.get("username"), "Enter the SMTP username.", 160)
        details["fromName"] = optional_text(payload.get("fromName"), "Enter the from name.", 80)
        details["useTls"] = bool(payload.get("useTls", previous_details.get("useTls", True)))
        fields["sender"] = clean_communication_sender(channel, payload.get("sender") or details["username"])
    elif channel == "whatsapp":
        fields["endpoint"] = clean_endpoint(payload.get("endpoint"))
        fields["sender"] = clean_communication_sender(channel, payload.get("sender"))
        details["apiVersion"] = optional_text(payload.get("apiVersion"), "Enter the WhatsApp API version.", 20)
        details["businessAccountId"] = clean_optional_digits(
            payload.get("businessAccountId"), "Enter the WhatsApp business account ID."
        )
    else:
        provider = clean_sms_provider(payload.get("provider"), payload.get("endpoint") or previous.get("endpoint"))
        details["provider"] = provider
        endpoint = str(payload.get("endpoint") or "").strip() or SMS_PROVIDER_ENDPOINTS.get(provider, "")
        fields["endpoint"] = clean_endpoint(endpoint)
        fields["sender"] = clean_communication_sender(channel, payload.get("sender"))
        # API KEY / USERNAME is the primary credential; API SECRET is optional
        # except for Africa's Talking and Twilio, where the secret is required.
        details["username"] = optional_text(
            payload.get("username"), "Enter the SMS API username or account ID.", 120
        )
        previous_secret = open_secret(previous_details.get("apiSecret") or "")
        requires_secret = provider in {"africastalking", "twilio"}
        if requires_secret:
            secret = keep_or_clean(
                payload.get("apiSecret"),
                previous_secret,
                "Enter the API secret / auth token.",
                8,
                255,
            )
        else:
            secret = keep_optional_secret(
                payload.get("apiSecret"),
                previous_secret,
                "Enter the API secret / auth token.",
                8,
                255,
            )
        details["apiSecret"] = seal_secret(secret) if secret else ""
    fields["details"] = json.dumps(details)
    return fields


def public_communication(row):
    if not row:
        return None
    details = communication_details(row.get("details"))
    channel = str(row.get("channel") or "")
    provider = ""
    api_secret = ""
    if channel == "sms" or details.get("provider"):
        provider = clean_sms_provider(details.get("provider"), row.get("endpoint"))
        api_secret = open_secret(details.get("apiSecret") or "")
    return {
        "enabled": bool(details.get("enabled", True)),
        "endpoint": row["endpoint"],
        "sender": row["sender"],
        "apiKey": masked_secret(row["api_key"]),
        "apiSecret": masked_secret(api_secret) if api_secret else "",
        "provider": provider,
        "username": details.get("username") or "",
        "port": details.get("port") or "",
        "fromName": details.get("fromName") or "",
        "useTls": bool(details.get("useTls", True)),
        "apiVersion": details.get("apiVersion") or "",
        "businessAccountId": details.get("businessAccountId") or "",
    }


def probe_endpoint(endpoint, headers=None, reject_codes=()):
    import ipaddress
    import urllib.error
    import urllib.request

    text = str(endpoint or "").strip()
    if not text:
        return {"connected": False, "reason": "Save the API endpoint first."}
    host = urlparse(text).hostname or ""
    try:
        address = ipaddress.ip_address(socket.gethostbyname(host))
    except (OSError, ValueError):
        return {"connected": False, "reason": "The API endpoint host could not be resolved."}
    if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified:
        return {"connected": False, "reason": "The API endpoint must be a public or LAN host."}
    request = urllib.request.Request(
        text,
        headers={"User-Agent": HTTP_USER_AGENT, **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            code = response.status
    except urllib.error.HTTPError as error:
        if error.code in reject_codes:
            return {
                "connected": False,
                "reason": f"The API rejected the saved credentials or sender ID (HTTP {error.code}).",
            }
        return {"connected": True, "reason": f"The API endpoint answered with HTTP {error.code}."}
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"connected": False, "reason": f"The API endpoint could not be reached: {getattr(error, 'reason', error)}."}
    return {"connected": True, "reason": f"The API endpoint answered with HTTP {code}."}


def probe_smtp(host, port, username, password, use_tls):
    import ipaddress
    import smtplib

    host = str(host or "").strip()
    if not host:
        return {"connected": False, "reason": "Save the SMTP host first."}
    try:
        address = ipaddress.ip_address(socket.gethostbyname(host))
    except (OSError, ValueError):
        return {"connected": False, "reason": "The SMTP host could not be resolved."}
    if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified:
        return {"connected": False, "reason": "The SMTP host must be a public or LAN host."}
    port = int(port or 465)
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=8)
        else:
            server = smtplib.SMTP(host, port, timeout=8)
    except (OSError, smtplib.SMTPException) as error:
        return {"connected": False, "reason": f"The SMTP server could not be reached: {error}."}
    try:
        server.ehlo()
        if use_tls and port != 465:
            try:
                server.starttls()
                server.ehlo()
            except (OSError, smtplib.SMTPException) as error:
                return {"connected": False, "reason": f"The SMTP server refused STARTTLS: {error}."}
        if not username and not password:
            return {"connected": True, "reason": "The SMTP server answered."}
        try:
            server.login(username or "", password or "")
        except smtplib.SMTPAuthenticationError:
            return {"connected": False, "reason": "The SMTP server rejected the username or password."}
        except smtplib.SMTPException as error:
            return {"connected": False, "reason": f"SMTP login failed: {error}."}
        return {"connected": True, "reason": "SMTP login succeeded."}
    finally:
        try:
            server.quit()
        except (OSError, smtplib.SMTPException):
            pass


def probe_communication(channel, row):
    row = row or {}
    details = communication_details(row.get("details"))
    if channel == "email":
        return probe_smtp(
            row.get("endpoint"),
            details.get("port"),
            details.get("username") or row.get("sender") or "",
            open_secret(row.get("api_key") or ""),
            bool(details.get("useTls", True)),
        )
    if channel == "whatsapp":
        endpoint = str(row.get("endpoint") or "").strip()
        token = open_secret(row.get("api_key") or "")
        version = str(details.get("apiVersion") or "").strip()
        sender = str(row.get("sender") or "").strip()
        if version and sender and endpoint:
            target = f"{endpoint.rstrip('/')}/{version}/{sender}"
            return probe_endpoint(
                target,
                headers={"Authorization": f"Bearer {token}"} if token else None,
                reject_codes=(400, 401, 403),
            )
        return probe_endpoint(endpoint)
    provider = clean_sms_provider(details.get("provider"), row.get("endpoint"))
    result = probe_endpoint(sms_send_target(provider, row.get("endpoint")))
    if channel == "sms" and result.get("connected"):
        label = SMS_PROVIDER_LABELS.get(provider, "SMS")
        sender = str(row.get("sender") or "").strip()
        result["reason"] = f"{label} — sender ID {sender}." if sender else f"{label} endpoint answered."
        balance = sms_credit_balance(row, provider)
        if balance.get("credits"):
            result["credits"] = balance["credits"]
            result["creditUnits"] = balance.get("units") or "sms"
    return result


def sms_destination(phone):
    normalized = pppoe_service.normalize_phone(phone) or "".join(
        character for character in str(phone or "") if character.isdigit()
    )
    if not normalized:
        return ""
    return normalized if normalized.startswith("254") else normalized


def load_active_channel(cursor, client_id, channel):
    """Resolve the SMS/WhatsApp/email gateway this ISP account currently uses."""
    cursor.execute(
        "SELECT mode FROM isp_communication_preferences WHERE client_id = %s AND channel = %s",
        (client_id, channel),
    )
    mode = ((cursor.fetchone() or {}).get("mode") or "own").strip()
    if mode == "company":
        cursor.execute(
            "SELECT channel, endpoint, sender, api_key, details FROM company_communication_settings WHERE channel = %s",
            (channel,),
        )
        row = cursor.fetchone()
    else:
        cursor.execute(
            """
            SELECT channel, endpoint, sender, api_key, details
            FROM isp_communication_settings
            WHERE client_id = %s AND channel = %s
            """,
            (client_id, channel),
        )
        row = cursor.fetchone()
        if not row:
            cursor.execute(
                "SELECT channel, endpoint, sender, api_key, details FROM company_communication_settings WHERE channel = %s",
                (channel,),
            )
            row = cursor.fetchone()
            mode = "company" if row else mode
    return mode, row


def load_active_sms(cursor, client_id):
    """Resolve the SMS gateway this ISP account currently uses (own or company)."""
    return load_active_channel(cursor, client_id, "sms")


def load_active_email(cursor, client_id):
    """Resolve the SMTP settings this ISP account currently uses (own or company)."""
    return load_active_channel(cursor, client_id, "email")


def send_email(row, to_address, subject, text_body, html_body=""):
    """Deliver one email through the saved company/ISP SMTP settings."""
    import smtplib
    from email.message import EmailMessage

    row = row or {}
    details = communication_details(row.get("details"))
    if details.get("enabled") is False:
        return {"ok": False, "reason": "The email channel is turned off."}
    host = str(row.get("endpoint") or "").strip()
    sender = str(row.get("sender") or "").strip()
    password = open_secret(row.get("api_key") or "")
    username = str(details.get("username") or sender or "").strip()
    from_name = str(details.get("fromName") or "ISP CENTRIC").strip() or "ISP CENTRIC"
    port = int(details.get("port") or 465)
    use_tls = bool(details.get("useTls", True))
    to_address = str(to_address or "").strip()
    subject = str(subject or "").strip()
    text_body = str(text_body or "").strip()
    if not host:
        return {"ok": False, "reason": "Save an SMTP host in Communications → Email first."}
    if not sender:
        return {"ok": False, "reason": "Save the from email address in Communications → Email first."}
    if not to_address or "@" not in to_address:
        return {"ok": False, "reason": "That account has no valid email address."}
    if not subject or not text_body:
        return {"ok": False, "reason": "The confirmation email could not be composed."}

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = f"{from_name} <{sender}>"
    message["To"] = to_address
    message.set_content(text_body)
    if html_body:
        message.add_alternative(html_body, subtype="html")

    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=20)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
    except (OSError, smtplib.SMTPException) as error:
        return {"ok": False, "reason": f"The SMTP server could not be reached: {error}."}
    try:
        server.ehlo()
        if use_tls and port != 465:
            server.starttls()
            server.ehlo()
        if username or password:
            server.login(username or "", password or "")
        server.send_message(message)
        return {"ok": True}
    except smtplib.SMTPAuthenticationError:
        return {"ok": False, "reason": "The SMTP server rejected the username or password."}
    except smtplib.SMTPException as error:
        return {"ok": False, "reason": f"The confirmation email could not be sent: {error}."}
    finally:
        try:
            server.quit()
        except (OSError, smtplib.SMTPException):
            pass


def mikrotik_action_token_hash(raw_token):
    return hashlib.sha256(str(raw_token or "").encode("utf-8")).hexdigest()


def sms_send_target(provider, endpoint):
    """BlessedTexts only accepts the /sendsms route — rows saved against the
    old preset keep the bare /api/sms/v1 base URL, which the API 404s."""
    target = str(endpoint or "").strip()
    if provider != "blessedtexts" or not target:
        return target
    parsed = urlparse(target)
    path = parsed.path.rstrip("/")
    if not path.endswith("/sendsms"):
        target = urlunparse(parsed._replace(path=f"{path}/sendsms" if path else "/api/sms/v1/sendsms"))
    return target


def sms_credit_target(provider, endpoint):
    """Balance-check URL derived from the saved send endpoint — BlessedTexts
    serves /credit-balance on the same /api/sms/v1 base as /sendsms, and
    Africa's Talking serves /version1/user beside /version1/messaging."""
    target = str(endpoint or "").strip()
    if not target:
        return ""
    if provider == "blessedtexts":
        parsed = urlparse(sms_send_target(provider, target))
        path = parsed.path.rstrip("/")
        if path.endswith("/sendsms"):
            path = f"{path[:-len('/sendsms')]}/credit-balance"
        elif not path.endswith("/credit-balance"):
            path = f"{path}/credit-balance" if path else "/api/sms/v1/credit-balance"
        return urlunparse(parsed._replace(path=path, query=""))
    if provider == "africastalking":
        parsed = urlparse(target)
        path = parsed.path.rstrip("/")
        if path.endswith("/messaging"):
            path = f"{path[:-len('/messaging')]}/user"
        elif not path.endswith("/user"):
            path = "/version1/user"
        return urlunparse(parsed._replace(path=path, query=""))
    return ""


def sms_credit_value(payload):
    """Pull a credit/balance figure out of a provider JSON body — the platform
    behind BlessedTexts answers [{"status": "200", "balance": "200"}],
    Africa's Talking {"UserData": {"balance": "KES 1,522.00"}}, and Twilio
    {"balance": "16.11", "currency": "USD"}."""
    if isinstance(payload, list):
        payload = payload[0] if payload else None
    if not isinstance(payload, dict):
        return ""
    currency = str(payload.get("currency") or "").strip()
    for key in ("balance", "credit_balance", "creditBalance", "sms_balance", "credits", "units"):
        value = payload.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            text = f"{value:g}"
        elif isinstance(value, str):
            text = value.strip()
        else:
            continue
        if text:
            return f"{text} {currency}" if currency and currency not in text else text
    for key in ("data", "UserData"):
        found = sms_credit_value(payload.get(key))
        if found:
            return found
    return ""


def sms_credit_balance(row, provider):
    """Ask the saved SMS provider for the remaining credit — best effort, so a
    failed balance call never turns into a failed connection test."""
    import urllib.error
    import urllib.parse
    import urllib.request

    row = row or {}
    details = communication_details(row.get("details"))
    api_key = open_secret(row.get("api_key") or "")
    api_secret = open_secret(details.get("apiSecret") or "")
    username = str(details.get("username") or "").strip()
    empty = {"ok": False, "credits": None, "units": None}
    if not api_key:
        return empty
    units = None
    try:
        if provider == "africastalking":
            at_user = username or api_key
            at_key = api_secret or (api_key if username else "")
            target = sms_credit_target(provider, row.get("endpoint"))
            if not at_key or not target:
                return empty
            joiner = "&" if "?" in target else "?"
            request = urllib.request.Request(
                f"{target}{joiner}{urllib.parse.urlencode({'username': at_user})}",
                headers={
                    "Accept": "application/json",
                    "apiKey": at_key,
                    "User-Agent": HTTP_USER_AGENT,
                },
            )
            units = "money"
        elif provider == "twilio":
            request = urllib.request.Request(
                f"https://api.twilio.com/2010-04-01/Accounts/{api_key}/Balance.json",
                headers={
                    "Accept": "application/json",
                    "Authorization": "Basic "
                    + base64.b64encode(f"{api_key}:{api_secret or username}".encode()).decode(),
                    "User-Agent": HTTP_USER_AGENT,
                },
            )
            units = "money"
        elif provider == "blessedtexts":
            target = sms_credit_target(provider, row.get("endpoint"))
            if not target:
                return empty
            body = json.dumps(
                {"api_key": api_key, "apiKey": api_key, "username": username or api_key}
            ).encode()
            request = urllib.request.Request(
                target,
                data=body,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": HTTP_USER_AGENT,
                },
                method="POST",
            )
            units = "sms"
        else:
            return empty
        with urllib.request.urlopen(request, timeout=8) as response:
            payload = response.read(4000)
        credits = sms_credit_value(json.loads(payload.decode("utf-8", errors="replace")))
        return {"ok": bool(credits), "credits": credits or None, "units": units if credits else None}
    except (urllib.error.URLError, OSError, ValueError):
        return empty


def send_sms(row, phone, message):
    """Deliver one SMS through the saved company/ISP SMS gateway settings."""
    import urllib.error
    import urllib.parse
    import urllib.request

    row = row or {}
    details = communication_details(row.get("details"))
    if details.get("enabled") is False:
        return {"ok": False, "reason": "The SMS channel is turned off."}
    endpoint = str(row.get("endpoint") or "").strip()
    sender = str(row.get("sender") or "").strip()
    api_key = open_secret(row.get("api_key") or "")
    api_secret = open_secret(details.get("apiSecret") or "")
    username = str(details.get("username") or "").strip()
    provider = clean_sms_provider(details.get("provider"), endpoint)
    to = sms_destination(phone)
    text = str(message or "").strip()
    if not endpoint:
        return {"ok": False, "reason": "Save an SMS API endpoint first."}
    if not api_key:
        return {"ok": False, "reason": "Save the SMS API key / username first."}
    if not to:
        return {"ok": False, "reason": "That client has no valid phone number."}
    if not text:
        return {"ok": False, "reason": "Enter a message to send."}

    try:
        if provider == "africastalking":
            # New form: API KEY/USERNAME = AT username, SECRET = AT apiKey.
            # Older rows may still keep username in details.username and the key in api_key.
            at_user = username or api_key
            at_key = api_secret or (api_key if username else "")
            if not at_key:
                return {"ok": False, "reason": "Save the Africa's Talking API key in the secret field."}
            form = urllib.parse.urlencode(
                {
                    "username": at_user,
                    "to": f"+{to}" if not to.startswith("+") else to,
                    "message": text,
                    **({"from": sender} if sender else {}),
                }
            ).encode()
            request = urllib.request.Request(
                endpoint,
                data=form,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": HTTP_USER_AGENT,
                    "apiKey": at_key,
                },
                method="POST",
            )
        elif provider == "twilio":
            account = api_key
            auth = api_secret or username
            target = endpoint.rstrip("/")
            if "Accounts" not in target:
                target = f"https://api.twilio.com/2010-04-01/Accounts/{account}/Messages.json"
            form = urllib.parse.urlencode(
                {
                    "To": f"+{to}" if not to.startswith("+") else to,
                    "From": sender,
                    "Body": text,
                }
            ).encode()
            request = urllib.request.Request(
                target,
                data=form,
                headers={
                    "Authorization": "Basic "
                    + base64.b64encode(f"{account}:{auth}".encode()).decode(),
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": HTTP_USER_AGENT,
                },
                method="POST",
            )
        else:
            # BlessedTexts and Custom HTTP — JSON body with common field names.
            body = json.dumps(
                {
                    "api_key": api_key,
                    "apiKey": api_key,
                    "username": username or api_key,
                    "sender": sender,
                    "sender_id": sender,
                    "to": to,
                    "phone": to,
                    "message": text,
                    "msg": text,
                    **({"api_secret": api_secret} if api_secret else {}),
                }
            ).encode()
            request = urllib.request.Request(
                sms_send_target(provider, endpoint),
                data=body,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": HTTP_USER_AGENT,
                },
                method="POST",
            )
        with urllib.request.urlopen(request, timeout=20) as response:
            code = response.status
            payload = response.read(4000)
        if provider == "blessedtexts":
            try:
                report = json.loads(payload.decode("utf-8", errors="replace"))
            except ValueError:
                report = None
            if isinstance(report, list):
                report = report[0] if report else None
            if isinstance(report, dict) and str(report.get("status_code") or ""):
                if str(report.get("status_code")) == "1000":
                    return {"ok": True, "reason": f"Sent (HTTP {code})."}
                return {
                    "ok": False,
                    "reason": str(
                        report.get("status_desc")
                        or f"BlessedTexts error {report.get('status_code')}."
                    ),
                }
        if code >= 400:
            return {"ok": False, "reason": f"The SMS API returned HTTP {code}."}
        return {"ok": True, "reason": f"Sent (HTTP {code})."}
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8", errors="replace")[:180]
        except Exception:
            detail = ""
        return {
            "ok": False,
            "reason": f"The SMS API rejected the message (HTTP {error.code}).{(' ' + detail) if detail else ''}",
        }
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"ok": False, "reason": f"The SMS API could not be reached: {getattr(error, 'reason', error)}."}


def send_whatsapp(row, phone, message):
    """Deliver one WhatsApp text through the saved Meta Cloud API settings.
    Free-form text only reaches numbers inside the 24-hour customer-service
    window — outside it Meta expects an approved template and rejects."""
    import urllib.error
    import urllib.request

    row = row or {}
    details = communication_details(row.get("details"))
    if details.get("enabled") is False:
        return {"ok": False, "reason": "The WhatsApp channel is turned off."}
    endpoint = str(row.get("endpoint") or "").strip().rstrip("/")
    token = open_secret(row.get("api_key") or "")
    version = str(details.get("apiVersion") or "").strip().strip("/")
    sender = str(row.get("sender") or "").strip()
    to = sms_destination(phone)
    text = str(message or "").strip()
    if not endpoint:
        return {"ok": False, "reason": "Save the WhatsApp API endpoint first."}
    if not token:
        return {"ok": False, "reason": "Save the WhatsApp access token first."}
    if not sender:
        return {"ok": False, "reason": "Save the WhatsApp phone number ID first."}
    if not to:
        return {"ok": False, "reason": "That client has no valid phone number."}
    if not text:
        return {"ok": False, "reason": "Enter a message to send."}
    target = f"{endpoint}/{version + '/' if version else ''}{sender}/messages"
    body = json.dumps(
        {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"preview_url": True, "body": text},
        }
    ).encode()
    request = urllib.request.Request(
        target,
        data=body,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": HTTP_USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            code = response.status
            response.read(4000)
        if code >= 400:
            return {"ok": False, "reason": f"The WhatsApp API returned HTTP {code}."}
        return {"ok": True, "reason": f"Sent (HTTP {code})."}
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8", errors="replace")[:180]
        except Exception:
            detail = ""
        return {
            "ok": False,
            "reason": f"The WhatsApp API rejected the message (HTTP {error.code}).{(' ' + detail) if detail else ''}",
        }
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"ok": False, "reason": f"The WhatsApp API could not be reached: {getattr(error, 'reason', error)}."}


def log_communication_dispatch(
    cursor, client_id, channel, source, recipient, subject, detail, outcome,
    employee="", client="", ref="",
):
    """Best-effort audit row for one SMS/WhatsApp/email send — powers the
    communication status page; a logging failure never blocks the send.
    `employee`/`client` snapshot who the message concerned — the staff member
    the ticket or account is allocated to and the customer it was about;
    `ref` links the send back to its ticket so a row can show whether the
    client was texted."""
    outcome = outcome or {}
    try:
        cursor.execute(
            """
            INSERT INTO isp_communication_dispatches
              (id, client_id, channel, source, recipient, subject, detail, ok, reason, employee, client, ref)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                client_id,
                channel,
                str(source or "own")[:8],
                str(recipient or "")[:160],
                str(subject or "")[:200],
                str(detail or "")[:300],
                1 if outcome.get("ok") else 0,
                str(outcome.get("reason") or "")[:400],
                str(employee or "")[:160],
                str(client or "")[:160],
                str(ref or "")[:64],
            ),
        )
    except Exception:
        pass


def dispatch_contact_keys(value):
    """The lookup keys a stored phone/email shares with a dispatch recipient —
    phones reduce to the canonical 254… form so '0712…' matches '+254712…'."""
    value = str(value or "").strip()
    if not value:
        return ()
    if "@" in value:
        return (("email", value.lower()),)
    normalized = pppoe_service.normalize_phone(value)
    if normalized:
        return (("phone", normalized),)
    digits = "".join(character for character in value if character.isdigit())
    return (("digits", digits),) if digits else ()


def tag_dispatch_recipients(cursor, client_id, dispatches):
    """Attach who each logged dispatch was addressed to — an employee (with
    their role), a client (PPPoE subscriber or hotspot buyer), or the account
    owner — so the status page shows the person behind the phone or email."""
    phones, emails = set(), set()
    for row in dispatches:
        value = str(row.get("recipient") or "").strip()
        if not value:
            continue
        if "@" in value:
            emails.add(value.lower())
        else:
            phones.update(pppoe_service.phone_variants(value) or {value})
    people = {}
    clauses, params = [], []
    if phones:
        clauses.append(f"phone IN ({', '.join(['%s'] * len(phones))})")
        params += sorted(phones)
    if emails:
        clauses.append(f"email IN ({', '.join(['%s'] * len(emails))})")
        params += sorted(emails)
    if not clauses:
        return

    def remember(record, kind, detail=""):
        person = {
            "name": f"{record.get('first_name') or ''} {record.get('last_name') or ''}".strip(),
            "kind": kind,
            "detail": detail,
        }
        keys = dispatch_contact_keys(record.get("phone")) + dispatch_contact_keys(
            record.get("email")
        )
        for key in keys:
            people.setdefault(key, person)

    where = " OR ".join(clauses)
    cursor.execute(
        f"""
        SELECT first_name, last_name, phone, email, role
        FROM isp_client_employees
        WHERE client_id = %s AND ({where})
        """,
        [client_id, *params],
    )
    for record in cursor.fetchall():
        remember(
            record,
            "employee",
            CLIENT_STAFF_ROLE_LABELS.get(record.get("role")) or "ISP employee",
        )
    cursor.execute(
        f"""
        SELECT first_name, last_name, phone, email
        FROM pppoe_subscribers
        WHERE client_id = %s AND ({where})
        """,
        [client_id, *params],
    )
    for record in cursor.fetchall():
        remember(record, "client")
    cursor.execute(
        "SELECT first_name, last_name, phone, email FROM isp_clients WHERE id = %s",
        (client_id,),
    )
    owner = cursor.fetchone()
    if owner:
        remember(owner, "owner", "Account owner")
    if phones:
        marks = ", ".join(["%s"] * len(phones))
        cursor.execute(
            f"""
            SELECT DISTINCT phone FROM hotspot_purchases
            WHERE client_id = %s AND phone IN ({marks})
            """,
            [client_id, *sorted(phones)],
        )
        for record in cursor.fetchall():
            remember(record, "client", "Hotspot")
    for row in dispatches:
        person = next(
            (
                people[key]
                for key in dispatch_contact_keys(row.get("recipient"))
                if key in people
            ),
            None,
        )
        row["recipientName"] = (person or {}).get("name", "")
        row["recipientKind"] = (person or {}).get("kind", "")
        row["recipientDetail"] = (person or {}).get("detail", "")


def deliver_client_message(cursor, client_id, channel, service, subject, message, ids):
    """Resolve the selected PPPoE/hotspot recipients and deliver one composed
    message to each — shared by immediate sends and the scheduled-message
    sweep, so both fill placeholders and log dispatches identically."""
    marks = ", ".join(["%s"] * len(ids))
    targets = []
    if service == "pppoe":
        cursor.execute(
            f"""
            SELECT id, first_name, last_name, phone, email
            FROM pppoe_subscribers
            WHERE client_id = %s AND id IN ({marks})
              AND COALESCE(service, 'pppoe') = 'pppoe'
            """,
            [client_id, *ids],
        )
        for row in cursor.fetchall():
            targets.append(
                {
                    "id": row["id"],
                    "name": f"{row['first_name']} {row['last_name']}".strip(),
                    "phone": row["phone"],
                    "email": row["email"],
                }
            )
    else:
        cursor.execute(
            f"""
            SELECT h.id, h.phone, h.device_id
            FROM hotspot_purchases h
            WHERE h.client_id = %s AND h.id IN ({marks})
              AND COALESCE(h.deleted, 0) = 0
              AND h.phone IS NOT NULL
              AND h.phone <> ''
            """,
            [client_id, *ids],
        )
        phones_seen = set()
        for row in cursor.fetchall():
            key = f"{row['device_id']}|{row['phone']}"
            if key in phones_seen:
                continue
            phones_seen.add(key)
            targets.append(
                {
                    "id": row["id"],
                    "name": f"Hotspot {row['phone']}",
                    "phone": row["phone"],
                }
            )
    if not targets:
        raise ApiError(400, "None of the selected clients could be found.")
    mode, channel_row = load_active_channel(cursor, client_id, channel)
    labels = {"sms": "SMS", "whatsapp": "WhatsApp", "email": "email"}
    if not channel_row:
        raise ApiError(400, f"Set up a {labels[channel]} gateway under Communications before sending.")
    details = communication_details(channel_row.get("details"))
    if details.get("enabled") is False:
        raise ApiError(400, f"Turn on the {labels[channel]} channel before sending.")
    import pppoe_notify

    def deliver(row):
        recipient = row["email"] if channel == "email" else row["phone"]
        text = message
        if service == "pppoe":
            billing_row = pppoe_notify._subscriber_billing_row(cursor, row["id"])
            if billing_row:
                text = fill_notification_message(
                    message, pppoe_notify.subscriber_message_values(cursor, billing_row)
                ).strip() or message
        else:
            text = fill_notification_message(message, {"name": row["name"], "phone": row["phone"]}).strip() or message
        if channel == "sms":
            outcome = send_sms(channel_row, recipient, text)
        elif channel == "whatsapp":
            outcome = send_whatsapp(channel_row, recipient, text)
        else:
            outcome = send_email(channel_row, recipient, subject, text)
        return recipient, text, outcome

    results = []
    sent = 0
    failed = 0
    for row in targets:
        recipient, text, outcome = deliver(row)
        log_communication_dispatch(
            cursor, client_id, channel, mode, recipient or row["phone"] or "-",
            f"Client message · {row['name']}", text, outcome,
            client=row["name"],
        )
        ok = bool(outcome.get("ok"))
        if ok:
            sent += 1
        else:
            failed += 1
        results.append(
            {
                "id": row["id"],
                "name": row["name"],
                "phone": row["phone"],
                "recipient": recipient,
                "ok": ok,
                "reason": outcome.get("reason") or "",
            }
        )
    return {
        "sent": sent,
        "failed": failed,
        "mode": mode,
        "channel": channel,
        "service": service,
        "results": results,
    }


def vapid_keys(cursor):
    """The company's Web Push identity — generated once, then reused so
    subscriptions keep working across restarts."""
    cursor.execute("SELECT vapid_public, vapid_private FROM company_push_settings WHERE id = 1")
    row = cursor.fetchone() or {}
    private = open_secret(row.get("vapid_private") or "")
    if row.get("vapid_public") and private:
        return row["vapid_public"], private
    public, private = webpush.generate_vapid_keys()
    cursor.execute(
        """
        INSERT INTO company_push_settings (id, vapid_public, vapid_private)
        VALUES (1, %s, %s)
        ON DUPLICATE KEY UPDATE
          vapid_public = VALUES(vapid_public),
          vapid_private = VALUES(vapid_private)
        """,
        (public, seal_secret(private)),
    )
    return public, private


def push_contact(cursor):
    contact = (os.environ.get("ISP_PUSH_CONTACT") or "").strip()
    if contact:
        return contact
    cursor.execute("SELECT email FROM company_profile_settings WHERE id = 1")
    email = str((cursor.fetchone() or {}).get("email") or "").strip()
    return f"mailto:{email}" if "@" in email else "mailto:alerts@localhost"


NOTIFICATION_TOGGLES = {
    "serverUnreachable": "server_unreachable",
    "mikrotikUnreachable": "mikrotik_unreachable",
    "mikrotikAdded": "mikrotik_added",
    "ispRegistered": "isp_registered",
    "systemPerformance": "system_performance",
    "communicationsFailed": "communications_failed",
    "paymentsFailed": "payments_failed",
}


ISP_NOTIFICATION_TOGGLES = {
    "mikrotikOnboarded": "mikrotik_onboarded",
    "mikrotikUnreachable": "mikrotik_unreachable",
    "mikrotikNoInternet": "mikrotik_no_internet",
    "clientCannotSurf": "client_cannot_surf",
    "clientsMoved": "clients_moved",
    "massDisconnect": "mass_disconnect",
    "uplinkRenewalNear": "uplink_renewal_near",
    "usageLimitHit": "usage_limit_hit",
    "subscriptionEnding": "subscription_ending",
    "communicationsFailed": "communications_failed",
    "paymentsFailed": "payments_failed",
    "serverUnreachable": "server_unreachable",
}

UPLINK_RENEWAL_NOTICE_DAYS = 3


ISP_CLIENT_NOTIFICATION_TOGGLES = {
    "accountCreated": "account_created",
    "ticketReceived": "ticket_received",
    "technicianAssigned": "technician_assigned",
    "ticketUpdated": "ticket_updated",
    "ticketResolved": "ticket_resolved",
    "ticketFailed": "ticket_failed",
    "subscriptionEnding": "subscription_ending",
    "subscriptionExpired": "subscription_expired",
    "paymentReceived": "payment_received",
    "accountActivated": "account_activated",
    "accountPaused": "account_paused",
    "accessAdjusted": "access_adjusted",
    "maintenance": "maintenance",
}


ISP_HOTSPOT_NOTIFICATION_TOGGLES = {
    "sessionEnding": "session_ending",
    "sessionExpired": "session_expired",
    "paymentReceived": "payment_received",
    "voucherActivated": "voucher_activated",
    "maintenance": "maintenance",
}


ISP_EMPLOYEE_NOTIFICATION_TOGGLES = {
    "employeeWelcome": "employee_welcome",
    "ticketAssigned": "ticket_assigned",
    "ticketUpdated": "ticket_updated",
    "clientOnline": "client_online",
    "clientCannotSurf": "client_cannot_surf",
    "clientExpired": "client_expired",
}


COMPANY_NOTIFICATION_DEFAULT_MESSAGES = {
    "serverUnreachable": "The company portal lost contact with the account service.",
    "mikrotikUnreachable": "{router} ({isp}) is unreachable: {reason}.",
    "mikrotikAdded": "{isp} onboarded router {router} at {site}.",
    "ispRegistered": "New ISP client {isp} registered and is waiting for review.",
    "systemPerformance": "Host {metric} is at {percent}% — check System performance.",
    "communicationsFailed": "The company communications API stopped working. Check company Communications settings.",
    "paymentsFailed": "The company payments API stopped working. Check company payment settings.",
}


ISP_NOTIFICATION_DEFAULT_MESSAGES = {
    "mikrotikOnboarded": "Router {router} at {site} was onboarded and is under management.",
    "mikrotikUnreachable": "{router} is unreachable: {reason}.",
    "mikrotikNoInternet": "{router} is online but has no internet on its uplinks.",
    "clientCannotSurf": "{name} on {router} is connected but cannot surf.",
    "clientsMoved": "{count} client(s) moved from {from} to {to}.",
    "massDisconnect": (
        "{count} clients on {routers} disconnected within {minutes} minute(s) — "
        "check for a power, AP, or uplink fault."
    ),
    "uplinkRenewalNear": "{router} uplink {provider} renews on {expiry} ({days} day(s) left).",
    "usageLimitHit": "{router} hit the {period} usage limit of {limit} ({used} used).",
    "subscriptionEnding": "{name}'s {package} package ends on {expiry}.",
    "communicationsFailed": "The communications API for this account stopped working. Check Communications settings.",
    "paymentsFailed": "The payments API for this account stopped working. Check payment settings.",
    "serverUnreachable": "This portal lost contact with the account service. Check connectivity and try again.",
}


ISP_CLIENT_NOTIFICATION_DEFAULT_MESSAGES = {
    "accountCreated": (
        "Hi {name}, your {package} ({speed}) account has been created{where}. "
        "PPPoE username: {username}, password: {password}. "
        "Pay KSh {amount} to activate it: {link}"
    ),
    "ticketReceived": (
        "Hi {name}, we have received your {ticket}: {request}. "
        "{visit}A technician will be assigned shortly."
    ),
    "technicianAssigned": (
        "Hi {name}, a technician, {technician}, has been assigned to your "
        "{ticket}: {request}. {visit}They will contact you shortly."
    ),
    "ticketUpdated": (
        "Hi {name}, the details of your {ticket} ({request}) have been updated. "
        "{visit}Contact us if anything looks wrong."
    ),
    "ticketResolved": (
        "Hi {name}, your {ticket} ({request}) has been resolved. "
        "Thank you for your patience."
    ),
    "ticketFailed": (
        "Hi {name}, your {ticket} ({request}) could not be completed. "
        "{reason}Please contact us for help."
    ),
    "subscriptionEnding": (
        "Hi {name}, your {package} subscription ends on {expiry}. "
        "Pay now to renew before service stops: {link}"
    ),
    "subscriptionExpired": (
        "Hi {name}, your {package} subscription has expired and service has stopped. "
        "Pay here to reconnect: {link}"
    ),
    "stkPushed": (
        "Hi {name}, an M-Pesa prompt of KSh {amount} was sent. "
        "If you missed it, pay here: {link}"
    ),
    "paymentReceived": (
        "Hi {name}, payment of KSh {amount} received. Your {package} package is active until {expiry}."
    ),
    "accountActivated": (
        "Welcome {name}. Your {package} ({speed}) account{where} is now active until {expiry}. "
        "PPPoE username: {username}, password: {password}."
    ),
    "accountPaused": (
        "Hi {name}, your internet account has been paused. Contact support if you need it restored."
    ),
    "accessAdjusted": (
        "Hi {name}, your {package} access was adjusted by {days} day(s) — it now runs until {expiry}."
    ),
    "maintenance": (
        "Hi {name}, maintenance is affecting service on {router}. "
        "Surfing may be unavailable until work is finished."
    ),
}


ISP_HOTSPOT_NOTIFICATION_DEFAULT_MESSAGES = {
    "sessionEnding": "Hi {name}, your hotspot session ends at {expiry}. Buy more time to stay online.",
    "sessionExpired": "Hi {name}, your hotspot session has expired. Purchase a new voucher to reconnect.",
    "paymentReceived": (
        "Payment received for {package} (KSh {amount}).\n\n"
        "Vouchers: {vouchers}\n{receipt}\n\n"
        "{partners}\n\n"
        "{thanks}"
    ),
    "voucherActivated": "Hi {name}, voucher {voucher} for {package} is active until {expiry}. Enjoy your session.",
    "maintenance": (
        "Hi {name}, maintenance is affecting hotspot service on {router}. "
        "Surfing may be unavailable until work is finished."
    ),
}


ISP_EMPLOYEE_NOTIFICATION_DEFAULT_MESSAGES = {
    "employeeWelcome": (
        "Welcome {name} to {company}! You have been added as {role}. "
        "Sign in at {link} — login code {loginCode}, password {password}.{approval}"
    ),
    "ticketAssigned": (
        "Hi {name}, {ticket} assigned to you — {client}. {details} Open Tickets to work on it."
    ),
    "ticketUpdated": "Hi {name}, the {ticket} for {client} is now {status}. {details}",
    "clientOnline": (
        "Hi {name}, your client {contact} is online{where} — their {package} account is now surfing."
    ),
    "clientCannotSurf": (
        "Hi {name}, your client {contact} cannot surf{where} — their account is {status}."
    ),
    "clientExpired": (
        "Hi {name}, the {package} account of your client {contact} expired on {expiry}. Follow up for renewal."
    ),
}


ISP_NOTIFICATION_MESSAGE_DEFAULTS = {
    "me": ISP_NOTIFICATION_DEFAULT_MESSAGES,
    "client": ISP_CLIENT_NOTIFICATION_DEFAULT_MESSAGES,
    "hotspot": ISP_HOTSPOT_NOTIFICATION_DEFAULT_MESSAGES,
    "employee": ISP_EMPLOYEE_NOTIFICATION_DEFAULT_MESSAGES,
}


def public_notification_settings(row, toggles):
    return {
        key: bool(row[column]) if row and column in row else True
        for key, column in toggles.items()
    }


def fill_notification_message(template, values=None):
    """Replace {placeholders} in a notification template; unknown keys stay put."""
    values = values or {}

    def replace(match):
        key = match.group(1)
        if key in values and values[key] is not None:
            return str(values[key])
        return match.group(0)

    return re.sub(r"\{([a-zA-Z0-9_]+)\}", replace, str(template or ""))


def clean_notification_message(value, maximum=640):
    message = str(value or "").strip()
    if not message:
        raise ApiError(400, "Enter a notification message.")
    if len(message) > maximum:
        raise ApiError(400, f"Keep the notification message under {maximum} characters.")
    return message


def load_notification_messages(cursor, defaults, client_id=None, audience=None):
    """Custom overrides only — missing keys mean the default message is in use."""
    if client_id is None:
        cursor.execute("SELECT event_key, message FROM company_notification_messages")
    else:
        cursor.execute(
            """
            SELECT event_key, message
            FROM isp_notification_messages
            WHERE client_id = %s AND audience = %s
            """,
            (client_id, audience),
        )
    rows = {row["event_key"]: str(row["message"] or "") for row in cursor.fetchall()}
    messages = {}
    for key, default in defaults.items():
        custom = rows.get(key, "").strip()
        if custom and custom != default.strip():
            messages[key] = custom
    return messages


def resolve_notification_message(cursor, defaults, key, client_id=None, audience=None):
    messages = load_notification_messages(cursor, defaults, client_id=client_id, audience=audience)
    return messages.get(key) or defaults.get(key) or ""


def save_notification_message_row(cursor, key, message, defaults, client_id=None, audience=None):
    default = defaults.get(key)
    if default is None:
        raise ApiError(400, "That notification event was not found.")
    if message is None or str(message).strip() == "" or str(message).strip() == default.strip():
        if client_id is None:
            cursor.execute("DELETE FROM company_notification_messages WHERE event_key = %s", (key,))
        else:
            cursor.execute(
                """
                DELETE FROM isp_notification_messages
                WHERE client_id = %s AND audience = %s AND event_key = %s
                """,
                (client_id, audience, key),
            )
        return
    cleaned = clean_notification_message(message)
    if client_id is None:
        cursor.execute(
            """
            INSERT INTO company_notification_messages (event_key, message)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE message = VALUES(message)
            """,
            (key, cleaned),
        )
    else:
        cursor.execute(
            """
            INSERT INTO isp_notification_messages (client_id, audience, event_key, message)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE message = VALUES(message)
            """,
            (client_id, audience, key, cleaned),
        )


def clean_company(payload):
    name = str(payload.get("name", "")).strip()
    email = str(payload.get("email", "")).strip()
    phone = str(payload.get("phone", "")).strip()
    website = str(payload.get("website", "")).strip()
    address = str(payload.get("address", "")).strip()
    logo = str(payload.get("logoDataUrl", "") or "")
    if not name or len(name) > 120:
        raise ApiError(400, "Enter the company name.")
    if email and (len(email) > 120 or "@" not in email):
        raise ApiError(400, "Enter a valid company email address.")
    if phone and not 7 <= len(digits(phone)) <= 15:
        raise ApiError(400, "Enter a company phone number with 7 to 15 digits.")
    if len(website) > 160:
        raise ApiError(400, "Enter a shorter company website.")
    if len(address) > 200:
        raise ApiError(400, "Enter a shorter company address.")
    if logo and (not logo.startswith("data:image/") or len(logo) > 200_000):
        raise ApiError(400, "The company logo could not be accepted.")
    return {
        "name": name,
        "email": email,
        "phone": phone,
        "website": website,
        "address": address,
        "logo": logo or None,
    }


def public_company(row):
    if not row:
        return None
    return {
        "name": row["company_name"],
        "email": row["email"],
        "phone": row["phone"],
        "website": row["website"],
        "address": row["address"],
        "logoDataUrl": row.get("logo_data_url") or "",
        "updatedAt": stamp(row["updated_at"]) or str(row["updated_at"]),
    }


def clean_advert(payload):
    name = str(payload.get("name", "")).strip()
    category = str(payload.get("category", "")).strip()
    website = str(payload.get("website", "")).strip()
    image = str(payload.get("imageDataUrl", "") or "")
    if not name or len(name) > 120:
        raise ApiError(400, "Enter the partner name.")
    if len(category) > 60:
        raise ApiError(400, "Keep the advert category under 60 characters.")
    if website and "://" not in website:
        website = f"https://{website}"
    if not website or len(website) > 255 or not website.lower().startswith(("http://", "https://")):
        raise ApiError(400, "Enter the partner website link.")
    if any(ord(character) < 32 or character.isspace() for character in website):
        raise ApiError(400, "Enter the partner website link.")
    if not image.startswith("data:image/") or len(image) > 200_000:
        raise ApiError(400, "Choose an image for the advert.")
    return {"name": name, "category": category, "website": website, "image": image}


def public_advert(row):
    return {
        "id": row["id"],
        "name": row["partner_name"],
        "category": str(row.get("category") or ""),
        "website": row["website"],
        "imageDataUrl": row.get("image_data_url") or "",
        "enabled": bool(row["enabled"]),
        "createdAt": stamp(row["created_at"]) or str(row["created_at"]),
        "updatedAt": stamp(row["updated_at"]) or str(row["updated_at"]),
    }


def clean_other_gateway(payload, existing):
    provider = str(payload.get("provider", "")).strip()
    if not provider or len(provider) > 80 or any(ord(character) < 32 for character in provider):
        raise ApiError(400, "Enter the payment gateway name.")
    environment = str(payload.get("environment", "")).strip()
    if environment not in {"sandbox", "live"}:
        raise ApiError(400, "Choose the payment gateway environment.")
    previous = existing or {}
    return {
        "provider": provider,
        "environment": environment,
        "endpoint": clean_endpoint(payload.get("endpoint")),
        "public_key": keep_or_clean(
            payload.get("publicKey"),
            previous.get("public_key"),
            "Enter the payment gateway public key.",
            8,
            255,
        ),
        "secret_key": keep_or_clean(
            payload.get("secretKey"),
            previous.get("secret_key"),
            "Enter the payment gateway secret key.",
            8,
            255,
        ),
    }


def public_other_gateway(row):
    if not row:
        return None
    return {
        "provider": row["provider"],
        "environment": row["environment"],
        "endpoint": row["endpoint"],
        "publicKey": masked_secret(row["public_key"]),
        "secretKey": masked_secret(row["secret_key"]),
    }


def public_payment(row, mask_urls=False):
    if not row:
        return None
    # C2B registration writes the callback secret into these URLs — they are
    # bearer credentials, so non-owner sessions never see them.
    urls = not mask_urls
    return {
        "environment": row["environment"],
        "accountType": row["account_type"],
        "shortCode": row["short_code"],
        "consumerKey": saved_flag(row["consumer_key"]),
        "consumerSecret": saved_flag(row["consumer_secret"]),
        "passkey": saved_flag(row["passkey"]),
        "callbackUrl": (row.get("callback_url") or "") if urls else "",
        "confirmationUrl": (row.get("confirmation_url") or "") if urls else "",
        "validationUrl": (row.get("validation_url") or "") if urls else "",
        "initiatorName": row.get("initiator_name") or "",
        "securityCredential": saved_flag(row.get("security_credential") or ""),
        "initiatorPassword": saved_flag(row.get("initiator_password_enc") or ""),
        "payoutShortcode": row.get("payout_shortcode") or "",
        "certificate": saved_flag(row.get("certificate") or ""),
        "updatedAt": stamp(row["updated_at"]) or str(row["updated_at"]),
    }


def public_package(row):
    data_amount = row.get("data_allowance_amount")
    fair_amount = row.get("fair_use_amount")
    return {
        "id": row["id"],
        "name": row["name"],
        "serviceType": row.get("service_type") or "pppoe",
        "price": format(Decimal(row["price"]), ".2f"),
        "billingModel": row.get("billing_model") or "recurring",
        "downloadMbps": int(row["download_mbps"]),
        "uploadMbps": int(row["upload_mbps"]),
        "burstEnabled": bool(row.get("burst_enabled")),
        "burstTimeSeconds": int(row.get("burst_time_seconds") or pppoe_service.DEFAULT_BURST_SECONDS),
        "validityAmount": int(row.get("validity_amount") or 1),
        "validityUnit": row.get("validity_unit") or "months",
        "dataAllowanceAmount": None if data_amount is None else format(Decimal(data_amount), ".2f"),
        "dataAllowanceUnit": row.get("data_allowance_unit"),
        "dataAllowanceAction": row.get("data_allowance_action"),
        "dataThrottleDownloadMbps": None if row.get("data_throttle_download") is None else int(row["data_throttle_download"]),
        "dataThrottleUploadMbps": None if row.get("data_throttle_upload") is None else int(row["data_throttle_upload"]),
        "dataResetAmount": None if row.get("data_reset_amount") is None else int(row["data_reset_amount"]),
        "dataResetUnit": row.get("data_reset_unit"),
        "fairUseAmount": None if fair_amount is None else format(Decimal(fair_amount), ".2f"),
        "fairUseUnit": row.get("fair_use_unit"),
        "fairUsePolicy": row.get("fair_use_policy") or "",
        "fairUseAction": row.get("fair_use_action"),
        "fairThrottleDownloadMbps": None if row.get("fair_throttle_download") is None else int(row["fair_throttle_download"]),
        "fairThrottleUploadMbps": None if row.get("fair_throttle_upload") is None else int(row["fair_throttle_upload"]),
        "fairResetAmount": None if row.get("fair_reset_amount") is None else int(row["fair_reset_amount"]),
        "fairResetUnit": row.get("fair_reset_unit"),
        "simultaneousDevices": int(row["simultaneous_devices"]) if row.get("simultaneous_devices") is not None else 1,
        "extraDevicePrice": None if row.get("extra_device_price") is None else format(Decimal(row["extra_device_price"]), ".2f"),
        "extraPeriodPrice": None if row.get("extra_period_price") is None else format(Decimal(row["extra_period_price"]), ".2f"),
        "graceAmount": None if row.get("grace_amount") is None else int(row["grace_amount"]),
        "graceUnit": row.get("grace_unit"),
        "status": row["status"],
        "routers": load_offer_names(row.get("availability_routers")),
        "defaultPackage": bool(row.get("company_package_id")) and not int(row.get("customized") or 0),
        "imageDataUrl": row.get("image_data_url") or "",
        "linkKind": row.get("link_kind") or "retail",
    }


SERVICE_TYPES = {"pppoe", "hotspot"}
BILLING_MODELS = {"recurring", "prepaid", "voucher", "usage"}
LINK_KINDS = {"retail", "wholesale"}
TIME_UNITS = {"hours", "days", "weeks", "months"}
DATA_UNITS = {"MB", "GB"}
PACKAGE_STATUSES = {"draft", "active", "archived", "suspended"}
COMPANY_PACKAGE_COLUMNS = """
  id, name, service_type, link_kind, price, billing_model, download_mbps, upload_mbps,
  burst_enabled, burst_time_seconds,
  validity_amount, validity_unit, data_allowance_amount, data_allowance_unit,
  fair_use_amount, fair_use_unit, fair_use_policy, fair_use_action,
  fair_throttle_download, fair_throttle_upload, data_allowance_action,
  data_throttle_download, data_throttle_upload,
  data_reset_amount, data_reset_unit, fair_reset_amount, fair_reset_unit,
  simultaneous_devices, extra_device_price, extra_period_price,
  grace_amount, grace_unit, status, availability_routers, availability_locations,
  availability_service_areas, availability_clients, applies_to_all, image_data_url
"""
ISP_PACKAGE_COLUMNS = """
  id, client_id, name, service_type, link_kind, price, billing_model, download_mbps, upload_mbps,
  burst_enabled, burst_time_seconds,
  validity_amount, validity_unit, data_allowance_amount, data_allowance_unit,
  data_allowance_action, data_throttle_download, data_throttle_upload,
  data_reset_amount, data_reset_unit,
  fair_use_amount, fair_use_unit, fair_use_policy, fair_use_action,
  fair_throttle_download, fair_throttle_upload, fair_reset_amount, fair_reset_unit,
  simultaneous_devices, extra_device_price, extra_period_price,
  grace_amount, grace_unit, status, availability_routers,
  company_package_id, customized, image_data_url
"""

# Every table holding rows owned by an ISP client account through client_id.
# delete_client_account wipes all of them plus the non-client_id stores that
# hang off rows in this list (subscriptions, RADIUS, hotspot events, batches).
CLIENT_DATA_TABLES = (
    "gateway_audit_log",
    "gateway_ledger_entries",
    "gateway_notifications",
    "gateway_payments",
    "gateway_payouts",
    "gateway_suspense_assignments",
    "hotspot_purchases",
    "hotspot_vouchers",
    "isp_billing_reset_confirms",
    "isp_c2b_payments",
    "isp_client_advert_overrides",
    "isp_client_adverts",
    "isp_client_employees",
    "isp_client_notification_settings",
    "isp_communication_dispatches",
    "isp_communication_preferences",
    "isp_communication_settings",
    "isp_company_settings",
    "isp_employee_notification_settings",
    "isp_expenses",
    "isp_hotspot_notification_settings",
    "isp_mikrotik_action_confirms",
    "isp_mikrotik_devices",
    "isp_mikrotik_health_events",
    "isp_mikrotik_usage",
    "isp_notification_messages",
    "isp_notification_reads",
    "isp_notification_settings",
    "isp_onboardings",
    "isp_packages",
    "isp_payment_preferences",
    "isp_payment_settings",
    "isp_payout_settings",
    "isp_payroll_accounts",
    "isp_payroll_transactions",
    "isp_performance_settings",
    "isp_push_dispatches",
    "isp_push_subscriptions",
    "isp_router_jobs",
    "isp_scheduled_messages",
    "isp_staff_signins",
    "isp_stock_items",
    "isp_wan_audit",
    "isp_wan_settings",
    "isp_wan_uplinks",
    "pppoe_events",
    "pppoe_invoices",
    "pppoe_move_notices",
    "pppoe_payments",
    "pppoe_stk_requests",
    "pppoe_subscribers",
    "pppoe_vouchers",
    "settlement_batches",
)


def package_choice(value, allowed, message):
    choice = str(value or "").strip()
    if choice not in allowed:
        raise ApiError(400, message)
    return choice


def package_money(value, message):
    if isinstance(value, bool):
        raise ApiError(400, message)
    try:
        amount = Decimal(str("" if value is None else value).strip())
    except InvalidOperation as error:
        raise ApiError(400, message) from error
    if amount < 0 or amount > Decimal("99999999.99") or amount.as_tuple().exponent < -2:
        raise ApiError(400, message)
    return format(amount, ".2f")


def package_count(value, message, maximum):
    if isinstance(value, bool):
        raise ApiError(400, message)
    if isinstance(value, float):
        if not value.is_integer():
            raise ApiError(400, message)
        value = int(value)
    text = str(value).strip()
    if not text.isdigit():
        raise ApiError(400, message)
    count = int(text)
    if count < 1 or count > maximum:
        raise ApiError(400, message)
    return count


def limit_reset(limit_amount, amount, unit, label):
    period_amount, period_unit = optional_duration(
        amount,
        unit,
        f"Enter how long the {label} runs before it resets, and choose hours, days, weeks, or months.",
    )
    if limit_amount and period_amount is None:
        raise ApiError(400, f"Enter how long the {label} runs before it resets.")
    if period_amount is not None and not limit_amount:
        raise ApiError(400, f"Enter the {label}, or leave the reset period empty.")
    return period_amount, period_unit


def optional_duration(amount, unit, message):
    amount_text = "" if amount is None else str(amount).strip()
    unit_text = "" if unit is None else str(unit).strip()
    if not amount_text and not unit_text:
        return None, None
    if not amount_text or unit_text not in TIME_UNITS:
        raise ApiError(400, message)
    return package_count(amount_text, message, 10000), unit_text


def optional_data_amount(amount, unit, message):
    amount_text = "" if amount is None else str(amount).strip()
    unit_text = "" if unit is None else str(unit).strip()
    if not amount_text and not unit_text:
        return None, None
    if not amount_text or unit_text not in DATA_UNITS:
        raise ApiError(400, message)
    try:
        quantity = Decimal(amount_text)
    except InvalidOperation as error:
        raise ApiError(400, message) from error
    if quantity <= 0 or quantity > Decimal("99999999.99") or quantity.as_tuple().exponent < -2:
        raise ApiError(400, message)
    return format(quantity, ".2f"), unit_text


def clean_router_ids(value, allowed, message):
    if value is None or value == "":
        return []
    if isinstance(value, str):
        parts = [item.strip() for item in value.replace("\n", ",").split(",")]
    elif isinstance(value, list):
        parts = [str(item).strip() for item in value]
    else:
        raise ApiError(400, message)
    chosen = []
    for router_id in parts:
        if not router_id:
            continue
        if router_id not in allowed:
            raise ApiError(400, message)
        if router_id not in chosen:
            chosen.append(router_id)
    if len(chosen) > 40:
        raise ApiError(400, "Select up to 40 routers.")
    return chosen


def load_offer_names(value):
    if not value:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return [part.strip() for part in str(value).split(",") if part.strip()]
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def link_active_packages_to_router(cursor, client_id, device_id):
    """Attach every active ISP package to a newly onboarded MikroTik.

    Packages → Routers (isp-package) is what makes a plan sellable on a router.
    Onboarding should pick those active packages automatically so the new
    MikroTik is ready without a manual 'Select site' pass.
    """
    cursor.execute(
        """
        SELECT id, availability_routers
        FROM isp_packages
        WHERE client_id = %s AND status = 'active'
        """,
        (client_id,),
    )
    linked = 0
    for row in cursor.fetchall():
        routers = load_offer_names(row.get("availability_routers"))
        if device_id in routers:
            continue
        routers.append(device_id)
        cursor.execute(
            "UPDATE isp_packages SET availability_routers = %s WHERE id = %s AND client_id = %s",
            (json.dumps(routers), row["id"], client_id),
        )
        linked += 1
    if linked:
        print(f"event=onboard-packages device={device_id} linked={linked}", flush=True)
    return linked


def clean_company_package(payload, allowed_client_ids):
    fields = clean_package_fields(payload)
    clients = clean_router_ids(
        payload.get("clients"),
        allowed_client_ids,
        "Select ISP clients that should receive this package.",
    )
    if allowed_client_ids and not clients:
        raise ApiError(400, "Select at least one ISP client.")
    fields.update(
        {
            "clients": clients,
            "applies_to_all": 1 if set(clients) == set(allowed_client_ids) else 0,
            "image": clean_package_image(payload.get("imageDataUrl")),
            "locations": "[]",
            "service_areas": "[]",
        }
    )
    return fields


def public_company_package(row):
    data_amount = row["data_allowance_amount"]
    fair_amount = row["fair_use_amount"]
    return {
        "id": row["id"],
        "name": row["name"],
        "serviceType": row["service_type"],
        "price": format(Decimal(row["price"]), ".2f"),
        "billingModel": row["billing_model"],
        "downloadMbps": int(row["download_mbps"]),
        "uploadMbps": int(row["upload_mbps"]),
        "burstEnabled": bool(row.get("burst_enabled")),
        "burstTimeSeconds": int(row.get("burst_time_seconds") or pppoe_service.DEFAULT_BURST_SECONDS),
        "validityAmount": int(row["validity_amount"]),
        "validityUnit": row["validity_unit"],
        "dataAllowanceAmount": None if data_amount is None else format(Decimal(data_amount), ".2f"),
        "dataAllowanceUnit": row["data_allowance_unit"],
        "dataAllowanceAction": row["data_allowance_action"],
        "dataThrottleDownloadMbps": None if row["data_throttle_download"] is None else int(row["data_throttle_download"]),
        "dataThrottleUploadMbps": None if row["data_throttle_upload"] is None else int(row["data_throttle_upload"]),
        "dataResetAmount": None if row["data_reset_amount"] is None else int(row["data_reset_amount"]),
        "dataResetUnit": row["data_reset_unit"],
        "fairUseAmount": None if fair_amount is None else format(Decimal(fair_amount), ".2f"),
        "fairUseUnit": row["fair_use_unit"],
        "fairUsePolicy": row["fair_use_policy"] or "",
        "fairUseAction": row["fair_use_action"],
        "fairThrottleDownloadMbps": None if row["fair_throttle_download"] is None else int(row["fair_throttle_download"]),
        "fairThrottleUploadMbps": None if row["fair_throttle_upload"] is None else int(row["fair_throttle_upload"]),
        "fairResetAmount": None if row["fair_reset_amount"] is None else int(row["fair_reset_amount"]),
        "fairResetUnit": row["fair_reset_unit"],
        "simultaneousDevices": int(row["simultaneous_devices"]) if row.get("simultaneous_devices") is not None else 1,
        "extraDevicePrice": None if row.get("extra_device_price") is None else format(Decimal(row["extra_device_price"]), ".2f"),
        "extraPeriodPrice": None if row.get("extra_period_price") is None else format(Decimal(row["extra_period_price"]), ".2f"),
        "graceAmount": None if row["grace_amount"] is None else int(row["grace_amount"]),
        "graceUnit": row["grace_unit"],
        "status": row["status"],
        "clients": load_offer_names(row.get("availability_clients")),
        "appliesToAll": bool(int(row.get("applies_to_all") or 0)),
        "imageDataUrl": row.get("image_data_url") or "",
        "linkKind": row.get("link_kind") or "retail",
    }


class ApiError(Exception):
    def __init__(self, status, message, details=None):
        super().__init__(message)
        self.status = status
        self.details = details or {}


def open_db(password, database=DB_NAME):
    return pymysql.connect(
        host=os.environ.get("ISP_DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("ISP_DB_PORT", "3306")),
        user=os.environ.get("ISP_DB_USER", "root"),
        password=password,
        database=database,
        charset="utf8mb4",
        autocommit=True,
        cursorclass=DictCursor,
    )


_DB_POOL = queue.LifoQueue(maxsize=max(2, int(os.environ.get("ISP_DB_POOL") or 16)))


class _PooledDb:
    """Proxy that returns its connection to the idle pool on close() instead
    of disconnecting — every caller's existing with/close() pattern is kept.
    Releasing also restores a clean session state (rollback + autocommit) so
    no transaction or session flag ever leaks into the next user."""

    __slots__ = ("_conn", "_closed")

    def __init__(self, conn):
        self._conn = conn
        self._closed = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        if self._closed:
            return
        self._closed = True
        conn = self._conn
        try:
            conn.rollback()
            conn.autocommit(True)
        except pymysql.MySQLError:
            conn.close()
            return
        try:
            _DB_POOL.put_nowait(conn)
        except queue.Full:
            conn.close()


def _pool_acquire(password):
    # Idle connections are pinged before reuse; dead ones are discarded and a
    # fresh connection is opened instead.
    for _ in range(4):
        try:
            conn = _DB_POOL.get_nowait()
        except queue.Empty:
            return _PooledDb(open_db(password))
        try:
            conn.ping(reconnect=False)
            return _PooledDb(conn)
        except pymysql.MySQLError:
            conn.close()
    return _PooledDb(open_db(password))


def connect():
    password = os.environ.get("ISP_DB_PASSWORD", "")
    try:
        return _pool_acquire(password)
    except pymysql.err.OperationalError as error:
        if password and error.args and error.args[0] == 1045:
            print("ISP_DB_PASSWORD was rejected by MySQL. Fix the configured password.", flush=True)
        raise


def ensure_database():
    """Create the database and its base account tables on a fresh server."""
    import seed

    password = os.environ.get("ISP_DB_PASSWORD", "")
    try:
        server = open_db(password, database=None)
    except pymysql.err.OperationalError as error:
        if password and error.args and error.args[0] == 1045:
            print("ISP_DB_PASSWORD was rejected by MySQL. Fix the configured password.", flush=True)
        raise
    try:
        with server.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{DB_NAME.replace('`', '``')}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
    finally:
        server.close()
    db = connect()
    try:
        with db.cursor() as cursor:
            for statement in seed.SCHEMA.split(";"):
                sql = statement.strip()
                if sql:
                    cursor.execute(sql)
    finally:
        db.close()


def start_hotspot_clock_now(cursor, table):
    """First run of the clock-time hotspot rule: logins already handed out
    used to count online time only, so their clock starts at this deploy
    instead of cutting them off on the first pass. The router's own
    limit-uptime still caps how long they can be online."""
    if table == "hotspot_vouchers":
        cursor.execute(
            """
            UPDATE hotspot_vouchers
            SET paused_seconds = GREATEST(0, TIMESTAMPDIFF(SECOND, used_at, NOW()))
            WHERE status = 'used' AND used_at IS NOT NULL
            """
        )
    else:
        cursor.execute(
            """
            UPDATE hotspot_purchases
            SET paused_seconds = GREATEST(0, TIMESTAMPDIFF(SECOND, COALESCE(paid_at, created_at), NOW()))
            WHERE status = 'paid' AND authorized = 1 AND ended_at IS NULL
            """
        )


def ensure_schema():
    ensure_database()
    db = connect()
    try:
        with db.cursor() as cursor:
            for table in ("isp_clients", "isp_employees"):
                cursor.execute(f"SHOW COLUMNS FROM {table} LIKE 'photo_data_url'")
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN photo_data_url MEDIUMTEXT NULL")
            cursor.execute("SHOW COLUMNS FROM isp_clients LIKE 'adverts_enabled'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE isp_clients ADD COLUMN adverts_enabled TINYINT NOT NULL DEFAULT 0")
            cursor.execute(
                """
                ALTER TABLE isp_clients
                MODIFY status ENUM('pending', 'approved', 'suspended') NOT NULL DEFAULT 'pending'
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_sessions (
                  token CHAR(64) NOT NULL PRIMARY KEY,
                  account_kind ENUM('client', 'employee') NOT NULL,
                  account_id CHAR(36) NOT NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute("SHOW COLUMNS FROM isp_sessions LIKE 'opened_by'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE isp_sessions ADD COLUMN opened_by CHAR(36) NULL")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_staff_signins (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  staff_id CHAR(36) NOT NULL,
                  token CHAR(64) NOT NULL,
                  signed_in_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  last_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  signed_out_at TIMESTAMP NULL,
                  UNIQUE KEY uq_staff_signin_token (token),
                  KEY idx_staff_signins (client_id, staff_id, signed_in_at)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_settings_verifications (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  purpose VARCHAR(40) NOT NULL,
                  code_salt CHAR(32) NOT NULL,
                  code_hash CHAR(64) NOT NULL,
                  delivery VARCHAR(300) NOT NULL DEFAULT '',
                  expires_at DATETIME NOT NULL,
                  attempts INT NOT NULL DEFAULT 0,
                  used_at DATETIME NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  KEY idx_settings_verifications (client_id, purpose, created_at)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_performance_settings (
                  client_id CHAR(36) NOT NULL PRIMARY KEY,
                  day_start TIME NOT NULL DEFAULT '08:00:00',
                  day_end TIME NOT NULL DEFAULT '17:00:00',
                  stage_new_minutes INT NOT NULL DEFAULT 60,
                  stage_onboarding_minutes INT NOT NULL DEFAULT 240,
                  stage_activation_minutes INT NOT NULL DEFAULT 1440,
                  stage_fault_minutes INT NOT NULL DEFAULT 240,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            for column, minutes in (
                ("stage_new_minutes", 60),
                ("stage_onboarding_minutes", 240),
                ("stage_activation_minutes", 1440),
                ("stage_fault_minutes", 240),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_performance_settings LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE isp_performance_settings ADD COLUMN {column} INT NOT NULL DEFAULT {minutes}")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_mikrotik_devices (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  name VARCHAR(80) NOT NULL,
                  site VARCHAR(80) NOT NULL,
                  role VARCHAR(40) NOT NULL,
                  routeros_version VARCHAR(20) NULL,
                  tunnel_ip VARCHAR(15) NOT NULL,
                  public_key CHAR(44) NOT NULL,
                  status ENUM('identity', 'waiting', 'active') NOT NULL DEFAULT 'identity',
                  backup_reference VARCHAR(160) NULL,
                  authorized_at DATETIME NULL,
                  recovery_confirmed_at DATETIME NULL,
                  stage_tested_at DATETIME NULL,
                  last_seen_at DATETIME NULL,
                  last_api_at DATETIME NULL,
                  tunnel_status ENUM('unknown', 'down', 'up') NOT NULL DEFAULT 'unknown',
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_mikrotik_tunnel_ip (tunnel_ip),
                  UNIQUE KEY uq_mikrotik_public_key (public_key),
                  UNIQUE KEY uq_mikrotik_client_name (client_id, name)
                )
                """
            )
            for column, definition in (
                ("backup_reference", "backup_reference VARCHAR(160) NULL"),
                ("authorized_at", "authorized_at DATETIME NULL"),
                ("recovery_confirmed_at", "recovery_confirmed_at DATETIME NULL"),
                ("stage_tested_at", "stage_tested_at DATETIME NULL"),
                ("last_seen_at", "last_seen_at DATETIME NULL"),
                ("last_api_at", "last_api_at DATETIME NULL"),
                ("tunnel_status", "tunnel_status ENUM('unknown', 'down', 'up') NOT NULL DEFAULT 'unknown'"),
                ("api_secret", "api_secret VARCHAR(512) NULL"),
                ("pppoe_enforced", "pppoe_enforced TINYINT NOT NULL DEFAULT 1"),
                ("hotspot_enabled", "hotspot_enabled TINYINT NOT NULL DEFAULT 1"),
                ("hotspot_block_sharing", "hotspot_block_sharing TINYINT NOT NULL DEFAULT 1"),
                ("wg_private", "wg_private VARCHAR(512) NULL"),
                ("port_plan", "port_plan TEXT NULL"),
                ("latitude", "latitude DECIMAL(10,7) NULL"),
                ("longitude", "longitude DECIMAL(10,7) NULL"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_mikrotik_devices LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE isp_mikrotik_devices ADD COLUMN {definition}")
            cursor.execute(
                """
                ALTER TABLE isp_mikrotik_devices
                MODIFY status ENUM('identity', 'waiting', 'active', 'suspended') NOT NULL DEFAULT 'identity'
                """
            )
            # Onboarding defaults: PPPoE + hotspot with sharing blocked.
            for column in ("pppoe_enforced", "hotspot_enabled", "hotspot_block_sharing"):
                cursor.execute(
                    f"ALTER TABLE isp_mikrotik_devices MODIFY {column} TINYINT NOT NULL DEFAULT 1"
                )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_mikrotik_health_events (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  device_id CHAR(36) NOT NULL,
                  subject VARCHAR(80) NOT NULL,
                  reason VARCHAR(160) NOT NULL,
                  started_at DATETIME NOT NULL,
                  ended_at DATETIME NULL,
                  KEY idx_health_device (client_id, device_id, started_at)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_mikrotik_action_confirms (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  device_id CHAR(36) NOT NULL,
                  action ENUM('suspend', 'delete') NOT NULL,
                  token_hash CHAR(64) NOT NULL,
                  status ENUM('pending', 'confirmed', 'cancelled', 'expired') NOT NULL DEFAULT 'pending',
                  requested_by CHAR(36) NULL,
                  requester_label VARCHAR(120) NOT NULL DEFAULT '',
                  device_name VARCHAR(80) NOT NULL,
                  device_site VARCHAR(80) NOT NULL DEFAULT '',
                  notify_email VARCHAR(120) NOT NULL,
                  expires_at DATETIME NOT NULL,
                  confirmed_at DATETIME NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_mikrotik_action_token (token_hash),
                  KEY idx_mikrotik_action_device (client_id, device_id, status),
                  KEY idx_mikrotik_action_expires (status, expires_at)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_billing_reset_confirms (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  mode ENUM('all', 'selected') NOT NULL,
                  token_hash CHAR(64) NOT NULL,
                  status ENUM('pending', 'confirmed', 'cancelled', 'expired') NOT NULL DEFAULT 'pending',
                  requested_by CHAR(36) NULL,
                  requester_label VARCHAR(120) NOT NULL DEFAULT '',
                  selection MEDIUMTEXT NULL,
                  selection_count INT NOT NULL DEFAULT 0,
                  notify_email VARCHAR(120) NOT NULL,
                  expires_at DATETIME NOT NULL,
                  confirmed_at DATETIME NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_billing_reset_token (token_hash),
                  KEY idx_billing_reset_client (client_id, status),
                  KEY idx_billing_reset_expires (status, expires_at)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_system_health_events (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  subject VARCHAR(80) NOT NULL,
                  reason VARCHAR(200) NOT NULL,
                  severity ENUM('warning', 'critical') NOT NULL DEFAULT 'warning',
                  started_at DATETIME NOT NULL,
                  ended_at DATETIME NULL,
                  KEY idx_system_health_open (subject, ended_at, started_at),
                  KEY idx_system_health_started (started_at)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_wan_settings (
                  device_id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  mode ENUM('load-balance', 'failover', 'hybrid', 'manual-single') NOT NULL DEFAULT 'manual-single'
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_wan_uplinks (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  device_id CHAR(36) NOT NULL,
                  interface_name VARCHAR(32) NOT NULL,
                  provider VARCHAR(40) NOT NULL,
                  method ENUM('dhcp', 'pppoe', 'static') NOT NULL,
                  gateway VARCHAR(15) NOT NULL DEFAULT '',
                  download_mbps INT NOT NULL,
                  upload_mbps INT NOT NULL,
                  active TINYINT NOT NULL DEFAULT 0,
                  account_number VARCHAR(64) NOT NULL DEFAULT '',
                  UNIQUE KEY uq_wan_uplink (device_id, interface_name)
                )
                """
            )
            cursor.execute("SHOW COLUMNS FROM isp_wan_uplinks LIKE 'account_number'")
            if cursor.fetchone() is None:
                cursor.execute(
                    "ALTER TABLE isp_wan_uplinks ADD COLUMN account_number VARCHAR(64) NOT NULL DEFAULT ''"
                )
            for column, definition in (
                ("cycle_started_on", "cycle_started_on DATE NULL"),
                ("cycle_days", "cycle_days INT NOT NULL DEFAULT 0"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_wan_uplinks LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE isp_wan_uplinks ADD COLUMN {definition}")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_mikrotik_usage (
                  device_id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  baseline_rx BIGINT NOT NULL DEFAULT 0,
                  baseline_tx BIGINT NOT NULL DEFAULT 0,
                  last_rx BIGINT NOT NULL DEFAULT 0,
                  last_tx BIGINT NOT NULL DEFAULT 0,
                  carried_rx BIGINT NOT NULL DEFAULT 0,
                  carried_tx BIGINT NOT NULL DEFAULT 0,
                  day_key DATE NULL,
                  day_rx BIGINT NOT NULL DEFAULT 0,
                  day_tx BIGINT NOT NULL DEFAULT 0,
                  month_key CHAR(7) NULL,
                  month_rx BIGINT NOT NULL DEFAULT 0,
                  month_tx BIGINT NOT NULL DEFAULT 0,
                  daily_alert_bytes BIGINT NOT NULL DEFAULT 0,
                  monthly_alert_bytes BIGINT NOT NULL DEFAULT 0,
                  daily_alerted_on DATE NULL,
                  monthly_alerted_on CHAR(7) NULL,
                  reset_at TIMESTAMP NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  KEY idx_mikrotik_usage_client (client_id)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_wan_audit (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  device_id CHAR(36) NOT NULL,
                  job_id CHAR(36) NULL,
                  previous_uplink VARCHAR(32) NOT NULL DEFAULT '',
                  requested_uplink VARCHAR(32) NOT NULL DEFAULT '',
                  outcome VARCHAR(20) NOT NULL,
                  detail_text TEXT NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  KEY idx_wan_audit_device (client_id, device_id, created_at)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_packages (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  name VARCHAR(80) NOT NULL,
                  price DECIMAL(10,2) NOT NULL,
                  download_mbps INT NOT NULL,
                  upload_mbps INT NOT NULL,
                  burst_enabled TINYINT NOT NULL DEFAULT 0,
                  burst_time_seconds INT NOT NULL DEFAULT 8,
                  status ENUM('active', 'suspended') NOT NULL DEFAULT 'active',
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  availability_routers TEXT NULL,
                  UNIQUE KEY uq_package_client_name (client_id, name)
                )
                """
            )
            cursor.execute("SHOW COLUMNS FROM isp_packages LIKE 'availability_routers'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE isp_packages ADD COLUMN availability_routers TEXT NULL")
            cursor.execute("SHOW COLUMNS FROM isp_packages LIKE 'company_package_id'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE isp_packages ADD COLUMN company_package_id CHAR(36) NULL")
            cursor.execute("SHOW COLUMNS FROM isp_packages LIKE 'customized'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE isp_packages ADD COLUMN customized TINYINT NOT NULL DEFAULT 0")
            cursor.execute("SHOW COLUMNS FROM isp_packages LIKE 'image_data_url'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE isp_packages ADD COLUMN image_data_url MEDIUMTEXT NULL")
            cursor.execute(
                """
                ALTER TABLE isp_packages
                MODIFY status ENUM('draft', 'active', 'archived', 'suspended') NOT NULL DEFAULT 'active'
                """
            )
            for column, definition in (
                ("service_type", "service_type ENUM('pppoe', 'hotspot') NOT NULL DEFAULT 'pppoe'"),
                ("billing_model", "billing_model ENUM('recurring', 'prepaid', 'voucher', 'usage') NOT NULL DEFAULT 'recurring'"),
                ("validity_amount", "validity_amount INT NOT NULL DEFAULT 1"),
                ("validity_unit", "validity_unit ENUM('hours', 'days', 'weeks', 'months') NOT NULL DEFAULT 'months'"),
                ("data_allowance_amount", "data_allowance_amount DECIMAL(12,2) NULL"),
                ("data_allowance_unit", "data_allowance_unit ENUM('MB', 'GB') NULL"),
                ("data_allowance_action", "data_allowance_action ENUM('throttle', 'disconnect') NULL"),
                ("data_throttle_download", "data_throttle_download INT NULL"),
                ("data_throttle_upload", "data_throttle_upload INT NULL"),
                ("data_reset_amount", "data_reset_amount INT NULL"),
                ("data_reset_unit", "data_reset_unit ENUM('hours', 'days', 'weeks', 'months') NULL"),
                ("fair_use_amount", "fair_use_amount DECIMAL(12,2) NULL"),
                ("fair_use_unit", "fair_use_unit ENUM('MB', 'GB') NULL"),
                ("fair_use_policy", "fair_use_policy VARCHAR(240) NULL"),
                ("fair_use_action", "fair_use_action ENUM('throttle', 'disconnect') NULL"),
                ("fair_throttle_download", "fair_throttle_download INT NULL"),
                ("fair_throttle_upload", "fair_throttle_upload INT NULL"),
                ("fair_reset_amount", "fair_reset_amount INT NULL"),
                ("fair_reset_unit", "fair_reset_unit ENUM('hours', 'days', 'weeks', 'months') NULL"),
                ("simultaneous_devices", "simultaneous_devices INT NOT NULL DEFAULT 1"),
                ("extra_device_price", "extra_device_price DECIMAL(10,2) NULL"),
                ("extra_period_price", "extra_period_price DECIMAL(10,2) NULL"),
                ("grace_amount", "grace_amount INT NULL"),
                ("grace_unit", "grace_unit ENUM('hours', 'days', 'weeks', 'months') NULL"),
                ("burst_enabled", "burst_enabled TINYINT NOT NULL DEFAULT 0"),
                ("burst_time_seconds", "burst_time_seconds INT NOT NULL DEFAULT 8"),
                ("link_kind", "link_kind ENUM('retail', 'wholesale') NOT NULL DEFAULT 'retail'"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_packages LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE isp_packages ADD COLUMN {definition}")
            cursor.execute(
                """
                SELECT COUNT(*) AS total FROM information_schema.statistics
                WHERE table_schema = DATABASE() AND table_name = 'isp_packages' AND index_name = 'uq_isp_package_company'
                """
            )
            if int(cursor.fetchone()["total"]) == 0:
                cursor.execute(
                    "ALTER TABLE isp_packages ADD UNIQUE KEY uq_isp_package_company (client_id, company_package_id)"
                )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_packages (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  name VARCHAR(80) NOT NULL,
                  service_type ENUM('pppoe', 'hotspot') NOT NULL DEFAULT 'pppoe',
                  price DECIMAL(10,2) NOT NULL,
                  billing_model ENUM('recurring', 'prepaid', 'voucher', 'usage') NOT NULL DEFAULT 'recurring',
                  download_mbps INT NOT NULL,
                  upload_mbps INT NOT NULL,
                  burst_enabled TINYINT NOT NULL DEFAULT 0,
                  burst_time_seconds INT NOT NULL DEFAULT 8,
                  validity_amount INT NOT NULL DEFAULT 1,
                  validity_unit ENUM('hours', 'days', 'weeks', 'months') NOT NULL DEFAULT 'months',
                  data_allowance_amount DECIMAL(12,2) NULL,
                  data_allowance_unit ENUM('MB', 'GB') NULL,
                  fair_use_amount DECIMAL(12,2) NULL,
                  fair_use_unit ENUM('MB', 'GB') NULL,
                  fair_use_policy VARCHAR(240) NULL,
                  simultaneous_devices INT NOT NULL DEFAULT 1,
                  grace_amount INT NULL,
                  grace_unit ENUM('hours', 'days', 'weeks', 'months') NULL,
                  status ENUM('draft', 'active', 'archived', 'suspended') NOT NULL DEFAULT 'draft',
                  availability_routers TEXT NULL,
                  availability_locations TEXT NULL,
                  availability_service_areas TEXT NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_company_package_name (name)
                )
                """
            )
            cursor.execute(
                """
                ALTER TABLE company_packages
                MODIFY status ENUM('draft', 'active', 'archived', 'suspended') NOT NULL DEFAULT 'active'
                """
            )
            for column, definition in (
                ("service_type", "service_type ENUM('pppoe', 'hotspot') NOT NULL DEFAULT 'pppoe'"),
                ("billing_model", "billing_model ENUM('recurring', 'prepaid', 'voucher', 'usage') NOT NULL DEFAULT 'recurring'"),
                ("validity_amount", "validity_amount INT NOT NULL DEFAULT 1"),
                ("validity_unit", "validity_unit ENUM('hours', 'days', 'weeks', 'months') NOT NULL DEFAULT 'months'"),
                ("data_allowance_amount", "data_allowance_amount DECIMAL(12,2) NULL"),
                ("data_allowance_unit", "data_allowance_unit ENUM('MB', 'GB') NULL"),
                ("fair_use_amount", "fair_use_amount DECIMAL(12,2) NULL"),
                ("fair_use_unit", "fair_use_unit ENUM('MB', 'GB') NULL"),
                ("fair_use_policy", "fair_use_policy VARCHAR(240) NULL"),
                ("fair_use_action", "fair_use_action ENUM('throttle', 'disconnect') NULL"),
                ("fair_throttle_download", "fair_throttle_download INT NULL"),
                ("fair_throttle_upload", "fair_throttle_upload INT NULL"),
                ("data_allowance_action", "data_allowance_action ENUM('throttle', 'disconnect') NULL"),
                ("data_throttle_download", "data_throttle_download INT NULL"),
                ("data_throttle_upload", "data_throttle_upload INT NULL"),
                ("data_reset_amount", "data_reset_amount INT NULL"),
                ("data_reset_unit", "data_reset_unit ENUM('hours', 'days', 'weeks', 'months') NULL"),
                ("fair_reset_amount", "fair_reset_amount INT NULL"),
                ("fair_reset_unit", "fair_reset_unit ENUM('hours', 'days', 'weeks', 'months') NULL"),
                ("simultaneous_devices", "simultaneous_devices INT NOT NULL DEFAULT 1"),
                ("extra_device_price", "extra_device_price DECIMAL(10,2) NULL"),
                ("extra_period_price", "extra_period_price DECIMAL(10,2) NULL"),
                ("grace_amount", "grace_amount INT NULL"),
                ("grace_unit", "grace_unit ENUM('hours', 'days', 'weeks', 'months') NULL"),
                ("availability_routers", "availability_routers TEXT NULL"),
                ("availability_locations", "availability_locations TEXT NULL"),
                ("availability_service_areas", "availability_service_areas TEXT NULL"),
                ("availability_clients", "availability_clients TEXT NULL"),
                ("applies_to_all", "applies_to_all TINYINT NOT NULL DEFAULT 1"),
                ("image_data_url", "image_data_url MEDIUMTEXT NULL"),
                ("burst_enabled", "burst_enabled TINYINT NOT NULL DEFAULT 0"),
                ("burst_time_seconds", "burst_time_seconds INT NOT NULL DEFAULT 8"),
                ("link_kind", "link_kind ENUM('retail', 'wholesale') NOT NULL DEFAULT 'retail'"),
            ):
                cursor.execute("SHOW COLUMNS FROM company_packages LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE company_packages ADD COLUMN {definition}")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_daraja_settings (
                  id TINYINT NOT NULL PRIMARY KEY,
                  environment ENUM('sandbox', 'live') NOT NULL,
                  account_type ENUM('paybill', 'till') NOT NULL,
                  short_code VARCHAR(10) NOT NULL,
                  consumer_key VARCHAR(128) NOT NULL,
                  consumer_secret VARCHAR(128) NOT NULL,
                  passkey VARCHAR(255) NOT NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_other_gateway (
                  id TINYINT NOT NULL PRIMARY KEY,
                  provider VARCHAR(80) NOT NULL,
                  environment ENUM('sandbox', 'live') NOT NULL,
                  endpoint VARCHAR(255) NOT NULL,
                  public_key VARCHAR(255) NOT NULL,
                  secret_key VARCHAR(255) NOT NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_communication_settings (
                  channel ENUM('sms', 'whatsapp', 'email') NOT NULL PRIMARY KEY,
                  endpoint VARCHAR(255) NOT NULL,
                  sender VARCHAR(120) NOT NULL,
                  api_key VARCHAR(255) NOT NULL,
                  details TEXT NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_profile_settings (
                  id TINYINT NOT NULL PRIMARY KEY,
                  company_name VARCHAR(120) NOT NULL,
                  email VARCHAR(120) NOT NULL DEFAULT '',
                  phone VARCHAR(20) NOT NULL DEFAULT '',
                  website VARCHAR(160) NOT NULL DEFAULT '',
                  address VARCHAR(200) NOT NULL DEFAULT '',
                  logo_data_url MEDIUMTEXT NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_notification_settings (
                  id TINYINT NOT NULL PRIMARY KEY,
                  server_unreachable TINYINT NOT NULL DEFAULT 1,
                  mikrotik_unreachable TINYINT NOT NULL DEFAULT 1,
                  mikrotik_added TINYINT NOT NULL DEFAULT 1,
                  isp_registered TINYINT NOT NULL DEFAULT 1,
                  system_performance TINYINT NOT NULL DEFAULT 1,
                  communications_failed TINYINT NOT NULL DEFAULT 1,
                  payments_failed TINYINT NOT NULL DEFAULT 1,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute("SHOW COLUMNS FROM company_notification_settings LIKE 'system_performance'")
            if cursor.fetchone() is None:
                cursor.execute(
                    "ALTER TABLE company_notification_settings ADD COLUMN system_performance TINYINT NOT NULL DEFAULT 1"
                )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_notification_messages (
                  event_key VARCHAR(64) NOT NULL PRIMARY KEY,
                  message TEXT NOT NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_push_settings (
                  id TINYINT NOT NULL PRIMARY KEY,
                  vapid_public VARCHAR(255) NOT NULL,
                  vapid_private VARCHAR(512) NOT NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS employee_push_subscriptions (
                  endpoint VARCHAR(500) NOT NULL PRIMARY KEY,
                  employee_id CHAR(36) NOT NULL,
                  p256dh VARCHAR(255) NOT NULL,
                  auth VARCHAR(64) NOT NULL,
                  user_agent VARCHAR(255) NOT NULL DEFAULT '',
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_push_dispatches (
                  item_id VARCHAR(96) NOT NULL PRIMARY KEY,
                  sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS employee_notification_reads (
                  employee_id CHAR(36) NOT NULL,
                  item_id VARCHAR(96) NOT NULL,
                  read_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  PRIMARY KEY (employee_id, item_id)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_payment_settings (
                  client_id CHAR(36) NOT NULL,
                  scope ENUM('own', 'company') NOT NULL,
                  environment ENUM('sandbox', 'live') NOT NULL,
                  account_type ENUM('paybill', 'till') NOT NULL,
                  short_code VARCHAR(10) NOT NULL,
                  consumer_key VARCHAR(128) NOT NULL,
                  consumer_secret VARCHAR(128) NOT NULL,
                  passkey VARCHAR(255) NOT NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  PRIMARY KEY (client_id, scope)
                )
                """
            )
            for column, definition in (
                ("callback_url", "callback_url VARCHAR(255) NOT NULL DEFAULT ''"),
                ("confirmation_url", "confirmation_url VARCHAR(255) NOT NULL DEFAULT ''"),
                ("validation_url", "validation_url VARCHAR(255) NOT NULL DEFAULT ''"),
                ("initiator_name", "initiator_name VARCHAR(128) NOT NULL DEFAULT ''"),
                ("security_credential", "security_credential TEXT NULL"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_payment_settings LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE isp_payment_settings ADD COLUMN {definition}")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_payment_preferences (
                  client_id CHAR(36) NOT NULL PRIMARY KEY,
                  mode ENUM('own', 'company') NOT NULL
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS hotspot_purchases (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  device_id CHAR(36) NOT NULL,
                  package_id CHAR(36) NOT NULL,
                  phone VARCHAR(20) NOT NULL,
                  amount DECIMAL(10,2) NOT NULL,
                  checkout_id VARCHAR(64) NOT NULL,
                  mac VARCHAR(20) NOT NULL DEFAULT '',
                  ip VARCHAR(45) NOT NULL DEFAULT '',
                  devices INT NOT NULL DEFAULT 1,
                  periods INT NOT NULL DEFAULT 1,
                  login_url VARCHAR(255) NOT NULL DEFAULT '',
                  orig_url VARCHAR(255) NOT NULL DEFAULT '',
                  username VARCHAR(40) NOT NULL DEFAULT '',
                  password VARCHAR(40) NOT NULL DEFAULT '',
                  status ENUM('pending', 'paid', 'failed') NOT NULL DEFAULT 'pending',
                  authorized TINYINT NOT NULL DEFAULT 0,
                  paid_at TIMESTAMP NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_hotspot_checkout (checkout_id),
                  KEY idx_hotspot_client (client_id, created_at)
                )
                """
            )
            for column, definition in (
                ("devices", "devices INT NOT NULL DEFAULT 1"),
                ("periods", "periods INT NOT NULL DEFAULT 1"),
                ("login_url", "login_url VARCHAR(255) NOT NULL DEFAULT ''"),
                ("orig_url", "orig_url VARCHAR(255) NOT NULL DEFAULT ''"),
                ("mpesa_code", "mpesa_code VARCHAR(20) NOT NULL DEFAULT ''"),
                ("deleted", "deleted TINYINT NOT NULL DEFAULT 0"),
                ("ended_at", "ended_at TIMESTAMP NULL"),
                ("last_verified_at", "last_verified_at DATETIME NULL"),
                ("sms_payment_notified", "sms_payment_notified TINYINT NOT NULL DEFAULT 0"),
            ):
                cursor.execute("SHOW COLUMNS FROM hotspot_purchases LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE hotspot_purchases ADD COLUMN {definition}")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS hotspot_vouchers (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  purchase_id CHAR(36) NOT NULL,
                  device_id CHAR(36) NOT NULL,
                  package_id CHAR(36) NOT NULL,
                  code VARCHAR(20) NOT NULL,
                  username VARCHAR(40) NOT NULL DEFAULT '',
                  password VARCHAR(40) NOT NULL DEFAULT '',
                  seconds INT NOT NULL DEFAULT 0,
                  status ENUM('issued','used','void') NOT NULL DEFAULT 'issued',
                  redeemed_ip VARCHAR(45) NOT NULL DEFAULT '',
                  redeemed_mac VARCHAR(20) NOT NULL DEFAULT '',
                  issued_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  used_at TIMESTAMP NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_hs_voucher_code (code),
                  KEY idx_hs_voucher_purchase (purchase_id),
                  KEY idx_hs_voucher_username (username)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS hotspot_events (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  purchase_id CHAR(36) NOT NULL,
                  username VARCHAR(40) NOT NULL DEFAULT '',
                  event VARCHAR(24) NOT NULL,
                  detail VARCHAR(255) NOT NULL DEFAULT '',
                  seq BIGINT NOT NULL AUTO_INCREMENT,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_hs_event_seq (seq),
                  KEY idx_hs_event_purchase (purchase_id, created_at)
                )
                """
            )
            for table, column, definition in (
                ("hotspot_vouchers", "expired_at", "expired_at TIMESTAMP NULL"),
                ("hotspot_vouchers", "paused_at", "paused_at DATETIME NULL"),
                ("hotspot_vouchers", "paused_seconds", "paused_seconds INT NOT NULL DEFAULT 0"),
                ("hotspot_purchases", "paused_at", "paused_at DATETIME NULL"),
                ("hotspot_purchases", "paused_seconds", "paused_seconds INT NOT NULL DEFAULT 0"),
                ("hotspot_vouchers", "seen_online", "seen_online TINYINT NOT NULL DEFAULT 0"),
                ("hotspot_vouchers", "router_back_at", "router_back_at DATETIME NULL"),
                ("hotspot_purchases", "seen_online", "seen_online TINYINT NOT NULL DEFAULT 0"),
                ("hotspot_purchases", "router_back_at", "router_back_at DATETIME NULL"),
            ):
                cursor.execute(f"SHOW COLUMNS FROM {table} LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
                    if column == "paused_seconds":
                        start_hotspot_clock_now(cursor, table)
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS hotspot_limit_state (
                  device_id CHAR(36) NOT NULL,
                  username VARCHAR(40) NOT NULL,
                  limit_key VARCHAR(8) NOT NULL,
                  base_bytes BIGINT UNSIGNED NOT NULL DEFAULT 0,
                  window_start DATETIME NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  PRIMARY KEY (device_id, username, limit_key)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_communication_settings (
                  client_id CHAR(36) NOT NULL,
                  channel ENUM('sms', 'whatsapp', 'email') NOT NULL,
                  endpoint VARCHAR(255) NOT NULL,
                  sender VARCHAR(120) NOT NULL,
                  api_key VARCHAR(255) NOT NULL,
                  details TEXT NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  PRIMARY KEY (client_id, channel)
                )
                """
            )
            # Secret columns are sealed at rest — widen them to hold the
            # sealed (nonce + mac + ciphertext) form of the longest value.
            for statement in (
                "ALTER TABLE company_daraja_settings MODIFY COLUMN consumer_secret VARCHAR(512) NOT NULL",
                "ALTER TABLE company_daraja_settings MODIFY COLUMN passkey VARCHAR(512) NOT NULL",
                "ALTER TABLE company_other_gateway MODIFY COLUMN secret_key VARCHAR(512) NOT NULL",
                "ALTER TABLE company_communication_settings MODIFY COLUMN api_key VARCHAR(512) NOT NULL",
                "ALTER TABLE isp_payment_settings MODIFY COLUMN consumer_secret VARCHAR(512) NOT NULL",
                "ALTER TABLE isp_payment_settings MODIFY COLUMN passkey VARCHAR(512) NOT NULL",
                "ALTER TABLE isp_communication_settings MODIFY COLUMN api_key VARCHAR(512) NOT NULL",
            ):
                cursor.execute(statement)
            for table in ("company_communication_settings", "isp_communication_settings"):
                cursor.execute(f"SHOW COLUMNS FROM {table} LIKE 'details'")
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN details TEXT NULL")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_communication_preferences (
                  client_id CHAR(36) NOT NULL,
                  channel ENUM('sms', 'whatsapp', 'email') NOT NULL,
                  mode ENUM('own', 'company') NOT NULL,
                  PRIMARY KEY (client_id, channel)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_communication_dispatches (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  channel ENUM('sms', 'whatsapp', 'email') NOT NULL,
                  source VARCHAR(8) NOT NULL DEFAULT 'own',
                  recipient VARCHAR(160) NOT NULL DEFAULT '',
                  subject VARCHAR(200) NOT NULL DEFAULT '',
                  detail VARCHAR(300) NOT NULL DEFAULT '',
                  ok TINYINT NOT NULL DEFAULT 0,
                  reason VARCHAR(400) NOT NULL DEFAULT '',
                  employee VARCHAR(160) NOT NULL DEFAULT '',
                  client VARCHAR(160) NOT NULL DEFAULT '',
                  ref VARCHAR(64) NOT NULL DEFAULT '',
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  KEY idx_isp_dispatch_client (client_id, created_at),
                  KEY idx_isp_dispatch_ref (client_id, ref)
                )
                """
            )
            for column, ddl in (
                ("employee", "VARCHAR(160) NOT NULL DEFAULT ''"),
                ("client", "VARCHAR(160) NOT NULL DEFAULT ''"),
                ("ref", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_communication_dispatches LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(
                        f"ALTER TABLE isp_communication_dispatches ADD COLUMN {column} {ddl}"
                    )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_scheduled_messages (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  channel ENUM('sms', 'whatsapp', 'email') NOT NULL,
                  service ENUM('pppoe', 'hotspot') NOT NULL DEFAULT 'pppoe',
                  subject VARCHAR(200) NOT NULL DEFAULT '',
                  message TEXT NOT NULL,
                  recipient_ids TEXT NOT NULL,
                  recipient_count INT NOT NULL DEFAULT 0,
                  scheduled_at DATETIME NOT NULL,
                  status ENUM('pending', 'sending', 'sent', 'failed', 'cancelled') NOT NULL DEFAULT 'pending',
                  sent INT NOT NULL DEFAULT 0,
                  failed INT NOT NULL DEFAULT 0,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  delivered_at DATETIME NULL,
                  KEY idx_isp_scheduled_due (status, scheduled_at),
                  KEY idx_isp_scheduled_client (client_id, scheduled_at)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_notification_settings (
                  client_id CHAR(36) NOT NULL PRIMARY KEY,
                  mikrotik_onboarded TINYINT NOT NULL DEFAULT 1,
                  mikrotik_unreachable TINYINT NOT NULL DEFAULT 1,
                  mikrotik_no_internet TINYINT NOT NULL DEFAULT 1,
                  client_cannot_surf TINYINT NOT NULL DEFAULT 1,
                  clients_moved TINYINT NOT NULL DEFAULT 1,
                  mass_disconnect TINYINT NOT NULL DEFAULT 1,
                  mass_disconnect_count INT NOT NULL DEFAULT 5,
                  mass_disconnect_minutes INT NOT NULL DEFAULT 5,
                  uplink_renewal_near TINYINT NOT NULL DEFAULT 1,
                  usage_limit_hit TINYINT NOT NULL DEFAULT 1,
                  subscription_ending TINYINT NOT NULL DEFAULT 1,
                  communications_failed TINYINT NOT NULL DEFAULT 1,
                  payments_failed TINYINT NOT NULL DEFAULT 1,
                  server_unreachable TINYINT NOT NULL DEFAULT 1,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            for column, definition in (
                ("clients_moved", "clients_moved TINYINT NOT NULL DEFAULT 1"),
                ("uplink_renewal_near", "uplink_renewal_near TINYINT NOT NULL DEFAULT 1"),
                ("usage_limit_hit", "usage_limit_hit TINYINT NOT NULL DEFAULT 1"),
                ("mass_disconnect", "mass_disconnect TINYINT NOT NULL DEFAULT 1"),
                ("mass_disconnect_count", "mass_disconnect_count INT NOT NULL DEFAULT 5"),
                ("mass_disconnect_minutes", "mass_disconnect_minutes INT NOT NULL DEFAULT 5"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_notification_settings LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(
                        f"ALTER TABLE isp_notification_settings ADD COLUMN {definition}"
                    )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_client_notification_settings (
                  client_id CHAR(36) NOT NULL PRIMARY KEY,
                  account_created TINYINT NOT NULL DEFAULT 1,
                  ticket_received TINYINT NOT NULL DEFAULT 1,
                  technician_assigned TINYINT NOT NULL DEFAULT 1,
                  ticket_updated TINYINT NOT NULL DEFAULT 1,
                  ticket_resolved TINYINT NOT NULL DEFAULT 1,
                  ticket_failed TINYINT NOT NULL DEFAULT 1,
                  subscription_ending TINYINT NOT NULL DEFAULT 1,
                  subscription_expired TINYINT NOT NULL DEFAULT 1,
                  payment_received TINYINT NOT NULL DEFAULT 1,
                  account_activated TINYINT NOT NULL DEFAULT 1,
                  account_paused TINYINT NOT NULL DEFAULT 1,
                  access_adjusted TINYINT NOT NULL DEFAULT 1,
                  maintenance TINYINT NOT NULL DEFAULT 1,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            for column in (
                "account_created", "technician_assigned", "access_adjusted", "maintenance",
                "ticket_resolved", "ticket_failed", "ticket_received", "ticket_updated",
            ):
                cursor.execute(f"SHOW COLUMNS FROM isp_client_notification_settings LIKE '{column}'")
                if cursor.fetchone() is None:
                    cursor.execute(
                        f"ALTER TABLE isp_client_notification_settings ADD COLUMN {column} TINYINT NOT NULL DEFAULT 1"
                    )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_hotspot_notification_settings (
                  client_id CHAR(36) NOT NULL PRIMARY KEY,
                  session_ending TINYINT NOT NULL DEFAULT 1,
                  session_expired TINYINT NOT NULL DEFAULT 1,
                  payment_received TINYINT NOT NULL DEFAULT 1,
                  voucher_activated TINYINT NOT NULL DEFAULT 1,
                  maintenance TINYINT NOT NULL DEFAULT 1,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_employee_notification_settings (
                  client_id CHAR(36) NOT NULL,
                  role VARCHAR(40) NOT NULL DEFAULT '',
                  employee_welcome TINYINT NOT NULL DEFAULT 1,
                  ticket_assigned TINYINT NOT NULL DEFAULT 1,
                  ticket_updated TINYINT NOT NULL DEFAULT 1,
                  client_online TINYINT NOT NULL DEFAULT 1,
                  client_cannot_surf TINYINT NOT NULL DEFAULT 1,
                  client_expired TINYINT NOT NULL DEFAULT 1,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  PRIMARY KEY (client_id, role)
                )
                """
            )
            cursor.execute("SHOW COLUMNS FROM isp_employee_notification_settings LIKE 'role'")
            if cursor.fetchone() is None:
                # Rows were first keyed by client alone — fan each saved row out
                # to every staff role so earlier saves keep applying.
                cursor.execute(
                    "ALTER TABLE isp_employee_notification_settings ADD COLUMN role VARCHAR(40) NOT NULL DEFAULT '' AFTER client_id"
                )
                cursor.execute(
                    "ALTER TABLE isp_employee_notification_settings DROP PRIMARY KEY, ADD PRIMARY KEY (client_id, role)"
                )
                cursor.execute(
                    """
                    INSERT INTO isp_employee_notification_settings
                      (client_id, role, ticket_assigned, ticket_updated, client_online, client_cannot_surf, client_expired)
                    SELECT s.client_id, r.role, s.ticket_assigned, s.ticket_updated,
                           s.client_online, s.client_cannot_surf, s.client_expired
                    FROM isp_employee_notification_settings s
                    JOIN (SELECT 'isp-technician' AS role
                          UNION ALL SELECT 'isp-customercare'
                          UNION ALL SELECT 'isp-manager'
                          UNION ALL SELECT 'isp-sales') r
                    WHERE s.role = ''
                    """
                )
                cursor.execute("DELETE FROM isp_employee_notification_settings WHERE role = ''")
            for column in ("employee_welcome", "ticket_assigned", "ticket_updated", "client_online", "client_cannot_surf", "client_expired"):
                cursor.execute(f"SHOW COLUMNS FROM isp_employee_notification_settings LIKE '{column}'")
                if cursor.fetchone() is None:
                    cursor.execute(
                        f"ALTER TABLE isp_employee_notification_settings ADD COLUMN {column} TINYINT NOT NULL DEFAULT 1"
                    )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_notification_messages (
                  client_id CHAR(36) NOT NULL,
                  audience VARCHAR(16) NOT NULL,
                  event_key VARCHAR(64) NOT NULL,
                  message TEXT NOT NULL,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  PRIMARY KEY (client_id, audience, event_key)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_notification_reads (
                  client_id CHAR(36) NOT NULL,
                  item_id VARCHAR(96) NOT NULL,
                  read_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  PRIMARY KEY (client_id, item_id)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_push_subscriptions (
                  endpoint VARCHAR(500) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  p256dh VARCHAR(255) NOT NULL,
                  auth VARCHAR(64) NOT NULL,
                  user_agent VARCHAR(255) NOT NULL DEFAULT '',
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_push_dispatches (
                  client_id CHAR(36) NOT NULL,
                  item_id VARCHAR(96) NOT NULL,
                  sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  PRIMARY KEY (client_id, item_id)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_company_settings (
                  client_id CHAR(36) NOT NULL PRIMARY KEY,
                  company_name VARCHAR(120) NOT NULL,
                  email VARCHAR(120) NOT NULL DEFAULT '',
                  phone VARCHAR(20) NOT NULL DEFAULT '',
                  website VARCHAR(160) NOT NULL DEFAULT '',
                  address VARCHAR(200) NOT NULL DEFAULT '',
                  logo_data_url MEDIUMTEXT NULL,
                  cpe_user VARCHAR(64) NOT NULL DEFAULT 'telecomadmin',
                  cpe_secret VARCHAR(255) NOT NULL DEFAULT '',
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            for column, definition in (
                ("cpe_user", "cpe_user VARCHAR(64) NOT NULL DEFAULT 'telecomadmin'"),
                ("cpe_secret", "cpe_secret VARCHAR(255) NOT NULL DEFAULT ''"),
                ("min_stk_amount", "min_stk_amount DECIMAL(10,2) NOT NULL DEFAULT 0"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_company_settings LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE isp_company_settings ADD COLUMN {definition}")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS company_adverts (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  partner_name VARCHAR(120) NOT NULL,
                  category VARCHAR(60) NOT NULL DEFAULT '',
                  website VARCHAR(255) NOT NULL DEFAULT '',
                  image_data_url MEDIUMTEXT NULL,
                  enabled TINYINT NOT NULL DEFAULT 1,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_client_adverts (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  partner_name VARCHAR(120) NOT NULL,
                  category VARCHAR(60) NOT NULL DEFAULT '',
                  website VARCHAR(255) NOT NULL DEFAULT '',
                  image_data_url MEDIUMTEXT NULL,
                  enabled TINYINT NOT NULL DEFAULT 1,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  KEY idx_client_advert (client_id)
                )
                """
            )
            for table in ("company_adverts", "isp_client_adverts"):
                cursor.execute(f"SHOW COLUMNS FROM {table} LIKE 'category'")
                if cursor.fetchone() is None:
                    cursor.execute(
                        f"ALTER TABLE {table} ADD COLUMN category VARCHAR(60) NOT NULL DEFAULT ''"
                    )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_client_advert_overrides (
                  client_id CHAR(36) NOT NULL,
                  advert_id CHAR(36) NOT NULL,
                  enabled TINYINT NOT NULL DEFAULT 1,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  PRIMARY KEY (client_id, advert_id)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_client_employees (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  first_name VARCHAR(60) NOT NULL,
                  last_name VARCHAR(60) NOT NULL,
                  title VARCHAR(60) NOT NULL DEFAULT '',
                  email VARCHAR(120) NOT NULL DEFAULT '',
                  phone VARCHAR(20) NOT NULL DEFAULT '',
                  login_code CHAR(6) NOT NULL,
                  password_salt CHAR(32) NOT NULL,
                  password_hash VARCHAR(128) NOT NULL,
                  photo_data_url MEDIUMTEXT NULL,
                  status ENUM('pending', 'active', 'suspended') NOT NULL DEFAULT 'pending',
                  role ENUM('isp-technician', 'isp-customercare', 'isp-manager', 'isp-sales') NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_isp_employee_login (login_code),
                  UNIQUE KEY uq_isp_employee_name (client_id, first_name, last_name),
                  KEY idx_isp_employee_client (client_id)
                )
                """
            )
            for column, definition in (
                ("email", "email VARCHAR(120) NOT NULL DEFAULT ''"),
                ("phone", "phone VARCHAR(20) NOT NULL DEFAULT ''"),
                ("photo_data_url", "photo_data_url MEDIUMTEXT NULL"),
                ("role", "role ENUM('isp-technician', 'isp-customercare', 'isp-manager', 'isp-sales') NULL"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_client_employees LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE isp_client_employees ADD COLUMN {definition}")
            cursor.execute(
                """
                ALTER TABLE isp_client_employees
                MODIFY status ENUM('pending', 'active', 'suspended') NOT NULL DEFAULT 'pending'
                """
            )
            cursor.execute(
                """
                ALTER TABLE isp_client_employees
                MODIFY role ENUM('isp-technician', 'isp-customercare', 'isp-manager', 'isp-sales') NULL
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_onboardings (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  staff_id CHAR(36) NOT NULL,
                  first_name VARCHAR(60) NOT NULL,
                  last_name VARCHAR(60) NOT NULL,
                  phone VARCHAR(20) NOT NULL,
                  email VARCHAR(120) NOT NULL DEFAULT '',
                  building_name VARCHAR(120) NOT NULL DEFAULT '',
                  house_number VARCHAR(40) NOT NULL DEFAULT '',
                  package_name VARCHAR(120) NOT NULL DEFAULT '',
                  status ENUM('pending_activation', 'activated', 'cancelled') NOT NULL DEFAULT 'pending_activation',
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  KEY idx_onboard_client (client_id, status),
                  KEY idx_onboard_staff (staff_id)
                )
                """
            )
            for column, definition in (
                ("router_id", "router_id CHAR(36) NULL"),
                ("package_id", "package_id CHAR(36) NULL"),
                ("serial", "serial VARCHAR(64) NOT NULL DEFAULT ''"),
                ("pppoe_username", "pppoe_username VARCHAR(64) NOT NULL DEFAULT ''"),
                ("pppoe_password", "pppoe_password VARCHAR(64) NOT NULL DEFAULT ''"),
                ("assigned_to", "assigned_to CHAR(36) NULL"),
                ("kind", "kind ENUM('onboarding','fault') NOT NULL DEFAULT 'onboarding'"),
                ("fault_client", "fault_client VARCHAR(120) NOT NULL DEFAULT ''"),
                ("fault_client_id", "fault_client_id CHAR(36) NULL"),
                ("fault_details", "fault_details TEXT NULL"),
                ("scheduled_date", "scheduled_date DATE NULL"),
                ("return_reason", "return_reason TEXT NULL"),
                ("close_reason", "close_reason TEXT NULL"),
                ("claimed_at", "claimed_at TIMESTAMP NULL"),
                ("submitted_at", "submitted_at TIMESTAMP NULL"),
                ("completed_at", "completed_at TIMESTAMP NULL"),
                ("needs_approval", "needs_approval TINYINT(1) NOT NULL DEFAULT 0"),
                ("approved_by", "approved_by CHAR(36) NULL"),
                ("approved_at", "approved_at TIMESTAMP NULL"),
                ("wifi_ssid", "wifi_ssid VARCHAR(64) NOT NULL DEFAULT ''"),
                ("wifi_password", "wifi_password VARCHAR(64) NOT NULL DEFAULT ''"),
            ):
                cursor.execute("SHOW COLUMNS FROM isp_onboardings LIKE %s", (column,))
                if cursor.fetchone() is None:
                    cursor.execute(f"ALTER TABLE isp_onboardings ADD COLUMN {definition}")
            cursor.execute(
                """
                ALTER TABLE isp_onboardings
                MODIFY status ENUM('new','onboarding','pending_activation','completed','cancelled') NOT NULL DEFAULT 'new'
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_payroll_accounts (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  staff_id CHAR(36) NOT NULL,
                  employee_no VARCHAR(40) NOT NULL DEFAULT '',
                  base_salary DECIMAL(12,2) NOT NULL DEFAULT 0,
                  pay_cycle ENUM('weekly','biweekly','monthly') NOT NULL DEFAULT 'monthly',
                  pay_method ENUM('mpesa','bank','cash') NOT NULL DEFAULT 'mpesa',
                  mpesa_phone VARCHAR(20) NOT NULL DEFAULT '',
                  bank_name VARCHAR(80) NOT NULL DEFAULT '',
                  bank_branch VARCHAR(80) NOT NULL DEFAULT '',
                  bank_account VARCHAR(60) NOT NULL DEFAULT '',
                  national_id VARCHAR(20) NOT NULL DEFAULT '',
                  kra_pin VARCHAR(20) NOT NULL DEFAULT '',
                  notes TEXT NULL,
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  UNIQUE KEY uq_payroll_staff (client_id, staff_id),
                  KEY idx_payroll_client (client_id)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS isp_payroll_transactions (
                  id CHAR(36) NOT NULL PRIMARY KEY,
                  client_id CHAR(36) NOT NULL,
                  staff_id CHAR(36) NOT NULL,
                  kind ENUM('salary','bonus','loan','advance','repayment','deduction') NOT NULL,
                  amount DECIMAL(12,2) NOT NULL,
                  period VARCHAR(7) NOT NULL DEFAULT '',
                  method ENUM('mpesa','bank','cash') NOT NULL DEFAULT 'cash',
                  reference VARCHAR(80) NOT NULL DEFAULT '',
                  notes VARCHAR(255) NOT NULL DEFAULT '',
                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  KEY idx_payroll_tx (client_id, staff_id, created_at)
                )
                """
            )
            router_jobs.ensure_tables(cursor)
            pppoe_store.ensure_schema(cursor)
            repaired = pppoe_store.repair_plain_passwords(cursor)
            if repaired:
                print(f"event=pppoe-repair result=resealed count={len(repaired)}", flush=True)
            provisioned = pppoe_store.provision_pending_onboardings(cursor)
            if provisioned:
                print(f"event=pppoe-repair result=provisioned count={len(provisioned)}", flush=True)
            gateway_store.ensure_schema(cursor)
            gateway_store.backfill_gateway_modes(cursor)
            gateway_store.reconcile_company_status(cursor)
            isp_c2b.ensure_schema(cursor)
    finally:
        db.close()


STATIC_TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".map": "application/json",
    ".txt": "text/plain",
    ".webmanifest": "application/manifest+json",
}


def web_root():
    try:
        root = WEB_ROOT.resolve()
    except OSError:
        return None
    return root if root.is_dir() else None


def verify_password(password, salt_hex, stored_hash):
    if stored_hash.startswith("pbkdf2$"):
        _, iteration_text, digest = stored_hash.split("$", 2)
        iterations = int(iteration_text)
        computed = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), iterations).hex()
        return hmac.compare_digest(computed, digest)
    legacy = hashlib.sha256(f"{salt_hex}:{password}".encode()).hexdigest()
    return hmac.compare_digest(legacy, stored_hash)


def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS).hex()
    return salt, f"pbkdf2${ITERATIONS}${digest}"


def digits(value):
    return "".join(character for character in value if character.isdigit())


def stored_router_key(sealed):
    if not sealed:
        return None
    try:
        key = routeros_api.open_password(sealed)
    except routeros_api.RouterError:
        return None
    if len(key) != 44 or not key.endswith("="):
        return None
    return key


def publish_tunnel_peers(cursor):
    import wg_host

    if not wg_host.local_server():
        return
    cursor.execute("SELECT public_key, tunnel_ip FROM isp_mikrotik_devices")
    try:
        wg_host.sync_peers(cursor.fetchall())
    except (OSError, RuntimeError) as error:
        print(f"event=wireguard error={error}", flush=True)


def wireguard_keypair():
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    except ImportError as error:
        raise ApiError(500, "The server cannot generate a device key pair.") from error
    private = X25519PrivateKey.generate()
    private_raw = private.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    public_raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(private_raw).decode(), base64.b64encode(public_raw).decode()


def next_tunnel_ip(cursor):
    cursor.execute("SELECT tunnel_ip FROM isp_mikrotik_devices")
    used = {row["tunnel_ip"] for row in cursor.fetchall()}
    network = wg_host.tunnel_network()
    for candidate in network.hosts():
        address = str(candidate)
        if address != wg_host.HOST_IP and address not in used:
            return address
    raise ApiError(409, f"No free tunnel addresses are left in {network}.")


def delete_mikrotik_records(cursor, client_id, device_id, router_name):
    """Full teardown shared by the manual delete and the stale-onboarding
    reaper — both must leave no device row, peer, or linked record behind."""
    pppoe_store.disconnect_router_clients(
        cursor, client_id, device_id, client_id, f"Router {router_name} was deleted."
    )
    cursor.execute("SELECT nasname FROM isp_radius_nas WHERE router_id = %s", (device_id,))
    nas = cursor.fetchone()
    if nas and nas.get("nasname"):
        cursor.execute("DELETE FROM nas WHERE nasname = %s AND description = %s", (nas["nasname"], device_id))
    cursor.execute("DELETE FROM isp_radius_nas WHERE router_id = %s", (device_id,))
    radius_server.nas_cache_clear()
    cursor.execute(
        "DELETE FROM isp_mikrotik_health_events WHERE device_id = %s AND client_id = %s",
        (device_id, client_id),
    )
    cursor.execute("DELETE FROM isp_wan_uplinks WHERE device_id = %s AND client_id = %s", (device_id, client_id))
    cursor.execute("DELETE FROM isp_wan_audit WHERE device_id = %s AND client_id = %s", (device_id, client_id))
    cursor.execute("DELETE FROM isp_wan_settings WHERE device_id = %s AND client_id = %s", (device_id, client_id))
    cursor.execute("DELETE FROM isp_router_jobs WHERE device_id = %s AND client_id = %s", (device_id, client_id))
    cursor.execute(
        "DELETE FROM isp_mikrotik_action_confirms WHERE device_id = %s AND client_id = %s",
        (device_id, client_id),
    )
    cursor.execute(
        "SELECT id, availability_routers FROM isp_packages WHERE client_id = %s",
        (client_id,),
    )
    for package in cursor.fetchall():
        routers = load_offer_names(package.get("availability_routers"))
        if device_id not in routers:
            continue
        remaining = [item for item in routers if item != device_id]
        cursor.execute(
            "UPDATE isp_packages SET availability_routers = %s WHERE id = %s AND client_id = %s",
            (json.dumps(remaining) if remaining else None, package["id"], client_id),
        )
    cursor.execute(
        "DELETE FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
        (device_id, client_id),
    )
    publish_tunnel_peers(cursor)


# Sites whose location was not picked from a map result land on Nairobi.
DEFAULT_SITE_LATITUDE = -1.2921
DEFAULT_SITE_LONGITUDE = 36.8219


def site_coordinates(payload):
    raw_latitude = payload.get("latitude")
    raw_longitude = payload.get("longitude")
    if raw_latitude in (None, "") and raw_longitude in (None, ""):
        return DEFAULT_SITE_LATITUDE, DEFAULT_SITE_LONGITUDE
    try:
        latitude = float(raw_latitude)
        longitude = float(raw_longitude)
    except (TypeError, ValueError):
        raise ApiError(400, "Enter a valid site location.")
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ApiError(400, "Enter a valid site location.")
    return latitude, longitude


def assert_login_allowed(portal, code):
    entry = LOCKS.get((portal, code))
    if entry and entry["until"] > time.time():
        raise ApiError(429, "Too many sign-in attempts. Try again in 15 minutes.")


def record_failure(portal, code):
    if len(LOCKS) > 50000:
        now = time.time()
        for key, entry in list(LOCKS.items()):
            if not entry["until"] or entry["until"] <= now:
                del LOCKS[key]
    entry = LOCKS.setdefault((portal, code), {"fails": 0, "until": 0})
    if entry["until"] and entry["until"] <= time.time():
        entry["fails"] = 0
        entry["until"] = 0
    entry["fails"] += 1
    if entry["fails"] >= MAX_FAILURES:
        entry["until"] = time.time() + LOCK_SECONDS


def clear_failure(portal, code):
    LOCKS.pop((portal, code), None)


def new_code(prefix, used):
    while True:
        code = prefix + "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        if code not in used:
            return code


def display_account_code(client_code):
    if not client_code:
        return None
    secret = os.environ.get("ISP_ACCOUNT_CODE_SECRET", "isp-centric-account-code")
    digest = hmac.new(secret.encode(), str(client_code).encode(), hashlib.sha256).digest()
    value = int.from_bytes(digest[:8], "big")
    chars = []
    for _ in range(8):
        chars.append(CODE_ALPHABET[value % len(CODE_ALPHABET)])
        value //= len(CODE_ALPHABET)
    return "".join(chars)


def public_client(row):
    return {
        "id": row["id"],
        "firstName": row["first_name"],
        "lastName": row["last_name"],
        "username": row["username"],
        "email": row["email"],
        "phone": row["phone"],
        "loginCode": row["login_code"],
        "photoDataUrl": row.get("photo_data_url") or "",
        "status": row["status"],
        "clientCode": row["client_code"],
        "dashboardCode": display_account_code(row["client_code"]),
        "advertsEnabled": bool(row.get("adverts_enabled")),
    }


def public_employee(row):
    return {
        "id": row["id"],
        "firstName": row["first_name"],
        "lastName": row["last_name"],
        "username": row["username"],
        "email": row["email"],
        "phone": row["phone"],
        "loginCode": row["login_code"],
        "photoDataUrl": row.get("photo_data_url") or "",
        "status": row["status"],
        "employeeCode": row["employee_code"],
        "dashboardCode": display_account_code(row["employee_code"]),
        "role": row["role"],
    }


def public_client_employee(row):
    return {
        "id": row["id"],
        "firstName": row["first_name"],
        "lastName": row["last_name"],
        "title": row["title"] or "",
        "email": row["email"],
        "phone": row["phone"],
        "loginCode": row["login_code"],
        "photoDataUrl": row.get("photo_data_url") or "",
        "status": row["status"],
        "role": row["role"],
        "createdAt": stamp(row["created_at"]),
    }


def clean_staff(payload):
    first = str(payload.get("firstName", "")).strip()
    last = str(payload.get("lastName", "")).strip()
    title = str(payload.get("title", "")).strip()
    email = str(payload.get("email", "")).strip()
    phone = str(payload.get("phone", "")).strip()
    login_code = str(payload.get("loginCode", "")).strip()
    password = str(payload.get("password", "")).strip()
    photo = str(payload.get("photoDataUrl", ""))
    role = str(payload.get("role", "")).strip()
    if not first or not last or len(first) > 60 or len(last) > 60:
        raise ApiError(400, "Enter the employee's first and last name.")
    if len(title) > 60:
        raise ApiError(400, "Keep the job title under 60 characters.")
    if not email or len(email) > 120 or "@" not in email:
        raise ApiError(400, "Enter a valid email address.")
    phone_digits = digits(phone)
    if len(phone_digits) < 10 or len(phone_digits) > 15:
        raise ApiError(400, "Enter a phone number with 10 to 15 digits.")
    if len(login_code) != 6 or not login_code.isdigit():
        raise ApiError(400, "The login code must be 6 digits.")
    if not password.isdigit() or not 6 <= len(password) <= 64:
        raise ApiError(400, "The password must be numbers only, at least 6 digits.")
    if photo and (not photo.startswith("data:image/jpeg") or len(photo) > 200_000):
        raise ApiError(400, "The profile photo could not be accepted.")
    if role and role not in CLIENT_STAFF_ROLES:
        raise ApiError(400, "Choose a valid role for this employee.")
    return {
        "first": first,
        "last": last,
        "title": title,
        "email": email,
        "phone": phone,
        "phone_digits": phone_digits,
        "login_code": login_code,
        "password": password,
        "photo": photo,
        "role": role,
    }


def clean_registration(payload):
    first = str(payload.get("firstName", "")).strip()
    last = str(payload.get("lastName", "")).strip()
    username = str(payload.get("username", "")).strip()
    email = str(payload.get("email", "")).strip()
    phone = str(payload.get("phone", "")).strip()
    login_code = str(payload.get("loginCode", "")).strip()
    password = str(payload.get("password", "")).strip()
    photo = str(payload.get("photoDataUrl", ""))
    if not first or not last or len(first) > 60 or len(last) > 60:
        raise ApiError(400, "Enter a first and last name.")
    if len(username) < 3 or len(username) > 24 or not all(character.isalnum() or character == "_" for character in username):
        raise ApiError(400, "Use 3 to 24 letters, numbers, or underscores.")
    if not email or len(email) > 120 or "@" not in email:
        raise ApiError(400, "Enter a valid email address.")
    phone_digits = digits(phone)
    if len(phone_digits) < 10 or len(phone_digits) > 15:
        raise ApiError(400, "Enter a phone number with 10 to 15 digits.")
    if len(login_code) != 6 or not login_code.isdigit():
        raise ApiError(400, "The login code must be 6 digits.")
    if not password.isdigit() or not 6 <= len(password) <= 64:
        raise ApiError(400, "The password must be numbers only, at least 6 digits.")
    if photo and (not photo.startswith("data:image/jpeg") or len(photo) > 200_000):
        raise ApiError(400, "The profile photo could not be accepted.")
    return {
        "first": first,
        "last": last,
        "username": username,
        "email": email,
        "phone": phone,
        "phone_digits": phone_digits,
        "login_code": login_code,
        "password": password,
        "photo": photo,
    }


def clean_profile(payload, existing):
    photo = str(payload.get("photoDataUrl", "")).strip()
    if photo.startswith("data:image/svg"):
        photo = ""
    data = {
        "firstName": payload.get("firstName", ""),
        "lastName": payload.get("lastName", ""),
        "username": payload.get("username", ""),
        "email": payload.get("email", ""),
        "phone": payload.get("phone", ""),
        "loginCode": str(payload.get("loginCode", "")).strip() or existing["login_code"],
        "password": str(payload.get("password", "")).strip() or "000000",
        "photoDataUrl": photo or existing["photo_data_url"] or "",
    }
    return clean_registration(data)


def phone_pattern(phone_digits):
    return "^[^0-9]*" + "[^0-9]*".join(phone_digits) + "[^0-9]*$"


def unique_taken(cursor, table, column, value, exclude_id):
    extra = " AND id <> %s" if exclude_id else ""
    params = (value, exclude_id) if exclude_id else (value,)
    cursor.execute(f"SELECT id FROM {table} WHERE {column} = %s{extra} LIMIT 1", params)
    return cursor.fetchone() is not None


def unique_phone_taken(cursor, table, phone_digits, exclude_id):
    extra = " AND id <> %s" if exclude_id else ""
    params = (phone_pattern(phone_digits), exclude_id) if exclude_id else (phone_pattern(phone_digits),)
    cursor.execute(f"SELECT id FROM {table} WHERE phone REGEXP %s{extra} LIMIT 1", params)
    return cursor.fetchone() is not None


def assert_unique(cursor, kind, fields, exclude_id=None):
    table = "isp_clients" if kind == "client" else "isp_employees"
    checks = (
        (table, "username", fields["username"], "That username is already in use."),
        (table, "email", fields["email"], "That email is already registered."),
    )
    for target, column, value, message in checks:
        if unique_taken(cursor, target, column, value, exclude_id):
            raise ApiError(409, message)
    if unique_phone_taken(cursor, table, fields["phone_digits"], exclude_id):
        raise ApiError(409, "That phone number is already registered.")
    if unique_taken(cursor, table, "login_code", fields["login_code"], exclude_id):
        label = "an ISP client account" if kind == "client" else "a company employee"
        raise ApiError(409, f"That login code is already in use by {label}.")
    if unique_taken(cursor, "isp_client_employees", "login_code", fields["login_code"], None):
        raise ApiError(409, "That login code is already in use by a staff account.")


def clean_staff_update(payload, existing):
    data = {
        "firstName": payload.get("firstName", ""),
        "lastName": payload.get("lastName", ""),
        "title": existing["title"] or "",
        "email": payload.get("email", ""),
        "phone": payload.get("phone", ""),
        "loginCode": str(payload.get("loginCode", "")).strip() or existing["login_code"],
        "password": str(payload.get("password", "")).strip() or "000000",
        "photoDataUrl": str(payload.get("photoDataUrl", "")) or existing["photo_data_url"] or "",
    }
    return clean_staff(data)


def _staff_role(cursor, staff_id):
    """Role of an ISP staff account — None for the owner session or an
    unknown id."""
    if not staff_id:
        return None
    cursor.execute("SELECT role FROM isp_client_employees WHERE id = %s", (staff_id,))
    row = cursor.fetchone()
    return row["role"] if row else None


def _staff_name(cursor, staff_id):
    """Display name of an ISP staff account — '' for the owner or unknown ids."""
    if not staff_id:
        return ""
    try:
        cursor.execute(
            "SELECT first_name, last_name FROM isp_client_employees WHERE id = %s",
            (staff_id,),
        )
        row = cursor.fetchone() or {}
        return f"{row.get('first_name') or ''} {row.get('last_name') or ''}".strip()
    except Exception:
        return ""


def _ticket_pending_approval(row):
    """A technician-filed ticket holds every client-facing step until an
    approver (owner, manager, or customercare) signs off."""
    return bool(row.get("needs_approval")) and not row.get("approved_at")


def public_onboarding(row):
    sms = row.get("sms") or {}
    return {
        "id": row["id"],
        "firstName": row["first_name"],
        "lastName": row["last_name"],
        "phone": row["phone"],
        "email": row["email"],
        "buildingName": row["building_name"],
        "houseNumber": row["house_number"],
        "routerId": row["router_id"],
        "packageId": row["package_id"],
        "packageName": row["package_name"],
        "serial": row["serial"],
        "pppoeUsername": row["pppoe_username"],
        "pppoePassword": row["pppoe_password"],
        "wifiName": row["wifi_ssid"],
        "wifiPassword": row["wifi_password"],
        "status": row["status"],
        "createdAt": str(row["created_at"]),
        "onboardedBy": row["staff_id"],
        "assignedTo": row["assigned_to"],
        "assignedName": f"{row.get('tech_first') or ''} {row.get('tech_last') or ''}".strip(),
        "smsStatus": ("sent" if sms.get("ok") else "failed") if sms else "",
        "smsSubject": str(sms.get("subject") or ""),
        "smsReason": str(sms.get("reason") or ""),
        "smsAt": str(sms.get("created_at") or ""),
        "kind": row["kind"],
        "faultClient": row["fault_client"],
        "faultClientId": row["fault_client_id"],
        "faultDetails": row["fault_details"] or "",
        "scheduledDate": str(row["scheduled_date"] or ""),
        "returnReason": row["return_reason"] or "",
        "closeReason": row["close_reason"] or "",
        "needsApproval": bool(row.get("needs_approval")),
        "pendingApproval": _ticket_pending_approval(row),
        "approvedBy": row.get("approved_by"),
        "approvedAt": str(row.get("approved_at") or ""),
    }


def _ticket_notify_recipient(cursor, row):
    """Who a ticket SMS goes to — fault tickets reach the affected subscriber,
    onboarding tickets use the captured client details."""
    if str(row.get("kind") or "") == "fault":
        cursor.execute(
            "SELECT first_name, last_name, phone FROM pppoe_subscribers WHERE id = %s AND deleted = 0",
            (row.get("fault_client_id"),),
        )
        sub = cursor.fetchone()
        if sub:
            return {
                "name": f"{sub['first_name'] or ''} {sub['last_name'] or ''}".strip(),
                "phone": str(sub["phone"] or ""),
            }
        # Unregistered-client fault tickets carry the contact on the ticket.
        phone = str(row.get("phone") or "").strip()
        if not phone:
            return None
        return {
            "name": str(row.get("fault_client") or "").strip(),
            "phone": phone,
        }
    return {
        "name": f"{row.get('first_name') or ''} {row.get('last_name') or ''}".strip(),
        "phone": str(row.get("phone") or ""),
    }


def _notify_ticket_received(cursor, row, client_id):
    """Acknowledge a ticket to its client — only called once the ticket is
    client-visible (filed straight into the queue, or just approved)."""
    import pppoe_notify

    try:
        recipient = _ticket_notify_recipient(cursor, row)
        if recipient:
            pppoe_notify.notify_ticket_client(
                cursor,
                client_id,
                recipient,
                "ticketReceived",
                pppoe_notify.ticket_sms_values(row),
                employee=_staff_name(cursor, row.get("staff_id")),
                ref=str(row.get("id") or ""),
            )
    except Exception as error:
        print(f"event=ticket-received-sms ticket={row.get('id')} error={error}", flush=True)


def _notify_ticket_assigned(cursor, row, client_id, technician_id):
    """Tell the ticket's client a technician picked up or was allocated their job."""
    import pppoe_notify

    try:
        cursor.execute(
            "SELECT first_name, last_name, phone FROM isp_client_employees WHERE id = %s",
            (technician_id,),
        )
        staff = cursor.fetchone() or {}
        technician = f"{staff.get('first_name') or ''} {staff.get('last_name') or ''}".strip()
        tech_phone = str(staff.get("phone") or "").strip()
        tech_name = technician
        if technician and tech_phone:
            technician = f"{technician} ({tech_phone})"
        elif tech_phone:
            technician = tech_phone
        if not technician:
            technician = "our technician"
        recipient = _ticket_notify_recipient(cursor, row)
        if recipient:
            pppoe_notify.notify_ticket_client(
                cursor,
                client_id,
                recipient,
                "technicianAssigned",
                {**pppoe_notify.ticket_sms_values(row), "technician": technician},
                employee=tech_name,
                ref=str(row.get("id") or ""),
            )
    except Exception as error:
        print(f"event=ticket-assigned-sms ticket={row.get('id')} error={error}", flush=True)


def _notify_ticket_edited(cursor, row, client_id, actor_id):
    """Ticket edit — text the staff who filed or hold the ticket, and the
    client once the ticket is past approval (a still-pending ticket was never
    acknowledged to them)."""
    import pppoe_notify

    pppoe_notify.notify_ticket_status(cursor, row, "updated", actor_id=actor_id)
    if _ticket_pending_approval(row):
        return
    try:
        recipient = _ticket_notify_recipient(cursor, row)
        if recipient:
            pppoe_notify.notify_ticket_client(
                cursor,
                client_id,
                recipient,
                "ticketUpdated",
                pppoe_notify.ticket_sms_values(row),
                employee=_staff_name(cursor, actor_id),
                ref=str(row.get("id") or ""),
            )
    except Exception as error:
        print(f"event=ticket-edited-sms ticket={row.get('id')} error={error}", flush=True)


def _claim_subscriber_staff(cursor, client_id, pppoe_username, staff_id):
    """Link a provisioned account to the staff member who brought the client
    in — the first claimer wins, so a later submit doesn't steal the sale."""
    if not staff_id or not pppoe_username:
        return
    try:
        cursor.execute(
            """UPDATE pppoe_subscribers SET staff_id = COALESCE(staff_id, %s)
               WHERE client_id = %s AND pppoe_username = %s AND deleted = 0""",
            (staff_id, client_id, pppoe_username),
        )
    except Exception as error:
        print(f"event=staff-claim user={pppoe_username} error={error}", flush=True)


def _notify_ticket_closed(cursor, row, outcome, reason=""):
    """Manual ticket close — text the client that their request was resolved,
    or that it could not be completed (with the reason when one was given)."""
    import pppoe_notify

    try:
        employee = _staff_name(cursor, row.get("assigned_to") or row.get("staff_id"))
        recipient = _ticket_notify_recipient(cursor, row)
        phone = str((recipient or {}).get("phone") or "").strip()
        if not recipient or not phone:
            log_communication_dispatch(
                cursor, row.get("client_id"), "sms", "own",
                str(row.get("phone") or ""), "Ticket closed", "",
                {"ok": False, "reason": "This ticket has no client phone number to notify."},
                employee=employee,
                client=pppoe_notify.ticket_sms_values(row).get("client") or "",
                ref=str(row.get("id") or ""),
            )
            return
        event_key = "ticketResolved" if outcome == "successful" else "ticketFailed"
        pppoe_notify.notify_ticket_client(
            cursor,
            row.get("client_id"),
            recipient,
            event_key,
            {
                **pppoe_notify.ticket_sms_values(row),
                "reason": f"Reason: {reason}. " if reason else "",
            },
            employee=employee,
            ref=str(row.get("id") or ""),
        )
    except Exception as error:
        print(f"event=ticket-close-sms ticket={row.get('id')} error={error}", flush=True)


def _notify_ticket_done(cursor, row):
    """Fault ticket resolved — pay-to-reconnect when the line is still unpaid,
    otherwise confirm the account is active."""
    import pppoe_notify

    try:
        subscriber_id = row.get("fault_client_id")
        if not subscriber_id:
            log_communication_dispatch(
                cursor, row.get("client_id"), "sms", "own",
                str(row.get("fault_client") or row.get("phone") or ""), "Account activated", "",
                {"ok": False, "reason": "This ticket has no linked client account to notify."},
                employee=_staff_name(cursor, row.get("assigned_to") or row.get("staff_id")),
                client=str(row.get("fault_client") or ""),
                ref=str(row.get("id") or ""),
            )
            return
        pppoe_notify.notify_ticket_done(cursor, subscriber_id, ref=str(row.get("id") or ""))
    except Exception as error:
        print(f"event=ticket-done-sms ticket={row.get('id')} error={error}", flush=True)
        log_communication_dispatch(
            cursor, row.get("client_id"), "sms", "own",
            str(row.get("fault_client") or row.get("phone") or ""), "Account activated", "",
            {"ok": False, "reason": str(error)[:400]},
            employee=_staff_name(cursor, row.get("assigned_to") or row.get("staff_id")),
            client=str(row.get("fault_client") or ""),
            ref=str(row.get("id") or ""),
        )


def assert_staff_unique(cursor, client_id, fields, exclude_id=None):
    extra = " AND id <> %s" if exclude_id else ""
    tail = (exclude_id,) if exclude_id else ()
    cursor.execute(
        f"SELECT id FROM isp_client_employees WHERE client_id = %s AND first_name = %s AND last_name = %s{extra}",
        (client_id, fields["first"], fields["last"]) + tail,
    )
    if cursor.fetchone():
        raise ApiError(409, "That name is already used by another employee on this account.")
    cursor.execute(
        f"SELECT id FROM isp_client_employees WHERE client_id = %s AND email = %s{extra}",
        (client_id, fields["email"]) + tail,
    )
    if cursor.fetchone():
        raise ApiError(409, "That email is already used by another employee on this account.")
    cursor.execute(
        f"SELECT id FROM isp_client_employees WHERE client_id = %s AND phone REGEXP %s{extra}",
        (client_id, phone_pattern(fields["phone_digits"])) + tail,
    )
    if cursor.fetchone():
        raise ApiError(409, "That phone number is already used by another employee on this account.")
    if unique_taken(cursor, "isp_employees", "login_code", fields["login_code"], None):
        raise ApiError(409, "That login code is already in use by a company employee.")
    if unique_taken(cursor, "isp_clients", "login_code", fields["login_code"], None):
        raise ApiError(409, "That login code is already in use by an ISP client account.")
    if unique_taken(cursor, "isp_client_employees", "login_code", fields["login_code"], exclude_id):
        raise ApiError(409, "That login code is already in use by another employee on this account.")


PAYROLL_CYCLES = ("weekly", "biweekly", "monthly")
PAYROLL_METHODS = ("mpesa", "bank", "cash")
PAYROLL_KINDS = ("salary", "bonus", "loan", "advance", "repayment", "deduction")


def public_payroll_account(row):
    return {
        "id": row["id"],
        "staffId": row["staff_id"],
        "employeeNo": row["employee_no"] or "",
        "baseSalary": float(row["base_salary"]),
        "payCycle": row["pay_cycle"],
        "payMethod": row["pay_method"],
        "mpesaPhone": row["mpesa_phone"] or "",
        "bankName": row["bank_name"] or "",
        "bankBranch": row["bank_branch"] or "",
        "bankAccount": row["bank_account"] or "",
        "nationalId": row["national_id"] or "",
        "kraPin": row["kra_pin"] or "",
        "notes": row["notes"] or "",
        "createdAt": stamp(row["created_at"]),
        "updatedAt": stamp(row["updated_at"]),
    }


def public_payroll_transaction(row):
    return {
        "id": row["id"],
        "staffId": row["staff_id"],
        "kind": row["kind"],
        "amount": float(row["amount"]),
        "period": row["period"] or "",
        "method": row["method"],
        "reference": row["reference"] or "",
        "notes": row["notes"] or "",
        "createdAt": stamp(row["created_at"]),
    }


def clean_amount(value, message="Enter a valid amount."):
    try:
        amount = round(float(str(value).replace(",", "").strip()), 2)
    except (TypeError, ValueError):
        raise ApiError(400, message)
    if not 0 < amount <= 99_999_999:
        raise ApiError(400, message)
    return amount


def clean_payroll(payload):
    employee_no = str(payload.get("employeeNo", "")).strip()[:40]
    base_salary = clean_amount(payload.get("baseSalary", 0), "Enter the employee's base salary.")
    pay_cycle = str(payload.get("payCycle", "")).strip()
    if pay_cycle not in PAYROLL_CYCLES:
        raise ApiError(400, "Choose how often this employee is paid.")
    pay_method = str(payload.get("payMethod", "")).strip()
    if pay_method not in PAYROLL_METHODS:
        raise ApiError(400, "Choose a payment method.")
    mpesa_phone = str(payload.get("mpesaPhone", "")).strip()[:20]
    bank_name = str(payload.get("bankName", "")).strip()[:80]
    bank_branch = str(payload.get("bankBranch", "")).strip()[:80]
    bank_account = str(payload.get("bankAccount", "")).strip()[:60]
    if pay_method == "mpesa" and not 10 <= len(digits(mpesa_phone)) <= 15:
        raise ApiError(400, "Enter the M-Pesa phone number used for salary payments.")
    if pay_method == "bank" and (not bank_name or not bank_account):
        raise ApiError(400, "Enter the bank name and account number used for salary payments.")
    return {
        "employee_no": employee_no,
        "base_salary": base_salary,
        "pay_cycle": pay_cycle,
        "pay_method": pay_method,
        "mpesa_phone": mpesa_phone if pay_method == "mpesa" else "",
        "bank_name": bank_name if pay_method == "bank" else "",
        "bank_branch": bank_branch if pay_method == "bank" else "",
        "bank_account": bank_account if pay_method == "bank" else "",
        "national_id": str(payload.get("nationalId", "")).strip()[:20],
        "kra_pin": str(payload.get("kraPin", "")).strip()[:20],
        "notes": str(payload.get("notes", "")).strip()[:2000],
    }


def clean_payroll_transaction(payload):
    kind = str(payload.get("kind", "")).strip()
    if kind not in PAYROLL_KINDS:
        raise ApiError(400, "Choose the type of payment to record.")
    amount = clean_amount(payload.get("amount", 0))
    method = str(payload.get("method", "")).strip()
    if method not in PAYROLL_METHODS:
        raise ApiError(400, "Choose how the payment was made.")
    period = str(payload.get("period", "")).strip()
    if period and not re.match(r"^\d{4}-\d{2}$", period):
        raise ApiError(400, "Enter the pay period as YYYY-MM.")
    return {
        "kind": kind,
        "amount": amount,
        "period": period,
        "method": method,
        "reference": str(payload.get("reference", "")).strip()[:80],
        "notes": str(payload.get("notes", "")).strip()[:255],
    }


def payroll_totals(row):
    lent = float(row["lent"] or 0)
    repaid = float(row["repaid"] or 0)
    return {
        "paidOut": float(row["paid_out"] or 0),
        "paidMonth": float(row["paid_month"] or 0),
        "deducted": float(row["deducted"] or 0),
        "outstanding": round(lent - repaid, 2),
    }


def session_account_id(cursor, token, kind):
    if not token:
        return None
    cursor.execute(
        "SELECT account_id FROM isp_sessions WHERE token = %s AND account_kind = %s AND created_at >= DATE_SUB(NOW(), INTERVAL %s SECOND)",
        (token, kind, SESSION_SECONDS),
    )
    row = cursor.fetchone()
    if not row:
        return None
    # Staff sign-ins are tracked separately so the performance report keeps
    # working after logout — bump last activity at most once a minute.
    cursor.execute(
        """UPDATE isp_staff_signins SET last_seen_at = NOW()
           WHERE token = %s AND signed_out_at IS NULL
             AND last_seen_at < DATE_SUB(NOW(), INTERVAL 60 SECOND)""",
        (token,),
    )
    return row["account_id"]


def approved_account(cursor, table, account_id):
    cursor.execute(f"SELECT status FROM {table} WHERE id = %s", (account_id,))
    row = cursor.fetchone()
    return row if row and row["status"] == "approved" else None


def reviewer_access(cursor, employee_id):
    cursor.execute("SELECT id FROM isp_employees WHERE status = 'approved' AND role = 'director'")
    directors = {row["id"] for row in cursor.fetchall()}
    if not directors:
        return "bootstrap"
    if employee_id in directors:
        return "allowed"
    return "denied"


def require_reviewer(cursor, employee_token):
    employee_id = session_account_id(cursor, employee_token, "employee")
    if not employee_id:
        raise ApiError(401, "Sign in to an employee account before reviewing accounts.")
    if not approved_account(cursor, "isp_employees", employee_id):
        raise ApiError(403, "An approved employee account is required to review accounts.")
    if reviewer_access(cursor, employee_id) == "denied":
        raise ApiError(403, "Only a signed-in Director can review accounts.")


def require_director(cursor, employee_token, subject="the company gateway"):
    """Director-only gate for the pooled-collection gateway. Other company
    settings may be read by any approved employee; money movement may not."""
    employee_id = session_account_id(cursor, employee_token, "employee")
    if not employee_id:
        raise ApiError(401, f"Sign in to the employee account before managing {subject}.")
    cursor.execute("SELECT status, role FROM isp_employees WHERE id = %s", (employee_id,))
    employee = cursor.fetchone()
    if not employee or employee["status"] != "approved":
        raise ApiError(403, f"An approved employee account is required to manage {subject}.")
    if (employee["role"] or "") != "director":
        raise ApiError(403, f"Only a signed-in Director can manage {subject}.")
    return employee_id


def session_opened_by(cursor, token):
    """Employee id when this client session was opened by staff via the
    director's "enter client portal" action — such sessions are read-only."""
    if not token:
        return None
    cursor.execute(
        "SELECT opened_by FROM isp_sessions WHERE token = %s AND account_kind = 'client'",
        (token,),
    )
    row = cursor.fetchone()
    return (row or {}).get("opened_by")


def session_staff_id(cursor, token):
    """Isp_client_employees id when this client session belongs to one of the
    ISP's own staff sign-ins — owner-only secrets stay hidden from them."""
    if not token:
        return None
    cursor.execute(
        "SELECT staff_id FROM isp_staff_signins WHERE token = %s AND signed_out_at IS NULL",
        (token,),
    )
    row = cursor.fetchone()
    return (row or {}).get("staff_id")


def owner_session_view(cursor, token):
    """True only for the account owner's own session — not staff sign-ins
    and not director-entered sessions."""
    return not session_opened_by(cursor, token) and not session_staff_id(cursor, token)


def require_owner_client(cursor, token, subject="payment settings"):
    """The ISP owner's own session — staff sign-ins and director-entered
    sessions may read but never change destination, timing, or gateway mode."""
    client_id = session_account_id(cursor, token, "client")
    if not client_id:
        raise ApiError(401, f"Sign in to the ISP client account before managing {subject}.")
    if not approved_account(cursor, "isp_clients", client_id):
        raise ApiError(403, "That account is still waiting for approval.")
    if session_opened_by(cursor, token) or session_staff_id(cursor, token):
        raise ApiError(403, f"Only the account owner can change {subject}.")
    return client_id


SETTINGS_CODE_TTL_MINUTES = 10
SETTINGS_CODE_RESEND_SECONDS = 45
SETTINGS_CODE_MAX_ATTEMPTS = 5
SETTINGS_CODE_MAX_PER_HOUR = 8
SETTINGS_UNLOCK_MINUTES = 30


def _mask_email(address):
    address = str(address or "").strip()
    if "@" not in address:
        return f"{address[:1]}•••" if address else ""
    local, domain = address.split("@", 1)
    return f"{local[:2]}•••@{domain}" if len(local) > 2 else f"{local[:1]}•••@{domain}"


def _mask_phone(phone):
    phone = str(phone or "").strip()
    return f"•••••{phone[-3:]}" if len(phone) > 4 else phone


def issue_settings_verification(cursor, client_id, purpose="gateway-settings"):
    """Password confirmed — send a 6-digit code on the account's configured
    email/SMS channels and stage its salted hash for the verify step."""
    import pppoe_notify

    cursor.execute(
        """
        SELECT id, delivery, created_at FROM isp_settings_verifications
        WHERE client_id = %s AND purpose = %s AND used_at IS NULL AND expires_at > NOW()
        ORDER BY created_at DESC LIMIT 1
        """,
        (client_id, purpose),
    )
    current = cursor.fetchone()
    if current:
        age = (datetime.now() - (current.get("created_at") or datetime.now())).total_seconds()
        if age < SETTINGS_CODE_RESEND_SECONDS:
            delivery = json.loads(current.get("delivery") or "[]")
            return {
                "resent": False,
                "retryAfterSeconds": int(SETTINGS_CODE_RESEND_SECONDS - age),
                "expiresInMinutes": SETTINGS_CODE_TTL_MINUTES,
                "sent": delivery,
            }
    cursor.execute(
        """
        SELECT COUNT(*) AS n FROM isp_settings_verifications
        WHERE client_id = %s AND purpose = %s AND created_at >= %s
        """,
        (client_id, purpose, datetime.now() - timedelta(hours=1)),
    )
    if int((cursor.fetchone() or {}).get("n") or 0) >= SETTINGS_CODE_MAX_PER_HOUR:
        raise ApiError(429, "Too many verification codes requested — wait a while and try again.")

    code = f"{secrets.randbelow(1000000):06d}"
    row_id = str(uuid.uuid4())
    salt = secrets.token_hex(16)
    cursor.execute(
        "UPDATE isp_settings_verifications SET used_at = NOW() "
        "WHERE client_id = %s AND purpose = %s AND used_at IS NULL",
        (client_id, purpose),
    )
    cursor.execute(
        """
        INSERT INTO isp_settings_verifications
          (id, client_id, purpose, code_salt, code_hash, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (
            row_id, client_id, purpose, salt,
            hashlib.sha256(f"{salt}:{code}".encode()).hexdigest(),
            datetime.now() + timedelta(minutes=SETTINGS_CODE_TTL_MINUTES),
        ),
    )

    cursor.execute(
        "SELECT first_name, email, phone FROM isp_clients WHERE id = %s", (client_id,))
    owner = cursor.fetchone() or {}
    name = str(owner.get("first_name") or "").strip() or "there"
    message = (
        f"Hello {name}, your ISP CENTRIC verification code is {code}. "
        f"It expires in {SETTINGS_CODE_TTL_MINUTES} minutes. "
        "If you did not request it, sign in and change your account password."
    )
    sent = []
    reasons = []
    email = str(owner.get("email") or "").strip()
    if email and "@" in email:
        import html as html_lib

        html_body = (
            '<!doctype html><html><body style="font-family:Segoe UI,Arial,sans-serif;'
            f'line-height:1.5;color:#0f172a"><p>Hello {html_lib.escape(name)},</p>'
            "<p>Use this code to unlock your payout settings:</p>"
            f'<p style="font-size:28px;font-weight:700;letter-spacing:8px">{code}</p>'
            f"<p>It expires in {SETTINGS_CODE_TTL_MINUTES} minutes. "
            "If you did not request it, sign in and change your account password.</p>"
            "</body></html>"
        )
        result = pppoe_notify.send_client_email(
            cursor, client_id, email, "Your payout settings verification code",
            message, html_body)
        if result.get("ok"):
            sent.append({"channel": "email", "destination": _mask_email(email)})
        else:
            reasons.append(str(result.get("reason") or "The email could not be sent."))
    phone = str(owner.get("phone") or "").strip()
    if phone:
        result = pppoe_notify.send_client_sms(
            cursor, client_id, phone, message, subject="Payout settings verification")
        if result.get("ok"):
            sent.append({"channel": "sms", "destination": _mask_phone(phone)})
        else:
            reasons.append(str(result.get("reason") or "The SMS could not be sent."))
    if not sent:
        cursor.execute("DELETE FROM isp_settings_verifications WHERE id = %s", (row_id,))
        reason = reasons[0] if reasons else "Add an email or phone number to the account first."
        raise ApiError(400, f"The verification code could not be sent — {reason}")
    cursor.execute(
        "UPDATE isp_settings_verifications SET delivery = %s WHERE id = %s",
        (json.dumps(sent)[:300], row_id),
    )
    return {
        "resent": True,
        "retryAfterSeconds": SETTINGS_CODE_RESEND_SECONDS,
        "expiresInMinutes": SETTINGS_CODE_TTL_MINUTES,
        "sent": sent,
    }


def consume_settings_verification(cursor, client_id, purpose, code):
    """Single-use 6-digit code check — raises ApiError on any mismatch."""
    cursor.execute(
        """
        SELECT id, code_salt, code_hash, attempts FROM isp_settings_verifications
        WHERE client_id = %s AND purpose = %s AND used_at IS NULL AND expires_at > NOW()
        ORDER BY created_at DESC LIMIT 1
        """,
        (client_id, purpose),
    )
    row = cursor.fetchone()
    if not row:
        raise ApiError(400, "Request a new verification code first.")
    if int(row.get("attempts") or 0) >= SETTINGS_CODE_MAX_ATTEMPTS:
        raise ApiError(400, "Too many wrong codes — request a new verification code.")
    candidate = hashlib.sha256(f"{row['code_salt']}:{code}".encode()).hexdigest()
    if not hmac.compare_digest(candidate, row["code_hash"]):
        cursor.execute(
            "UPDATE isp_settings_verifications SET attempts = attempts + 1 WHERE id = %s",
            (row["id"],),
        )
        raise ApiError(400, "That code doesn't match — check the latest email or SMS and try again.")
    cursor.execute(
        "UPDATE isp_settings_verifications SET used_at = NOW() WHERE id = %s", (row["id"],))


def settings_verified_recently(cursor, client_id, purpose="gateway-settings"):
    """A consumed code inside the unlock window lets follow-up saves through."""
    cursor.execute(
        """
        SELECT id FROM isp_settings_verifications
        WHERE client_id = %s AND purpose = %s AND used_at IS NOT NULL AND used_at >= %s
        LIMIT 1
        """,
        (client_id, purpose, datetime.now() - timedelta(minutes=SETTINGS_UNLOCK_MINUTES)),
    )
    return cursor.fetchone() is not None


HOTSPOT_PREVIEW_TOKENS = {
    "ip": "10.5.50.23",
    "mac": "8A:4F:7D:2C:91:B6",
    "mac-esc": "8A%3A4F%3A7D%3A2C%3A91%3AB6",
    "link-login": "http://10.5.50.1/login",
    "link-login-only": "http://10.5.50.1/login",
    "link-status": "http://10.5.50.1/status",
    "link-orig": "http://example.com/",
    "link-orig-esc": "http%3A%2F%2Fexample.com%2F",
    "error": "Your session ended — pay again to get back online.",
    "username": "hs-1a2b3c4d",
    "uptime": "0h42m",
    "session-time-left": "23h18m",
    "bytes-in-nice": "84 MB",
    "bytes-out-nice": "412 MB",
    "identity": "HotSpot",
    "hostname": "guest-phone",
}

def hotspot_preview_html(body):
    """Fill the RouterOS $(...) tokens with samples and drop the meta refresh
    so the preview stays on the page instead of forwarding to the portal."""
    html = body.decode("utf-8")
    html = re.sub(
        r"\$\(([\w-]+)\)",
        lambda match: HOTSPOT_PREVIEW_TOKENS.get(match.group(1), match.group(0)),
        html,
    )
    return re.sub(r'<meta[^>]*http-equiv="refresh"[^>]*>', "", html, flags=re.IGNORECASE)


# Fallback pay settings so the interactive preview still shows the full
# M-Pesa flow when the account has not saved Daraja details yet. Display-only:
# the simulated payment never calls Daraja, so nothing is ever charged.
PORTAL_PREVIEW_PAYMENT = {
    "account_type": "paybill",
    "short_code": "522001",
}

PREVIEW_BANNER = (
    '<div class=card><div style="margin:-6px 0 14px;padding:6px 10px;background:#fef3c7;color:#92400e;'
    "font-size:11px;font-weight:700;letter-spacing:.06em;text-align:center;border-radius:8px;"
    'text-transform:uppercase">Preview — nothing here is charged or saved</div>'
)

# Answers the pay pages' fetch calls with a scripted M-Pesa flow so the whole
# journey — pick a package, "pay", wait for the PIN, then land on a dummy
# speed test — runs end-to-end without touching Daraja, the database,
# or the router. Once the page sends a pay request a small panel asks the
# person previewing to approve or decline the simulated M-Pesa prompt;
# declining makes the status poll answer "failed" so the page itself shows
# the reason and asks the customer to try again.
PREVIEW_STUB = """
<script>
(function(){
var SIG=__SIG__;
var polls=0,onl=0,devices=1,outcome=null;
var codes=['4821K','7359M','2048P','6613T','9175W','3407B','5298F','1842H','8564N','2736R'];
var realFetch=window.fetch;
function js(o){return Promise.resolve(new Response(JSON.stringify(o),{status:200,headers:{"Content-Type":"application/json"}}));}
function simPanel(){
 var old=document.getElementById('pv-sim');if(old)old.remove();
 var d=document.createElement('div');
 d.id='pv-sim';
 d.style.cssText='position:fixed;left:12px;right:12px;bottom:12px;z-index:2147483647;background:#0b1220;color:#e2e8f0;border-radius:12px;padding:12px 14px;box-shadow:0 10px 32px rgba(2,6,23,.45);font:13px/1.5 -apple-system,Segoe UI,Roboto,sans-serif';
 d.innerHTML='<div style="font-size:11px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;color:#fbbf24;margin-bottom:4px">Preview simulation</div>'
  +'<div style="margin-bottom:10px;color:#cbd5e1">The M-Pesa prompt is on the phone. Pick what the customer does:</div>'
  +'<button type=button id=pv-ok style="border:0;border-radius:9px;padding:9px 14px;font-weight:700;font-size:13px;background:#22c55e;color:#052e16;cursor:pointer;margin-right:8px">Approve payment</button>'
  +'<button type=button id=pv-no style="border:0;border-radius:9px;padding:9px 14px;font-weight:700;font-size:13px;background:#ef4444;color:#fff;cursor:pointer">Decline payment</button>';
 document.body.appendChild(d);
 d.querySelector('#pv-ok').onclick=function(){outcome='paid';d.remove();};
 d.querySelector('#pv-no').onclick=function(){outcome='failed';d.remove();};
}
window.fetch=function(u,o){
 var p=String(u);
 if(p==='/hotspot/pay'){try{devices=Math.min(50,Math.max(1,parseInt(JSON.parse(o.body).devices,10)||1));}catch(e){}polls=0;outcome=null;simPanel();return js({checkoutId:'demo-'+Date.now()});}
 if(p.indexOf('/hotspot/status')===0){polls+=1;if(outcome==='failed')return js({state:'failed',reason:'The M-Pesa prompt was declined on the phone.'});if(outcome!=='paid'||polls<3)return js({state:'pending'});var vs=[];for(var i=0;i<devices;i++)vs.push({code:codes[i%codes.length],status:i===0?'used':'issued'});return js({state:'paid',purchase:'demo-purchase',username:'hs-demo1a2b',password:'demo1a2b',vouchers:vs});}
 if(p.indexOf('/hotspot/offers')===0)return js({state:'sale',sig:SIG});
 if(p==='/hotspot/redeem')return js({state:'connected',purchase:'demo-purchase'});
 if(p==='/pay'){polls=0;onl=0;outcome=null;simPanel();return js({checkoutId:'demo-'+Date.now()});}
 if(p.indexOf('/pay/status')===0){polls+=1;if(outcome==='failed')return js({state:'failed',reason:'The M-Pesa prompt was declined on the phone.'});if(outcome!=='paid'||polls<3)return js({state:'pending'});return js({state:'paid',voucher:codes[0]});}
 if(p.indexOf('/pay/online')===0){onl+=1;if(onl<3)return js({state:'connecting'});return js({state:'online'});}
 if(p.indexOf('/pay/offers')===0)return js({state:'sale',sig:SIG});
 return realFetch.apply(this,arguments);
};
})();
</script>
"""


# Landing page shown when the preview's "Done — continue" is pressed. The
# sandboxed preview frame cannot send the session cookie, so this page is
# fully self-contained and needs no account data — it stands in for the
# customer's own destination once they are online.
SPEEDTEST_HTML = """<!doctype html>
<html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Internet speed test</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:radial-gradient(1100px 700px at 50% -10%,#16233f,#0b1220);color:#e2e8f0;font:15px/1.55 -apple-system,"Segoe UI",Roboto,sans-serif}
.box{width:320px;background:rgba(17,28,51,.92);border:1px solid #22345c;border-radius:20px;padding:26px 26px 18px;box-shadow:0 24px 60px rgba(0,0,0,.5);text-align:center}
.brand{font-size:11px;font-weight:800;letter-spacing:.14em;text-transform:uppercase;color:#38bdf8}
.num{font-size:56px;font-weight:800;color:#fff;font-variant-numeric:tabular-nums;line-height:1;margin:16px 0 2px}
.unit{font-size:14px;color:#94a3b8;font-weight:600}
.row{display:flex;justify-content:space-between;margin-top:14px;font-size:13px;color:#94a3b8}
.row b{color:#e2e8f0;font-variant-numeric:tabular-nums}
.note{margin-top:18px;font-size:11px;color:#64748b;border-top:1px dashed #334155;padding-top:12px}
</style></head><body>
<div class=box>
<div class=brand>Speed test</div>
<div class=num id=n>0.0</div><div class=unit id=u>connecting…</div>
<div class=row><span>Ping</span><b id=pg>— ms</b></div>
<div class=row><span>Download</span><b id=dl>— Mbps</b></div>
<div class=row><span>Upload</span><b id=ul>— Mbps</b></div>
<div class=note>You are online — this speed test is simulated for the preview.</div>
</div>
<script>
(function(){
var n=document.getElementById('n'),u=document.getElementById('u');
var pg=document.getElementById('pg'),dl=document.getElementById('dl'),ul=document.getElementById('ul');
var ping=6+Math.floor(Math.random()*14),down=18+Math.random()*40,up=6+Math.random()*20;
pg.textContent=ping+' ms';
function run(target,label,done){
 u.textContent='Mbps '+label;var t0=null;
 function step(ts){if(!t0)t0=ts;var k=Math.min(1,(ts-t0)/1800);var e=1-Math.pow(1-k,3);n.textContent=(target*e).toFixed(1);if(k<1)requestAnimationFrame(step);else if(done)done();}
 requestAnimationFrame(step);
}
setTimeout(function(){run(down,'download',function(){dl.textContent=down.toFixed(1)+' Mbps';setTimeout(function(){run(up,'upload',function(){ul.textContent=up.toFixed(1)+' Mbps';});},500);});},600);
})();
</script></body></html>"""


def portal_preview_html(body, sig="", interactive=False, images=None):
    html = hotspot_preview_html(body)
    html = html.replace("'/thank-you", "'/api/portal-preview/speedtest")
    # Live pages fetch package art from the portal's /pkg-img endpoint; the
    # preview has no portal origin, so the stored data URLs are swapped back
    # in — preview weight does not matter the way the captive pages' does.
    # URLs may include &v=<image_sig> for browser caching on the live portal.
    for package_id, data_url in (images or {}).items():
        if data_url:
            html = re.sub(
                rf'src="/pkg-img\?id={re.escape(str(package_id))}(?:&amp;v=[^"]*|&v=[^"]*)?"',
                f'src="{data_url}"',
                html,
            )
    if interactive:
        stub = PREVIEW_STUB.replace("__SIG__", json.dumps(sig))
        html = html.replace("<div class=card>", PREVIEW_BANNER, 1).replace("</body>", stub + "</body>")
    return html


class PreviewPage:
    __slots__ = ("html",)

    def __init__(self, html):
        self.html = html


def gateway_feed_items(cursor, audience, client_id=None):
    """Gateway notices merged into the existing feeds — same item shape. A
    notice kind matching a notification event keeps it so the feed labels and
    groups it properly; anything else stays a generic 'gateway' item."""
    items = []
    known = ISP_NOTIFICATION_TOGGLES if audience == "client" else NOTIFICATION_TOGGLES
    for row in gateway_notify.feed_items(cursor, audience, client_id=client_id, limit=50):
        kind = str(row.get("kind") or "")
        items.append(
            {
                "id": f"gateway-{row['id']}",
                "kind": kind if kind in known else "gateway",
                "subject": row["subject"],
                "detail": row["detail"],
                "at": stamp(row["created_at"]),
                "open": False,
            }
        )
    return items


def company_notification_items(cursor):
    """The company feed as data — shared by the notifications page and the
    push dispatcher, which diffs it to find genuinely new events."""
    cursor.execute("SELECT * FROM company_notification_settings WHERE id = 1")
    prefs = public_notification_settings(cursor.fetchone(), NOTIFICATION_TOGGLES)
    items = []
    if prefs["ispRegistered"]:
        cursor.execute(
            """
            SELECT id, first_name, last_name, status, created_at
            FROM isp_clients
            ORDER BY created_at DESC
            LIMIT 20
            """
        )
        for row in cursor.fetchall():
            name = f"{row['first_name']} {row['last_name']}".strip()
            items.append(
                {
                    "id": f"client-{row['id']}",
                    "kind": "ispRegistered",
                    "subject": "New ISP registered",
                    "detail": f"{name} signed up — status {row['status']}.",
                    "at": stamp(row["created_at"]),
                    "open": row["status"] == "pending",
                }
            )
    if prefs["mikrotikAdded"]:
        cursor.execute(
            """
            SELECT d.id, d.name, d.created_at, c.first_name, c.last_name
            FROM isp_mikrotik_devices d
            JOIN isp_clients c ON c.id = d.client_id
            ORDER BY d.created_at DESC
            LIMIT 20
            """
        )
        for row in cursor.fetchall():
            owner = f"{row['first_name']} {row['last_name']}".strip()
            items.append(
                {
                    "id": f"device-{row['id']}",
                    "kind": "mikrotikAdded",
                    "subject": "MikroTik onboarded",
                    "detail": f"{row['name']} was onboarded by {owner}.",
                    "at": stamp(row["created_at"]),
                    "open": False,
                }
            )
    if prefs["mikrotikUnreachable"]:
        cursor.execute(
            """
            SELECT e.id, e.subject, e.reason, e.started_at, e.ended_at,
                   d.name AS device_name, c.first_name, c.last_name
            FROM isp_mikrotik_health_events e
            JOIN isp_mikrotik_devices d ON d.id = e.device_id
            JOIN isp_clients c ON c.id = e.client_id
            ORDER BY e.started_at DESC
            LIMIT 30
            """
        )
        for row in cursor.fetchall():
            ended = row["ended_at"] is not None
            owner = f"{row['first_name']} {row['last_name']}".strip()
            items.append(
                {
                    "id": f"health-{row['id']}",
                    "kind": "mikrotikUnreachable",
                    "subject": row["subject"],
                    "detail": f"{row['device_name']} ({owner}): {row['reason']}" + ("" if ended else " — still down."),
                    "at": stamp(row["started_at"]),
                    "open": not ended,
                }
            )
    if prefs["systemPerformance"]:
        items += system_performance_feed_items(cursor)
    items += gateway_feed_items(cursor, "company")
    items.sort(key=lambda item: item["at"] or "", reverse=True)
    return items


SYSTEM_HEALTH_SUBJECTS = (
    "CPU",
    "Memory",
    "Disk space",
    "Database",
    "System performance",
    "VPS connection",
)


def system_health_observations(snapshot, measured=None):
    """Map a live snapshot to (subject, reason, severity) for open drops, or
    (subject, None, None) when that check recovered. Only subjects listed in
    `measured` are updated — callers that skip a probe leave those rows alone."""
    observations = []
    measured = set(measured or SYSTEM_HEALTH_SUBJECTS)

    def percent_issue(subject, percent, detail):
        if subject not in measured:
            return
        if percent is None:
            # Host could not report this metric (common on Windows) — leave alone.
            return
        if percent < 75:
            observations.append((subject, None, None))
            return
        band = "critical" if percent >= 90 else "warning"
        observations.append((subject, f"{detail} — {band} threshold.", band))

    cpu = snapshot.get("cpu") or {}
    percent = cpu.get("percent")
    if "CPU" in measured and percent is not None:
        load = cpu.get("load1")
        cores = cpu.get("cores") or 1
        detail = (
            f"Host CPU is at {percent}% (load {load} across {cores} cores)"
            if load is not None
            else f"Host CPU is at {percent}%"
        )
        percent_issue("CPU", percent, detail)

    memory = snapshot.get("memory")
    if "Memory" in measured and memory and memory.get("percent") is not None:
        percent_issue(
            "Memory",
            memory.get("percent"),
            f"Memory is at {memory.get('percent')}% "
            f"({_format_bytes(memory.get('used') or 0)} of {_format_bytes(memory.get('total') or 0)})",
        )

    disk = snapshot.get("disk") or {}
    if "Disk space" in measured and disk.get("percent") is not None:
        percent_issue(
            "Disk space",
            disk.get("percent"),
            f"Disk is at {disk.get('percent')}% with {_format_bytes(disk.get('free') or 0)} free",
        )

    database = snapshot.get("database") or {}
    db_ms = database.get("latencyMs")
    if "Database" in measured and db_ms is not None:
        if db_ms < 500:
            observations.append(("Database", None, None))
        else:
            band = "critical" if db_ms >= 2000 else "warning"
            threads = database.get("threads") or 0
            observations.append(
                (
                    "Database",
                    f"Database responded in {db_ms} ms with {threads} open connections — {band} latency.",
                    band,
                )
            )

    api = snapshot.get("api") or {}
    api_ms = api.get("avgMs")
    if "System performance" in measured and api_ms is not None:
        if api_ms < 400:
            observations.append(("System performance", None, None))
        else:
            band = "critical" if api_ms >= 1000 else "warning"
            rpm = api.get("requestsPerMinute") or 0
            observations.append(
                (
                    "System performance",
                    f"Average API response is {api_ms} ms at {rpm} req/min — {band} latency.",
                    band,
                )
            )

    uplink = snapshot.get("uplink") or {}
    if "VPS connection" in measured and uplink.get("status"):
        if uplink.get("status") == "ok":
            observations.append(("VPS connection", None, None))
        else:
            observations.append(
                (
                    "VPS connection",
                    "Outbound internet check to 8.8.8.8:53 failed — connection is down.",
                    "critical",
                )
            )
    return observations


def _format_bytes(value):
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    unit = 0
    while size >= 1024 and unit < len(units) - 1:
        size /= 1024
        unit += 1
    return f"{int(round(size))} {units[unit]}" if size >= 100 else f"{size:.1f} {units[unit]}"


def sync_system_health_events(cursor, observations):
    """Open or close host health drops the same way router health events work.
    Only subjects present in `observations` are touched — omitted probes stay as-is."""
    changed = False
    for subject, reason, severity in observations:
        cursor.execute(
            """
            SELECT id FROM isp_system_health_events
            WHERE subject = %s AND ended_at IS NULL
            ORDER BY started_at DESC
            LIMIT 1
            """,
            (subject,),
        )
        open_event = cursor.fetchone()
        if reason and not open_event:
            cursor.execute(
                """
                INSERT INTO isp_system_health_events (id, subject, reason, severity, started_at)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                """,
                (str(uuid.uuid4()), subject, str(reason)[:200], severity or "warning"),
            )
            changed = True
        elif reason and open_event:
            cursor.execute(
                """
                UPDATE isp_system_health_events
                SET reason = %s, severity = %s
                WHERE id = %s
                """,
                (str(reason)[:200], severity or "warning", open_event["id"]),
            )
        elif reason is None and open_event:
            cursor.execute(
                "UPDATE isp_system_health_events SET ended_at = CURRENT_TIMESTAMP WHERE id = %s",
                (open_event["id"],),
            )
            changed = True
    if changed:
        notify_push_now()


def list_system_health_drops(cursor, limit=24):
    cursor.execute(
        """
        SELECT subject, reason, severity, started_at, ended_at
        FROM isp_system_health_events
        ORDER BY started_at DESC
        LIMIT %s
        """,
        (limit,),
    )
    now = datetime.now()
    drops = []
    for event in cursor.fetchall():
        item = routeros_api.health_event(
            event["subject"], event["reason"], event["started_at"], event["ended_at"], now
        )
        item["severity"] = event["severity"]
        drops.append(item)
    return drops


def probe_system_health_snapshot():
    """Lightweight host probe used by the company feed — enough to open/close
    the same health drops the System performance page records."""
    disk_payload = {"total": 0, "used": 0, "free": 0, "percent": None}
    try:
        disk = shutil.disk_usage(os.environ.get("ISP_DISK_PATH", "/"))
        disk_payload = {
            "total": disk.total,
            "used": disk.used,
            "free": disk.free,
            "percent": round(disk.used / disk.total * 100, 1),
        }
    except OSError:
        pass
    return {
        "cpu": cpu_usage(),
        "memory": memory_usage(),
        "disk": disk_payload,
        "database": {"latencyMs": None, "threads": 0},
        "api": {"avgMs": None, "requestsPerMinute": 0},
        "uplink": uplink_probe(),
    }


def system_performance_feed_items(cursor=None):
    """Host pressure alerts for the company feed. When a cursor is available,
    sync persisted health drops so duration and cause match System performance."""
    day = datetime.now().strftime("%Y-%m-%d")
    now = datetime.now().isoformat(timespec="seconds")
    items = []

    if cursor is not None:
        sync_system_health_events(
            cursor,
            system_health_observations(
                probe_system_health_snapshot(),
                measured=("CPU", "Memory", "Disk space", "VPS connection"),
            ),
        )
        cursor.execute(
            """
            SELECT id, subject, reason, severity, started_at
            FROM isp_system_health_events
            WHERE ended_at IS NULL
            ORDER BY started_at DESC
            LIMIT 20
            """
        )
        for row in cursor.fetchall():
            started = row["started_at"]
            duration = routeros_api.duration_label(started, None, datetime.now())
            items.append(
                {
                    "id": f"perf-{row['id']}",
                    "kind": "systemPerformance",
                    "subject": f"System {row['subject']} is {row['severity']}",
                    "detail": f"{row['reason']} Ongoing for {duration}.",
                    "at": stamp(started) or now,
                    "open": True,
                }
            )
        return items

    def add(metric, percent, label):
        if percent is None or percent < 75:
            return
        band = "critical" if percent >= 90 else "warning"
        items.append(
            {
                "id": f"perf-{metric}-{day}-{band}",
                "kind": "systemPerformance",
                "subject": f"System {label} is {band}",
                "detail": f"Host {label} is at {percent}% — check System performance.",
                "at": now,
                "open": True,
            }
        )

    snapshot = probe_system_health_snapshot()
    add("cpu", (snapshot.get("cpu") or {}).get("percent"), "CPU")
    memory = snapshot.get("memory")
    if memory:
        add("memory", memory.get("percent"), "memory")
    add("disk", (snapshot.get("disk") or {}).get("percent"), "disk")
    if (snapshot.get("uplink") or {}).get("status") != "ok":
        items.append(
            {
                "id": f"perf-uplink-{day}-down",
                "kind": "systemPerformance",
                "subject": "System uplink is down",
                "detail": "The host could not reach the internet on this check.",
                "at": now,
                "open": True,
            }
        )
    return items


def client_notification_items(cursor, client_id):
    """An ISP client's feed as data — shared by the notifications page, the
    read-marker, and the push dispatcher (same role as
    company_notification_items on the staff side)."""
    cursor.execute(
        "SELECT * FROM isp_notification_settings WHERE client_id = %s", (client_id,)
    )
    prefs = public_notification_settings(cursor.fetchone(), ISP_NOTIFICATION_TOGGLES)
    items = []
    if prefs["mikrotikOnboarded"]:
        cursor.execute(
            """
            SELECT id, name, site, COALESCE(authorized_at, created_at) AS happened_at
            FROM isp_mikrotik_devices
            WHERE client_id = %s
            ORDER BY happened_at DESC
            LIMIT 20
            """,
            (client_id,),
        )
        for row in cursor.fetchall():
            site = str(row["site"] or "").strip()
            items.append(
                {
                    "id": f"onboarded-{row['id']}",
                    "kind": "mikrotikOnboarded",
                    "subject": f"{row['name']} was onboarded",
                    "detail": f"Router {row['name']} at {site} is under management." if site else f"Router {row['name']} is under management.",
                    "at": stamp(row["happened_at"]),
                    "open": False,
                }
            )
    if prefs["mikrotikUnreachable"]:
        cursor.execute(
            """
            SELECT e.id, e.subject, e.reason, e.started_at, e.ended_at, d.name AS device_name
            FROM isp_mikrotik_health_events e
            JOIN isp_mikrotik_devices d ON d.id = e.device_id
            WHERE e.client_id = %s
            ORDER BY e.started_at DESC
            LIMIT 30
            """,
            (client_id,),
        )
        for row in cursor.fetchall():
            ended = row["ended_at"] is not None
            items.append(
                {
                    "id": f"health-{row['id']}",
                    "kind": "mikrotikUnreachable",
                    "subject": row["subject"],
                    "detail": f"{row['device_name']}: {row['reason']}" + ("" if ended else " — still down."),
                    "at": stamp(row["started_at"]),
                    "open": not ended,
                }
            )
    if prefs["clientsMoved"]:
        cursor.execute(
            """
            SELECT id, from_router, to_router, moved_count, failed_count, detail, created_at, updated_at
            FROM pppoe_move_notices
            WHERE client_id = %s AND moved_count > 0
            ORDER BY COALESCE(updated_at, created_at) DESC
            LIMIT 30
            """,
            (client_id,),
        )
        for row in cursor.fetchall():
            moved = int(row["moved_count"] or 0)
            failed = int(row["failed_count"] or 0)
            source = str(row["from_router"] or "").strip() or "previous MikroTik"
            target = str(row["to_router"] or "").strip() or "MikroTik"
            sample = str(row["detail"] or "").strip()
            detail = f"{moved} client{'s' if moved != 1 else ''} moved from {source} to {target}."
            if sample:
                detail = f"{detail} {sample}."
            if failed:
                detail = f"{detail} {failed} could not be moved."
            items.append(
                {
                    "id": f"moved-{row['id']}",
                    "kind": "clientsMoved",
                    "subject": f"{moved} client{'s' if moved != 1 else ''} moved to {target}",
                    "detail": detail,
                    "at": stamp(row.get("updated_at") or row["created_at"]),
                    "open": False,
                }
            )
    if prefs.get("uplinkRenewalNear"):
        cursor.execute(
            """
            SELECT u.device_id, u.interface_name, u.provider, u.account_number, u.cycle_started_on, u.cycle_days,
                   d.name AS device_name
            FROM isp_wan_uplinks u
            JOIN isp_mikrotik_devices d ON d.id = u.device_id AND d.client_id = u.client_id
            WHERE u.client_id = %s AND u.cycle_started_on IS NOT NULL AND u.cycle_days > 0
            """,
            (client_id,),
        )
        today = date.today()
        for row in cursor.fetchall():
            ends = uplink_cycle_end(row.get("cycle_started_on"), row.get("cycle_days"))
            if not ends:
                continue
            days_left = (ends - today).days
            if days_left < 0 or days_left > UPLINK_RENEWAL_NOTICE_DAYS:
                continue
            provider = str(row.get("provider") or "").strip() or row["interface_name"]
            account = str(row.get("account_number") or "").strip()
            detail = fill_notification_message(
                ISP_NOTIFICATION_DEFAULT_MESSAGES["uplinkRenewalNear"],
                {
                    "router": row["device_name"],
                    "provider": provider,
                    "expiry": ends.isoformat(),
                    "days": days_left,
                },
            )
            if account:
                detail = f"{detail} Account {account}."
            items.append(
                {
                    "id": f"uplink-renewal-{row['device_id']}-{row['interface_name']}-{ends.isoformat()}",
                    "kind": "uplinkRenewalNear",
                    "subject": f"{row['device_name']} uplink renews soon",
                    "detail": detail,
                    "at": stamp(datetime.combine(today, datetime.min.time())),
                    "open": days_left >= 0,
                }
            )
    items += gateway_feed_items(cursor, "client", client_id=client_id)
    items.sort(key=lambda item: item["at"] or "", reverse=True)
    return items


def cpu_usage():
    cores = os.cpu_count() or 1
    try:
        load1, load5, load15 = os.getloadavg()
    except (AttributeError, OSError):
        return {"cores": cores, "load1": None, "load5": None, "load15": None, "percent": None}
    return {
        "cores": cores,
        "load1": round(load1, 2),
        "load5": round(load5, 2),
        "load15": round(load15, 2),
        "percent": round(min(load1 / cores, 1) * 100, 1),
    }


def memory_usage():
    """Total/available bytes from /proc/meminfo — present on the Linux VPS,
    absent on a Windows dev box, where the panel just shows n/a."""
    try:
        stats = {}
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                stats[name.strip()] = int(rest.strip().split()[0]) * 1024
        total = stats.get("MemTotal")
        available = stats.get("MemAvailable")
        if not total or available is None:
            return None
        used = total - available
        return {"total": total, "used": used, "percent": round(used / total * 100, 1)}
    except (OSError, ValueError, IndexError):
        return None


def host_uptime():
    try:
        with open("/proc/uptime", encoding="utf-8") as handle:
            return int(float(handle.read().split()[0]))
    except (OSError, ValueError, IndexError):
        return int(time.time() - STARTED_AT)


def uplink_probe():
    """Outbound TCP reachability — the VPS's own path to the internet."""
    started = time.perf_counter()
    try:
        with socket.create_connection(("8.8.8.8", 53), timeout=2):
            pass
        return {"status": "ok", "latencyMs": int((time.perf_counter() - started) * 1000)}
    except OSError:
        return {"status": "down", "latencyMs": None}


def active_session_summary(cursor):
    """Who is signed into client/employee accounts right now — names + codes."""
    cursor.execute(
        """
        SELECT s.account_kind, s.account_id, s.opened_by, s.created_at,
               c.first_name AS client_first, c.last_name AS client_last,
               c.client_code, c.login_code AS client_login,
               e.first_name AS emp_first, e.last_name AS emp_last,
               e.employee_code, e.login_code AS emp_login, e.role AS emp_role,
               st.first_name AS staff_first, st.last_name AS staff_last,
               st.login_code AS staff_login, st.role AS staff_role, st.title AS staff_title
        FROM isp_sessions s
        LEFT JOIN isp_clients c
          ON s.account_kind = 'client' AND c.id = s.account_id
        LEFT JOIN isp_employees e
          ON s.account_kind = 'employee' AND e.id = s.account_id
        LEFT JOIN isp_client_employees st
          ON s.opened_by IS NOT NULL AND st.id = s.opened_by
        WHERE s.created_at >= DATE_SUB(NOW(), INTERVAL %s SECOND)
        ORDER BY s.created_at DESC
        """,
        (SESSION_SECONDS,),
    )
    people = []
    clients = 0
    employees = 0
    for row in cursor.fetchall():
        since = stamp(row["created_at"])
        if row["account_kind"] == "employee":
            employees += 1
            name = f"{row['emp_first'] or ''} {row['emp_last'] or ''}".strip() or "Staff"
            code = display_account_code(row["employee_code"]) or row["employee_code"] or row["emp_login"] or ""
            people.append(
                {
                    "kind": "employee",
                    "label": "Company staff",
                    "name": name,
                    "code": code,
                    "loginCode": row["emp_login"] or "",
                    "role": row["emp_role"] or "",
                    "accountName": "",
                    "since": since,
                }
            )
            continue
        clients += 1
        account_name = f"{row['client_first'] or ''} {row['client_last'] or ''}".strip() or "Client"
        account_code = display_account_code(row["client_code"]) or row["client_code"] or row["client_login"] or ""
        if row["opened_by"] and (row["staff_first"] or row["staff_last"] or row["staff_login"]):
            staff_name = f"{row['staff_first'] or ''} {row['staff_last'] or ''}".strip() or "ISP staff"
            role = CLIENT_STAFF_ROLE_LABELS.get(row["staff_role"]) or row["staff_title"] or "ISP employee"
            people.append(
                {
                    "kind": "client-staff",
                    "label": role,
                    "name": staff_name,
                    "code": account_code,
                    "loginCode": row["staff_login"] or "",
                    "role": row["staff_role"] or "",
                    "accountName": account_name,
                    "since": since,
                }
            )
        else:
            people.append(
                {
                    "kind": "client",
                    "label": "ISP client",
                    "name": account_name,
                    "code": account_code,
                    "loginCode": row["client_login"] or "",
                    "role": "",
                    "accountName": "",
                    "since": since,
                }
            )
    subscribers = None
    try:
        cursor.execute("SELECT COUNT(*) AS live FROM radacct WHERE acctstoptime IS NULL")
        subscribers = int(cursor.fetchone()["live"] or 0)
    except pymysql.MySQLError:
        pass
    return {
        "clients": clients,
        "employees": employees,
        "subscribers": subscribers,
        "total": clients + employees,
        "people": people,
    }


def client_session_summary(cursor, client_id):
    """Session counts scoped to one ISP account — its own sign-ins (including
    staff delegate sessions) plus subscribers currently live on RADIUS."""
    cursor.execute(
        """
        SELECT COUNT(*) AS live,
               SUM(opened_by IS NOT NULL) AS delegated
        FROM isp_sessions
        WHERE account_kind = 'client' AND account_id = %s
          AND created_at >= DATE_SUB(NOW(), INTERVAL %s SECOND)
        """,
        (client_id, SESSION_SECONDS),
    )
    row = cursor.fetchone() or {}
    sessions = int(row.get("live") or 0)
    staff = int(row.get("delegated") or 0)
    subscribers = None
    try:
        cursor.execute(
            """
            SELECT COUNT(*) AS live
            FROM radacct a
            JOIN pppoe_subscribers s ON s.pppoe_username = a.username
            WHERE a.acctstoptime IS NULL AND s.client_id = %s AND s.deleted = 0
            """,
            (client_id,),
        )
        subscribers = int(cursor.fetchone()["live"] or 0)
    except pymysql.MySQLError:
        pass
    return {"sessions": sessions, "staff": staff, "subscribers": subscribers}


def api_request_stats():
    now = time.time()
    with REQUEST_LOCK:
        samples = [(at, ms) for at, ms in REQUEST_TIMES if at >= now - 300]
    recent = [ms for _, ms in samples]
    return {
        "avgMs": round(sum(recent) / len(recent), 1) if recent else None,
        "maxMs": max(recent) if recent else None,
        "requestsPerMinute": sum(1 for at, _ in samples if at >= now - 60),
        "tracked": len(samples),
    }


class ApiServer(ThreadingHTTPServer):
    """Refuses to share its port: without SO_EXCLUSIVEADDRUSE a second
    api.py instance can bind the same TCP port on Windows and silently
    split the service (one owns HTTP, the other owns RADIUS). On POSIX,
    SO_REUSEADDR is safe — it only permits rebinding over TIME_WAIT
    connections, never a second live listener — so restarts under load
    do not hit EADDRINUSE."""

    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    request_queue_size = 128
    max_workers = int(os.environ.get("ISP_HTTP_WORKERS") or 64)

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


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 keep-alive: one TCP connection + thread serves many requests,
    # so a page load stops paying a handshake and thread spawn per asset.
    # Idle keep-alive slots are bounded so parked browsers cannot starve the
    # 64-worker pool.
    protocol_version = "HTTP/1.1"
    keepalive_seconds = max(2, int(os.environ.get("ISP_HTTP_KEEPALIVE") or 10))

    def log_message(self, fmt, *args):
        return

    def setup(self):
        super().setup()
        self.connection.settimeout(45)

    def handle(self):
        self.close_connection = True
        try:
            self.handle_one_request()
            self.connection.settimeout(self.keepalive_seconds)
            while not self.close_connection:
                self.handle_one_request()
        except OSError:
            pass

    def do_GET(self):
        if remote_access.proxy_request(self):
            return
        self.route("GET")

    def do_POST(self):
        if remote_access.proxy_request(self):
            return
        self.route("POST")

    def do_PUT(self):
        if remote_access.proxy_request(self):
            return
        self.send_json(405, {"error": "That method is not supported."})

    def do_DELETE(self):
        if remote_access.proxy_request(self):
            return
        self.send_json(405, {"error": "That method is not supported."})

    def do_PATCH(self):
        if remote_access.proxy_request(self):
            return
        self.send_json(405, {"error": "That method is not supported."})

    def do_HEAD(self):
        if remote_access.proxy_request(self):
            return
        self.route("GET")

    def do_OPTIONS(self):
        if remote_access.proxy_request(self):
            return
        self.send_json(405, {"error": "That method is not supported."})

    def route(self, method):
        started = time.perf_counter()
        status = 500
        path = urlparse(self.path).path
        try:
            if method == "GET" and not path.startswith("/api/"):
                if path == "/manifest.webmanifest":
                    status = self.serve_manifest()
                    return
                status = self.serve_static(path)
                return
            bucket = "callback" if path.startswith("/api/daraja/") else ("auth" if path in AUTH_PATHS else "api")
            if not rate_ok((bucket, request_ip(self)), *RATE_RULES[bucket]):
                raise ApiError(429, "Too many requests. Wait a moment and try again.")
            payload = self.read_json() if method == "POST" else {}
            token = self.cookies()
            query = parse_qs(urlparse(self.path).query)
            # A pooled connection can die between its ping and the query —
            # retry reads once on a fresh connection so a blip is not a 500.
            for attempt in range(2 if method == "GET" else 1):
                try:
                    with connect() as db:
                        with db.cursor() as cursor:
                            body, cookie = self.dispatch(cursor, method, path, payload, token, query)
                    break
                except pymysql.err.OperationalError:
                    if attempt:
                        raise
            status = 200
            if isinstance(body, PreviewPage):
                self.send_html(200, body.html.encode("utf-8"))
                return
            self.send_json(status, body, cookie)
        except ApiError as error:
            status = error.status
            body = {"error": str(error)}
            if error.details:
                body.update(error.details)
            self.send_json(status, body)
        except pppoe_store.PppoeError as error:
            status = error.status
            body = {"error": str(error)}
            if error.details:
                body.update(error.details)
            self.send_json(status, body)
        except pymysql.MySQLError as error:
            print(f"event=db-error method={method} path={path} error={error}", flush=True)
            self.send_json(status, {"error": "The account database could not be reached."})
        except gateway_crypto.GatewayCryptoError as error:
            status = 503
            print(f"event=gateway-crypto path={path} error={error}", flush=True)
            self.send_json(status, {"error": str(error)})
        except Exception:
            traceback.print_exc()
            # send_json may have already run `status = 200` before the body
            # failed to serialize — a crash is always a 500, never a masked
            # success, or the UI swallows the error body as real data.
            status = 500
            self.send_json(status, {"error": "The account service could not complete that request."})
        finally:
            elapsed = int((time.perf_counter() - started) * 1000)
            if path.startswith("/api/"):
                with REQUEST_LOCK:
                    REQUEST_TIMES.append((time.time(), elapsed))
            print(f"event=request method={method} path={path} status={status} ms={elapsed}", flush=True)

    def dispatch(self, cursor, method, path, payload, token, query):
        if path.startswith("/api/public/pay/"):
            return self.public_pay(cursor, method, path, payload, query), None
        if path.startswith("/api/public/mikrotik-action/"):
            return self.public_mikrotik_action(cursor, method, path, payload), None
        if path.startswith("/api/public/billing-reset/"):
            return self.public_billing_reset(cursor, method, path, payload), None
        if path.startswith("/api/public/destination-change/"):
            return self.public_destination_change(cursor, method, path, payload), None
        handled = pppoe_store.dispatch(cursor, method, path, payload, token, query)
        if handled is not None:
            return handled
        if method == "GET" and path == "/api/client/session":
            return {"account": self.client_by_session(cursor, token.get("isp_client_session"))}, None
        if method == "GET" and path == "/api/employee/session":
            return {"employee": self.employee_by_session(cursor, token.get("isp_employee_session"))}, None
        if method == "GET" and path == "/api/employee/access":
            employee_id = session_account_id(cursor, token.get("isp_employee_session"), "employee")
            return {"access": reviewer_access(cursor, employee_id)}, None
        if method == "GET" and path == "/api/client/reviews":
            require_reviewer(cursor, token.get("isp_employee_session"))
            cursor.execute("SELECT * FROM isp_clients ORDER BY first_name, last_name")
            return {"accounts": [public_client(row) for row in cursor.fetchall()]}, None
        if method == "GET" and path == "/api/employee/reviews":
            require_reviewer(cursor, token.get("isp_employee_session"))
            cursor.execute("SELECT * FROM isp_employees ORDER BY first_name, last_name")
            return {"employees": [public_employee(row) for row in cursor.fetchall()]}, None
        if method == "POST" and path == "/api/client/login":
            return self.login(cursor, "client", payload)
        if method == "POST" and path == "/api/employee/login":
            return self.login(cursor, "employee", payload)
        if method == "POST" and path == "/api/client/logout":
            self.clear_session(cursor, token.get("isp_client_session"), "client")
            return {"ok": True}, ("isp_client_session", "", 0)
        if method == "POST" and path == "/api/employee/logout":
            self.clear_session(cursor, token.get("isp_employee_session"), "employee")
            return {"ok": True}, ("isp_employee_session", "", 0)
        if method == "POST" and path == "/api/client/register":
            return {"account": self.register(cursor, "client", payload)}, None
        if method == "POST" and path == "/api/employee/register":
            return {"employee": self.register(cursor, "employee", payload)}, None
        if method == "GET" and path == "/api/login-code/check":
            return self.check_login_code(cursor, query), None
        if method == "POST" and path == "/api/client/profile":
            return self.update_profile(cursor, "client", payload, token.get("isp_client_session"))
        if method == "GET" and path == "/api/client/staff":
            return self.list_client_staff(cursor, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/client/performance-settings":
            return self.read_performance_settings(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/client/performance-settings":
            return self.save_performance_settings(cursor, payload, token.get("isp_client_session")), None
        if method == "GET" and path.startswith("/api/client/staff/") and path.endswith("/performance"):
            leaf = path.removeprefix("/api/client/staff/").removesuffix("/performance").strip("/")
            return self.staff_performance(cursor, leaf, token.get("isp_client_session"), query), None
        if method == "POST" and path == "/api/client/staff":
            return {"staff": self.create_client_staff(cursor, payload, token.get("isp_client_session"))}, None
        if method == "POST" and path.startswith("/api/client/staff/"):
            leaf = path.removeprefix("/api/client/staff/").strip("/")
            return self.change_client_staff(cursor, leaf, payload, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/client/payroll":
            return self.list_payroll(cursor, token.get("isp_client_session")), None
        if path.startswith("/api/client/payroll/"):
            leaf = path.removeprefix("/api/client/payroll/").strip("/")
            if method == "GET" and "/" not in leaf:
                return self.payroll_account(cursor, leaf, token.get("isp_client_session")), None
            if method == "POST":
                return self.change_payroll(cursor, leaf, payload, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/client/onboardings":
            return self.list_onboardings(cursor, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/client/onboardings/report":
            return self.report_onboardings(cursor, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/client/technicians":
            session = self.onboarding_session(cursor, token.get("isp_client_session"))
            cursor.execute(
                """SELECT id, first_name, last_name, role, status FROM isp_client_employees
                   WHERE client_id = %s AND status IN ('active', 'pending')
                   ORDER BY status <> 'active', first_name, last_name""",
                (session["account_id"],),
            )
            return {"technicians": [{"id": r["id"], "name": f"{r['first_name']} {r['last_name']}".strip(), "role": r["role"], "status": r["status"]} for r in cursor.fetchall()]}, None
        if method == "POST" and path == "/api/client/onboardings":
            return self.create_onboarding(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/client/onboardings/new":
            return self.create_onboarding_ticket(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path.startswith("/api/client/onboardings/"):
            leaf = path.removeprefix("/api/client/onboardings/").strip("/")
            return self.change_onboarding(cursor, leaf, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/employee/profile":
            return self.update_profile(cursor, "employee", payload, token.get("isp_employee_session"))
        if method == "GET" and path == "/api/employee/company/packages":
            employee_token = token.get("isp_employee_session")
            return {
                "packages": self.list_company_packages(cursor, employee_token),
                "clients": self.public_package_clients(cursor),
            }, None
        if method == "POST" and path == "/api/employee/company/packages":
            return {"package": self.create_company_package(cursor, payload, token.get("isp_employee_session"))}, None
        if method == "POST" and path.startswith("/api/employee/company/packages/"):
            return self.change_company_package(
                cursor,
                path.removeprefix("/api/employee/company/packages/").strip("/"),
                payload,
                token.get("isp_employee_session"),
            )
        if method == "GET" and path == "/api/employee/company/payments":
            return self.read_company_payments(cursor, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/payments":
            return self.save_company_payments(cursor, payload, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/payments/test":
            return {"test": self.test_company_payments(cursor, payload, token.get("isp_employee_session"))}, None
        if method == "GET" and path == "/api/employee/company/payments/c2b":
            return self.read_company_c2b(cursor, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/payments/c2b/register":
            return self.register_company_c2b(cursor, payload, token.get("isp_employee_session")), None
        if path.startswith("/api/employee/company/gateway"):
            return self.company_gateway(cursor, method, path, payload, query, token), None
        if method == "GET" and path == "/api/employee/company/communications":
            return self.read_company_communications(cursor, token.get("isp_employee_session")), None
        if method == "GET" and path == "/api/employee/company/communications/status":
            return self.company_communication_status(cursor, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/communications":
            return self.save_company_communication(cursor, payload, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/communications/test":
            return {"test": self.test_company_communication(cursor, payload, token.get("isp_employee_session"))}, None
        if method == "POST" and path == "/api/employee/company/communications/resend":
            return self.resend_company_communication(cursor, payload, token.get("isp_employee_session")), None
        if method == "GET" and path == "/api/employee/company/profile":
            return self.read_company_profile(cursor, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/profile":
            return self.save_company_profile(cursor, payload, token.get("isp_employee_session")), None
        if method == "GET" and path == "/api/employee/company/adverts":
            return self.read_company_adverts(cursor, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/adverts":
            return {"advert": self.create_company_advert(cursor, payload, token.get("isp_employee_session"))}, None
        if method == "POST" and path == "/api/employee/company/adverts/clients":
            return self.save_advert_client(cursor, payload, token.get("isp_employee_session")), None
        if method == "POST" and path.startswith("/api/employee/company/adverts/"):
            return self.change_company_advert(
                cursor,
                path.removeprefix("/api/employee/company/adverts/").strip("/"),
                payload,
                token.get("isp_employee_session"),
            )
        if method == "GET" and path == "/api/employee/company/notifications":
            return self.read_company_notifications(cursor, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/notifications":
            return self.save_company_notifications(cursor, payload, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/notifications/messages":
            return self.save_company_notification_message(cursor, payload, token.get("isp_employee_session")), None
        if method == "GET" and path == "/api/employee/company/notifications/feed":
            return self.company_notification_feed(cursor, token.get("isp_employee_session")), None
        if method == "GET" and path == "/api/employee/company/notifications/push":
            return self.read_company_push(cursor, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/notifications/push/subscribe":
            return self.save_company_push_subscription(cursor, payload, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/notifications/push/unsubscribe":
            return self.delete_company_push_subscription(cursor, payload, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/notifications/push/test":
            return self.test_company_push(cursor, payload, token.get("isp_employee_session")), None
        if method == "POST" and path == "/api/employee/company/notifications/read":
            return self.mark_company_notifications_read(cursor, payload, token.get("isp_employee_session")), None
        if method == "GET" and path == "/api/director/system":
            return {"system": self.system_health(cursor, token.get("isp_employee_session"))}, None
        if method == "GET" and path == "/api/client/system":
            return {"system": self.client_system_health(cursor, token.get("isp_client_session"))}, None
        if method == "POST" and path == "/api/director/clients/enter":
            require_reviewer(cursor, token.get("isp_employee_session"))
            employee_id = session_account_id(cursor, token.get("isp_employee_session"), "employee")
            return self.enter_client_portal(cursor, str(payload.get("id", "")), employee_id)
        if method == "POST" and path == "/api/director/clients/status":
            require_reviewer(cursor, token.get("isp_employee_session"))
            return {
                "account": self.set_client_status(
                    cursor,
                    str(payload.get("id", "")),
                    str(payload.get("status", "")).strip(),
                )
            }, None
        if method == "POST" and path == "/api/director/clients/adverts":
            require_reviewer(cursor, token.get("isp_employee_session"))
            return {
                "account": self.set_client_adverts(
                    cursor,
                    str(payload.get("id", "")),
                    bool(payload.get("enabled")),
                )
            }, None
        if method == "POST" and path == "/api/director/clients/update":
            require_reviewer(cursor, token.get("isp_employee_session"))
            return {"account": self.update_client_account(cursor, str(payload.get("id", "")), payload)}, None
        if method == "POST" and path == "/api/director/clients/delete":
            require_reviewer(cursor, token.get("isp_employee_session"))
            return self.delete_client_account(cursor, str(payload.get("id", ""))), None
        if method == "POST" and path == "/api/client/approve":
            require_reviewer(cursor, token.get("isp_employee_session"))
            return {"account": self.approve_client(cursor, str(payload.get("id", "")))}, None
        if method == "POST" and path == "/api/employee/approve":
            require_reviewer(cursor, token.get("isp_employee_session"))
            return {"employee": self.approve_employee(cursor, str(payload.get("id", "")))}, None
        if method == "POST" and path == "/api/employee/role":
            require_reviewer(cursor, token.get("isp_employee_session"))
            return {
                "employee": self.allocate_role(
                    cursor,
                    str(payload.get("id", "")),
                    str(payload.get("role", "")).strip(),
                )
            }, None
        if method == "POST" and path == "/api/daraja/callback":
            expected = os.environ.get("ISP_DARAJA_CALLBACK_TOKEN", "").strip()
            supplied = str((query.get("key") or [""])[0])
            # Fails closed: an unconfigured token means no callback may write
            # receipts or revive failed requests — the endpoint only records
            # Daraja proof, so a forged body must never get through.
            if not expected or not supplied or not hmac.compare_digest(supplied, expected):
                raise ApiError(403, "That callback was not recognised.")
            return {"callback": pppoe_store.record_daraja_callback(cursor, payload)}, None
        routed_isp = isp_c2b.route(path) if method == "POST" else None
        if routed_isp:
            # /api/daraja/isp/<callback_secret>/<endpoint> — optional own-Daraja
            # C2B. Unknown or disabled secrets look like a missing path.
            secret, endpoint = routed_isp
            client_id = isp_c2b.client_for_secret(cursor, secret)
            if not client_id:
                raise ApiError(404, "Not found.")
            if endpoint == "c2b/validation" and isp_c2b.strict_validation():
                return (
                    isp_c2b.ACK
                    if isp_c2b.validation_verdict(cursor, client_id, payload)
                    else isp_c2b.REJECT
                ), None
            event_id = gateway_store.log_callback_event(
                cursor, f"isp/{endpoint}", payload
            )
            if event_id:
                isp_c2b.enqueue(connect, client_id, endpoint, payload, event_id)
            return isp_c2b.ACK, None
        routed = gateway_callbacks.route(path) if method == "POST" else None
        if routed:
            # /api/daraja/<callback_secret>/<endpoint> — an unknown secret or
            # endpoint is indistinguishable from a nonexistent path.
            secret, endpoint = routed
            if not gateway_callbacks.secret_ok(cursor, secret):
                raise ApiError(404, "Not found.")
            if endpoint == "c2b/validation" and isp_c2b.strict_validation():
                return (
                    gateway_callbacks.ACK
                    if gateway_callbacks.validate_c2b(cursor, payload)
                    else gateway_callbacks.REJECT
                ), None
            event_id = gateway_callbacks.handle(cursor, endpoint, payload)
            if event_id:
                gateway_callbacks.enqueue(connect, endpoint, payload, event_id)
            return gateway_callbacks.ACK, None
        if method == "GET" and path == "/api/health":
            return self.health(cursor), None
        if method == "GET" and path == "/api/dashboard/summary":
            return {"summary": self.dashboard_summary(cursor, token.get("isp_client_session"))}, None
        if method == "POST" and path == "/api/mikrotiks":
            return {"device": self.create_mikrotik(cursor, payload, token.get("isp_client_session"))}, None
        if method == "GET" and path == "/api/mikrotiks":
            return self.list_mikrotiks(cursor, token.get("isp_client_session"), query), None
        if method == "GET" and path.startswith("/api/jobs/"):
            return {"job": self.read_job(cursor, path.removeprefix("/api/jobs/").strip("/"), token.get("isp_client_session"))}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/jobs"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/jobs").strip("/")
            return {"job": self.enqueue_job(cursor, device_id, token.get("isp_client_session"), payload)}, None
        if method == "GET" and path.startswith("/api/mikrotiks/") and path.endswith("/health"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/health").strip("/")
            selected = query.get("range", ["live"])[0]
            return {"trend": self.router_health_trend(cursor, device_id, token.get("isp_client_session"), selected)}, None
        if method == "GET" and path.startswith("/api/mikrotiks/") and path.endswith("/live"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/live").strip("/")
            view = str((query.get("view") or [""])[0]).strip().lower()
            return {"live": self.live_mikrotik(cursor, device_id, token.get("isp_client_session"), view)}, None
        if method == "GET" and path.startswith("/api/mikrotiks/") and path.endswith("/setup"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/setup").strip("/")
            return {"setup": self.setup_mikrotik(cursor, device_id, token.get("isp_client_session"))}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/details"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/details").strip("/")
            return {"device": self.save_mikrotik_details(cursor, device_id, token.get("isp_client_session"), payload)}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/access"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/access").strip("/")
            return {"device": self.save_mikrotik_access(cursor, device_id, token.get("isp_client_session"), payload)}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/pppoe"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/pppoe").strip("/")
            return self.save_pppoe_enforcement(cursor, device_id, token.get("isp_client_session"), payload), None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/ports"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/ports").strip("/")
            return self.save_port_uses(cursor, device_id, token.get("isp_client_session"), payload), None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/hotspot"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/hotspot").strip("/")
            return self.save_hotspot_access(cursor, device_id, token.get("isp_client_session"), payload), None
        if method == "GET" and path.startswith("/api/mikrotiks/") and path.endswith("/hotspot/pages"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/hotspot/pages").strip("/")
            return {"pages": self.hotspot_page_previews(cursor, device_id, token.get("isp_client_session"))}, None
        if method == "GET" and path.startswith("/api/mikrotiks/") and path.endswith("/pppoe/pages"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/pppoe/pages").strip("/")
            return {"pages": self.pppoe_page_previews(cursor, device_id, token.get("isp_client_session"))}, None
        if method == "GET" and path == "/api/portal-preview/thank-you":
            return self.preview_thank_you(cursor, token.get("isp_client_session"), query), None
        if method == "GET" and path == "/api/portal-preview/speedtest":
            return PreviewPage(SPEEDTEST_HTML), None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/apply"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/apply").strip("/")
            return self.apply_selection(cursor, device_id, token.get("isp_client_session"), payload), None
        if method == "GET" and path.startswith("/api/mikrotiks/") and path.endswith("/wan/reachability"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/wan/reachability").strip("/")
            return {"health": self.wan_reachability(cursor, device_id, token.get("isp_client_session"))}, None
        if method == "GET" and path.startswith("/api/mikrotiks/") and path.endswith("/wan"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/wan").strip("/")
            return self.read_wan(cursor, device_id, token.get("isp_client_session")), None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/wan/switch"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/wan/switch").strip("/")
            return {"job": self.request_wan_switch(cursor, device_id, token.get("isp_client_session"), payload)}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/wan/active"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/wan/active").strip("/")
            return self.record_wan_active(cursor, device_id, token.get("isp_client_session"), payload), None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/wan"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/wan").strip("/")
            return self.save_wan(cursor, device_id, token.get("isp_client_session"), payload), None
        if method == "GET" and path.startswith("/api/mikrotiks/") and path.endswith("/usage"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/usage").strip("/")
            return {"usage": self.read_mikrotik_usage(cursor, device_id, token.get("isp_client_session"))}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/usage/reset"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/usage/reset").strip("/")
            return {"usage": self.reset_mikrotik_usage(cursor, device_id, token.get("isp_client_session"))}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/usage/alerts"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/usage/alerts").strip("/")
            return {"usage": self.save_mikrotik_usage_alerts(cursor, device_id, token.get("isp_client_session"), payload)}, None
        if method == "POST" and path.startswith("/api/jobs/") and path.endswith("/cancel"):
            job_id = path.removeprefix("/api/jobs/").removesuffix("/cancel").strip("/")
            return {"job": self.cancel_router_job(cursor, job_id, token.get("isp_client_session"))}, None
        if method == "GET" and path.startswith("/api/mikrotiks/"):
            return {"device": self.read_mikrotik(cursor, path.removeprefix("/api/mikrotiks/"), token.get("isp_client_session"))}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/waiting"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/waiting").strip("/")
            return {"device": self.mark_mikrotik_waiting(cursor, device_id, token.get("isp_client_session"), payload)}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/stage-test"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/stage-test").strip("/")
            return {"device": self.record_stage_test(cursor, device_id, token.get("isp_client_session"), payload)}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/delete"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/delete").strip("/")
            return self.request_mikrotik_action(
                cursor, device_id, token.get("isp_client_session"), "delete", self.request_public_base(cursor)
            ), None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/suspend"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/suspend").strip("/")
            return self.request_mikrotik_action(
                cursor, device_id, token.get("isp_client_session"), "suspend", self.request_public_base(cursor)
            ), None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/unsuspend"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/unsuspend").strip("/")
            return {"device": self.set_mikrotik_suspended(cursor, device_id, token.get("isp_client_session"), False)}, None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/cancel-action"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/cancel-action").strip("/")
            return self.cancel_mikrotik_action(cursor, device_id, token.get("isp_client_session")), None
        if method == "POST" and path.startswith("/api/mikrotiks/") and path.endswith("/reboot"):
            device_id = path.removeprefix("/api/mikrotiks/").removesuffix("/reboot").strip("/")
            return self.reboot_mikrotik(cursor, device_id, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/billings/reset":
            client_id = session_account_id(cursor, token.get("isp_client_session"), "client")
            if not client_id:
                raise ApiError(401, "Sign in to the ISP client account before reviewing billing records.")
            if not approved_account(cursor, "isp_clients", client_id):
                raise ApiError(403, "That account is still waiting for approval.")
            return {"reset": self.pending_billing_reset(cursor, client_id)}, None
        if method == "POST" and path == "/api/billings/reset":
            return self.request_billing_reset(
                cursor, token.get("isp_client_session"), payload, self.request_public_base(cursor)
            ), None
        if method == "POST" and path == "/api/billings/reset/cancel":
            return self.cancel_billing_reset(cursor, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/packages":
            client_token = token.get("isp_client_session")
            return {
                "packages": self.list_packages(cursor, client_token),
                "routers": self.public_package_routers(cursor, self.require_package_client(cursor, client_token)),
            }, None
        if method == "POST" and path == "/api/packages":
            return {"package": self.create_package(cursor, payload, token.get("isp_client_session"))}, None
        if method == "POST" and path.startswith("/api/packages/"):
            return self.change_package(cursor, path.removeprefix("/api/packages/").strip("/"), payload, token.get("isp_client_session"))
        if method == "GET" and path == "/api/company":
            return self.read_company(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/company":
            return self.save_company(cursor, payload, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/payments":
            return self.read_payments(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/payments":
            return self.save_payments(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/payments/test":
            return {"test": self.test_payments(cursor, payload, token.get("isp_client_session"))}, None
        if method == "GET" and path == "/api/payments/c2b":
            return self.read_isp_c2b(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/payments/c2b":
            return self.save_isp_c2b(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/payments/c2b/register":
            return self.register_isp_c2b(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/payments/c2b/rotate-secret":
            return self.rotate_isp_c2b_secret(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/payments/c2b/retry":
            return self.retry_isp_c2b_payment(cursor, payload, token.get("isp_client_session")), None
        if path.startswith("/api/gateway"):
            return self.isp_gateway(cursor, method, path, payload, query, token), None
        if method == "GET" and path == "/api/communications":
            return self.read_communications(cursor, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/communications/status":
            return self.communication_status(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/communications":
            return self.save_communication(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/communications/test":
            return {"test": self.test_communication(cursor, payload, token.get("isp_client_session"))}, None
        if method == "POST" and path == "/api/communications/resend":
            return self.resend_communication(cursor, payload, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/adverts":
            return self.read_adverts(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/adverts":
            return {"advert": self.create_advert(cursor, payload, token.get("isp_client_session"))}, None
        if method == "POST" and path.startswith("/api/adverts/"):
            return self.change_advert(
                cursor,
                path.removeprefix("/api/adverts/").strip("/"),
                payload,
                token.get("isp_client_session"),
            )
        if method == "GET" and path == "/api/notifications":
            return self.read_notifications(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/notifications":
            return self.save_notifications(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/notifications/messages":
            return self.save_notification_message(cursor, payload, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/notifications/message-recipients":
            return self.message_recipients(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/notifications/message":
            return self.send_client_message(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/notifications/message/cancel":
            return self.cancel_scheduled_message(cursor, payload, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/notifications/feed":
            return self.notification_feed(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/notifications/feed/read":
            return self.mark_notifications_read(cursor, payload, token.get("isp_client_session")), None
        if method == "GET" and path == "/api/notifications/push":
            return self.read_client_push(cursor, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/notifications/push/subscribe":
            return self.save_client_push_subscription(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/notifications/push/unsubscribe":
            return self.delete_client_push_subscription(cursor, payload, token.get("isp_client_session")), None
        if method == "POST" and path == "/api/notifications/push/test":
            return self.test_client_push(cursor, payload, token.get("isp_client_session")), None
        raise ApiError(404, "That account request was not found.")

    def public_pay_row(self, cursor, token):
        token = str(token or "").strip()
        if not token or len(token) < 12:
            raise ApiError(404, "That payment link was not found.")
        cursor.execute(
            """
            SELECT s.id, s.client_id, s.first_name, s.last_name, s.phone, s.pppoe_username, s.status,
                   s.package_id, s.pay_token, sub.expiry_date, sub.price, sub.cycle_days,
                   p.name AS package_name, p.price AS package_price
            FROM pppoe_subscribers s
            LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
            LEFT JOIN isp_packages p ON p.id = s.package_id
            WHERE s.pay_token = %s AND s.deleted = 0 AND s.service = 'pppoe'
            LIMIT 1
            """,
            (token,),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That payment link was not found.")
        return row

    def public_pay_page(self, row, link, minimum=None):
        from html import escape as esc

        minimum = Decimal(str(minimum or 0))
        min_hint = (
            f'<p class="hint">Smallest payment: KSh {esc(portal_server.ksh(minimum))}.</p>' if minimum > 0 else ""
        )
        name = f"{row.get('first_name') or ''} {row.get('last_name') or ''}".strip() or "Customer"
        package = str(row.get("package_name") or "Internet package").strip()
        try:
            amount = format(Decimal(row.get("price") or row.get("package_price") or 0), ".2f")
        except (InvalidOperation, TypeError, ValueError):
            amount = "0.00"
        phone = str(row.get("phone") or "")
        expiry = row.get("expiry_date")
        expiry_text = expiry.strftime("%d %b %Y") if hasattr(expiry, "strftime") else str(expiry or "")
        status = str(row.get("status") or "")
        return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pay for internet</title>
<style>
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:radial-gradient(1000px 640px at 50% -20%,#1e3a5f,#0b1220);color:#e2e8f0;
font:15px/1.5 -apple-system,"Segoe UI",Roboto,sans-serif;padding:20px}}
.card{{width:100%;max-width:420px;background:rgba(15,23,42,.92);border:1px solid #243b63;border-radius:18px;
padding:22px;box-shadow:0 24px 60px rgba(0,0,0,.45)}}
h1{{margin:0 0 6px;font-size:1.35rem}} .sub{{color:#94a3b8;margin:0 0 18px}}
label{{display:block;font-size:.78rem;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:#94a3b8;margin:12px 0 6px}}
input{{width:100%;box-sizing:border-box;border-radius:10px;border:1px solid #334155;background:#0f172a;color:#f8fafc;
padding:12px 14px;font:inherit}} button{{width:100%;margin-top:16px;border:0;border-radius:12px;padding:13px 16px;
font:inherit;font-weight:700;background:#22c55e;color:#052e16;cursor:pointer}}
button:disabled{{opacity:.6;cursor:wait}} .meta{{display:grid;gap:8px;margin:0 0 8px}}
.row{{display:flex;justify-content:space-between;gap:12px;padding:10px 12px;border-radius:10px;background:#111827;border:1px solid #1f2937}}
.row span:last-child{{font-weight:700;color:#f8fafc}} .err{{margin-top:12px;color:#fecaca;background:#7f1d1d55;
border:1px solid #991b1b;border-radius:10px;padding:10px 12px}} .ok{{margin-top:12px;color:#bbf7d0}}
.hint{{color:#94a3b8;font-size:.9rem;margin-top:12px}}
</style></head><body><div class="card">
<h1>Hi {esc(name)}</h1>
<p class="sub">Pay for your account — an M-Pesa prompt will open on your phone.</p>
<div class="meta">
<div class="row"><span>Package</span><span>{esc(package)}</span></div>
{"<div class='row'><span>Expires</span><span>" + esc(expiry_text) + "</span></div>" if expiry_text else ""}
<div class="row"><span>Status</span><span>{esc(status or "unknown")}</span></div>
</div>
<label for="phone">M-Pesa phone</label>
<input id="phone" inputmode="tel" autocomplete="tel" value="{esc(phone)}">
<label for="amount">Amount (KSh)</label>
<input id="amount" inputmode="decimal" value="{esc(amount)}">
{min_hint}
<button id="pay" type="button">Pay with M-Pesa</button>
<div id="msg" aria-live="polite"></div>
<p class="hint">Keep this page open after you approve the prompt. Your line reconnects once payment is confirmed.</p>
<script>
const BASE={json.dumps(link)};
const MIN={int(minimum * 100)};
let cid=null,paying=false;
async function poll(){{
 if(!cid)return;
 try{{
  const r=await fetch(BASE+'/status?id='+encodeURIComponent(cid));
  const b=await r.json();
  if(b.state==='paid'){{document.getElementById('msg').innerHTML='<div class=ok>Payment received. Your internet will reconnect shortly.</div>';cid=null;return;}}
  if(b.state==='failed'){{document.getElementById('msg').innerHTML='<div class=err>'+(b.reason||'Payment was not completed.')+'</div>';cid=null;paying=false;document.getElementById('pay').disabled=false;return;}}
 }}catch(e){{}}
 setTimeout(poll,2500);
}}
document.getElementById('pay').onclick=async function(){{
 const paid=Math.round(parseFloat(String(document.getElementById('amount').value||'0').replace(/,/g,''))*100)||0;
 if(MIN&&paid<MIN){{document.getElementById('msg').innerHTML='<div class=err>The smallest payment is KSh '+(MIN/100)+'.</div>';return;}}
 if(paying)return; paying=true; this.disabled=true; this.textContent='Sending M-Pesa prompt…';
 document.getElementById('msg').innerHTML='';
 try{{
  const r=await fetch(BASE+'/stk',{{method:'POST',headers:{{'Content-Type':'application/json'}},
   body:JSON.stringify({{phone:document.getElementById('phone').value,amount:document.getElementById('amount').value}})}});
  const b=await r.json();
  if(b.checkoutId){{cid=b.checkoutId;document.getElementById('msg').innerHTML='<div class=ok>Approve the M-Pesa prompt on your phone.</div>';poll();return;}}
  document.getElementById('msg').innerHTML='<div class=err>'+(b.error||'Could not start the payment.')+'</div>';
 }}catch(e){{document.getElementById('msg').innerHTML='<div class=err>Could not reach the payment service.</div>';}}
 paying=false; this.disabled=false; this.textContent='Pay with M-Pesa';
}};
</script></div></body></html>"""

    def public_pay(self, cursor, method, path, payload, query):
        parts = [part for part in path.strip("/").split("/") if part]
        # /api/public/pay/{token}[/stk|/status]
        if len(parts) < 4 or parts[0] != "api" or parts[1] != "public" or parts[2] != "pay":
            raise ApiError(404, "That payment link was not found.")
        token = parts[3]
        action = parts[4] if len(parts) > 4 else ""
        row = self.public_pay_row(cursor, token)
        import pppoe_notify

        link = pppoe_notify.payment_link(cursor, row["id"]) or f"/api/public/pay/{token}"
        if method == "GET" and not action:
            return PreviewPage(self.public_pay_page(row, link, portal_server.min_stk_amount(cursor, row["client_id"])))
        if method == "POST" and action == "stk":
            minimum = portal_server.min_stk_amount(cursor, row["client_id"])
            try:
                requested = Decimal(str(payload.get("amount") or row.get("price") or row.get("package_price") or "0"))
            except InvalidOperation:
                requested = Decimal("0")
            if minimum and requested < minimum:
                raise ApiError(400, f"The smallest payment is KSh {portal_server.ksh(minimum)}.")
            started = pppoe_store.start_subscriber_stk(
                cursor,
                row["client_id"],
                row["id"],
                payload.get("amount") or row.get("price") or row.get("package_price"),
                phone=payload.get("phone") or row.get("phone"),
                package_id=row.get("package_id"),
            )
            return started
        if method == "GET" and action == "status":
            checkout = str((query.get("id") or [""])[0] or "").strip()
            if not checkout:
                raise ApiError(400, "Missing payment id.")
            cursor.execute(
                """
                SELECT status, last_error
                FROM pppoe_stk_requests
                WHERE checkout_id = %s AND subscriber_id = %s
                LIMIT 1
                """,
                (checkout, row["id"]),
            )
            request = cursor.fetchone()
            if not request:
                raise ApiError(404, "That payment was not found.")
            status = str(request.get("status") or "")
            if status == "paid":
                return {"state": "paid"}
            if status == "failed":
                return {"state": "failed", "reason": request.get("last_error") or "Payment was not completed."}
            return {"state": "pending"}
        raise ApiError(404, "That payment link was not found.")

    def login(self, cursor, kind, payload):
        code = str(payload.get("loginCode", "")).strip()
        password = str(payload.get("password", ""))
        if len(code) != 6 or not code.isdigit():
            raise ApiError(400, "Enter the 6-digit login code.")
        if not password.isdigit() or len(password) < 6:
            raise ApiError(400, "Enter your password — numbers only, at least 6 digits.")
        assert_login_allowed(kind, code)
        table = "isp_clients" if kind == "client" else "isp_employees"
        cursor.execute(f"SELECT * FROM {table} WHERE login_code = %s", (code,))
        account = cursor.fetchone()
        staff = None
        if kind == "client" and not account:
            cursor.execute("SELECT * FROM isp_client_employees WHERE login_code = %s", (code,))
            staff = cursor.fetchone()
        subject = account or staff
        salt = subject["password_salt"] if subject else "00" * 16
        stored = subject["password_hash"] if subject else f"pbkdf2${ITERATIONS}${'00' * 32}"
        valid = verify_password(password, salt, stored)
        if not subject or not valid:
            record_failure(kind, code)
            raise ApiError(401, "The login code or password is incorrect.")
        if staff and staff["status"] == "pending":
            raise ApiError(403, "That staff sign-in is still waiting for the account owner's approval.")
        if staff and staff["status"] != "active":
            raise ApiError(403, "That staff sign-in is suspended. Ask the account owner to reactivate it.")
        if staff:
            cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (staff["client_id"],))
            account = cursor.fetchone()
        if kind == "client" and account and account["status"] == "suspended":
            raise ApiError(403, "That ISP account has been suspended. Contact ISP CENTRIC for help.")
        clear_failure(kind, code)
        session = secrets.token_hex(32)
        if staff:
            cursor.execute(
                "INSERT INTO isp_sessions (token, account_kind, account_id, opened_by) VALUES (%s, 'client', %s, %s)",
                (session, staff["client_id"], staff["id"]),
            )
            cursor.execute(
                "INSERT INTO isp_staff_signins (id, client_id, staff_id, token) VALUES (%s, %s, %s, %s)",
                (str(uuid.uuid4()), staff["client_id"], staff["id"], session),
            )
            public = public_client(account)
            public["delegate"] = {
                "kind": "isp-employee",
                "id": staff["id"],
                "name": f"{staff['first_name']} {staff['last_name']}",
                "title": CLIENT_STAFF_ROLE_LABELS.get(staff["role"]) or staff["title"] or "ISP employee",
                "role": staff["role"],
            }
            return {"account": public}, ("isp_client_session", session, SESSION_SECONDS)
        cursor.execute(
            "INSERT INTO isp_sessions (token, account_kind, account_id) VALUES (%s, %s, %s)",
            (session, kind, account["id"]),
        )
        cookie_name = "isp_client_session" if kind == "client" else "isp_employee_session"
        public = public_client(account) if kind == "client" else public_employee(account)
        key = "account" if kind == "client" else "employee"
        return {key: public}, (cookie_name, session, SESSION_SECONDS)

    def register(self, cursor, kind, payload):
        fields = clean_registration(payload)
        assert_unique(cursor, kind, fields)
        salt, password_hash = hash_password(fields["password"])
        account_id = str(uuid.uuid4())
        if kind == "client":
            cursor.execute(
                """
                INSERT INTO isp_clients (
                  id, first_name, last_name, username, email, phone, login_code,
                  password_salt, password_hash, photo_data_url, status, client_code
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', NULL)
                """,
                (
                    account_id,
                    fields["first"],
                    fields["last"],
                    fields["username"],
                    fields["email"],
                    fields["phone"],
                    fields["login_code"],
                    salt,
                    password_hash,
                    fields["photo"],
                ),
            )
            notify_push_now()
            cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
            return public_client(cursor.fetchone())
        cursor.execute(
            """
            INSERT INTO isp_employees (
              id, first_name, last_name, username, email, phone, login_code,
              password_salt, password_hash, photo_data_url, status, employee_code, role
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', NULL, NULL)
            """,
            (
                account_id,
                fields["first"],
                fields["last"],
                fields["username"],
                fields["email"],
                fields["phone"],
                fields["login_code"],
                salt,
                password_hash,
                fields["photo"],
            ),
        )
        cursor.execute("SELECT * FROM isp_employees WHERE id = %s", (account_id,))
        return public_employee(cursor.fetchone())

    def check_login_code(self, cursor, query):
        code = str((query.get("code") or [""])[0] or "").strip()
        kind = str((query.get("kind") or ["client"])[0] or "").strip()
        exclude = str((query.get("exclude") or [""])[0] or "").strip() or None
        if len(code) != 6 or not code.isdigit():
            raise ApiError(400, "Enter a 6-digit login code.")
        if kind not in ("client", "employee", "staff"):
            raise ApiError(400, "That account kind is not supported.")
        if kind == "staff":
            if unique_taken(cursor, "isp_employees", "login_code", code, None):
                return {"loginCode": code, "available": False, "reason": "That login code is already in use by a company employee."}
            if unique_taken(cursor, "isp_clients", "login_code", code, None):
                return {"loginCode": code, "available": False, "reason": "That login code is already in use by an ISP client account."}
            if unique_taken(cursor, "isp_client_employees", "login_code", code, exclude):
                return {"loginCode": code, "available": False, "reason": "That login code is already in use by another staff account."}
            return {"loginCode": code, "available": True, "reason": ""}
        table = "isp_clients" if kind == "client" else "isp_employees"
        if unique_taken(cursor, table, "login_code", code, None):
            label = "an ISP client account" if kind == "client" else "a company employee"
            return {"loginCode": code, "available": False, "reason": f"That login code is already in use by {label}."}
        if unique_taken(cursor, "isp_client_employees", "login_code", code, None):
            return {"loginCode": code, "available": False, "reason": "That login code is already in use by a staff account."}
        return {"loginCode": code, "available": True, "reason": ""}

    def update_profile(self, cursor, kind, payload, token):
        account_id = session_account_id(cursor, token, kind)
        if not account_id:
            raise ApiError(401, "Sign in before editing the profile.")
        table = "isp_clients" if kind == "client" else "isp_employees"
        if kind == "client" and session_opened_by(cursor, token):
            raise ApiError(403, "Only the account owner can change the profile.")
        cursor.execute(f"SELECT * FROM {table} WHERE id = %s", (account_id,))
        existing = cursor.fetchone()
        if not existing:
            raise ApiError(404, "That account was not found.")
        fields = clean_profile(payload, existing)
        assert_unique(cursor, kind, fields, exclude_id=account_id)
        columns = "first_name = %s, last_name = %s, username = %s, email = %s, phone = %s, login_code = %s, photo_data_url = %s"
        values = [
            fields["first"],
            fields["last"],
            fields["username"],
            fields["email"],
            fields["phone"],
            fields["login_code"],
            fields["photo"],
        ]
        password_changed = bool(str(payload.get("password", "")).strip())
        if password_changed:
            salt, password_hash = hash_password(fields["password"])
            columns += ", password_salt = %s, password_hash = %s"
            values += [salt, password_hash]
        values.append(account_id)
        cursor.execute(f"UPDATE {table} SET {columns} WHERE id = %s", tuple(values))
        if password_changed:
            if kind == "client":
                cursor.execute(
                    "UPDATE isp_staff_signins SET signed_out_at = NOW() WHERE client_id = %s AND signed_out_at IS NULL AND token <> %s",
                    (account_id, token or ""),
                )
            cursor.execute(
                "DELETE FROM isp_sessions WHERE account_id = %s AND account_kind = %s AND token <> %s",
                (account_id, kind, token or ""),
            )
        cursor.execute(f"SELECT * FROM {table} WHERE id = %s", (account_id,))
        row = cursor.fetchone()
        if kind == "client":
            return {"account": public_client(row)}, None
        return {"employee": public_employee(row)}, None

    def enter_client_portal(self, cursor, account_id, employee_id=None):
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        account = cursor.fetchone()
        if not account:
            raise ApiError(404, "That ISP client was not found.")
        session = secrets.token_hex(32)
        cursor.execute(
            "INSERT INTO isp_sessions (token, account_kind, account_id, opened_by) VALUES (%s, %s, %s, %s)",
            (session, "client", account["id"], employee_id),
        )
        return {"account": public_client(account)}, ("isp_client_session", session, SESSION_SECONDS)

    def approve_client(self, cursor, account_id):
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        account = cursor.fetchone()
        if not account:
            raise ApiError(404, "That account was not found.")
        code = account["client_code"]
        if not code:
            cursor.execute("SELECT client_code FROM isp_clients WHERE client_code IS NOT NULL")
            code = new_code("IC-", {row["client_code"] for row in cursor.fetchall()})
        cursor.execute(
            "UPDATE isp_clients SET status = 'approved', client_code = %s WHERE id = %s",
            (code, account_id),
        )
        self.copy_default_packages_to_client(cursor, account_id)
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        return public_client(cursor.fetchone())

    def set_client_status(self, cursor, account_id, status):
        if status not in ("approved", "suspended"):
            raise ApiError(400, "Choose approve or suspend.")
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        account = cursor.fetchone()
        if not account:
            raise ApiError(404, "That account was not found.")
        if status == "approved":
            # Reactivating goes through approval so a code and the default
            # packages exist even if the account was never live before.
            return self.approve_client(cursor, account_id)
        if account["status"] == "suspended":
            return public_client(account)
        cursor.execute("UPDATE isp_clients SET status = 'suspended' WHERE id = %s", (account_id,))
        self.sign_out_client(cursor, account_id)
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        return public_client(cursor.fetchone())

    def set_client_adverts(self, cursor, account_id, enabled):
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        account = cursor.fetchone()
        if not account:
            raise ApiError(404, "That account was not found.")
        cursor.execute(
            "UPDATE isp_clients SET adverts_enabled = %s WHERE id = %s",
            (1 if enabled else 0, account_id),
        )
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        return public_client(cursor.fetchone())

    def sign_out_client(self, cursor, account_id):
        cursor.execute(
            "UPDATE isp_staff_signins SET signed_out_at = NOW() WHERE client_id = %s AND signed_out_at IS NULL",
            (account_id,),
        )
        cursor.execute(
            "DELETE FROM isp_sessions WHERE account_id = %s AND account_kind = 'client'",
            (account_id,),
        )

    def update_client_account(self, cursor, account_id, payload):
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        existing = cursor.fetchone()
        if not existing:
            raise ApiError(404, "That account was not found.")
        fields = clean_profile(payload, existing)
        assert_unique(cursor, "client", fields, exclude_id=account_id)
        columns = "first_name = %s, last_name = %s, username = %s, email = %s, phone = %s, login_code = %s, photo_data_url = %s"
        values = [
            fields["first"],
            fields["last"],
            fields["username"],
            fields["email"],
            fields["phone"],
            fields["login_code"],
            fields["photo"],
        ]
        password_changed = bool(str(payload.get("password", "")).strip())
        if password_changed:
            salt, password_hash = hash_password(fields["password"])
            columns += ", password_salt = %s, password_hash = %s"
            values += [salt, password_hash]
        values.append(account_id)
        cursor.execute(f"UPDATE isp_clients SET {columns} WHERE id = %s", tuple(values))
        if password_changed:
            self.sign_out_client(cursor, account_id)
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        return public_client(cursor.fetchone())

    def delete_client_account(self, cursor, account_id):
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        account = cursor.fetchone()
        if not account:
            raise ApiError(404, "That account was not found.")

        def ids_of(sql):
            cursor.execute(sql, (account_id,))
            return [row["id"] for row in cursor.fetchall()]

        device_ids = ids_of("SELECT id FROM isp_mikrotik_devices WHERE client_id = %s")
        subscriber_ids = ids_of("SELECT id FROM pppoe_subscribers WHERE client_id = %s")
        package_ids = ids_of("SELECT id FROM isp_packages WHERE client_id = %s")
        purchase_ids = ids_of("SELECT id FROM hotspot_purchases WHERE client_id = %s")
        batch_ids = ids_of("SELECT id FROM settlement_batches WHERE client_id = %s")

        # Drop live PPPoE sessions before their RADIUS rows disappear.
        cursor.execute(
            "SELECT id, router_id, pppoe_username FROM pppoe_subscribers WHERE client_id = %s",
            (account_id,),
        )
        for sub in cursor.fetchall():
            try:
                pppoe_store.coa_for(cursor, sub, sub["pppoe_username"])
            except Exception:
                pass

        if device_ids:
            marks = ", ".join(["%s"] * len(device_ids))
            cursor.execute(f"SELECT nasname FROM isp_radius_nas WHERE router_id IN ({marks})", device_ids)
            for nas in cursor.fetchall():
                if nas.get("nasname"):
                    cursor.execute(
                        f"DELETE FROM nas WHERE nasname = %s AND description IN ({marks})",
                        (nas["nasname"], *device_ids),
                    )
            cursor.execute(f"DELETE FROM isp_radius_nas WHERE router_id IN ({marks})", device_ids)
            cursor.execute(f"DELETE FROM hotspot_limit_state WHERE device_id IN ({marks})", device_ids)
            radius_server.nas_cache_clear()
        if purchase_ids:
            marks = ", ".join(["%s"] * len(purchase_ids))
            cursor.execute(f"DELETE FROM hotspot_events WHERE purchase_id IN ({marks})", purchase_ids)
        if subscriber_ids:
            marks = ", ".join(["%s"] * len(subscriber_ids))
            cursor.execute(f"DELETE FROM pppoe_subscriptions WHERE subscriber_id IN ({marks})", subscriber_ids)
        if batch_ids:
            marks = ", ".join(["%s"] * len(batch_ids))
            cursor.execute(f"DELETE FROM settlement_batch_entries WHERE batch_id IN ({marks})", batch_ids)
        if package_ids:
            groups = [f"pppoe-{pid}" for pid in package_ids]
            marks = ", ".join(["%s"] * len(groups))
            cursor.execute(f"DELETE FROM radgroupreply WHERE groupname IN ({marks})", groups)
        # RADIUS auth + accounting rows are keyed by the PPPoE username.
        cursor.execute("SELECT pppoe_username FROM pppoe_subscribers WHERE client_id = %s", (account_id,))
        usernames = [row["pppoe_username"] for row in cursor.fetchall()]
        if usernames:
            marks = ", ".join(["%s"] * len(usernames))
            for table in ("radcheck", "radreply", "radusergroup", "radacct"):
                cursor.execute(f"DELETE FROM {table} WHERE username IN ({marks})", usernames)
        cursor.execute("SELECT tunnel_ip FROM isp_mikrotik_devices WHERE client_id = %s", (account_id,))
        tunnel_ips = [row["tunnel_ip"] for row in cursor.fetchall() if row.get("tunnel_ip")]
        if tunnel_ips:
            marks = ", ".join(["%s"] * len(tunnel_ips))
            cursor.execute(f"DELETE FROM radacct WHERE nasipaddress IN ({marks})", tunnel_ips)

        self.sign_out_client(cursor, account_id)
        for table in CLIENT_DATA_TABLES:
            cursor.execute(f"DELETE FROM {table} WHERE client_id = %s", (account_id,))

        # Take the account out of company package visibility lists.
        cursor.execute("SELECT id, availability_clients FROM company_packages")
        for row in cursor.fetchall():
            clients = load_offer_names(row.get("availability_clients"))
            if account_id in clients:
                clients.remove(account_id)
                cursor.execute(
                    "UPDATE company_packages SET availability_clients = %s WHERE id = %s",
                    (json.dumps(clients), row["id"]),
                )

        cursor.execute("DELETE FROM isp_clients WHERE id = %s", (account_id,))
        publish_tunnel_peers(cursor)
        return {"ok": True}

    def approve_employee(self, cursor, account_id):
        cursor.execute("SELECT * FROM isp_employees WHERE id = %s", (account_id,))
        employee = cursor.fetchone()
        if not employee:
            raise ApiError(404, "That employee was not found.")
        code = employee["employee_code"]
        if not code:
            cursor.execute("SELECT employee_code FROM isp_employees WHERE employee_code IS NOT NULL")
            code = new_code("EM-", {row["employee_code"] for row in cursor.fetchall()})
        cursor.execute(
            "UPDATE isp_employees SET status = 'approved', employee_code = %s WHERE id = %s",
            (code, account_id),
        )
        cursor.execute("SELECT * FROM isp_employees WHERE id = %s", (account_id,))
        return public_employee(cursor.fetchone())

    def allocate_role(self, cursor, account_id, role):
        if role not in ROLES:
            raise ApiError(400, "Choose a valid role.")
        cursor.execute("SELECT status FROM isp_employees WHERE id = %s", (account_id,))
        employee = cursor.fetchone()
        if not employee:
            raise ApiError(404, "That employee was not found.")
        if employee["status"] != "approved":
            raise ApiError(400, "Approve the employee before allocating a role.")
        cursor.execute("UPDATE isp_employees SET role = %s WHERE id = %s", (role, account_id))
        cursor.execute("SELECT * FROM isp_employees WHERE id = %s", (account_id,))
        return public_employee(cursor.fetchone())

    def session_delegate(self, cursor, token):
        """Who opened this client session, when it wasn't the account owner —
        a client-scoped ISP employee or a company staff member."""
        opened_by = session_opened_by(cursor, token)
        if not opened_by:
            return None
        cursor.execute(
            "SELECT first_name, last_name, title, role FROM isp_client_employees WHERE id = %s",
            (opened_by,),
        )
        staff = cursor.fetchone()
        if staff:
            return {
                "kind": "isp-employee",
                "id": opened_by,
                "name": f"{staff['first_name']} {staff['last_name']}",
                "title": CLIENT_STAFF_ROLE_LABELS.get(staff["role"]) or staff["title"] or "ISP employee",
                "role": staff["role"],
            }
        cursor.execute("SELECT first_name, last_name FROM isp_employees WHERE id = %s", (opened_by,))
        employee = cursor.fetchone()
        if employee:
            return {
                "kind": "staff",
                "name": f"{employee['first_name']} {employee['last_name']}",
                "title": "ISP CENTRIC staff",
            }
        return {"kind": "staff", "name": "", "title": "Delegated session"}

    def client_by_session(self, cursor, token):
        account_id = session_account_id(cursor, token, "client")
        if not account_id:
            return None
        cursor.execute("SELECT * FROM isp_clients WHERE id = %s", (account_id,))
        row = cursor.fetchone()
        if not row:
            return None
        public = public_client(row)
        delegate = self.session_delegate(cursor, token)
        if delegate:
            public["delegate"] = delegate
        return public

    def employee_by_session(self, cursor, token):
        account_id = session_account_id(cursor, token, "employee")
        if not account_id:
            return None
        cursor.execute("SELECT * FROM isp_employees WHERE id = %s", (account_id,))
        row = cursor.fetchone()
        return public_employee(row) if row else None

    def clear_session(self, cursor, token, kind):
        if token:
            cursor.execute(
                "UPDATE isp_staff_signins SET signed_out_at = NOW() WHERE token = %s AND signed_out_at IS NULL",
                (token,),
            )
            cursor.execute("DELETE FROM isp_sessions WHERE token = %s AND account_kind = %s", (token, kind))

    def require_client(self, cursor, token):
        client_id = session_account_id(cursor, token, "client")
        if not client_id:
            raise ApiError(401, "Sign in to the ISP client account before onboarding a router.")
        if not approved_account(cursor, "isp_clients", client_id):
            raise ApiError(403, "That account is still waiting for approval.")
        return client_id

    def onboarding_session(self, cursor, token):
        cursor.execute(
            "SELECT account_id, opened_by FROM isp_sessions WHERE token = %s AND account_kind = 'client'",
            (token,),
        )
        session = cursor.fetchone()
        if not session:
            raise ApiError(401, "Sign in before onboarding a client.")
        return session

    def list_onboardings(self, cursor, token):
        session = self.onboarding_session(cursor, token)
        overview = False
        if session["opened_by"]:
            cursor.execute("SELECT role FROM isp_client_employees WHERE id = %s", (session["opened_by"],))
            staff = cursor.fetchone()
            overview = bool(staff and staff["role"] in ("isp-customercare", "isp-manager"))
        base = """
            SELECT o.*, tech.first_name AS tech_first, tech.last_name AS tech_last
            FROM isp_onboardings o
            LEFT JOIN isp_client_employees tech ON tech.id = o.assigned_to
        """
        if session["opened_by"] and not overview:
            cursor.execute(
                base + """ WHERE o.client_id = %s AND ((o.assigned_to IS NULL AND o.status = 'new') OR o.assigned_to = %s OR o.staff_id = %s)
                       ORDER BY o.created_at DESC""",
                (session["account_id"], session["opened_by"], session["opened_by"]),
            )
        else:
            cursor.execute(
                base + " WHERE o.client_id = %s ORDER BY o.created_at DESC",
                (session["account_id"],),
            )
        rows = cursor.fetchall()
        ticket_ids = [str(row["id"]) for row in rows]
        if ticket_ids:
            # The newest dispatch tagged with each ticket id decides whether
            # the client's last SMS went out — the dashboard reads it as the
            # ticket's message status.
            marks = ",".join(["%s"] * len(ticket_ids))
            cursor.execute(
                f"""SELECT ref, ok, reason, subject, recipient, created_at
                    FROM isp_communication_dispatches
                    WHERE client_id = %s AND ref IN ({marks})
                    ORDER BY created_at DESC""",
                (session["account_id"], *ticket_ids),
            )
            latest = {}
            for dispatch in cursor.fetchall():
                latest.setdefault(str(dispatch["ref"]), dispatch)
            for row in rows:
                row["sms"] = latest.get(str(row["id"]))
        return {"onboardings": [public_onboarding(row) for row in rows]}

    def report_onboardings(self, cursor, token):
        session = self.onboarding_session(cursor, token)
        overview = False
        if session["opened_by"]:
            cursor.execute("SELECT role FROM isp_client_employees WHERE id = %s", (session["opened_by"],))
            staff = cursor.fetchone()
            overview = bool(staff and staff["role"] in ("isp-customercare", "isp-manager"))
        base = """
            SELECT o.*,
                   tech.first_name AS tech_first, tech.last_name AS tech_last, tech.role AS tech_role,
                   filer.first_name AS filer_first, filer.last_name AS filer_last,
                   r.name AS router_name, r.site AS router_site,
                   s.id AS subscriber_id, s.router_serial AS subscriber_serial,
                   s.phone AS sub_phone, s.building_name AS sub_building, s.house_number AS sub_house
            FROM isp_onboardings o
            LEFT JOIN isp_client_employees tech ON tech.id = o.assigned_to
            LEFT JOIN isp_client_employees filer ON filer.id = o.staff_id
            LEFT JOIN isp_mikrotik_devices r ON r.id = o.router_id
            LEFT JOIN pppoe_subscribers s
              ON s.client_id = o.client_id AND s.deleted = 0
             AND ((o.kind = 'fault' AND s.id = o.fault_client_id)
                  OR (o.kind <> 'fault' AND o.pppoe_username <> '' AND s.pppoe_username = o.pppoe_username))
        """
        if session["opened_by"] and not overview:
            cursor.execute(
                base + """ WHERE o.client_id = %s AND ((o.assigned_to IS NULL AND o.status = 'new') OR o.assigned_to = %s OR o.staff_id = %s)
                       ORDER BY o.created_at DESC""",
                (session["account_id"], session["opened_by"], session["opened_by"]),
            )
        else:
            cursor.execute(base + " WHERE o.client_id = %s ORDER BY o.created_at DESC", (session["account_id"],))
        rows = cursor.fetchall()
        sub_ids = sorted({str(row["subscriber_id"]) for row in rows if row.get("subscriber_id")})
        payments = {}
        if sub_ids:
            marks = ",".join(["%s"] * len(sub_ids))
            cursor.execute(
                f"""SELECT subscriber_id, amount, method, mpesa_reference, created_at
                    FROM pppoe_payments WHERE client_id = %s AND subscriber_id IN ({marks})
                    ORDER BY created_at DESC""",
                (session["account_id"], *sub_ids),
            )
            for pay in cursor.fetchall():
                bucket = payments.setdefault(str(pay["subscriber_id"]), {"total": 0.0, "count": 0, "latest": None})
                bucket["total"] += float(pay["amount"] or 0)
                bucket["count"] += 1
                if bucket["latest"] is None:
                    bucket["latest"] = pay
        items = []
        for row in rows:
            client = str(row["fault_client"] or "") if row["kind"] == "fault" else f"{row['first_name']} {row['last_name']}".strip()
            location = " · ".join(
                part
                for part in (str(row["building_name"] or row["sub_building"] or ""), str(row["house_number"] or row["sub_house"] or ""))
                if part
            )
            filer = f"{row['filer_first'] or ''} {row['filer_last'] or ''}".strip()
            if not filer and row["staff_id"] and str(row["staff_id"]) == str(row["client_id"]):
                filer = "Account owner"
            gadgets = [part for part in (str(row["serial"] or row["subscriber_serial"] or ""), str(row["router_name"] or "")) if part]
            pay = payments.get(str(row["subscriber_id"])) if row.get("subscriber_id") else None
            latest = pay["latest"] if pay else None
            items.append(
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "status": row["status"],
                    "pendingApproval": _ticket_pending_approval(row),
                    "client": client,
                    "phone": str(row["phone"] or row["sub_phone"] or ""),
                    "email": str(row["email"] or ""),
                    "location": location,
                    "package": str(row["package_name"] or ""),
                    "employee": f"{row['tech_first'] or ''} {row['tech_last'] or ''}".strip(),
                    "employeeRole": str(row["tech_role"] or ""),
                    "filedBy": filer,
                    "gadgets": " · ".join(gadgets),
                    "payments": pay["count"] if pay else 0,
                    "paidTotal": f"{pay['total']:.2f}" if pay else "",
                    "paymentMethod": str(latest["method"] or "") if latest else "",
                    "paymentRef": str(latest["mpesa_reference"] or "") if latest else "",
                    "paidAt": str(latest["created_at"]) if latest else "",
                    "createdAt": str(row["created_at"]),
                    "completedAt": str(row["completed_at"] or ""),
                    "faultDetails": str(row["fault_details"] or ""),
                    "scheduledDate": str(row["scheduled_date"] or ""),
                    "returnReason": str(row["return_reason"] or ""),
                    "closeReason": str(row["close_reason"] or ""),
                }
            )
        return {"report": items}

    def create_onboarding(self, cursor, payload, token):
        session = self.onboarding_session(cursor, token)
        if not session["opened_by"]:
            raise ApiError(403, "Sign in as a staff member to onboard clients.")
        first = str(payload.get("firstName", "")).strip()
        last = str(payload.get("lastName", "")).strip()
        phone = str(payload.get("phone", "")).strip()
        email = str(payload.get("email", "")).strip()
        building = str(payload.get("buildingName", "")).strip()[:120]
        house = str(payload.get("houseNumber", "")).strip()[:40]
        package_name = str(payload.get("packageName", "")).strip()[:120]
        router_id = str(payload.get("routerId", "")).strip()[:36] or None
        package_id = str(payload.get("packageId", "")).strip()[:36] or None
        serial = str(payload.get("serial", "")).strip()[:64]
        pppoe_username = pppoe_service.clean_username(payload.get("pppoeUsername"))[:64]
        pppoe_password = str(payload.get("pppoePassword", ""))[:64]
        if len(first) < 2 or len(last) < 2:
            raise ApiError(400, "Enter the client's first and last name.")
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 10 or len(digits) > 15:
            raise ApiError(400, "Enter a phone number with 10 to 15 digits.")
        if not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email):
            raise ApiError(400, "Enter a valid email address.")
        if not pppoe_service.USERNAME_PATTERN.fullmatch(pppoe_username):
            raise ApiError(400, "Use 3 to 64 letters, numbers, hyphens, or underscores for the PPPoE username.")
        if not pppoe_service.password_ok(pppoe_password):
            raise ApiError(400, pppoe_service.PASSWORD_HINT)
        if not router_id:
            raise ApiError(400, "Choose the MikroTik router for this client.")
        cursor.execute(
            "SELECT id FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (router_id, session["account_id"]),
        )
        if not cursor.fetchone():
            raise ApiError(400, "That router is not part of this account.")
        if not package_id:
            raise ApiError(400, "Choose the client's package.")
        row_id = str(uuid.uuid4())
        # Staff never collect money — the account is provisioned unpaid and the
        # client pays through the SMS pay link (or at activation). A free
        # package is the only one that starts live. A technician's submit
        # instead waits for an approver before the account — and its SMS —
        # goes out; the ticket details are stored so approval provisions it.
        technician_filed = _staff_role(cursor, session["opened_by"]) not in (
            "isp-customercare", "isp-manager"
        )
        if not technician_filed:
            self.provision_ticket_account(
                cursor,
                session["account_id"],
                {
                    "firstName": first,
                    "lastName": last,
                    "phone": phone,
                    "email": email,
                    "buildingName": building,
                    "houseNumber": house,
                    "username": pppoe_username,
                    "password": pppoe_password,
                    "routerId": router_id,
                    "packageId": package_id,
                    "serial": serial or "",
                },
                row_id,
            )
            _claim_subscriber_staff(cursor, session["account_id"], pppoe_username, session["opened_by"])
        cursor.execute(
            """INSERT INTO isp_onboardings
               (id, client_id, staff_id, first_name, last_name, phone, email, building_name, house_number, package_name, router_id, package_id, serial, pppoe_username, pppoe_password, status, submitted_at, needs_approval)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                row_id, session["account_id"], session["opened_by"], first, last, phone, email,
                building, house, package_name, router_id, package_id, serial, pppoe_username, pppoe_password,
                "new" if technician_filed else "pending_activation",
                None if technician_filed else datetime.now(),
                1 if technician_filed else 0,
            ),
        )
        cursor.execute("SELECT * FROM isp_onboardings WHERE id = %s", (row_id,))
        return {"onboarding": public_onboarding(cursor.fetchone())}

    def provision_ticket_account(self, cursor, client_id, fields, log_id=""):
        """Create the PPPoE account behind a ticket — unpaid, so it stays
        restricted and the client gets the pay-link SMS (a free package starts
        live). When the subscriber already exists, a paid-but-unflipped
        account is activated and the matching welcome/pay-link SMS goes out."""
        cursor.execute(
            """SELECT s.id, s.status, sub.billing_status
               FROM pppoe_subscribers s
               LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
               WHERE s.pppoe_username = %s AND s.client_id = %s AND s.deleted = 0 LIMIT 1""",
            (fields["username"], client_id),
        )
        existing = cursor.fetchone()
        if existing:
            if existing["status"] == "pending_activation" and existing["billing_status"] == "paid":
                pppoe_store.activate(cursor, client_id, existing["id"], ref=log_id)
            import pppoe_notify

            try:
                pppoe_notify.notify_onboarded(cursor, existing["id"], ref=log_id)
            except Exception as error:
                print(f"event=ticket-done-sms ticket={log_id} error={error}", flush=True)
            return
        free = self.onboarding_package_free(cursor, client_id, fields.get("packageId"))
        pppoe_store.register_subscriber(
            cursor,
            client_id,
            {
                "firstName": fields["firstName"],
                "lastName": fields["lastName"],
                "phone": fields["phone"],
                "email": fields["email"],
                "buildingName": fields["buildingName"],
                "houseNumber": fields["houseNumber"],
                "username": fields["username"],
                "password": fields["password"],
                "routerId": fields["routerId"],
                "packageId": fields["packageId"],
                "serial": fields.get("serial") or "",
                "wifiName": fields.get("wifiName") or "",
                "wifiPassword": fields.get("wifiPassword") or "",
                "initialPayment": "0.00",
                "startDate": date.today().isoformat() if free else None,
                "ticketRef": log_id,
            },
        )

    def onboarding_package_free(self, cursor, client_id, package_id):
        """True when the package price is zero — the account then starts active
        instead of waiting on the client's pay-link payment."""
        cursor.execute(
            "SELECT price FROM isp_packages WHERE id = %s AND client_id = %s",
            (package_id, client_id),
        )
        row = cursor.fetchone()
        if not row:
            return False
        try:
            net = Decimal(str(row["price"] or 0))
        except (InvalidOperation, TypeError, ValueError):
            net = Decimal(0)
        return net <= 0

    def clean_ticket_details(self, payload):
        first = str(payload.get("firstName", "")).strip()[:60]
        last = str(payload.get("lastName", "")).strip()[:60]
        phone = str(payload.get("phone", "")).strip()[:20]
        email = str(payload.get("email", "")).strip()[:120]
        building = str(payload.get("buildingName", "")).strip()[:120]
        if len(first) < 2:
            raise ApiError(400, "Enter the client's first name.")
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 10 or len(digits) > 15:
            raise ApiError(400, "Enter a phone number with 10 to 15 digits.")
        if not building:
            raise ApiError(400, "Enter the client's location.")
        if email and not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email):
            raise ApiError(400, "Enter a valid email address.")
        return {
            "first": first,
            "last": last,
            "phone": phone,
            "email": email,
            "building": building,
            "house": str(payload.get("houseNumber", "")).strip()[:40],
            "package_name": str(payload.get("packageName", "")).strip()[:120],
        }

    def create_onboarding_ticket(self, cursor, payload, token):
        session = self.onboarding_session(cursor, token)
        kind = str(payload.get("kind", "onboarding")).strip()
        row_id = str(uuid.uuid4())
        creator = session["opened_by"] or session["account_id"]
        # Staff-filed tickets hold for approval before any client-facing step
        # (claim, allocation, onboarding) can text the client — only dispatch
        # roles and the owner file straight into the working queue.
        needs_approval = 1 if (
            session["opened_by"]
            and _staff_role(cursor, session["opened_by"]) not in ("isp-customercare", "isp-manager")
        ) else 0
        if kind == "fault":
            fault_client_id = str(payload.get("faultClientId", "")).strip()[:36] or None
            fault_details = str(payload.get("faultDetails", "")).strip()
            if len(fault_details) < 3:
                raise ApiError(400, "Describe the fault briefly.")
            scheduled = str(payload.get("scheduledDate", "")).strip()
            if scheduled:
                try:
                    scheduled = date.fromisoformat(scheduled).isoformat()
                except ValueError:
                    raise ApiError(400, "Enter a valid date for the fault visit.")
            else:
                scheduled = date.today().isoformat()
            if fault_client_id:
                # Registered client — snapshot their details onto the ticket so
                # it still reads correctly if the account is edited or removed.
                cursor.execute(
                    """SELECT s.first_name, s.last_name, s.phone, s.email,
                              s.building_name, s.house_number, p.name AS package_name
                       FROM pppoe_subscribers s
                       LEFT JOIN isp_packages p ON p.id = s.package_id
                       WHERE s.id = %s AND s.client_id = %s AND s.deleted = 0""",
                    (fault_client_id, session["account_id"]),
                )
                sub = cursor.fetchone()
                if not sub:
                    raise ApiError(400, "Choose the client facing the fault.")
                fault_client = (
                    f"{sub['first_name'] or ''} {sub['last_name'] or ''}".strip()
                    or str(payload.get("faultClient", "")).strip()
                )[:120]
                cursor.execute(
                    """INSERT INTO isp_onboardings
                       (id, client_id, staff_id, first_name, last_name, phone, email,
                        building_name, house_number, package_name,
                        fault_client, fault_client_id, fault_details, scheduled_date, kind, status, needs_approval)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'fault', 'new', %s)""",
                    (
                        row_id, session["account_id"], creator,
                        str(sub["first_name"] or "")[:60], str(sub["last_name"] or "")[:60],
                        str(sub["phone"] or "")[:20], str(sub["email"] or "")[:120],
                        str(sub["building_name"] or "")[:120], str(sub["house_number"] or "")[:40],
                        str(sub["package_name"] or "")[:120],
                        fault_client, fault_client_id, fault_details, scheduled, needs_approval,
                    ),
                )
            else:
                # New client — keep their contact on the ticket only; they are
                # not registered as a PPPoE subscriber.
                first = str(payload.get("firstName", "")).strip()[:60]
                last = str(payload.get("lastName", "")).strip()[:60]
                phone = str(payload.get("phone", "")).strip()[:20]
                email = str(payload.get("email", "")).strip()[:120]
                building = str(payload.get("buildingName", "")).strip()[:120]
                house = str(payload.get("houseNumber", "")).strip()[:40]
                if len(first) < 2:
                    raise ApiError(400, "Enter the client's first name.")
                digits = re.sub(r"\D", "", phone)
                if len(digits) < 10 or len(digits) > 15:
                    raise ApiError(400, "Enter a phone number with 10 to 15 digits.")
                if not building:
                    raise ApiError(400, "Enter the client's location.")
                if email and not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email):
                    raise ApiError(400, "Enter a valid email address.")
                cursor.execute(
                    """INSERT INTO isp_onboardings
                       (id, client_id, staff_id, first_name, last_name, phone, email,
                        building_name, house_number, fault_client, fault_details, scheduled_date, kind, status, needs_approval)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'fault', 'new', %s)""",
                    (
                        row_id, session["account_id"], creator, first, last, phone, email,
                        building, house, f"{first} {last}".strip()[:120], fault_details, scheduled, needs_approval,
                    ),
                )
        else:
            fields = self.clean_ticket_details(payload)
            pppoe_username = pppoe_service.clean_username(payload.get("pppoeUsername"))[:64]
            pppoe_password = str(payload.get("pppoePassword", ""))[:64]
            if not pppoe_service.USERNAME_PATTERN.fullmatch(pppoe_username):
                raise ApiError(400, "Use 3 to 64 letters, numbers, hyphens, or underscores for the PPPoE username.")
            if not pppoe_service.password_ok(pppoe_password):
                raise ApiError(400, pppoe_service.PASSWORD_HINT)
            cursor.execute(
                """INSERT INTO isp_onboardings
                   (id, client_id, staff_id, first_name, last_name, phone, email, building_name, house_number, package_name, pppoe_username, pppoe_password, kind, status, needs_approval)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'onboarding', 'new', %s)""",
                (row_id, session["account_id"], creator,
                 fields["first"], fields["last"], fields["phone"], fields["email"],
                 fields["building"], fields["house"], fields["package_name"], pppoe_username, pppoe_password,
                 needs_approval),
            )
        cursor.execute("SELECT * FROM isp_onboardings WHERE id = %s", (row_id,))
        row = cursor.fetchone()
        if not _ticket_pending_approval(row):
            # Staff-filed tickets stay silent until approved — everyone else's
            # filing is acknowledged to the client right away.
            _notify_ticket_received(cursor, row, session["account_id"])
        return {"onboarding": public_onboarding(row)}

    def change_onboarding(self, cursor, leaf, payload, token):
        row_id, _, action = leaf.partition("/")
        if action not in {"claim", "onboard", "activate", "reassign", "return", "close", "approve", "update"}:
            raise ApiError(404, "That ticket request was not found.")
        session = self.onboarding_session(cursor, token)
        cursor.execute("SELECT * FROM isp_onboardings WHERE id = %s AND client_id = %s", (row_id, session["account_id"]))
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That ticket was not found.")
        if action == "approve":
            if session["opened_by"]:
                if _staff_role(cursor, session["opened_by"]) not in ("isp-customercare", "isp-manager"):
                    raise ApiError(403, "Only dispatch, manager, or the account owner can approve tickets.")
            if row["status"] != "new":
                raise ApiError(409, "That ticket can no longer be approved.")
            if not _ticket_pending_approval(row):
                raise ApiError(409, "That ticket does not need approval.")
            approver = session["opened_by"] or session["account_id"]
            if row["kind"] != "fault" and row["router_id"] and row["package_id"]:
                # Deferred technician onboard — approving provisions the
                # account now, which is when the client's first SMS goes out.
                self.provision_ticket_account(
                    cursor,
                    session["account_id"],
                    {
                        "firstName": row["first_name"],
                        "lastName": row["last_name"],
                        "phone": row["phone"],
                        "email": row["email"],
                        "buildingName": row["building_name"],
                        "houseNumber": row["house_number"],
                        "username": row["pppoe_username"],
                        "password": row["pppoe_password"],
                        "routerId": row["router_id"],
                        "packageId": row["package_id"],
                        "serial": row["serial"] or "",
                        "wifiName": row["wifi_ssid"] or "",
                        "wifiPassword": row["wifi_password"] or "",
                    },
                    row["id"],
                )
                _claim_subscriber_staff(cursor, row["client_id"], row["pppoe_username"], row["staff_id"])
                cursor.execute(
                    """UPDATE isp_onboardings
                       SET status = 'pending_activation', submitted_at = NOW(),
                           approved_by = %s, approved_at = NOW()
                       WHERE id = %s""",
                    (approver, row["id"]),
                )
                outcome = "approved — waiting for activation"
            else:
                cursor.execute(
                    "UPDATE isp_onboardings SET approved_by = %s, approved_at = NOW() WHERE id = %s",
                    (approver, row["id"]),
                )
                outcome = "approved"
                # The ticket was silent while it waited — approval is the
                # client's first word that their request is in the queue.
                _notify_ticket_received(cursor, row, session["account_id"])
            import pppoe_notify

            pppoe_notify.notify_ticket_status(cursor, row, outcome, actor_id=session["opened_by"])
        elif action == "update":
            # Open tickets stay editable — closed ones are frozen. Dispatch
            # roles and the owner can fix any ticket; other staff only the
            # ones they filed or hold.
            if row["status"] in ("completed", "cancelled"):
                raise ApiError(409, "That ticket is already closed.")
            if (
                session["opened_by"]
                and _staff_role(cursor, session["opened_by"]) not in ("isp-customercare", "isp-manager")
                and str(row["staff_id"]) != str(session["opened_by"])
                and str(row["assigned_to"] or "") != str(session["opened_by"])
            ):
                raise ApiError(403, "You can only edit tickets you filed or hold.")
            updates = {}
            if payload.get("scheduledDate") is not None:
                scheduled = str(payload.get("scheduledDate") or "").strip()
                if scheduled:
                    try:
                        scheduled = date.fromisoformat(scheduled).isoformat()
                    except ValueError:
                        raise ApiError(400, "Enter a valid date for the visit.")
                    updates["scheduled_date"] = scheduled
                else:
                    updates["scheduled_date"] = None
            if row["kind"] == "fault":
                details = str(payload.get("faultDetails", "")).strip()
                if len(details) < 3:
                    raise ApiError(400, "Describe the fault briefly.")
                updates["fault_details"] = details
                fault_client_id = str(payload.get("faultClientId", "") or "").strip()[:36] or None
                if fault_client_id:
                    # Pointing the ticket at another registered client
                    # re-snapshots their details, exactly like filing does.
                    cursor.execute(
                        """SELECT s.first_name, s.last_name, s.phone, s.email,
                                  s.building_name, s.house_number, p.name AS package_name
                           FROM pppoe_subscribers s
                           LEFT JOIN isp_packages p ON p.id = s.package_id
                           WHERE s.id = %s AND s.client_id = %s AND s.deleted = 0""",
                        (fault_client_id, session["account_id"]),
                    )
                    sub = cursor.fetchone()
                    if not sub:
                        raise ApiError(400, "Choose the client facing the fault.")
                    updates.update(
                        {
                            "first_name": str(sub["first_name"] or "")[:60],
                            "last_name": str(sub["last_name"] or "")[:60],
                            "phone": str(sub["phone"] or "")[:20],
                            "email": str(sub["email"] or "")[:120],
                            "building_name": str(sub["building_name"] or "")[:120],
                            "house_number": str(sub["house_number"] or "")[:40],
                            "package_name": str(sub["package_name"] or "")[:120],
                            "fault_client": (
                                f"{sub['first_name'] or ''} {sub['last_name'] or ''}".strip()
                                or str(payload.get("faultClient", "")).strip()
                            )[:120],
                            "fault_client_id": fault_client_id,
                        }
                    )
                else:
                    # Unregistered client — the ticket row is their only record.
                    first = str(payload.get("firstName", "")).strip()[:60]
                    last = str(payload.get("lastName", "")).strip()[:60]
                    phone = str(payload.get("phone", "")).strip()[:20]
                    email = str(payload.get("email", "")).strip()[:120]
                    building = str(payload.get("buildingName", "")).strip()[:120]
                    if len(first) < 2:
                        raise ApiError(400, "Enter the client's first name.")
                    digits = re.sub(r"\D", "", phone)
                    if len(digits) < 10 or len(digits) > 15:
                        raise ApiError(400, "Enter a phone number with 10 to 15 digits.")
                    if not building:
                        raise ApiError(400, "Enter the client's location.")
                    if email and not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email):
                        raise ApiError(400, "Enter a valid email address.")
                    updates.update(
                        {
                            "first_name": first,
                            "last_name": last,
                            "phone": phone,
                            "email": email,
                            "building_name": building,
                            "house_number": str(payload.get("houseNumber", "")).strip()[:40],
                            "fault_client": f"{first} {last}".strip()[:120],
                            "fault_client_id": None,
                        }
                    )
            else:
                fields = self.clean_ticket_details(payload)
                updates.update(
                    {
                        "first_name": fields["first"],
                        "last_name": fields["last"],
                        "phone": fields["phone"],
                        "email": fields["email"],
                        "building_name": fields["building"],
                        "house_number": fields["house"],
                        "package_name": fields["package_name"],
                    }
                )
                if row["status"] != "pending_activation":
                    # Service fields stay editable until the account is
                    # provisioned — after that they belong to the subscriber
                    # record and are frozen here.
                    pppoe_username = pppoe_service.clean_username(payload.get("pppoeUsername"))[:64]
                    pppoe_password = str(payload.get("pppoePassword", ""))[:64]
                    if not pppoe_service.USERNAME_PATTERN.fullmatch(pppoe_username):
                        raise ApiError(400, "Use 3 to 64 letters, numbers, hyphens, or underscores for the PPPoE username.")
                    if not pppoe_service.password_ok(pppoe_password):
                        raise ApiError(400, pppoe_service.PASSWORD_HINT)
                    router_id = str(payload.get("routerId", "") or "").strip()[:36] or None
                    package_id = str(payload.get("packageId", "") or "").strip()[:36] or None
                    if router_id:
                        cursor.execute(
                            "SELECT id FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
                            (router_id, session["account_id"]),
                        )
                        if not cursor.fetchone():
                            raise ApiError(400, "That router is not part of this account.")
                    if package_id:
                        cursor.execute(
                            "SELECT id FROM isp_packages WHERE id = %s AND client_id = %s",
                            (package_id, session["account_id"]),
                        )
                        if not cursor.fetchone():
                            raise ApiError(400, "That package is not part of this account.")
                    updates.update(
                        {
                            "pppoe_username": pppoe_username,
                            "pppoe_password": pppoe_password,
                            "router_id": router_id,
                            "package_id": package_id,
                            "serial": str(payload.get("serial", "")).strip()[:64],
                            "wifi_ssid": str(payload.get("wifiName", "")).strip()[:64],
                            "wifi_password": str(payload.get("wifiPassword", ""))[:64],
                        }
                    )
            if updates:
                assignments = ", ".join(f"{column} = %s" for column in updates)
                cursor.execute(
                    f"UPDATE isp_onboardings SET {assignments} WHERE id = %s",
                    (*updates.values(), row["id"]),
                )
                cursor.execute("SELECT * FROM isp_onboardings WHERE id = %s", (row_id,))
                _notify_ticket_edited(
                    cursor, cursor.fetchone(), session["account_id"], session["opened_by"]
                )
        elif action == "reassign":
            if session["opened_by"]:
                cursor.execute("SELECT role FROM isp_client_employees WHERE id = %s", (session["opened_by"],))
                me = cursor.fetchone()
                if not me or me["role"] not in ("isp-customercare", "isp-manager"):
                    raise ApiError(403, "Only dispatch or manager staff can reallocate tickets.")
            if row["status"] not in ("new", "onboarding"):
                raise ApiError(409, "Only new or onboarding tickets can be allocated.")
            if _ticket_pending_approval(row):
                raise ApiError(409, "That ticket is waiting for approval — approve it before allocating.")
            target_id = str(payload.get("assignedTo", "")).strip()
            if target_id:
                cursor.execute(
                    "SELECT id FROM isp_client_employees WHERE id = %s AND client_id = %s AND status IN ('active', 'pending')",
                    (target_id, session["account_id"]),
                )
                if not cursor.fetchone():
                    raise ApiError(400, "Choose a valid technician.")
                cursor.execute(
                    "UPDATE isp_onboardings SET assigned_to = %s, status = 'onboarding', claimed_at = COALESCE(claimed_at, NOW()) WHERE id = %s",
                    (target_id, row["id"]),
                )
                _notify_ticket_assigned(cursor, row, session["account_id"], target_id)
                import pppoe_notify

                pppoe_notify.notify_staff(
                    cursor,
                    session["account_id"],
                    target_id,
                    "ticketAssigned",
                    pppoe_notify.ticket_sms_values(row),
                    ref=str(row["id"]),
                )
            else:
                # Empty target hands the ticket back to the pool — it shows up
                # under New tickets for any staff member to claim again.
                cursor.execute(
                    "UPDATE isp_onboardings SET assigned_to = NULL, status = 'new' WHERE id = %s",
                    (row["id"],),
                )
        elif action == "activate":
            if session["opened_by"]:
                cursor.execute("SELECT role FROM isp_client_employees WHERE id = %s", (session["opened_by"],))
                me = cursor.fetchone()
                if not me or me["role"] not in ("isp-customercare", "isp-manager"):
                    raise ApiError(403, "Only dispatch, manager, or the account owner can activate a ticket.")
            if row["status"] != "pending_activation":
                raise ApiError(409, "That ticket is not waiting for activation.")
            if row["kind"] == "onboarding":
                # Activation is where the money lands: dispatch records what
                # the client paid (with an optional reference) and the amount
                # is prorated into days on the package. An empty amount only
                # closes the ticket when the account is already live or the
                # package costs nothing.
                amount_text = str(payload.get("amount", "")).strip()
                paid = None
                if amount_text:
                    paid = pppoe_service.money(amount_text, "amount")
                    if paid is None or paid <= 0:
                        raise ApiError(400, "Enter the amount the client paid with up to two decimal places, or leave it empty.")
                reference = str(payload.get("mpesaReference", "")).strip()[:40]
                cursor.execute(
                    "SELECT id, client_id, status FROM pppoe_subscribers WHERE pppoe_username = %s AND client_id = %s AND deleted = 0 LIMIT 1",
                    (row["pppoe_username"], row["client_id"]),
                )
                existing = cursor.fetchone()
                free = self.onboarding_package_free(cursor, row["client_id"], row["package_id"])
                if not existing:
                    if not paid and not free:
                        raise ApiError(
                            400,
                            "Enter the amount the client paid — an unpaid account activates itself through the SMS pay link.",
                        )
                    # The technician's submit already provisions the account
                    # (restricted until paid); this fallback covers tickets
                    # filed before that step or where it failed.
                    pppoe_store.register_subscriber(
                        cursor,
                        row["client_id"],
                        {
                            "firstName": row["first_name"],
                            "lastName": row["last_name"],
                            "phone": row["phone"],
                            "email": row["email"],
                            "buildingName": row["building_name"],
                            "houseNumber": row["house_number"],
                            "username": row["pppoe_username"],
                            "password": row["pppoe_password"],
                            "routerId": row["router_id"],
                            "packageId": row["package_id"],
                            "serial": row["serial"] or "",
                            "wifiName": row["wifi_ssid"],
                            "wifiPassword": row["wifi_password"],
                            "startDate": datetime.now().date().isoformat() if free else None,
                            "ticketRef": row["id"],
                        },
                    )
                    cursor.execute(
                        "SELECT id, client_id, status FROM pppoe_subscribers WHERE pppoe_username = %s AND client_id = %s AND deleted = 0 LIMIT 1",
                        (row["pppoe_username"], row["client_id"]),
                    )
                    existing = cursor.fetchone()
                    _claim_subscriber_staff(cursor, row["client_id"], row["pppoe_username"], row["staff_id"])
                if paid:
                    # renew() converts the amount into whole days on the
                    # package, writes the invoice + payment, opens the
                    # session, and texts the welcome with the expiry date.
                    pppoe_store.renew(
                        cursor,
                        row["client_id"],
                        existing["id"],
                        {"amount": format(paid, ".2f"), "mpesaReference": reference, "ticketRef": row["id"]},
                    )
                elif existing["status"] == "pending_activation" and str(existing["client_id"]) == str(row["client_id"]):
                    # Provisioned at technician submit but still restricted —
                    # only a free package goes live without a payment.
                    if not free:
                        raise ApiError(
                            400,
                            "Enter the amount the client paid — an unpaid account activates itself through the SMS pay link.",
                        )
                    pppoe_store.activate(cursor, row["client_id"], existing["id"], ref=str(row["id"]))
                    import pppoe_notify

                    try:
                        pppoe_notify.notify_onboarded(cursor, existing["id"], ref=str(row["id"]))
                    except Exception as error:
                        print(f"event=ticket-done-sms ticket={row.get('id')} error={error}", flush=True)
            cursor.execute("UPDATE isp_onboardings SET status = 'completed', completed_at = NOW() WHERE id = %s", (row["id"],))
            import pppoe_notify

            skip = set()
            cursor.execute(
                """SELECT staff_id FROM pppoe_subscribers
                   WHERE pppoe_username = %s AND client_id = %s AND deleted = 0 LIMIT 1""",
                (row["pppoe_username"], row["client_id"]),
            )
            claimed = cursor.fetchone() or {}
            if claimed.get("staff_id"):
                # The client-online SMS already goes to the staff member who
                # owns this account — don't send them a second ticket text.
                skip.add(str(claimed["staff_id"]))
            pppoe_notify.notify_ticket_status(
                cursor, row, "completed — the client is online", actor_id=session["opened_by"], skip=skip
            )
        elif action == "return":
            if session["opened_by"]:
                cursor.execute("SELECT role FROM isp_client_employees WHERE id = %s", (session["opened_by"],))
                me = cursor.fetchone()
                if not me or me["role"] not in ("isp-customercare", "isp-manager"):
                    raise ApiError(403, "Only dispatch, manager, or the account owner can return tickets.")
            if row["status"] != "pending_activation":
                raise ApiError(409, "Only pending tickets can be returned.")
            reason = str(payload.get("reason", "")).strip()
            if len(reason) < 3:
                raise ApiError(400, "Give a reason for returning the ticket.")
            cursor.execute(
                "UPDATE isp_onboardings SET status = 'onboarding', return_reason = %s, submitted_at = NULL WHERE id = %s",
                (reason, row["id"]),
            )
            import pppoe_notify

            pppoe_notify.notify_ticket_status(cursor, row, "returned for rework", actor_id=session["opened_by"])
        elif action == "close":
            if session["opened_by"]:
                cursor.execute("SELECT role FROM isp_client_employees WHERE id = %s", (session["opened_by"],))
                me = cursor.fetchone()
                if not me or me["role"] not in ("isp-customercare", "isp-manager"):
                    raise ApiError(403, "Only dispatch, manager, or the account owner can close tickets.")
            if row["status"] in ("completed", "cancelled"):
                raise ApiError(409, "That ticket is already closed.")
            outcome = str(payload.get("outcome", "")).strip().lower()
            if outcome not in ("successful", "failed"):
                raise ApiError(400, "Choose whether the ticket closed successfully or failed.")
            reason = str(payload.get("reason", "")).strip()[:500]
            cursor.execute(
                "UPDATE isp_onboardings SET status = %s, close_reason = %s, completed_at = NOW() WHERE id = %s",
                ("completed" if outcome == "successful" else "cancelled", reason or None, row["id"]),
            )
            # A ticket that was never approved was never acknowledged to the
            # client — closing it stays silent toward them.
            if not _ticket_pending_approval(row):
                _notify_ticket_closed(cursor, row, outcome, reason)
            import pppoe_notify

            pppoe_notify.notify_ticket_status(
                cursor,
                row,
                "closed" if outcome == "successful" else "closed — failed",
                actor_id=session["opened_by"],
            )
        elif not session["opened_by"]:
            raise ApiError(403, "Sign in as a staff member to work on tickets.")
        elif action == "claim":
            if _ticket_pending_approval(row):
                raise ApiError(409, "That ticket is waiting for approval.")
            if row["status"] != "new" or row["assigned_to"]:
                raise ApiError(409, "That ticket has already been picked up.")
            cursor.execute(
                "UPDATE isp_onboardings SET status = 'onboarding', assigned_to = %s, claimed_at = NOW() WHERE id = %s",
                (session["opened_by"], row["id"]),
            )
            _notify_ticket_assigned(cursor, row, session["account_id"], session["opened_by"])
            import pppoe_notify

            pppoe_notify.notify_ticket_status(cursor, row, "in progress", actor_id=session["opened_by"])
        else:
            if _ticket_pending_approval(row):
                raise ApiError(409, "That ticket is waiting for approval.")
            if row["status"] != "onboarding" or row["assigned_to"] != session["opened_by"]:
                raise ApiError(409, "Pick up the ticket before onboarding it.")
            if row["kind"] == "fault":
                cursor.execute("UPDATE isp_onboardings SET status = 'completed', completed_at = NOW() WHERE id = %s", (row["id"],))
                _notify_ticket_done(cursor, row)
                import pppoe_notify

                pppoe_notify.notify_ticket_status(cursor, row, "completed", actor_id=session["opened_by"])
                cursor.execute("SELECT * FROM isp_onboardings WHERE id = %s", (row["id"],))
                return {"onboarding": public_onboarding(cursor.fetchone())}
            router_id = str(payload.get("routerId", "")).strip()[:36] or None
            package_id = str(payload.get("packageId", "")).strip()[:36] or None
            serial = str(payload.get("serial", "")).strip()[:64]
            pppoe_username = pppoe_service.clean_username(payload.get("pppoeUsername"))[:64]
            pppoe_password = str(payload.get("pppoePassword", ""))[:64]
            wifi_ssid = str(payload.get("wifiName", "")).strip()[:64]
            wifi_password = str(payload.get("wifiPassword", ""))[:64]
            if not router_id:
                raise ApiError(400, "Choose the MikroTik router for this client.")
            cursor.execute(
                "SELECT id FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
                (router_id, session["account_id"]),
            )
            if not cursor.fetchone():
                raise ApiError(400, "That router is not part of this account.")
            if not package_id:
                raise ApiError(400, "Choose the client's package.")
            if not pppoe_service.USERNAME_PATTERN.fullmatch(pppoe_username):
                raise ApiError(400, "Use 3 to 64 letters, numbers, hyphens, or underscores for the PPPoE username.")
            if not pppoe_service.password_ok(pppoe_password):
                raise ApiError(400, pppoe_service.PASSWORD_HINT)
            cursor.execute(
                """UPDATE isp_onboardings
                   SET router_id = %s, package_id = %s, package_name = %s, serial = %s,
                       pppoe_username = %s, pppoe_password = %s, wifi_ssid = %s, wifi_password = %s,
                       status = 'pending_activation', submitted_at = NOW(), staff_id = %s
                   WHERE id = %s""",
                (router_id, package_id, str(payload.get("packageName", "")).strip()[:120],
                 serial, pppoe_username, pppoe_password, wifi_ssid, wifi_password,
                 session["opened_by"], row["id"]),
            )
            # Provision the account now, unpaid — staff never collect money, so
            # the client stays restricted and the pay link in their SMS
            # activates them on payment (a free package starts live). The
            # dispatcher's Activate just closes the ticket afterwards.
            try:
                self.provision_ticket_account(
                    cursor,
                    session["account_id"],
                    {
                        "firstName": row["first_name"],
                        "lastName": row["last_name"],
                        "phone": row["phone"],
                        "email": row["email"],
                        "buildingName": row["building_name"],
                        "houseNumber": row["house_number"],
                        "username": pppoe_username,
                        "password": pppoe_password,
                        "routerId": router_id,
                        "packageId": package_id,
                        "serial": serial or "",
                        "wifiName": wifi_ssid,
                        "wifiPassword": wifi_password,
                    },
                    row["id"],
                )
            except Exception:
                cursor.execute(
                    "UPDATE isp_onboardings SET status = 'onboarding', submitted_at = NULL WHERE id = %s",
                    (row["id"],),
                )
                raise
            _claim_subscriber_staff(cursor, row["client_id"], pppoe_username, session["opened_by"])
            import pppoe_notify

            pppoe_notify.notify_ticket_status(cursor, row, "waiting for activation", actor_id=session["opened_by"])
        cursor.execute("SELECT * FROM isp_onboardings WHERE id = %s", (row["id"],))
        return {"onboarding": public_onboarding(cursor.fetchone())}

    def list_client_staff(self, cursor, token):
        client_id = require_owner_client(cursor, token, "staff accounts")
        cursor.execute(
            "SELECT * FROM isp_client_employees WHERE client_id = %s ORDER BY first_name, last_name",
            (client_id,),
        )
        return {"staff": [public_client_employee(row) for row in cursor.fetchall()]}

    STAGE_TARGET_DEFAULTS = {"new": 60, "onboarding": 240, "pendingActivation": 1440, "fault": 240}
    STAGE_TARGET_COLUMNS = {
        "new": "stage_new_minutes",
        "onboarding": "stage_onboarding_minutes",
        "pendingActivation": "stage_activation_minutes",
        "fault": "stage_fault_minutes",
    }

    def performance_targets(self, cursor, client_id):
        cursor.execute(
            """SELECT stage_new_minutes, stage_onboarding_minutes, stage_activation_minutes, stage_fault_minutes
               FROM isp_performance_settings WHERE client_id = %s""",
            (client_id,),
        )
        row = cursor.fetchone()
        if not row:
            return dict(self.STAGE_TARGET_DEFAULTS)
        return {
            "new": int(row["stage_new_minutes"]),
            "onboarding": int(row["stage_onboarding_minutes"]),
            "pendingActivation": int(row["stage_activation_minutes"]),
            "fault": int(row["stage_fault_minutes"]),
        }

    def performance_workday(self, cursor, client_id):
        cursor.execute(
            """SELECT TIME_FORMAT(day_start, '%%H:%%i') AS day_start,
                      TIME_FORMAT(day_end, '%%H:%%i') AS day_end
               FROM isp_performance_settings WHERE client_id = %s""",
            (client_id,),
        )
        row = cursor.fetchone()
        if not row:
            return {"start": "08:00", "end": "17:00"}
        return {"start": row["day_start"], "end": row["day_end"]}

    def read_performance_settings(self, cursor, token):
        client_id = require_owner_client(cursor, token, "performance settings")
        return {
            "workday": self.performance_workday(cursor, client_id),
            "stages": self.performance_targets(cursor, client_id),
        }

    def save_performance_settings(self, cursor, payload, token):
        client_id = require_owner_client(cursor, token, "performance settings")

        def pick_time(name):
            raw = str(payload.get(name, "")).strip()
            if not re.match(r"^\d{2}:\d{2}$", raw):
                raise ApiError(400, "Enter the day start and end times.")
            hour, minute = (int(part) for part in raw.split(":"))
            if hour > 23 or minute > 59:
                raise ApiError(400, "Enter the day start and end times.")
            return raw

        day_start = pick_time("dayStart")
        day_end = pick_time("dayEnd")
        if day_end <= day_start:
            raise ApiError(400, "The day end must be later than the day start.")
        submitted = payload.get("stages") or {}
        current = self.performance_targets(cursor, client_id)

        def pick_minutes(name):
            raw = submitted.get(name, current[name])
            try:
                minutes = int(raw)
            except (TypeError, ValueError):
                raise ApiError(400, "Enter how long each ticket stage should take.")
            if not 1 <= minutes <= 43200:
                raise ApiError(400, "Each stage target must be between a minute and 30 days.")
            return minutes

        stages = {name: pick_minutes(name) for name in self.STAGE_TARGET_COLUMNS}
        cursor.execute(
            """INSERT INTO isp_performance_settings (
                 client_id, day_start, day_end,
                 stage_new_minutes, stage_onboarding_minutes, stage_activation_minutes, stage_fault_minutes
               ) VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE
                 day_start = VALUES(day_start), day_end = VALUES(day_end),
                 stage_new_minutes = VALUES(stage_new_minutes),
                 stage_onboarding_minutes = VALUES(stage_onboarding_minutes),
                 stage_activation_minutes = VALUES(stage_activation_minutes),
                 stage_fault_minutes = VALUES(stage_fault_minutes)""",
            (
                client_id, day_start, day_end,
                stages["new"], stages["onboarding"], stages["pendingActivation"], stages["fault"],
            ),
        )
        return self.read_performance_settings(cursor, token)

    def staff_performance(self, cursor, staff_id, token, query):
        client_id = require_owner_client(cursor, token, "employee performance")
        cursor.execute(
            "SELECT id FROM isp_client_employees WHERE id = %s AND client_id = %s",
            (staff_id, client_id),
        )
        if not cursor.fetchone():
            raise ApiError(404, "That employee was not found.")

        def pick_date(name, fallback):
            raw = str((query.get(name) or [""])[0]).strip()
            try:
                return datetime.strptime(raw, "%Y-%m-%d").date()
            except ValueError:
                return fallback

        today = datetime.now().date()
        start = pick_date("from", today - timedelta(days=29))
        end = pick_date("to", today)
        if end < start:
            start, end = end, start
        if (end - start).days > 366:
            start = end - timedelta(days=366)
        until = end + timedelta(days=1)
        workday = self.performance_workday(cursor, client_id)
        day_open = tuple(int(part) for part in workday["start"].split(":"))
        day_close = tuple(int(part) for part in workday["end"].split(":"))
        cursor.execute(
            """SELECT s.signed_in_at, s.last_seen_at, s.signed_out_at,
                      sess.created_at AS live_since
               FROM isp_staff_signins s
               LEFT JOIN isp_sessions sess
                 ON sess.token = s.token AND sess.created_at >= DATE_SUB(NOW(), INTERVAL %s SECOND)
               WHERE s.client_id = %s AND s.staff_id = %s
                 AND s.signed_in_at >= %s AND s.signed_in_at < %s
               ORDER BY s.signed_in_at""",
            (SESSION_SECONDS, client_id, staff_id, start, until),
        )
        signins = list(cursor.fetchall())
        # Sessions opened before sign-in tracking began still count toward the
        # day; without a tracked sign-out they only contribute their sign-in.
        cursor.execute(
            """SELECT created_at, created_at >= DATE_SUB(NOW(), INTERVAL %s SECOND) AS fresh
               FROM isp_sessions
               WHERE account_kind = 'client' AND account_id = %s AND opened_by = %s
                 AND created_at >= %s AND created_at < %s
                 AND token NOT IN (SELECT token FROM isp_staff_signins)""",
            (SESSION_SECONDS, client_id, staff_id, start, until),
        )
        signins += [
            {"signed_in_at": row["created_at"], "last_seen_at": row["created_at"],
             "signed_out_at": None, "live_since": row["created_at"] if row["fresh"] else None}
            for row in cursor.fetchall()
        ]
        now = datetime.now()
        days = {}
        for row in signins:
            sign_in = row["signed_in_at"]
            live = row["signed_out_at"] is None and row["live_since"] is not None
            seen = [value for value in (row["signed_out_at"], row["last_seen_at"]) if value is not None]
            sign_out = max(now, *seen) if live else (max(seen) if seen else sign_in)
            window_open = sign_in.replace(hour=day_open[0], minute=day_open[1], second=0, microsecond=0)
            window_close = sign_in.replace(hour=day_close[0], minute=day_close[1], second=0, microsecond=0)
            counted = max(0, (min(sign_out, window_close) - max(sign_in, window_open)).total_seconds())
            day = str(sign_in.date())
            entry = days.setdefault(day, {"stamps": [], "seconds": 0, "live": False})
            entry["stamps"].append(sign_in)
            entry["seconds"] += counted
            entry["live"] = entry["live"] or live
        stage_targets = self.performance_targets(cursor, client_id)
        cursor.execute(
            """SELECT id, kind, status, first_name, last_name, fault_client,
                      created_at, claimed_at, submitted_at, completed_at
               FROM isp_onboardings
               WHERE client_id = %s AND (staff_id = %s OR assigned_to = %s)
                 AND created_at >= %s AND created_at < %s
               ORDER BY created_at DESC""",
            (client_id, staff_id, staff_id, start, until),
        )
        items = []
        by_status = {}
        for row in cursor.fetchall():
            by_status[row["status"]] = by_status.get(row["status"], 0) + 1
            name = row["fault_client"] or f"{row['first_name']} {row['last_name']}".strip()

            def stage_minutes(opened, closed):
                if opened is None or closed is None:
                    return None
                return max(0, round((closed - opened).total_seconds() / 60))

            status = row["status"]
            stage_minutes_map = {
                "new": stage_minutes(
                    row["created_at"],
                    row["claimed_at"] or (now if status == "new" else None),
                ),
                "onboarding": stage_minutes(
                    row["claimed_at"],
                    row["submitted_at"] or row["completed_at"] or (now if status == "onboarding" else None),
                ),
                "pendingActivation": stage_minutes(
                    row["submitted_at"],
                    row["completed_at"] or (now if status == "pending_activation" else None),
                ),
                # Faults skip activation — measured as total time to clear.
                "fault": stage_minutes(
                    row["created_at"] if row["kind"] == "fault" else None,
                    row["completed_at"] or (now if status != "completed" else None),
                ),
            }
            breached = any(
                minutes is not None and minutes > stage_targets[stage]
                for stage, minutes in stage_minutes_map.items()
            )
            items.append({
                "id": row["id"],
                "kind": row["kind"],
                "status": status,
                "clientName": name,
                "createdAt": str(row["created_at"]),
                "stageMinutes": stage_minutes_map,
                "breached": breached,
            })
        day_open_minutes = day_open[0] * 60 + day_open[1]
        return {
            "range": {"from": str(start), "to": str(end)},
            "workday": workday,
            "stages": stage_targets,
            "days": [
                {
                    "date": day,
                    "logins": sorted(stamp.strftime("%H:%M") for stamp in entry["stamps"]),
                    "firstLogin": min(entry["stamps"]).strftime("%H:%M"),
                    "sessions": len(entry["stamps"]),
                    "minutesInSession": round(entry["seconds"] / 60),
                    "minutesLate": min(entry["stamps"]).hour * 60 + min(entry["stamps"]).minute - day_open_minutes,
                    "live": entry["live"],
                }
                for day, entry in sorted(days.items(), reverse=True)
            ],
            "tickets": {"attended": len(items), "byStatus": by_status, "items": items},
        }

    def create_client_staff(self, cursor, payload, token):
        client_id = require_owner_client(cursor, token, "staff accounts")
        fields = clean_staff(payload)
        assert_staff_unique(cursor, client_id, fields)
        salt, password_hash = hash_password(fields["password"])
        staff_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO isp_client_employees (
              id, client_id, first_name, last_name, title, email, phone,
              login_code, password_salt, password_hash, photo_data_url, status, role
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                staff_id,
                client_id,
                fields["first"],
                fields["last"],
                fields["title"],
                fields["email"],
                fields["phone"],
                fields["login_code"],
                salt,
                password_hash,
                fields["photo"],
                "active" if fields["role"] else "pending",
                fields["role"] or None,
            ),
        )
        cursor.execute("SELECT * FROM isp_client_employees WHERE id = %s", (staff_id,))
        staff = cursor.fetchone()
        cursor.execute("SELECT client_code FROM isp_clients WHERE id = %s", (client_id,))
        client_code = (cursor.fetchone() or {}).get("client_code")
        base = self.request_public_base(cursor)
        link = f"{base}/{display_account_code(client_code)}/hr" if base and client_code else ""
        try:
            import pppoe_notify

            pppoe_notify.notify_employee_welcome(cursor, client_id, staff, fields["password"], link)
        except Exception as error:
            print(f"event=staff-welcome staff={staff_id} error={error}", flush=True)
        return public_client_employee(staff)

    def change_client_staff(self, cursor, leaf, payload, token):
        client_id = require_owner_client(cursor, token, "staff accounts")
        staff_id, _, action = leaf.partition("/")
        if action not in {"approve", "update", "suspend", "unsuspend", "remove"}:
            raise ApiError(404, "That staff request was not found.")
        cursor.execute(
            "SELECT * FROM isp_client_employees WHERE id = %s AND client_id = %s",
            (staff_id, client_id),
        )
        staff = cursor.fetchone()
        if not staff:
            raise ApiError(404, "That staff account was not found.")
        if action in {"suspend", "remove"}:
            cursor.execute(
                "UPDATE isp_staff_signins SET signed_out_at = NOW() WHERE staff_id = %s AND signed_out_at IS NULL",
                (staff["id"],),
            )
            cursor.execute(
                "DELETE FROM isp_sessions WHERE account_kind = 'client' AND opened_by = %s",
                (staff["id"],),
            )
        if action == "remove":
            cursor.execute("DELETE FROM isp_client_employees WHERE id = %s", (staff["id"],))
            return {"ok": True}
        if action == "approve":
            role = str(payload.get("role", "")).strip()
            if role not in CLIENT_STAFF_ROLES:
                raise ApiError(400, "Choose a valid role for this employee.")
            cursor.execute(
                "UPDATE isp_client_employees SET status = 'active', role = %s WHERE id = %s",
                (role, staff["id"]),
            )
        elif action == "update":
            if staff["status"] == "pending":
                raise ApiError(409, "Approve or remove the pending employee before editing their details.")
            fields = clean_staff_update(payload, staff)
            assert_staff_unique(cursor, client_id, fields, exclude_id=staff["id"])
            columns = "first_name = %s, last_name = %s, email = %s, phone = %s, login_code = %s"
            values = [fields["first"], fields["last"], fields["email"], fields["phone"], fields["login_code"]]
            if fields["photo"]:
                columns += ", photo_data_url = %s"
                values.append(fields["photo"])
            password_changed = bool(str(payload.get("password", "")).strip())
            if password_changed:
                salt, password_hash = hash_password(fields["password"])
                columns += ", password_salt = %s, password_hash = %s"
                values += [salt, password_hash]
            values.append(staff["id"])
            cursor.execute(f"UPDATE isp_client_employees SET {columns} WHERE id = %s", tuple(values))
            if password_changed:
                cursor.execute(
                    "UPDATE isp_staff_signins SET signed_out_at = NOW() WHERE staff_id = %s AND signed_out_at IS NULL",
                    (staff["id"],),
                )
                cursor.execute(
                    "DELETE FROM isp_sessions WHERE account_kind = 'client' AND opened_by = %s",
                    (staff["id"],),
                )
        else:
            status = "suspended" if action == "suspend" else "active"
            cursor.execute("UPDATE isp_client_employees SET status = %s WHERE id = %s", (status, staff["id"]))
        cursor.execute("SELECT * FROM isp_client_employees WHERE id = %s", (staff["id"],))
        return {"staff": public_client_employee(cursor.fetchone())}

    def payroll_staff(self, cursor, client_id, staff_id):
        cursor.execute(
            "SELECT * FROM isp_client_employees WHERE id = %s AND client_id = %s",
            (staff_id, client_id),
        )
        staff = cursor.fetchone()
        if not staff:
            raise ApiError(404, "That employee was not found.")
        return staff

    def payroll_account_row(self, cursor, client_id, staff_id):
        cursor.execute(
            "SELECT * FROM isp_payroll_accounts WHERE client_id = %s AND staff_id = %s",
            (client_id, staff_id),
        )
        return cursor.fetchone()

    def payroll_summary(self, cursor, client_id, staff_id=None):
        extra = " AND staff_id = %s" if staff_id else ""
        params = (client_id, staff_id) if staff_id else (client_id,)
        cursor.execute(
            f"""SELECT staff_id,
                      SUM(CASE WHEN kind IN ('salary','bonus','loan','advance') THEN amount ELSE 0 END) AS paid_out,
                      SUM(CASE WHEN kind IN ('salary','bonus')
                               AND created_at >= DATE_FORMAT(NOW(), '%%Y-%%m-01') THEN amount ELSE 0 END) AS paid_month,
                      SUM(CASE WHEN kind IN ('loan','advance') THEN amount ELSE 0 END) AS lent,
                      SUM(CASE WHEN kind = 'repayment' THEN amount ELSE 0 END) AS repaid,
                      SUM(CASE WHEN kind = 'deduction' THEN amount ELSE 0 END) AS deducted
               FROM isp_payroll_transactions
               WHERE client_id = %s{extra}
               GROUP BY staff_id""",
            params,
        )
        return {row["staff_id"]: payroll_totals(row) for row in cursor.fetchall()}

    def payroll_entry(self, cursor, client_id, staff, summaries=None):
        account = self.payroll_account_row(cursor, client_id, staff["id"])
        summary = (summaries or self.payroll_summary(cursor, client_id, staff["id"])).get(
            staff["id"],
            {"paidOut": 0, "paidMonth": 0, "deducted": 0, "outstanding": 0},
        )
        return {
            "staff": public_client_employee(staff),
            "account": public_payroll_account(account) if account else None,
            "summary": summary,
        }

    def list_payroll(self, cursor, token):
        client_id = require_owner_client(cursor, token, "payroll")
        cursor.execute(
            "SELECT * FROM isp_client_employees WHERE client_id = %s ORDER BY first_name, last_name",
            (client_id,),
        )
        staff = cursor.fetchall()
        summaries = self.payroll_summary(cursor, client_id)
        return {"employees": [self.payroll_entry(cursor, client_id, row, summaries) for row in staff]}

    def payroll_account(self, cursor, staff_id, token):
        client_id = require_owner_client(cursor, token, "payroll")
        staff = self.payroll_staff(cursor, client_id, staff_id)
        cursor.execute(
            """SELECT * FROM isp_payroll_transactions
               WHERE client_id = %s AND staff_id = %s
               ORDER BY created_at DESC, id DESC LIMIT 200""",
            (client_id, staff_id),
        )
        return {
            **self.payroll_entry(cursor, client_id, staff),
            "transactions": [public_payroll_transaction(row) for row in cursor.fetchall()],
        }

    def change_payroll(self, cursor, leaf, payload, token):
        client_id = require_owner_client(cursor, token, "payroll")
        staff_id, _, action = leaf.partition("/")
        staff = self.payroll_staff(cursor, client_id, staff_id)
        if not action:
            fields = clean_payroll(payload)
            existing = self.payroll_account_row(cursor, client_id, staff_id)
            if existing:
                cursor.execute(
                    """UPDATE isp_payroll_accounts SET
                         employee_no = %s, base_salary = %s, pay_cycle = %s, pay_method = %s,
                         mpesa_phone = %s, bank_name = %s, bank_branch = %s, bank_account = %s,
                         national_id = %s, kra_pin = %s, notes = %s
                       WHERE id = %s""",
                    (
                        fields["employee_no"], fields["base_salary"], fields["pay_cycle"],
                        fields["pay_method"], fields["mpesa_phone"], fields["bank_name"],
                        fields["bank_branch"], fields["bank_account"], fields["national_id"],
                        fields["kra_pin"], fields["notes"], existing["id"],
                    ),
                )
            else:
                cursor.execute(
                    """INSERT INTO isp_payroll_accounts (
                         id, client_id, staff_id, employee_no, base_salary, pay_cycle, pay_method,
                         mpesa_phone, bank_name, bank_branch, bank_account, national_id, kra_pin, notes
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        str(uuid.uuid4()), client_id, staff_id, fields["employee_no"],
                        fields["base_salary"], fields["pay_cycle"], fields["pay_method"],
                        fields["mpesa_phone"], fields["bank_name"], fields["bank_branch"],
                        fields["bank_account"], fields["national_id"], fields["kra_pin"],
                        fields["notes"],
                    ),
                )
            return self.payroll_entry(cursor, client_id, self.payroll_staff(cursor, client_id, staff_id))
        if action == "transactions":
            fields = clean_payroll_transaction(payload)
            cursor.execute(
                """INSERT INTO isp_payroll_transactions (
                     id, client_id, staff_id, kind, amount, period, method, reference, notes
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    str(uuid.uuid4()), client_id, staff_id, fields["kind"], fields["amount"],
                    fields["period"], fields["method"], fields["reference"], fields["notes"],
                ),
            )
            return self.payroll_account(cursor, staff_id, token)
        if action.startswith("transactions/") and action.endswith("/remove"):
            tx_id = action.removeprefix("transactions/").removesuffix("/remove").strip("/")
            cursor.execute(
                "DELETE FROM isp_payroll_transactions WHERE id = %s AND client_id = %s AND staff_id = %s",
                (tx_id, client_id, staff_id),
            )
            if cursor.rowcount == 0:
                raise ApiError(404, "That payment record was not found.")
            return self.payroll_account(cursor, staff_id, token)
        raise ApiError(404, "That payroll request was not found.")

    def health(self, cursor):
        cursor.execute("SELECT 1 AS ok")
        cursor.fetchone()
        import wg_host

        radius = {f"udp/{port}": state for port, state in sorted(radius_server.STATUS.items())}
        if not radius:
            radius = {"state": "starting"}
        if wg_host.local_server():
            wireguard = "running" if wg_host.tunnel_running_cached() else "stopped"
        else:
            wireguard = "external" if os.environ.get("ISP_WG_PUBLIC_KEY", "").strip() else "pending"
        return {
            "database": "ok",
            "queue": "database",
            "workers": "in-process",
            "routerLink": "not-configured",
            "redis": "not-configured",
            "celery": "not-configured",
            "components": {
                "radius": radius,
                "portal": portal_server.STATUS.get("portal", "pending"),
                "wireguard": wireguard,
                "web": "serving" if web_root() else "not-built",
            },
        }

    def system_snapshot(self, cursor):
        started = time.perf_counter()
        cursor.execute("SELECT 1 AS ok")
        cursor.fetchone()
        db_ms = int((time.perf_counter() - started) * 1000)
        cursor.execute(
            "SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected', 'Uptime')"
        )
        status_rows = {row["Variable_name"]: row["Value"] for row in cursor.fetchall()}
        disk = shutil.disk_usage(os.environ.get("ISP_DISK_PATH", "/"))
        db_status = "ok"
        if db_ms >= 2000:
            db_status = "critical"
        elif db_ms >= 500:
            db_status = "warning"
        snapshot = {
            "at": datetime.now().isoformat(timespec="seconds"),
            "cpu": cpu_usage(),
            "memory": memory_usage(),
            "disk": {
                "total": disk.total,
                "used": disk.used,
                "free": disk.free,
                "percent": round(disk.used / disk.total * 100, 1),
            },
            "database": {
                "status": db_status,
                "latencyMs": db_ms,
                "threads": int(status_rows.get("Threads_connected") or 0),
                "uptimeSeconds": int(status_rows.get("Uptime") or 0),
            },
            "api": api_request_stats(),
            "host": {"uptimeSeconds": host_uptime()},
            "uplink": uplink_probe(),
        }
        sync_system_health_events(cursor, system_health_observations(snapshot))
        snapshot["drops"] = list_system_health_drops(cursor)
        return snapshot

    def system_health(self, cursor, token):
        require_director(cursor, token, "system performance")
        snapshot = self.system_snapshot(cursor)
        snapshot["sessions"] = active_session_summary(cursor)
        return snapshot

    def client_system_health(self, cursor, token):
        client_id = self.require_client(cursor, token)
        snapshot = self.system_snapshot(cursor)
        snapshot["sessions"] = client_session_summary(cursor, client_id)
        return snapshot

    def dashboard_summary(self, cursor, token):
        client_id = self.require_client(cursor, token)
        cursor.execute(
            """
            SELECT id, status, tunnel_ip, tunnel_status
            FROM isp_mikrotik_devices
            WHERE client_id = %s
            """,
            (client_id,),
        )
        devices = list(cursor.fetchall())
        # Same read-only TCP probe as the router list — the cards must show
        # the live tunnel state, not whatever the last sweep left behind.
        probe_mikrotik_tunnels(cursor, client_id, devices)
        total = len(devices)
        status_counts = {"active": 0, "waiting": 0, "identity": 0}
        online = 0
        tunnel_down = 0
        for device in devices:
            status = device.get("status") or ""
            if status in status_counts:
                status_counts[status] += 1
            tunnel = device.get("tunnel_status") or "unknown"
            if tunnel == "up":
                online += 1
            elif tunnel == "down":
                tunnel_down += 1
        tunnel_unknown = total - online - tunnel_down
        # Healthy means verified good: tunnel confirmed up and no open issue.
        # A router still awaiting a probe result is unknown, never healthy.
        cursor.execute(
            """
            SELECT COUNT(*) AS unhealthy
            FROM (
                SELECT device_id FROM isp_mikrotik_health_events
                WHERE client_id = %s AND ended_at IS NULL
                UNION
                SELECT id FROM isp_mikrotik_devices
                WHERE client_id = %s AND tunnel_status <> 'up'
            ) flagged
            """,
            (client_id, client_id),
        )
        unhealthy = int(cursor.fetchone()["unhealthy"] or 0)
        cursor.execute(
            """
            SELECT s.service, s.status, sub.expiry_date, d.tunnel_status,
                   (SELECT COUNT(*) FROM radacct a
                    WHERE a.username = s.pppoe_username AND a.acctstoptime IS NULL) AS open_sessions,
                   (SELECT COUNT(*) FROM radacct a
                    WHERE a.username = s.pppoe_username) AS any_sessions,
                   (SELECT e.action FROM pppoe_events e
                    WHERE e.subscriber_id = s.id ORDER BY e.created_at DESC LIMIT 1) AS last_action
            FROM pppoe_subscribers s
            LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
            LEFT JOIN isp_mikrotik_devices d ON d.id = s.router_id
            WHERE s.client_id = %s AND s.deleted = 0 AND s.service = 'pppoe'
            """,
            (client_id,),
        )
        clients = []
        for item in cursor.fetchall():
            clients.append(
                {
                    "service": item["service"],
                    "status": item["status"],
                    "expiry_date": pppoe_store.as_day(item["expiry_date"]),
                    "open_sessions": item["open_sessions"],
                    "any_sessions": item["any_sessions"],
                    "last_action": item["last_action"] or "",
                    "tunnel_status": item["tunnel_status"] or "unknown",
                }
            )
        now = datetime.now()
        client_analysis = pppoe_service.tally_client_analysis(clients, now.date())
        cursor.execute(
            """
            SELECT h.status,
                   (SELECT COUNT(*) FROM hotspot_vouchers v
                    WHERE v.purchase_id = h.id AND v.status = 'used') AS used_vouchers,
                   (SELECT MAX(TIMESTAMPADD(SECOND, v.seconds, v.used_at)) FROM hotspot_vouchers v
                    WHERE v.purchase_id = h.id AND v.status = 'used' AND v.used_at IS NOT NULL) AS surf_until
            FROM hotspot_purchases h
            WHERE h.client_id = %s AND h.deleted = 0
            """,
            (client_id,),
        )
        client_analysis["hotspot"] = pppoe_service.tally_hotspot_analysis(cursor.fetchall(), now)
        # radacct usernames that belong to hotspot guests — the paying device
        # surfs under h.username and each redeemed voucher under v.username.
        hotspot_ids = """
            SELECT h.client_id, h.device_id, v.username
            FROM hotspot_vouchers v
            JOIN hotspot_purchases h ON h.id = v.purchase_id
            WHERE h.deleted = 0
            UNION ALL
            SELECT h.client_id, h.device_id, h.username
            FROM hotspot_purchases h
            WHERE h.deleted = 0 AND h.username IS NOT NULL AND h.username <> ''
        """
        cursor.execute(
            """
            SELECT COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
                   COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
            FROM pppoe_subscribers s
            LEFT JOIN radacct a ON a.username = s.pppoe_username AND a.acctstarttime >= CURDATE()
            WHERE s.client_id = %s AND s.deleted = 0 AND s.service = 'pppoe'
            """,
            (client_id,),
        )
        pppoe_today = cursor.fetchone()
        usage = {
            "pppoe": {"bytesIn": int(pppoe_today["bytes_in"] or 0), "bytesOut": int(pppoe_today["bytes_out"] or 0)},
            "hotspot": {"bytesIn": 0, "bytesOut": 0},
        }
        cursor.execute(
            f"""
            SELECT COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
                   COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
            FROM ({hotspot_ids}) ids
            JOIN radacct a ON a.username = ids.username AND a.acctstarttime >= CURDATE()
            WHERE ids.client_id = %s
            """,
            (client_id,),
        )
        hotspot_today = cursor.fetchone()
        usage["hotspot"]["bytesIn"] += int(hotspot_today["bytes_in"] or 0)
        usage["hotspot"]["bytesOut"] += int(hotspot_today["bytes_out"] or 0)
        cursor.execute(
            """
            SELECT d.id, d.name, d.site, d.tunnel_status,
                   COUNT(DISTINCT s.id) AS subscribers,
                   COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
                   COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
            FROM isp_mikrotik_devices d
            LEFT JOIN pppoe_subscribers s ON s.router_id = d.id AND s.client_id = d.client_id
                AND s.deleted = 0 AND s.service = 'pppoe'
            LEFT JOIN radacct a ON a.username = s.pppoe_username AND a.acctstarttime >= CURDATE()
            WHERE d.client_id = %s
            GROUP BY d.id, d.name, d.site, d.tunnel_status
            """,
            (client_id,),
        )
        usage_by_router = {}
        for item in cursor.fetchall():
            entry = usage_by_router.setdefault(
                item["id"],
                {
                    "id": item["id"],
                    "name": item["name"],
                    "site": item["site"] or "",
                    "tunnelStatus": item["tunnel_status"] or "unknown",
                    "subscribers": 0,
                    "openSessions": 0,
                    "hotspotGuests": 0,
                    "hotspotSessions": 0,
                    "pppoe": {"bytesIn": 0, "bytesOut": 0},
                    "hotspot": {"bytesIn": 0, "bytesOut": 0},
                },
            )
            entry["subscribers"] = int(item["subscribers"] or 0)
            entry["pppoe"] = {"bytesIn": int(item["bytes_in"] or 0), "bytesOut": int(item["bytes_out"] or 0)}
        cursor.execute(
            """
            SELECT s.router_id, COUNT(*) AS open_sessions
            FROM pppoe_subscribers s
            JOIN radacct a ON a.username = s.pppoe_username AND a.acctstoptime IS NULL
            WHERE s.client_id = %s AND s.deleted = 0 AND s.service = 'pppoe'
            GROUP BY s.router_id
            """,
            (client_id,),
        )
        for item in cursor.fetchall():
            entry = usage_by_router.get(item["router_id"])
            if entry is not None:
                entry["openSessions"] = int(item["open_sessions"] or 0)
        cursor.execute(
            f"""
            SELECT ids.device_id,
                   COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
                   COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
            FROM ({hotspot_ids}) ids
            JOIN radacct a ON a.username = ids.username AND a.acctstarttime >= CURDATE()
            WHERE ids.client_id = %s
            GROUP BY ids.device_id
            """,
            (client_id,),
        )
        for item in cursor.fetchall():
            entry = usage_by_router.get(item["device_id"])
            if entry is not None:
                entry["hotspot"]["bytesIn"] += int(item["bytes_in"] or 0)
                entry["hotspot"]["bytesOut"] += int(item["bytes_out"] or 0)
        cursor.execute(
            f"""
            SELECT ids.device_id, COUNT(*) AS open_sessions
            FROM ({hotspot_ids}) ids
            JOIN radacct a ON a.username = ids.username AND a.acctstoptime IS NULL
            WHERE ids.client_id = %s
            GROUP BY ids.device_id
            """,
            (client_id,),
        )
        for item in cursor.fetchall():
            entry = usage_by_router.get(item["device_id"])
            if entry is not None:
                entry["hotspotSessions"] = int(item["open_sessions"] or 0)
        cursor.execute(
            """
            SELECT h.device_id, COUNT(*) AS guests
            FROM hotspot_purchases h
            WHERE h.client_id = %s AND h.deleted = 0
            GROUP BY h.device_id
            """,
            (client_id,),
        )
        for item in cursor.fetchall():
            entry = usage_by_router.get(item["device_id"])
            if entry is not None:
                entry["hotspotGuests"] = int(item["guests"] or 0)
        routers_usage = list(usage_by_router.values())
        for entry in routers_usage:
            entry["bytesIn"] = entry["pppoe"]["bytesIn"] + entry["hotspot"]["bytesIn"]
            entry["bytesOut"] = entry["pppoe"]["bytesOut"] + entry["hotspot"]["bytesOut"]
        routers_usage.sort(key=lambda item: item["bytesIn"] + item["bytesOut"], reverse=True)
        return {
            "generatedAt": datetime.now().isoformat(sep=" ", timespec="seconds"),
            "source": "database",
            "routers": {
                "total": total,
                "active": status_counts["active"],
                "waiting": status_counts["waiting"],
                "identity": status_counts["identity"],
                "tunnelUp": online,
                "tunnelDown": tunnel_down,
                "tunnelUnknown": tunnel_unknown,
                "online": online,
                "offline": tunnel_down,
                "unknown": tunnel_unknown,
                "healthy": max(0, total - unhealthy),
                "unhealthy": unhealthy,
            },
            "clients": client_analysis,
            "usageToday": usage,
            "usageByRouter": routers_usage,
        }

    def list_mikrotiks(self, cursor, token, query):
        client_id = self.require_client(cursor, token)
        try:
            limit = min(50, max(1, int(query.get("limit", ["20"])[0])))
            offset = max(0, int(query.get("offset", ["0"])[0]))
        except ValueError as error:
            raise ApiError(400, "Page size and offset must be numbers.") from error
        cursor.execute(
            "SELECT COUNT(*) AS total FROM isp_mikrotik_devices WHERE client_id = %s",
            (client_id,),
        )
        total = int(cursor.fetchone()["total"])
        cursor.execute(
            """
            SELECT id, name, site, role, routeros_version, status, tunnel_status, last_seen_at, last_api_at,
                   latitude, longitude, tunnel_ip, api_secret IS NOT NULL AS api_ready
            FROM isp_mikrotik_devices
            WHERE client_id = %s
            ORDER BY name
            LIMIT %s OFFSET %s
            """,
            (client_id, limit, offset),
        )
        rows = list(cursor.fetchall())
        # Read-only TCP reachability on the page — never logs in or pushes config,
        # so polling the list cannot drop PPPoE clients.
        probe_mikrotik_tunnels(cursor, client_id, rows)
        health = mikrotik_health_percents(cursor, client_id, [row["id"] for row in rows])
        pending = self.pending_mikrotik_actions(cursor, client_id, [row["id"] for row in rows])
        devices = []
        for row in rows:
            device_id = row["id"]
            devices.append(
                {
                    "id": device_id,
                    "name": row["name"],
                    "site": row["site"],
                    "role": row["role"],
                    "latitude": float(row["latitude"]) if row["latitude"] is not None else None,
                    "longitude": float(row["longitude"]) if row["longitude"] is not None else None,
                    "routerosVersion": row["routeros_version"] or "",
                    "status": row["status"],
                    "tunnelStatus": row["tunnel_status"] or "unknown",
                    "healthPercent": health.get(device_id, 100),
                    "pendingAction": pending.get(device_id),
                    "lastSeen": row["last_seen_at"].isoformat(sep=" ") if row["last_seen_at"] else None,
                    "lastApi": row["last_api_at"].isoformat(sep=" ") if row["last_api_at"] else None,
                    "apiReady": bool(row["api_ready"]),
                }
            )
        return {
            "devices": devices,
            "total": total,
            "limit": limit,
            "offset": offset,
            "generatedAt": datetime.now().isoformat(sep=" ", timespec="seconds"),
        }

    def enqueue_job(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        if not router_jobs.allow_job(client_id):
            raise ApiError(429, "Too many router checks were requested. Wait a moment and try again.")
        self.mikrotik_row(cursor, device_id, client_id)
        operation = str(payload.get("operation") or "discover").strip()
        try:
            job, _created = router_jobs.enqueue(cursor, client_id, device_id, operation)
        except router_jobs.JobError as error:
            raise ApiError(error.status, str(error)) from error
        return job

    def cancel_router_job(self, cursor, job_id, token):
        client_id = self.require_client(cursor, token)
        try:
            return router_jobs.cancel(cursor, client_id, job_id)
        except router_jobs.JobError as error:
            raise ApiError(error.status, str(error)) from error

    def read_wan(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        cursor.execute("SELECT mode FROM isp_wan_settings WHERE device_id = %s AND client_id = %s", (device_id, client_id))
        settings = cursor.fetchone()
        cursor.execute(
            """
            SELECT interface_name, provider, method, gateway, download_mbps, upload_mbps, active,
                   account_number, cycle_started_on, cycle_days
            FROM isp_wan_uplinks
            WHERE device_id = %s AND client_id = %s
            ORDER BY interface_name
            """,
            (device_id, client_id),
        )
        uplinks = []
        for row in cursor.fetchall():
            started = row.get("cycle_started_on")
            days = int(row.get("cycle_days") or 0)
            ends = uplink_cycle_end(started, days)
            uplinks.append(
                {
                    "interface": row["interface_name"],
                    "provider": row["provider"],
                    "method": row["method"],
                    "gateway": row["gateway"],
                    "downloadMbps": row["download_mbps"],
                    "uploadMbps": row["upload_mbps"],
                    "active": bool(row["active"]),
                    "accountNumber": row["account_number"] or "",
                    "cycleStartedOn": started.isoformat() if hasattr(started, "isoformat") else (str(started or "")[:10]),
                    "cycleDays": days,
                    "cycleEndsOn": ends.isoformat() if ends else "",
                    "eligible": True,
                }
            )
        cursor.execute(
            """
            SELECT previous_uplink, requested_uplink, outcome, detail_text, created_at
            FROM isp_wan_audit
            WHERE device_id = %s AND client_id = %s
            ORDER BY created_at DESC
            LIMIT 8
            """,
            (device_id, client_id),
        )
        audit = []
        for row in cursor.fetchall():
            created = row["created_at"]
            audit.append(
                {
                    "previous": row["previous_uplink"],
                    "requested": row["requested_uplink"],
                    "outcome": row["outcome"],
                    "at": created.isoformat(sep=" ") if hasattr(created, "isoformat") else str(created),
                }
            )
        return {
            "mode": settings["mode"] if settings else "manual-single",
            "uplinks": uplinks,
            "audit": audit,
            "canOverride": self.client_may_override(cursor, token),
        }

    def save_wan(self, cursor, device_id, token, payload):
        import wan_switch

        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        try:
            mode = wan_switch.clean_mode(payload.get("mode"))
            uplinks = [wan_switch.clean_uplink(item) for item in payload.get("uplinks") or []]
        except wan_switch.SwitchError as error:
            raise ApiError(400, str(error)) from error
        names = [item["interface"] for item in uplinks]
        if len(names) != len(set(names)):
            raise ApiError(400, "Each uplink interface can be saved once.")
        active = [item for item in uplinks if item["active"]]
        if len(active) > 1:
            raise ApiError(400, "Only one uplink can be active.")
        connection = cursor.connection
        connection.autocommit(False)
        try:
            cursor.execute(
                """
                INSERT INTO isp_wan_settings (device_id, client_id, mode)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE mode = VALUES(mode)
                """,
                (device_id, client_id, mode),
            )
            cursor.execute("DELETE FROM isp_wan_uplinks WHERE device_id = %s AND client_id = %s", (device_id, client_id))
            for item in uplinks:
                cursor.execute(
                    """
                    INSERT INTO isp_wan_uplinks (
                      id, client_id, device_id, interface_name, provider, method, gateway,
                      download_mbps, upload_mbps, active, account_number, cycle_started_on, cycle_days
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        str(uuid.uuid4()),
                        client_id,
                        device_id,
                        item["interface"],
                        item["provider"],
                        item["method"],
                        item["gateway"],
                        item["downloadMbps"],
                        item["uploadMbps"],
                        1 if item["active"] else 0,
                        item["accountNumber"],
                        item.get("cycleStartedOn") or None,
                        int(item.get("cycleDays") or 0),
                    ),
                )
            saved = self.read_wan(cursor, device_id, token)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.autocommit(True)
        return saved

    def request_wan_switch(self, cursor, device_id, token, payload):
        import wan_switch

        client_id = self.require_client(cursor, token)
        if not router_jobs.allow_job(client_id):
            raise ApiError(429, "Too many router checks were requested. Wait a moment and try again.")
        device = self.mikrotik_row(cursor, device_id, client_id)
        saved = self.read_wan(cursor, device_id, token)
        if saved["mode"] != "manual-single":
            raise ApiError(400, "Manual switching is available only in Manual Single-Uplink mode.")
        health = self._uplink_health(cursor, device_id, token, [item["interface"] for item in saved["uplinks"]])
        uplinks = []
        for item in saved["uplinks"]:
            item = dict(item)
            item["health"] = health.get(item["interface"], "unknown")
            uplinks.append(item)
        target_name = str(payload.get("interface") or "")
        known = next((item for item in uplinks if item["interface"] == target_name), None)
        if known and known["health"] != "healthy" and bool(payload.get("override")) and not saved["canOverride"]:
            raise ApiError(403, "A director, supervisor, or IT support session must confirm an uplink that is not healthy.")
        try:
            plan = wan_switch.prepare_switch(
                uplinks,
                str(payload.get("interface") or ""),
                saved["mode"],
                bool(payload.get("confirm")),
                bool(payload.get("override")),
                device.get("routerosVersion"),
            )
        except wan_switch.SwitchError as error:
            raise ApiError(400, str(error)) from error
        if not plan["allowed"]:
            raise ApiError(400, plan["reason"])
        request = wan_switch.public_request(
            {
                "interface": payload.get("interface"),
                "confirm": bool(payload.get("confirm")),
                "override": bool(payload.get("override")),
                "mode": saved["mode"],
                "uplinks": uplinks,
                "routerosVersion": device.get("routerosVersion"),
            }
        )
        try:
            job, created = router_jobs.enqueue(cursor, client_id, device_id, "switch-uplink", request)
        except router_jobs.JobError as error:
            raise ApiError(error.status, str(error)) from error
        if not created:
            job["reused"] = True
        return job

    def record_wan_active(self, cursor, device_id, token, payload):
        import wan_switch

        client_id = self.require_client(cursor, token)
        device = self.mikrotik_row(cursor, device_id, client_id)
        saved = self.read_wan(cursor, device_id, token)
        try:
            recorded = wan_switch.record_current(
                saved["uplinks"],
                str(payload.get("interface") or ""),
                saved["mode"],
                bool(payload.get("confirm")),
            )
        except wan_switch.SwitchError as error:
            raise ApiError(400, str(error)) from error
        cursor.execute(
            "UPDATE isp_wan_uplinks SET active = CASE WHEN interface_name = %s THEN 1 ELSE 0 END WHERE client_id = %s AND device_id = %s",
            (recorded["target"], client_id, device_id),
        )
        cursor.execute(
            """
            INSERT INTO isp_wan_audit (
              id, client_id, device_id, job_id, previous_uplink, requested_uplink, outcome, detail_text
            ) VALUES (%s, %s, %s, NULL, %s, %s, 'recorded', %s)
            """,
            (
                str(uuid.uuid4()),
                client_id,
                device_id,
                recorded["source"][:32],
                recorded["target"][:32],
                json.dumps({"routerosVersion": device.get("routerosVersion"), "moved": False}),
            ),
        )
        return self.read_wan(cursor, device_id, token)

    def wan_reachability(self, cursor, device_id, token):
        saved = self.read_wan(cursor, device_id, token)
        if not rate_ok(("router-read", device_id), *RATE_RULES["router-read"]):
            raise ApiError(429, "That router is being polled too quickly. Wait a moment.")
        names = [item["interface"] for item in saved["uplinks"]]
        return self._uplink_health(cursor, device_id, token, names)

    def ensure_mikrotik_usage_row(self, cursor, client_id, device_id):
        cursor.execute(
            """
            INSERT INTO isp_mikrotik_usage (device_id, client_id)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE device_id = device_id
            """,
            (device_id, client_id),
        )
        cursor.execute(
            "SELECT * FROM isp_mikrotik_usage WHERE device_id = %s AND client_id = %s",
            (device_id, client_id),
        )
        return cursor.fetchone()

    def read_mikrotik_usage(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        return public_usage_row(self.ensure_mikrotik_usage_row(cursor, client_id, device_id))

    def reset_mikrotik_usage(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        row = self.ensure_mikrotik_usage_row(cursor, client_id, device_id)
        cursor.execute(
            """
            UPDATE isp_mikrotik_usage
            SET baseline_rx = last_rx,
                baseline_tx = last_tx,
                carried_rx = 0,
                carried_tx = 0,
                day_rx = 0,
                day_tx = 0,
                month_rx = 0,
                month_tx = 0,
                daily_alerted_on = NULL,
                monthly_alerted_on = NULL,
                reset_at = CURRENT_TIMESTAMP
            WHERE device_id = %s AND client_id = %s
            """,
            (device_id, client_id),
        )
        cursor.execute(
            "SELECT * FROM isp_mikrotik_usage WHERE device_id = %s AND client_id = %s",
            (device_id, client_id),
        )
        return public_usage_row(cursor.fetchone() or row)

    def save_mikrotik_usage_alerts(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        self.ensure_mikrotik_usage_row(cursor, client_id, device_id)

        def alert_bytes(raw):
            if raw in (None, "", False):
                return 0
            if isinstance(raw, dict):
                amount = raw.get("amount")
                if amount in (None, "", 0, "0"):
                    return 0
                return usage_alert_unit_bytes(amount, raw.get("unit") or "GB")
            return usage_alert_unit_bytes(raw, "GB")

        daily = alert_bytes(payload.get("dailyAlert"))
        monthly = alert_bytes(payload.get("monthlyAlert"))
        cursor.execute(
            """
            UPDATE isp_mikrotik_usage
            SET daily_alert_bytes = %s,
                monthly_alert_bytes = %s,
                daily_alerted_on = CASE
                  WHEN %s <= 0 OR %s <> daily_alert_bytes THEN NULL
                  ELSE daily_alerted_on
                END,
                monthly_alerted_on = CASE
                  WHEN %s <= 0 OR %s <> monthly_alert_bytes THEN NULL
                  ELSE monthly_alerted_on
                END
            WHERE device_id = %s AND client_id = %s
            """,
            (daily, monthly, daily, daily, monthly, monthly, device_id, client_id),
        )
        return self.read_mikrotik_usage(cursor, device_id, token)

    def wan_counter_totals(self, cursor, client_id, device_id, interfaces):
        names = []
        cursor.execute(
            """
            SELECT interface_name
            FROM isp_wan_uplinks
            WHERE client_id = %s AND device_id = %s
            ORDER BY active DESC, interface_name
            """,
            (client_id, device_id),
        )
        configured = [row["interface_name"] for row in cursor.fetchall()]
        if configured:
            names = configured
        else:
            for item in interfaces or []:
                name = str(item.get("name") or "")
                kind = str(item.get("type") or "")
                if not name or name == "isp-centric":
                    continue
                if kind in {"wg", "bridge", "vlan"}:
                    continue
                names.append(name)
        by_name = {str(item.get("name") or ""): item for item in interfaces or []}
        rx = 0
        tx = 0
        for name in names:
            item = by_name.get(name)
            if not item:
                continue
            rx += usage_byte_count(item.get("rxByte"))
            tx += usage_byte_count(item.get("txByte"))
        return rx, tx

    def sync_mikrotik_usage(self, cursor, client_id, device_id, interfaces, router_name=""):
        row = self.ensure_mikrotik_usage_row(cursor, client_id, device_id)
        current_rx, current_tx = self.wan_counter_totals(cursor, client_id, device_id, interfaces)
        today = date.today()
        month_key = today.strftime("%Y-%m")
        day_key = row.get("day_key")
        if hasattr(day_key, "isoformat"):
            day_key = day_key.isoformat()
        day_key = str(day_key or "")[:10]
        same_day = day_key == today.isoformat()
        same_month = str(row.get("month_key") or "") == month_key

        last_rx = int(row.get("last_rx") or 0)
        last_tx = int(row.get("last_tx") or 0)
        baseline_rx = int(row.get("baseline_rx") or 0)
        baseline_tx = int(row.get("baseline_tx") or 0)
        carried_rx = int(row.get("carried_rx") or 0)
        carried_tx = int(row.get("carried_tx") or 0)
        prev = usage_since_reset(row)

        if current_rx < last_rx:
            carried_rx += max(0, last_rx - baseline_rx)
            baseline_rx = 0
        if current_tx < last_tx:
            carried_tx += max(0, last_tx - baseline_tx)
            baseline_tx = 0
        last_rx = current_rx
        last_tx = current_tx
        next_totals = {
            "downloadBytes": carried_rx + max(0, last_rx - baseline_rx),
            "uploadBytes": carried_tx + max(0, last_tx - baseline_tx),
        }
        delta_rx = max(0, next_totals["downloadBytes"] - prev["downloadBytes"])
        delta_tx = max(0, next_totals["uploadBytes"] - prev["uploadBytes"])
        day_rx = (int(row.get("day_rx") or 0) if same_day else 0) + delta_rx
        day_tx = (int(row.get("day_tx") or 0) if same_day else 0) + delta_tx
        month_rx = (int(row.get("month_rx") or 0) if same_month else 0) + delta_rx
        month_tx = (int(row.get("month_tx") or 0) if same_month else 0) + delta_tx
        daily_alerted = row.get("daily_alerted_on") if same_day else None
        monthly_alerted = row.get("monthly_alerted_on") if same_month else None
        if hasattr(daily_alerted, "isoformat"):
            daily_alerted = daily_alerted.isoformat()
        daily_alerted = str(daily_alerted or "")[:10] or None
        monthly_alerted = str(monthly_alerted or "")[:7] or None

        cursor.execute(
            """
            UPDATE isp_mikrotik_usage
            SET baseline_rx = %s,
                baseline_tx = %s,
                last_rx = %s,
                last_tx = %s,
                carried_rx = %s,
                carried_tx = %s,
                day_key = %s,
                day_rx = %s,
                day_tx = %s,
                month_key = %s,
                month_rx = %s,
                month_tx = %s,
                daily_alerted_on = %s,
                monthly_alerted_on = %s
            WHERE device_id = %s AND client_id = %s
            """,
            (
                baseline_rx,
                baseline_tx,
                last_rx,
                last_tx,
                carried_rx,
                carried_tx,
                today.isoformat(),
                day_rx,
                day_tx,
                month_key,
                month_rx,
                month_tx,
                daily_alerted,
                monthly_alerted,
                device_id,
                client_id,
            ),
        )

        daily_limit = int(row.get("daily_alert_bytes") or 0)
        monthly_limit = int(row.get("monthly_alert_bytes") or 0)
        day_total = day_rx + day_tx
        month_total = month_rx + month_tx
        notices = []
        if daily_limit > 0 and day_total >= daily_limit and daily_alerted != today.isoformat():
            notices.append(("daily", daily_limit, day_total))
            daily_alerted = today.isoformat()
        if monthly_limit > 0 and month_total >= monthly_limit and monthly_alerted != month_key:
            notices.append(("monthly", monthly_limit, month_total))
            monthly_alerted = month_key
        if notices:
            cursor.execute(
                "SELECT usage_limit_hit FROM isp_notification_settings WHERE client_id = %s",
                (client_id,),
            )
            prefs = cursor.fetchone()
            enabled = True if not prefs else bool(prefs.get("usage_limit_hit", 1))
            if enabled:
                for period, limit, used in notices:
                    gateway_notify.send(
                        cursor,
                        gateway_notify.notice(
                            "client",
                            "usageLimitHit",
                            f"{router_name or 'Router'} hit {period} usage limit",
                            fill_notification_message(
                                resolve_notification_message(
                                    cursor,
                                    ISP_NOTIFICATION_DEFAULT_MESSAGES,
                                    "usageLimitHit",
                                    client_id=client_id,
                                    audience="me",
                                ),
                                {
                                    "router": router_name or "Router",
                                    "period": period,
                                    "limit": human_usage_bytes(limit),
                                    "used": human_usage_bytes(used),
                                },
                            ),
                            client_id=client_id,
                        ),
                    )
            cursor.execute(
                """
                UPDATE isp_mikrotik_usage
                SET daily_alerted_on = %s, monthly_alerted_on = %s
                WHERE device_id = %s AND client_id = %s
                """,
                (daily_alerted, monthly_alerted, device_id, client_id),
            )
            notify_push_now()

        cursor.execute(
            "SELECT * FROM isp_mikrotik_usage WHERE device_id = %s AND client_id = %s",
            (device_id, client_id),
        )
        return public_usage_row(cursor.fetchone())

    def client_may_override(self, cursor, token):
        import wan_switch

        cursor.execute(
            "SELECT opened_by FROM isp_sessions WHERE token = %s AND account_kind = 'client'",
            (token,),
        )
        session = cursor.fetchone()
        role = ""
        opened_by = session.get("opened_by") if session else None
        if opened_by:
            cursor.execute("SELECT role, status FROM isp_employees WHERE id = %s", (opened_by,))
            employee = cursor.fetchone()
            if employee and employee["status"] == "approved":
                role = employee["role"] or ""
        cursor.execute(
            """
            SELECT COUNT(*) AS total
            FROM isp_employees
            WHERE status = 'approved' AND role IN ('director', 'supervisor', 'it-support')
            """
        )
        staff_ready = int(cursor.fetchone()["total"]) > 0
        return wan_switch.override_allowed(role, staff_ready)

    def _uplink_health(self, cursor, device_id, token, names):
        client_id = self.require_client(cursor, token)
        unique = []
        for name in names:
            if name and name not in unique:
                unique.append(name)
        unknown = {name: "unknown" for name in unique}
        cursor.execute(
            "SELECT tunnel_ip, api_secret FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row or not row.get("api_secret") or not unique:
            return unknown
        try:
            password = routeros_api.open_password(row["api_secret"])
            return routeros_api.probe_wan(row["tunnel_ip"], password, unique)
        except routeros_api.RouterError as error:
            if str(error) == "The management tunnel did not answer." and _probe_failed(device_id):
                _record_tunnel_down(cursor, client_id, device_id)
            return unknown

    def read_job(self, cursor, job_id, token):
        client_id = self.require_client(cursor, token)
        try:
            return router_jobs.read_job(cursor, client_id, job_id)
        except router_jobs.JobError as error:
            raise ApiError(error.status, str(error)) from error

    def create_mikrotik(self, cursor, payload, token):
        client_id = self.require_client(cursor, token)
        name = str(payload.get("name", "")).strip()
        site = str(payload.get("site", "")).strip()
        role_input = payload.get("role", "")
        if isinstance(role_input, list):
            requested = [str(item).strip() for item in role_input]
        else:
            requested = [item.strip() for item in str(role_input).split(",")]
        allowed = ["hotspot", "pppoe", "static", "dhcp", "edge", "core", "site", "concentrator"]
        chosen = []
        for item in requested:
            if not item or item in chosen:
                continue
            if item not in allowed:
                raise ApiError(400, "Choose how customers connect.")
            chosen.append(item)
        role = ",".join(item for item in allowed if item in chosen)
        if len(role) > 40:
            raise ApiError(400, "Choose fewer connection methods.")
        version = str(payload.get("routerosVersion", "")).strip()
        if not name or len(name) > 80 or not site or len(site) > 80 or any(ord(character) < 32 for character in name + site):
            raise ApiError(400, "Enter a device name and site.")
        if version not in {"", "7", "6"}:
            raise ApiError(400, "Choose a known RouterOS version or leave it blank.")
        latitude, longitude = site_coordinates(payload)
        cursor.execute(
            "SELECT * FROM isp_mikrotik_devices WHERE client_id = %s AND name = %s",
            (client_id, name),
        )
        existing = cursor.fetchone()
        if existing:
            return self.reissue_mikrotik(cursor, existing, site, role, latitude, longitude)
        private_key, public_key = wireguard_keypair()
        tunnel_ip = next_tunnel_ip(cursor)
        cursor.execute("SELECT id FROM isp_mikrotik_devices WHERE public_key = %s", (public_key,))
        if cursor.fetchone():
            raise ApiError(409, "That device key is already registered to another router.")
        device_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO isp_mikrotik_devices (
              id, client_id, name, site, role, routeros_version, tunnel_ip, public_key, status, latitude, longitude,
              pppoe_enforced, hotspot_enabled, hotspot_block_sharing
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'identity', %s, %s, 1, 1, 1)
            """,
            (device_id, client_id, name, site, role, version or None, tunnel_ip, public_key, latitude, longitude),
        )
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET wg_private = %s WHERE id = %s",
            (routeros_api.seal_password(private_key), device_id),
        )
        link_active_packages_to_router(cursor, client_id, device_id)
        publish_tunnel_peers(cursor)
        notify_push_now()
        device = self.mikrotik_row(cursor, device_id, client_id)
        device["privateKey"] = private_key
        return device

    def reissue_mikrotik(self, cursor, existing, site, role, latitude, longitude):
        private_key = stored_router_key(existing.get("wg_private"))
        if not private_key:
            # Minting a replacement keypair changes the server-side peer identity
            # while the live MikroTik still has the old private key — that drops
            # the tunnel until the WinBox script is re-run. Never do it silently
            # when a key was already issued (e.g. after ISP_ROUTER_SECRET drift).
            if existing.get("wg_private") or existing.get("public_key"):
                raise ApiError(
                    409,
                    "This router's WireGuard key could not be opened. "
                    "Restore ISP_ROUTER_SECRET, or delete the device and onboard it again.",
                )
            private_key, public_key = wireguard_keypair()
            cursor.execute(
                """
                UPDATE isp_mikrotik_devices
                SET site = %s, role = %s, latitude = %s, longitude = %s, public_key = %s, wg_private = %s
                WHERE id = %s
                """,
                (site, role, latitude, longitude, public_key, routeros_api.seal_password(private_key), existing["id"]),
            )
        else:
            cursor.execute(
                "UPDATE isp_mikrotik_devices SET site = %s, role = %s, latitude = %s, longitude = %s WHERE id = %s",
                (site, role, latitude, longitude, existing["id"]),
            )
        link_active_packages_to_router(cursor, existing["client_id"], existing["id"])
        publish_tunnel_peers(cursor)
        device = self.mikrotik_row(cursor, existing["id"], existing["client_id"])
        device["privateKey"] = private_key
        return device

    def read_mikrotik(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        self.observe_tunnel(cursor, device_id, client_id)
        return self.mikrotik_row(cursor, device_id, client_id)

    def pending_mikrotik_actions(self, cursor, client_id, device_ids):
        if not device_ids:
            return {}
        placeholders = ", ".join(["%s"] * len(device_ids))
        cursor.execute(
            f"""
            SELECT device_id, action, notify_email, expires_at, created_at
            FROM isp_mikrotik_action_confirms
            WHERE client_id = %s
              AND device_id IN ({placeholders})
              AND status = 'pending'
              AND expires_at > NOW()
            ORDER BY created_at DESC
            """,
            (client_id, *device_ids),
        )
        pending = {}
        for row in cursor.fetchall():
            device_id = row["device_id"]
            if device_id in pending:
                continue
            pending[device_id] = {
                "action": row["action"],
                "email": row["notify_email"],
                "expiresAt": row["expires_at"].isoformat(sep=" ") if row["expires_at"] else None,
                "requestedAt": row["created_at"].isoformat(sep=" ") if row["created_at"] else None,
            }
        return pending

    def request_mikrotik_action(self, cursor, device_id, token, action, public_base):
        if action not in {"suspend", "delete"}:
            raise ApiError(400, "Choose suspend or delete.")
        client_id = self.require_client(cursor, token)
        router = self.mikrotik_row(cursor, device_id, client_id)
        if action == "suspend" and router.get("status") == "suspended":
            raise ApiError(400, "That router is already suspended.")
        cursor.execute(
            "SELECT id, first_name, last_name, email, login_code FROM isp_clients WHERE id = %s",
            (client_id,),
        )
        owner = cursor.fetchone()
        if not owner or not str(owner.get("email") or "").strip():
            raise ApiError(400, "Add an email address on the ISP account before confirming router changes.")
        mail_mode, mail = load_active_email(cursor, client_id)
        if not mail:
            raise ApiError(
                400,
                "Save SMTP settings under Account → Communications → Email before suspending or deleting a router.",
            )

        opened_by = session_opened_by(cursor, token)
        requester_label = f"{owner['first_name']} {owner['last_name']}".strip() or "Account owner"
        if opened_by:
            cursor.execute(
                "SELECT first_name, last_name, email FROM isp_client_employees WHERE id = %s AND client_id = %s",
                (opened_by, client_id),
            )
            staff = cursor.fetchone()
            if staff:
                requester_label = f"{staff['first_name']} {staff['last_name']}".strip() or "Staff"

        cursor.execute(
            """
            UPDATE isp_mikrotik_action_confirms
            SET status = 'cancelled'
            WHERE client_id = %s AND device_id = %s AND status = 'pending'
            """,
            (client_id, device_id),
        )

        raw_token = secrets.token_urlsafe(32)
        confirm_id = str(uuid.uuid4())
        expires_at = datetime.now().replace(microsecond=0) + timedelta(minutes=30)
        notify_email = str(owner["email"]).strip()
        cursor.execute(
            """
            INSERT INTO isp_mikrotik_action_confirms
              (id, client_id, device_id, action, token_hash, status, requested_by, requester_label,
               device_name, device_site, notify_email, expires_at)
            VALUES (%s, %s, %s, %s, %s, 'pending', %s, %s, %s, %s, %s, %s)
            """,
            (
                confirm_id,
                client_id,
                device_id,
                action,
                mikrotik_action_token_hash(raw_token),
                opened_by,
                requester_label[:120],
                router["name"],
                router.get("site") or "",
                notify_email[:120],
                expires_at,
            ),
        )

        base = (public_base or "").rstrip("/")
        if not base:
            raise ApiError(
                400,
                "Open the dashboard over the public HTTPS domain once so confirmation links can be emailed.",
            )
        confirm_url = f"{base}/confirm/mikrotik/{raw_token}"
        action_label = "suspend" if action == "suspend" else "delete"
        subject = f"Confirm MikroTik {action_label}: {router['name']}"
        site_line = f" at {router['site']}" if router.get("site") else ""
        text_body = (
            f"{requester_label} asked to {action_label} MikroTik {router['name']}{site_line}.\n\n"
            f"Open this link within 30 minutes to confirm. The change runs as soon as you confirm:\n"
            f"{confirm_url}\n\n"
            f"If you did not request this, ignore the email — nothing changes until you confirm."
        )
        import html as html_lib

        safe_requester = html_lib.escape(requester_label)
        safe_name = html_lib.escape(str(router["name"]))
        safe_site = html_lib.escape(site_line)
        safe_url = html_lib.escape(confirm_url, quote=True)
        html_body = f"""<!doctype html>
<html><body style="font-family:Segoe UI,Arial,sans-serif;line-height:1.5;color:#0f172a">
  <p><strong>{safe_requester}</strong> asked to <strong>{action_label}</strong> MikroTik
  <strong>{safe_name}</strong>{safe_site}.</p>
  <p>Confirm within 30 minutes. The change runs as soon as you confirm.</p>
  <p><a href="{safe_url}" style="display:inline-block;padding:12px 18px;background:#5b21b6;color:#fff;border-radius:10px;text-decoration:none;font-weight:600">
    Confirm {action_label}
  </a></p>
  <p style="font-size:13px;color:#64748b">Or open:<br>{safe_url}</p>
  <p style="font-size:13px;color:#64748b">If you did not request this, ignore the email — nothing changes until you confirm.</p>
</body></html>"""
        delivered = send_email(mail, notify_email, subject, text_body, html_body)
        log_communication_dispatch(
            cursor, client_id, "email", mail_mode, notify_email, subject, text_body, delivered
        )
        if not delivered.get("ok"):
            cursor.execute(
                "UPDATE isp_mikrotik_action_confirms SET status = 'cancelled' WHERE id = %s",
                (confirm_id,),
            )
            raise ApiError(400, delivered.get("reason") or "The confirmation email could not be sent.")
        return {
            "pending": True,
            "action": action,
            "email": notify_email,
            "expiresAt": expires_at.isoformat(sep=" "),
            "message": f"A confirmation email was sent to {notify_email}. Confirm there to {action_label} this router.",
        }

    def cancel_mikrotik_action(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        cursor.execute(
            """
            UPDATE isp_mikrotik_action_confirms
            SET status = 'cancelled'
            WHERE client_id = %s AND device_id = %s AND status = 'pending'
            """,
            (client_id, device_id),
        )
        return {"ok": True, "cancelled": cursor.rowcount > 0}

    def mikrotik_action_by_token(self, cursor, raw_token):
        token_hash = mikrotik_action_token_hash(raw_token)
        if not raw_token or len(token_hash) != 64:
            raise ApiError(404, "That confirmation link was not found.")
        cursor.execute(
            """
            SELECT *
            FROM isp_mikrotik_action_confirms
            WHERE token_hash = %s
            LIMIT 1
            """,
            (token_hash,),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That confirmation link was not found.")
        if row["status"] == "pending" and row["expires_at"] and row["expires_at"] < datetime.now():
            cursor.execute(
                "UPDATE isp_mikrotik_action_confirms SET status = 'expired' WHERE id = %s AND status = 'pending'",
                (row["id"],),
            )
            row["status"] = "expired"
        return row

    def public_mikrotik_action(self, cursor, method, path, payload):
        parts = [part for part in path.strip("/").split("/") if part]
        # /api/public/mikrotik-action/{token}[/confirm]
        if len(parts) < 4 or parts[0] != "api" or parts[1] != "public" or parts[2] != "mikrotik-action":
            raise ApiError(404, "That confirmation link was not found.")
        raw_token = parts[3]
        action_leaf = parts[4] if len(parts) > 4 else ""
        row = self.mikrotik_action_by_token(cursor, raw_token)
        summary = {
            "action": row["action"],
            "status": row["status"],
            "deviceName": row["device_name"],
            "deviceSite": row["device_site"] or "",
            "requester": row["requester_label"] or "",
            "email": row["notify_email"],
            "expiresAt": row["expires_at"].isoformat(sep=" ") if row["expires_at"] else None,
            "confirmedAt": row["confirmed_at"].isoformat(sep=" ") if row.get("confirmed_at") else None,
        }
        if method == "GET" and not action_leaf:
            return summary
        if method == "POST" and action_leaf == "confirm":
            return self.confirm_mikrotik_action(cursor, row)
        raise ApiError(404, "That confirmation link was not found.")

    def confirm_mikrotik_action(self, cursor, row):
        if row["status"] == "confirmed":
            return {
                "ok": True,
                "already": True,
                "action": row["action"],
                "deviceName": row["device_name"],
                "message": f"{row['device_name']} was already confirmed.",
            }
        if row["status"] != "pending":
            raise ApiError(400, f"That confirmation is {row['status']}. Request a new one from Mikrotiks.")
        client_id = row["client_id"]
        device_id = row["device_id"]
        action = row["action"]
        cursor.execute(
            """
            UPDATE isp_mikrotik_action_confirms
            SET status = 'confirmed', confirmed_at = CURRENT_TIMESTAMP
            WHERE id = %s AND status = 'pending'
            """,
            (row["id"],),
        )
        if cursor.rowcount != 1:
            raise ApiError(409, "That confirmation was already used.")
        if action == "suspend":
            self.apply_mikrotik_suspend(cursor, client_id, device_id)
            message = f"{row['device_name']} is now suspended."
        else:
            self.apply_mikrotik_delete(cursor, client_id, device_id, row["device_name"])
            message = f"{row['device_name']} was deleted."
        return {"ok": True, "action": action, "deviceName": row["device_name"], "message": message}

    def apply_mikrotik_suspend(self, cursor, client_id, device_id):
        router = self.mikrotik_row(cursor, device_id, client_id)
        if router.get("status") == "suspended":
            return router
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET status = 'suspended' WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        return self.mikrotik_row(cursor, device_id, client_id)

    def apply_mikrotik_delete(self, cursor, client_id, device_id, router_name=""):
        router = self.mikrotik_row(cursor, device_id, client_id)
        delete_mikrotik_records(cursor, client_id, device_id, router_name or router["name"])
        return {"ok": True}

    def pending_billing_reset(self, cursor, client_id):
        cursor.execute(
            """
            SELECT mode, selection_count, notify_email, requester_label, expires_at, created_at
            FROM isp_billing_reset_confirms
            WHERE client_id = %s AND status = 'pending' AND expires_at > NOW()
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (client_id,),
        )
        row = cursor.fetchone()
        if not row:
            return None
        return {
            "mode": row["mode"],
            "count": row["selection_count"],
            "email": row["notify_email"],
            "requester": row["requester_label"] or "",
            "expiresAt": row["expires_at"].isoformat(sep=" ") if row["expires_at"] else None,
            "requestedAt": row["created_at"].isoformat(sep=" ") if row["created_at"] else None,
        }

    def request_billing_reset(self, cursor, token, payload, public_base):
        client_id = require_owner_client(cursor, token, "billing records")
        payload = payload or {}
        mode = str(payload.get("mode") or "").strip().lower()
        if mode not in {"all", "selected"}:
            raise ApiError(400, "Choose all transactions or a selection.")
        parsed = []
        selection_json = None
        if mode == "selected":
            try:
                parsed = pppoe_store.parse_transaction_ids(payload.get("ids"))
            except pppoe_store.PppoeError as error:
                raise ApiError(error.status, str(error))
            selection_json = json.dumps([[prefix, row_id] for prefix, row_id in parsed])
        count = len(parsed)
        cursor.execute(
            "SELECT id, first_name, last_name, email FROM isp_clients WHERE id = %s",
            (client_id,),
        )
        owner = cursor.fetchone()
        if not owner or not str(owner.get("email") or "").strip():
            raise ApiError(400, "Add an email address on the ISP account before resetting billing records.")
        mail_mode, mail = load_active_email(cursor, client_id)
        if not mail:
            raise ApiError(
                400,
                "Save SMTP settings under Account → Communications → Email before resetting billing records.",
            )
        requester_label = f"{owner['first_name']} {owner['last_name']}".strip() or "Account owner"

        cursor.execute(
            """
            UPDATE isp_billing_reset_confirms
            SET status = 'cancelled'
            WHERE client_id = %s AND status = 'pending'
            """,
            (client_id,),
        )

        raw_token = secrets.token_urlsafe(32)
        confirm_id = str(uuid.uuid4())
        expires_at = datetime.now().replace(microsecond=0) + timedelta(minutes=30)
        notify_email = str(owner["email"]).strip()
        cursor.execute(
            """
            INSERT INTO isp_billing_reset_confirms
              (id, client_id, mode, token_hash, status, requester_label, selection,
               selection_count, notify_email, expires_at)
            VALUES (%s, %s, %s, %s, 'pending', %s, %s, %s, %s, %s)
            """,
            (
                confirm_id,
                client_id,
                mode,
                mikrotik_action_token_hash(raw_token),
                requester_label[:120],
                selection_json,
                count,
                notify_email[:120],
                expires_at,
            ),
        )

        base = (public_base or "").rstrip("/")
        if not base:
            cursor.execute(
                "UPDATE isp_billing_reset_confirms SET status = 'cancelled' WHERE id = %s",
                (confirm_id,),
            )
            raise ApiError(
                400,
                "Open the dashboard over the public HTTPS domain once so confirmation links can be emailed.",
            )
        confirm_url = f"{base}/confirm/billing-reset/{raw_token}"
        scope_line = (
            "every transaction on the billing ledger"
            if mode == "all"
            else f"{count} selected transaction{'s' if count != 1 else ''} on the billing ledger"
        )
        subject = "Confirm billing reset: erase all transactions" if mode == "all" else f"Confirm billing reset: {count} transaction{'s' if count != 1 else ''}"
        text_body = (
            f"{requester_label} asked to erase {scope_line}.\n\n"
            f"Open this link within 30 minutes to confirm. The records are deleted as soon as you confirm:\n"
            f"{confirm_url}\n\n"
            f"If you did not request this, ignore the email — nothing is deleted until you confirm."
        )
        import html as html_lib

        safe_requester = html_lib.escape(requester_label)
        safe_scope = html_lib.escape(scope_line)
        safe_url = html_lib.escape(confirm_url, quote=True)
        html_body = f"""<!doctype html>
<html><body style="font-family:Segoe UI,Arial,sans-serif;line-height:1.5;color:#0f172a">
  <p><strong>{safe_requester}</strong> asked to erase <strong>{safe_scope}</strong>.</p>
  <p>Confirm within 30 minutes. The records are deleted as soon as you confirm — this cannot be undone.</p>
  <p><a href="{safe_url}" style="display:inline-block;padding:12px 18px;background:#b91c1c;color:#fff;border-radius:10px;text-decoration:none;font-weight:600">
    Confirm reset
  </a></p>
  <p style="font-size:13px;color:#64748b">Or open:<br>{safe_url}</p>
  <p style="font-size:13px;color:#64748b">If you did not request this, ignore the email — nothing is deleted until you confirm.</p>
</body></html>"""
        delivered = send_email(mail, notify_email, subject, text_body, html_body)
        log_communication_dispatch(
            cursor, client_id, "email", mail_mode, notify_email, subject, text_body, delivered
        )
        if not delivered.get("ok"):
            cursor.execute(
                "UPDATE isp_billing_reset_confirms SET status = 'cancelled' WHERE id = %s",
                (confirm_id,),
            )
            raise ApiError(400, delivered.get("reason") or "The confirmation email could not be sent.")
        return {
            "pending": True,
            "mode": mode,
            "count": count,
            "email": notify_email,
            "expiresAt": expires_at.isoformat(sep=" "),
            "message": f"A confirmation email was sent to {notify_email}. Confirm there to erase {scope_line}.",
        }

    def cancel_billing_reset(self, cursor, token):
        client_id = session_account_id(cursor, token, "client")
        if not client_id:
            raise ApiError(401, "Sign in to the ISP client account before reviewing billing records.")
        if not approved_account(cursor, "isp_clients", client_id):
            raise ApiError(403, "That account is still waiting for approval.")
        cursor.execute(
            """
            UPDATE isp_billing_reset_confirms
            SET status = 'cancelled'
            WHERE client_id = %s AND status = 'pending'
            """,
            (client_id,),
        )
        return {"ok": True, "cancelled": cursor.rowcount > 0}

    def billing_reset_by_token(self, cursor, raw_token):
        token_hash = mikrotik_action_token_hash(raw_token)
        if not raw_token or len(token_hash) != 64:
            raise ApiError(404, "That confirmation link was not found.")
        cursor.execute(
            """
            SELECT *
            FROM isp_billing_reset_confirms
            WHERE token_hash = %s
            LIMIT 1
            """,
            (token_hash,),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That confirmation link was not found.")
        if row["status"] == "pending" and row["expires_at"] and row["expires_at"] < datetime.now():
            cursor.execute(
                "UPDATE isp_billing_reset_confirms SET status = 'expired' WHERE id = %s AND status = 'pending'",
                (row["id"],),
            )
            row["status"] = "expired"
        return row

    def public_billing_reset(self, cursor, method, path, payload):
        parts = [part for part in path.strip("/").split("/") if part]
        # /api/public/billing-reset/{token}[/confirm]
        if len(parts) < 4 or parts[0] != "api" or parts[1] != "public" or parts[2] != "billing-reset":
            raise ApiError(404, "That confirmation link was not found.")
        raw_token = parts[3]
        action_leaf = parts[4] if len(parts) > 4 else ""
        row = self.billing_reset_by_token(cursor, raw_token)
        summary = {
            "mode": row["mode"],
            "count": row["selection_count"],
            "status": row["status"],
            "requester": row["requester_label"] or "",
            "email": row["notify_email"],
            "expiresAt": row["expires_at"].isoformat(sep=" ") if row["expires_at"] else None,
            "confirmedAt": row["confirmed_at"].isoformat(sep=" ") if row.get("confirmed_at") else None,
        }
        if method == "GET" and not action_leaf:
            return summary
        if method == "POST" and action_leaf == "confirm":
            return self.confirm_billing_reset(cursor, row)
        raise ApiError(404, "That confirmation link was not found.")

    def public_destination_change(self, cursor, method, path, payload):
        parts = [part for part in path.strip("/").split("/") if part]
        # /api/public/destination-change/{token}[/confirm]
        if len(parts) < 4 or parts[0] != "api" or parts[1] != "public" or parts[2] != "destination-change":
            raise ApiError(404, "That confirmation link was not found.")
        raw_token = parts[3]
        action_leaf = parts[4] if len(parts) > 4 else ""
        if method == "GET" and not action_leaf:
            summary = gateway_store.destination_change_summary(cursor, raw_token)
            if not summary:
                raise ApiError(404, "That confirmation link was not found.")
            return summary
        if method == "POST" and action_leaf == "confirm":
            result, error = gateway_store.confirm_destination_change(cursor, raw_token)
            if error:
                raise ApiError(400, error)
            return result
        raise ApiError(404, "That confirmation link was not found.")

    def confirm_billing_reset(self, cursor, row):
        if row["status"] == "confirmed":
            return {
                "ok": True,
                "already": True,
                "mode": row["mode"],
                "message": "That billing reset was already confirmed.",
            }
        if row["status"] != "pending":
            raise ApiError(400, f"That confirmation is {row['status']}. Request a new one from Billings.")
        parsed = None
        if row["mode"] == "selected":
            try:
                parsed = [tuple(item) for item in json.loads(row["selection"] or "[]")]
            except (ValueError, TypeError):
                parsed = []
            if not parsed:
                raise ApiError(400, "That confirmation no longer lists any transactions. Request a new one from Billings.")
        cursor.execute(
            """
            UPDATE isp_billing_reset_confirms
            SET status = 'confirmed', confirmed_at = CURRENT_TIMESTAMP
            WHERE id = %s AND status = 'pending'
            """,
            (row["id"],),
        )
        if cursor.rowcount != 1:
            raise ApiError(409, "That confirmation was already used.")
        counts = pppoe_store.reset_transactions(cursor, row["client_id"], row["mode"], parsed)
        removed = counts["payments"] + counts["invoices"] + counts["stk"] + counts["purchases"] + counts["gateway"]
        if row["mode"] == "all":
            message = f"The billing ledger was cleared — {removed} record{'s' if removed != 1 else ''} deleted."
        else:
            message = f"{removed} record{'s' if removed != 1 else ''} deleted from the billing ledger."
        return {"ok": True, "mode": row["mode"], "removed": removed, "counts": counts, "message": message}

    def delete_mikrotik(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        router = self.mikrotik_row(cursor, device_id, client_id)
        return self.apply_mikrotik_delete(cursor, client_id, device_id, router["name"])

    def set_mikrotik_suspended(self, cursor, device_id, token, suspended):
        client_id = self.require_client(cursor, token)
        current = self.mikrotik_row(cursor, device_id, client_id)
        if suspended:
            return self.apply_mikrotik_suspend(cursor, client_id, device_id)
        if current["status"] != "suspended":
            raise ApiError(400, "That router is not suspended.")
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET status = 'active' WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        return self.mikrotik_row(cursor, device_id, client_id)

    def observe_tunnel(self, cursor, device_id, client_id):
        cursor.execute(
            """
            SELECT tunnel_ip, api_secret, status, pppoe_enforced, hotspot_enabled, hotspot_block_sharing
            FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s
            """,
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row or not row.get("api_secret") or not row.get("tunnel_ip"):
            return
        try:
            password = routeros_api.open_password(row["api_secret"])
            live = routeros_api.read_router(row["tunnel_ip"], password, timeout=5)
        except routeros_api.RouterError:
            return
        version = (live.get("version") or "")[:20] or None
        previous_status = row.get("status") or "identity"
        cursor.execute(
            """
            UPDATE isp_mikrotik_devices
            SET status = IF(status = 'suspended', status, 'active'), tunnel_status = 'up', last_seen_at = CURRENT_TIMESTAMP,
                last_api_at = CURRENT_TIMESTAMP, routeros_version = COALESCE(%s, routeros_version)
            WHERE id = %s AND client_id = %s
            """,
            (version, device_id, client_id),
        )
        cursor.execute(
            "UPDATE isp_mikrotik_health_events SET ended_at = CURRENT_TIMESTAMP WHERE client_id = %s AND device_id = %s AND subject = 'Management tunnel' AND ended_at IS NULL",
            (client_id, device_id),
        )
        self.apply_onboard_access_defaults(cursor, device_id, client_id, previous_status, row)

    def apply_onboard_access_defaults(self, cursor, device_id, client_id, previous_status, row=None):
        """Turn on PPPoE + hotspot (block sharing) when a router first comes up.

        Flags are stored on create; this pushes them to RouterOS once the
        management tunnel answers. Also seeds already-active routers that
        never had either service enabled (legacy onboardings).
        """
        if previous_status == "suspended":
            return
        flags = row or {}
        never_seeded = not flags.get("pppoe_enforced") and not flags.get("hotspot_enabled") and not flags.get(
            "hotspot_block_sharing"
        )
        first_up = previous_status in {"identity", "waiting"}
        if not first_up and not never_seeded:
            return
        link_active_packages_to_router(cursor, client_id, device_id)
        cursor.execute(
            """
            UPDATE isp_mikrotik_devices
            SET pppoe_enforced = 1, hotspot_enabled = 1, hotspot_block_sharing = 1
            WHERE id = %s AND client_id = %s
            """,
            (device_id, client_id),
        )
        try:
            self.push_pppoe_enforcement(cursor, device_id, client_id, True)
        except routeros_api.RouterError as error:
            print(f"event=onboard-access device={device_id} change=pppoe error={error}", flush=True)
        try:
            self.push_hotspot_access(cursor, device_id, client_id, True, True, False)
        except routeros_api.RouterError as error:
            print(f"event=onboard-access device={device_id} change=hotspot error={error}", flush=True)

    def mark_mikrotik_waiting(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        current = self.mikrotik_row(cursor, device_id, client_id)
        if current["status"] == "active":
            return current
        backup_reference = str(payload.get("backupReference", "")).strip()
        if len(backup_reference) < 4 or len(backup_reference) > 160:
            raise ApiError(400, "Record where the recoverable backup copy is kept before changing the router.")
        if payload.get("previewAccepted") is not True:
            raise ApiError(400, "Preview the change and confirm it before it can be applied.")
        if payload.get("recoveryConfirmed") is not True:
            raise ApiError(400, "Confirm the backup copy can be restored before changing the router.")
        if payload.get("authorized") is not True:
            raise ApiError(400, "This change needs explicit authorization before it can be applied.")
        api_password = str(payload.get("apiPassword", "")).strip()
        sealed = self.seal_router_password(api_password) if api_password else None
        if sealed:
            cursor.execute(
                """
                UPDATE isp_mikrotik_devices
                SET status = 'waiting', backup_reference = %s, api_secret = %s,
                    authorized_at = CURRENT_TIMESTAMP, recovery_confirmed_at = CURRENT_TIMESTAMP
                WHERE id = %s AND client_id = %s
                """,
                (backup_reference, sealed, device_id, client_id),
            )
        else:
            cursor.execute(
                """
                UPDATE isp_mikrotik_devices
                SET status = 'waiting', backup_reference = %s, authorized_at = CURRENT_TIMESTAMP, recovery_confirmed_at = CURRENT_TIMESTAMP
                WHERE id = %s AND client_id = %s
                """,
                (backup_reference, device_id, client_id),
            )
        return self.mikrotik_row(cursor, device_id, client_id)

    def record_stage_test(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        current = self.mikrotik_row(cursor, device_id, client_id)
        if current["status"] == "identity":
            raise ApiError(400, "Apply the previewed change before recording a stage test.")
        if payload.get("localManagement") is not True:
            raise ApiError(400, "Confirm local management still connects after the change.")
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET stage_tested_at = CURRENT_TIMESTAMP WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        return self.mikrotik_row(cursor, device_id, client_id)

    def save_pppoe_enforcement(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        current = self.mikrotik_row(cursor, device_id, client_id)
        enforced = payload.get("enforced")
        if not isinstance(enforced, bool):
            raise ApiError(400, "Choose whether PPPoE enforcement is on or off.")
        previous = 1 if current.get("pppoeEnforced") else 0
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET pppoe_enforced = %s WHERE id = %s AND client_id = %s",
            (1 if enforced else 0, device_id, client_id),
        )
        device = self.mikrotik_row(cursor, device_id, client_id)
        if payload.get("push") is not True:
            return {"device": device, "applied": False, "message": ""}
        try:
            self.push_pppoe_enforcement(cursor, device_id, client_id, enforced)
        except routeros_api.RouterError as error:
            cursor.execute(
                "UPDATE isp_mikrotik_devices SET pppoe_enforced = %s WHERE id = %s AND client_id = %s",
                (previous, device_id, client_id),
            )
            return {
                "device": self.mikrotik_row(cursor, device_id, client_id),
                "applied": False,
                "message": routeros_api.router_change_message(error),
            }
        return {"device": device, "applied": True, "message": "Updated on the router."}

    def push_pppoe_enforcement(self, cursor, device_id, client_id, enforced):
        cursor.execute(
            "SELECT tunnel_ip, api_secret, pppoe_interface, port_plan FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row or not row.get("api_secret") or not row.get("tunnel_ip"):
            raise routeros_api.RouterError("Router access is not saved yet, so nothing was changed on the router.")
        password = routeros_api.open_password(row["api_secret"])
        plan = self.read_port_plan(row)
        access = (row.get("pppoe_interface") or "") or next(
            (name for name, uses in plan.items() if "pppoe" in uses), ""
        )
        radius = None
        if enforced:
            pppoe_store.sync_router_access(cursor, client_id, device_id)
            cursor.execute(
                "SELECT id, name, tunnel_ip FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
                (device_id, client_id),
            )
            router = cursor.fetchone()
            pppoe_store.ensure_nas(cursor, router)
            cursor.execute("SELECT secret_sealed FROM isp_radius_nas WHERE router_id = %s", (device_id,))
            nas = cursor.fetchone()
            secret = routeros_api.open_password(nas["secret_sealed"]) if nas and nas.get("secret_sealed") else ""
            radius = {
                "address": os.environ.get("ISP_RADIUS_HOST") or wg_host.HOST_IP,
                "secret": secret,
                "source": row["tunnel_ip"],
            }
        routeros_api.apply_pppoe_enforcement(row["tunnel_ip"], password, enforced, radius=radius, access=access or None)

    def save_port_uses(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        current = self.mikrotik_row(cursor, device_id, client_id)
        plan = self.clean_port_plan(payload)
        if plan is None or not any(plan.values()):
            raise ApiError(400, "Choose what at least one port will do.")
        try:
            self.push_port_uses(cursor, device_id, client_id, plan)
        except routeros_api.RouterError as error:
            return {"applied": False, "message": routeros_api.router_change_message(error), "portPlan": current.get("portPlan") or {}}
        wants_customer = any(
            use in {"hotspot", "pppoe", "static"} for uses in plan.values() for use in uses
        )
        if wants_customer:
            cursor.execute(
                """
                UPDATE isp_mikrotik_devices
                SET port_plan = %s, pppoe_enforced = 1, hotspot_enabled = 1, hotspot_block_sharing = 1
                WHERE id = %s AND client_id = %s
                """,
                (json.dumps(plan), device_id, client_id),
            )
            try:
                self.push_pppoe_enforcement(cursor, device_id, client_id, True)
            except routeros_api.RouterError as error:
                print(f"event=port-plan device={device_id} change=pppoe error={error}", flush=True)
            try:
                self.push_hotspot_access(cursor, device_id, client_id, True, True, False)
            except routeros_api.RouterError as error:
                print(f"event=port-plan device={device_id} change=hotspot error={error}", flush=True)
        else:
            cursor.execute(
                "UPDATE isp_mikrotik_devices SET port_plan = %s WHERE id = %s AND client_id = %s",
                (json.dumps(plan), device_id, client_id),
            )
        return {"applied": True, "message": "Updated on the router.", "portPlan": plan}

    def push_port_uses(self, cursor, device_id, client_id, plan):
        cursor.execute(
            "SELECT tunnel_ip, api_secret FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row or not row.get("api_secret") or not row.get("tunnel_ip"):
            raise routeros_api.RouterError("Router access is not saved yet, so nothing was changed on the router.")
        password = routeros_api.open_password(row["api_secret"])
        routeros_api.apply_port_uses(row["tunnel_ip"], password, plan)

    def save_hotspot_access(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        current = self.mikrotik_row(cursor, device_id, client_id)
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise ApiError(400, "Choose whether the hotspot is on or off.")
        previous = 1 if current.get("hotspotEnabled") else 0
        previous_block = 1 if current.get("hotspotBlockSharing") else 0
        block = payload.get("blockSharing", bool(previous_block))
        if not isinstance(block, bool):
            raise ApiError(400, "Choose whether sharing is blocked.")
        cursor.execute(
            """
            UPDATE isp_mikrotik_devices SET hotspot_enabled = %s, hotspot_block_sharing = %s
            WHERE id = %s AND client_id = %s
            """,
            (1 if enabled else 0, 1 if block else 0, device_id, client_id),
        )
        device = self.mikrotik_row(cursor, device_id, client_id)
        if payload.get("push") is not True:
            return {"device": device, "applied": False, "message": ""}
        # Only the sharing switch moved on a live hotspot: change just that
        # rule instead of re-running the whole hotspot setup.
        sharing_only = enabled and previous and block != bool(previous_block)
        try:
            report = self.push_hotspot_access(cursor, device_id, client_id, enabled, block, sharing_only)
        except routeros_api.RouterError as error:
            cursor.execute(
                """
                UPDATE isp_mikrotik_devices SET hotspot_enabled = %s, hotspot_block_sharing = %s
                WHERE id = %s AND client_id = %s
                """,
                (previous, previous_block, device_id, client_id),
            )
            return {
                "device": self.mikrotik_row(cursor, device_id, client_id),
                "applied": False,
                "message": routeros_api.router_change_message(error),
            }
        return {"device": device, "applied": True, "message": (report or {}).get("message") or "Updated on the router."}

    def push_hotspot_access(self, cursor, device_id, client_id, enabled, block_sharing=None, sharing_only=False):
        cursor.execute(
            "SELECT tunnel_ip, api_secret FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row or not row.get("api_secret") or not row.get("tunnel_ip"):
            raise routeros_api.RouterError("Router access is not saved yet, so nothing was changed on the router.")
        password = routeros_api.open_password(row["api_secret"])
        if sharing_only:
            return routeros_api.apply_hotspot_sharing(row["tunnel_ip"], password, bool(block_sharing))
        return routeros_api.apply_hotspot_access(row["tunnel_ip"], password, enabled, block_sharing=block_sharing)

    def hotspot_page_previews(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        cursor.execute(
            "SELECT name, site FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        found = cursor.fetchone() or {}
        device = {
            "id": device_id,
            "name": found.get("name") or "Corner Shop Wi-Fi",
            "site": found.get("site") or "Town centre",
        }
        # Match the live /hotspot page, which sells the client's own packages
        # (isp_packages); the company catalog only stands in when none exist.
        offers = portal_server.hotspot_packages(cursor, client_id, device_id) or portal_server.company_hotspot_packages(
            cursor, client_id, device_id
        )
        payment = portal_server.daraja_settings(cursor, client_id) or PORTAL_PREVIEW_PAYMENT
        first = offers[0] if offers else {}
        ctx = {
            "ip": HOTSPOT_PREVIEW_TOKENS["ip"],
            "mac": HOTSPOT_PREVIEW_TOKENS["mac"],
            "login": HOTSPOT_PREVIEW_TOKENS["link-login-only"],
            "orig": HOTSPOT_PREVIEW_TOKENS["link-orig"],
        }
        receipt = {
            "package_name": first.get("name") or "Wi-Fi bundle",
            "amount": str(first.get("price") or "100.00"),
            "vouchers": [
                {"code": "4821K", "status": "issued"},
                {"code": "7359M", "status": "issued"},
            ],
        }
        pages = [
            (
                "login",
                "login.html",
                "Sign-in page",
                "The first screen a guest sees after joining the Wi-Fi. It forwards them to the payment page.",
                portal_server.router_page("login.html"),
            ),
            (
                "buy",
                "/hotspot",
                "Bundle page",
                "Guests pick a Wi-Fi bundle, pay with M-Pesa, or enter a voucher code.",
                portal_server.hotspot_page(
                    device, offers, ctx, payment, portal_server.support_phone(cursor, client_id)
                ),
            ),
            (
                "thank-you",
                "/thank-you",
                "Connected / thank-you page",
                "Shown once the guest is online after a payment or voucher — it confirms the connection and lists the voucher code for each paid device slot.",
                portal_server.thankyou_hotspot_page(
                    receipt,
                    portal_server.advert_rows(cursor, client_id),
                    company=portal_server.client_company(cursor, client_id),
                ),
            ),
            (
                "error",
                "error.html",
                "Error page",
                "The router shows this when a sign-in or session fails.",
                portal_server.router_page("error.html"),
            ),
        ]
        sig = portal_server.hotspot_signature(offers, payment)
        images = portal_server.package_image_map(cursor, [offer["id"] for offer in offers])
        return [
            {
                "id": slug,
                "name": name,
                "title": title,
                "description": description,
                "html": portal_preview_html(body, sig, slug == "buy", images),
            }
            for slug, name, title, description, body in pages
            if body
        ]

    def pppoe_page_previews(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        support_phone = self.preview_support_phone(cursor, client_id)
        # Match the live pay page, which offers the client's own packages
        # (isp_packages); the company catalog only stands in when none exist.
        live_offers = portal_server.pppoe_packages(cursor, client_id, device_id)
        catalog = portal_server.company_pppoe_packages(cursor, client_id, device_id)
        source = live_offers or catalog
        payment = portal_server.daraja_settings(cursor, client_id) or PORTAL_PREVIEW_PAYMENT
        first = source[0] if source else {}
        subscriber = {
            "client_id": client_id,
            "router_id": device_id,
            "package_id": first.get("id") or "sample-package",
            "package_name": first.get("name") or "Home 10 Mbps",
            "price": first.get("price") or "500.00",
            "download_mbps": first.get("download_mbps") or 10,
            "upload_mbps": first.get("upload_mbps") or 10,
            "package_devices": first.get("simultaneous_devices"),
            "cycle_days": 30,
            "first_name": "Amina",
            "last_name": "Wanjiku",
            "phone": "0712 345 678",
            "pppoe_username": "amina.wanjiku",
        }
        offers = source or portal_server.pppoe_offers(cursor, subscriber)
        voucher = {
            "first_name": subscriber["first_name"],
            "last_name": subscriber["last_name"],
            "status": "issued",
            "code": "4821K",
            "package_name": subscriber["package_name"],
            "amount": str(subscriber["price"] or "0"),
            "pppoe_username": subscriber["pppoe_username"],
        }
        pages = [
            (
                "pay",
                "/",
                "Recharge page",
                "What a blocked customer sees — they pick a package and pay with M-Pesa to get back online.",
                portal_server.pay_page(
                    subscriber, offers, payment, portal_server.min_stk_amount(cursor, client_id)
                ),
            ),
            (
                "paused",
                "/",
                "Paused page",
                "Shown instead of the recharge page while the account is paused by the provider.",
                portal_server.paused_page(subscriber),
            ),
            (
                "unknown",
                "/",
                "No subscription page",
                "Shown when a session cannot be matched to an account.",
                portal_server.unknown_page(),
            ),
            (
                "help",
                "/help",
                "Help page",
                "The page a customer lands on when a payment fails or the link has not come back yet — it lists your customer care number.",
                portal_server.help_page(support_phone),
            ),
            (
                "thank-you",
                "/thank-you",
                "Thank-you page",
                "Shown after a payment lands — it lists the single-use voucher receipt.",
                portal_server.thankyou_page(
                    voucher,
                    portal_server.advert_rows(cursor, client_id),
                    company=portal_server.client_company(cursor, client_id),
                ),
            ),
            (
                "error",
                "error.html",
                "Error page",
                "Shown when the M-Pesa prompt is declined or the payment cannot complete.",
                portal_server.router_page("error.html"),
            ),
        ]
        sig = portal_server.pay_signature(subscriber, offers, payment)
        images = portal_server.package_image_map(cursor, [offer["id"] for offer in offers])
        return [
            {
                "id": slug,
                "name": name,
                "title": title,
                "description": description,
                "html": portal_preview_html(body, sig, slug == "pay", images),
            }
            for slug, name, title, description, body in pages
            if body
        ]

    def preview_thank_you(self, cursor, token, query):
        """Receipt page the interactive preview lands on after a simulated payment."""
        client_id = self.require_client(cursor, token)
        purchase = str((query.get("purchase") or [""])[0])
        code = str((query.get("code") or [""])[0])
        if purchase:
            receipt = portal_server.hotspot_receipt(cursor, purchase, client_id) or {
                "package_name": "Wi-Fi bundle",
                "amount": "100.00",
                "vouchers": [
                    {"code": "4821K", "status": "used"},
                    {"code": "7359M", "status": "issued"},
                ],
            }
            return PreviewPage(
                portal_server.thankyou_hotspot_page(
                    receipt,
                    portal_server.advert_rows(cursor, client_id),
                    company=portal_server.client_company(cursor, client_id),
                ).decode("utf-8")
            )
        voucher = (pppoe_store.voucher_detail(cursor, code, client_id) if code else None) or {
            "first_name": "Amina",
            "last_name": "Wanjiku",
            "status": "issued",
            "code": code or "4821K",
            "package_name": "Home 10 Mbps",
            "amount": "500.00",
            "pppoe_username": "amina.wanjiku",
        }
        return PreviewPage(
            portal_server.thankyou_page(
                voucher,
                portal_server.advert_rows(cursor, client_id),
                company=portal_server.client_company(cursor, client_id),
            ).decode("utf-8")
        )

    def preview_support_phone(self, cursor, client_id):
        """The customer care line shown on preview help pages — the company
        phone when one is saved, otherwise the account phone."""
        cursor.execute(
            "SELECT phone FROM isp_company_settings WHERE client_id = %s",
            (client_id,),
        )
        phone = str((cursor.fetchone() or {}).get("phone") or "").strip()
        if not phone:
            cursor.execute("SELECT phone FROM isp_clients WHERE id = %s", (client_id,))
            phone = str((cursor.fetchone() or {}).get("phone") or "").strip()
        return phone

    def reboot_mikrotik(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        if not router_jobs.allow_job(client_id):
            raise ApiError(429, "Too many router checks were requested. Wait a moment and try again.")
        self.mikrotik_row(cursor, device_id, client_id)
        cursor.execute(
            "SELECT tunnel_ip, api_secret FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row or not row.get("api_secret") or not row.get("tunnel_ip"):
            raise ApiError(400, "Router access is not saved yet, so the router cannot be restarted.")
        password = None
        try:
            password = routeros_api.open_password(row["api_secret"])
            routeros_api.reboot_router(row["tunnel_ip"], password)
        except routeros_api.RouterError as error:
            message = str(error)
            if message == "The management tunnel did not answer.":
                if os.environ.get("ISP_ENV", "development") != "production" and password == routeros_api.DEV_PASSWORD:
                    return {"rebooting": True, "message": "Development mode: no router is connected, so nothing was restarted."}
                raise ApiError(502, "The router did not answer, so it was not restarted.")
            raise ApiError(502, routeros_api.router_change_message(error))
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET tunnel_status = 'down' WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        return {"rebooting": True, "message": "The router is restarting. It will answer again in a minute or two."}

    def apply_selection(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        if not router_jobs.allow_job(client_id):
            raise ApiError(429, "Too many router checks were requested. Wait a moment and try again.")
        self.mikrotik_row(cursor, device_id, client_id)
        source = str(payload.get("script") or "")
        if not routeros_api.script_is_allowed(source):
            raise ApiError(400, "That choice cannot be applied.")
        cursor.execute(
            "SELECT tunnel_ip, api_secret FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row or not row.get("api_secret") or not row.get("tunnel_ip"):
            plan = self.remember_port_plan(cursor, device_id, client_id, payload)
            return {"applied": False, "message": "Router access is not saved yet, so nothing was changed on the router.", "portPlan": plan}
        try:
            password = routeros_api.open_password(row["api_secret"])
            result = routeros_api.run_script(row["tunnel_ip"], password, source)
        except routeros_api.RouterError as error:
            message = str(error)
            if message == "The management tunnel did not answer.":
                message = "The router did not answer. This choice is saved here and was not changed on the router."
            plan = self.remember_port_plan(cursor, device_id, client_id, payload)
            return {"applied": False, "message": message, "portPlan": plan}
        plan = self.remember_port_plan(cursor, device_id, client_id, payload)
        if plan is not None:
            result["portPlan"] = plan
        return result

    def remember_port_plan(self, cursor, device_id, client_id, payload):
        plan = self.clean_port_plan(payload)
        if plan is None or not plan:
            return None
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET port_plan = %s WHERE id = %s AND client_id = %s",
            (json.dumps(plan), device_id, client_id),
        )
        return plan

    def ensure_customer_port_services(self, uses):
        """Customer ports always activate hotspot + PPPoE together."""
        cleaned = [use for use in uses if use in {"wan", "lan", "hotspot", "pppoe", "static", "dhcp"}]
        customer = any(use in {"hotspot", "pppoe", "static"} for use in cleaned)
        if not customer:
            return cleaned
        ordered = ["hotspot", "pppoe"]
        for use in cleaned:
            if use not in ordered:
                ordered.append(use)
        return ordered

    def clean_port_plan(self, payload):
        raw = payload.get("ports") if isinstance(payload, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, list) or len(raw) > 32:
            raise ApiError(400, "Choose a port that exists on this router.")
        allowed = ("wan", "lan", "hotspot", "pppoe", "static", "dhcp")
        plan = {}
        for item in raw:
            if not isinstance(item, dict):
                raise ApiError(400, "Choose a port that exists on this router.")
            iface = str(item.get("iface") or "")
            if not iface or len(iface) > 32 or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-" for character in iface):
                raise ApiError(400, "Choose a port that exists on this router.")
            uses = item.get("uses") or []
            if not isinstance(uses, list) or len(uses) > len(allowed):
                raise ApiError(400, "Choose what that port will do.")
            cleaned = []
            for use in uses:
                use = str(use)
                if use not in allowed or use in cleaned:
                    raise ApiError(400, "Choose what that port will do.")
                cleaned.append(use)
            plan[iface] = self.ensure_customer_port_services(cleaned)
        return plan

    def read_port_plan(self, row):
        raw = row.get("port_plan") or ""
        try:
            loaded = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}
        if not isinstance(loaded, dict):
            return {}
        allowed = {"wan", "lan", "hotspot", "pppoe", "static", "dhcp"}
        plan = {}
        for iface, uses in loaded.items():
            name = str(iface)
            if not isinstance(uses, list):
                continue
            cleaned = self.ensure_customer_port_services([str(use) for use in uses if str(use) in allowed])
            if cleaned:
                plan[name] = cleaned
        return plan

    def mikrotik_row(self, cursor, device_id, client_id):
        cursor.execute(
            "SELECT * FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That router was not found.")
        def stamp(value):
            if value is None:
                return None
            return value.isoformat(sep=" ") if hasattr(value, "isoformat") else str(value)

        endpoint = os.environ.get("ISP_WG_ENDPOINT", "").strip()
        server_public_key = os.environ.get("ISP_WG_PUBLIC_KEY", "").strip()
        tunnel_up = (row.get("tunnel_status") or "") == "up"
        ready = bool(endpoint and server_public_key and row["status"] == "active" and tunnel_up)
        return {
            "id": row["id"],
            "name": row["name"],
            "site": row["site"],
            "role": row["role"],
            "latitude": float(row["latitude"]) if row.get("latitude") is not None else None,
            "longitude": float(row["longitude"]) if row.get("longitude") is not None else None,
            "routerosVersion": row["routeros_version"] or "",
            "tunnelIp": row["tunnel_ip"],
            "publicKey": row["public_key"],
            "status": row["status"],
            "tunnelStatus": row.get("tunnel_status") or "unknown",
            "lastSeen": stamp(row.get("last_seen_at")),
            "lastApi": stamp(row.get("last_api_at")),
            "apiReady": bool(row.get("api_secret")),
            "pppoeEnforced": bool(row.get("pppoe_enforced")),
            "hotspotEnabled": bool(row.get("hotspot_enabled")),
            "hotspotBlockSharing": bool(row.get("hotspot_block_sharing")),
            "stageTested": bool(row.get("stage_tested_at")),
            "serverTunnelIp": wg_host.HOST_IP,
            "endpoint": endpoint,
            "endpointPort": int(os.environ.get("ISP_WG_PORT", "51820")),
            "serverPublicKey": server_public_key,
            "checks": {
                "handshake": tunnel_up,
                "privateIp": tunnel_up,
                "apiLogin": tunnel_up and bool(row.get("last_api_at")),
                "identity": tunnel_up and bool(row.get("routeros_version")),
                "ready": ready,
            },
            "portPlan": self.read_port_plan(row),
        }

    def seal_router_password(self, password):
        allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789@._-")
        if not (12 <= len(password) <= 64 and all(character in allowed for character in password)):
            raise ApiError(400, "Enter the API password from the WinBox script.")
        return routeros_api.seal_password(password)

    def save_mikrotik_details(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        name = str(payload.get("name", "")).strip()
        site = str(payload.get("site", "")).strip()
        if not name or len(name) > 80 or not site or len(site) > 80 or any(ord(character) < 32 for character in name + site):
            raise ApiError(400, "Enter the router name and location.")
        cursor.execute(
            "SELECT id FROM isp_mikrotik_devices WHERE client_id = %s AND name = %s AND id <> %s",
            (client_id, name, device_id),
        )
        if cursor.fetchone():
            raise ApiError(409, "A router with that name is already recorded.")
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET name = %s, site = %s WHERE id = %s AND client_id = %s",
            (name, site, device_id, client_id),
        )
        return self.mikrotik_row(cursor, device_id, client_id)

    def save_mikrotik_access(self, cursor, device_id, token, payload):
        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        sealed = self.seal_router_password(str(payload.get("apiPassword", "")).strip())
        cursor.execute(
            "UPDATE isp_mikrotik_devices SET api_secret = %s WHERE id = %s AND client_id = %s",
            (sealed, device_id, client_id),
        )
        return self.mikrotik_row(cursor, device_id, client_id)

    def live_mikrotik(self, cursor, device_id, token, view=""):
        ports_only = view == "ports"
        client_id = self.require_client(cursor, token)
        cursor.execute(
            "SELECT * FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That router was not found.")
        if not rate_ok(("router-read", device_id), *RATE_RULES["router-read"]):
            raise ApiError(429, "That router is being polled too quickly. Wait a moment.")
        checked_at = datetime.now().isoformat(sep=" ", timespec="seconds")
        if not row.get("api_secret"):
            return {
                "reachable": False,
                "apiReady": False,
                "name": row["name"],
                "message": "Save the API password from the WinBox script to read this router.",
                "checkedAt": checked_at,
                "interfaces": [],
            }
        password = None
        try:
            password = routeros_api.open_password(row["api_secret"])
            live = (
                routeros_api.read_router_ports(row["tunnel_ip"], password)
                if ports_only
                else routeros_api.read_router(row["tunnel_ip"], password)
            )
        except routeros_api.RouterError as error:
            message = str(error)
            if message == "The management tunnel did not answer.":
                # One failed read is a blip, not an outage — the debounced
                # probes own the health event and the push notification.
                if _probe_failed(device_id):
                    _record_tunnel_down(cursor, client_id, device_id)
                if os.environ.get("ISP_ENV", "development") != "production" and password == routeros_api.DEV_PASSWORD:
                    live = routeros_api.sample_router(row["name"])
                    live["apiReady"] = True
                    live["name"] = row["name"]
                    live["checkedAt"] = checked_at
                    live["message"] = "No router is connected. Showing a development sample."
                    if ports_only:
                        live.pop("health", None)
                    else:
                        live["health"] = routeros_api.sample_health()
                        live["usage"] = self.sync_mikrotik_usage(
                            cursor,
                            client_id,
                            device_id,
                            live.get("interfaces") or [],
                            router_name=row["name"],
                        )
                    return live
                if ports_only:
                    return {
                        "reachable": False,
                        "apiReady": True,
                        "name": row["name"],
                        "message": message,
                        "checkedAt": checked_at,
                        "interfaces": [],
                    }
                health = self.sync_router_health(cursor, client_id, device_id, [])
                return {
                    "reachable": False,
                    "apiReady": True,
                    "name": row["name"],
                    "message": message,
                    "checkedAt": checked_at,
                    "interfaces": [],
                    "health": health,
                }
            return {
                "reachable": False,
                "apiReady": True,
                "name": row["name"],
                "message": message,
                "checkedAt": checked_at,
                "interfaces": [],
            }
        version = (live.get("version") or "")[:20] or None
        if ports_only:
            cursor.execute(
                """
                UPDATE isp_mikrotik_devices
                SET tunnel_status = 'up', last_seen_at = CURRENT_TIMESTAMP, last_api_at = CURRENT_TIMESTAMP
                WHERE id = %s AND client_id = %s
                """,
                (device_id, client_id),
            )
        else:
            cursor.execute(
                """
                UPDATE isp_mikrotik_devices
                SET tunnel_status = 'up', last_seen_at = CURRENT_TIMESTAMP, last_api_at = CURRENT_TIMESTAMP,
                    routeros_version = COALESCE(%s, routeros_version)
                WHERE id = %s AND client_id = %s
                """,
                (version, device_id, client_id),
            )
        routeros_api.label_port_roles(live.get("interfaces"), self.read_port_plan(row))
        live["apiReady"] = True
        live["name"] = row["name"]
        live["site"] = row.get("site") or ""
        live["checkedAt"] = checked_at
        live["message"] = "This router answered over the management tunnel."
        if not ports_only:
            observations = [("Management tunnel", None)]
            for item in live.get("interfaces") or []:
                observations.append((item.get("name") or "interface", routeros_api.interface_outage(item)))
            live["health"] = self.sync_router_health(cursor, client_id, device_id, observations)
            live["usage"] = self.sync_mikrotik_usage(
                cursor,
                client_id,
                device_id,
                live.get("interfaces") or [],
                router_name=row["name"],
            )
        return live

    def setup_mikrotik(self, cursor, device_id, token):
        client_id = self.require_client(cursor, token)
        cursor.execute(
            "SELECT * FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
            (device_id, client_id),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That router was not found.")
        if not rate_ok(("router-read", device_id), *RATE_RULES["router-read"]):
            raise ApiError(429, "That router is being polled too quickly. Wait a moment.")
        checked_at = datetime.now().isoformat(sep=" ", timespec="seconds")
        empty = {
            "reachable": False,
            "apiReady": bool(row.get("api_secret")),
            "identity": row["name"],
            "dns": "",
            "ntpEnabled": None,
            "services": [],
            "users": [],
            "wifi": [],
            "managementUser": routeros_api.API_USER,
            "managementPassword": "",
            "checkedAt": checked_at,
        }
        if not row.get("api_secret"):
            empty["message"] = "Save the API password from the WinBox script to read this router."
            return empty
        password = ""
        try:
            password = routeros_api.open_password(row["api_secret"])
            setup = routeros_api.read_setup(row["tunnel_ip"], password)
        except routeros_api.RouterError as error:
            message = str(error)
            if message == "The management tunnel did not answer." and os.environ.get("ISP_ENV", "development") != "production" and password == routeros_api.DEV_PASSWORD:
                setup = routeros_api.sample_setup(row["name"])
                setup["apiReady"] = True
                setup["managementUser"] = routeros_api.API_USER
                setup["managementPassword"] = password
                setup["checkedAt"] = checked_at
                setup["message"] = "No router is connected. Showing a development sample."
                return setup
            empty["message"] = message
            empty["managementPassword"] = password
            return empty
        setup["apiReady"] = True
        setup["managementUser"] = routeros_api.API_USER
        setup["managementPassword"] = password
        setup["checkedAt"] = checked_at
        setup["message"] = "These details were read from the router."
        return setup

    def sync_router_health(self, cursor, client_id, device_id, observations):
        for subject, reason in observations:
            subject = str(subject or "router")[:80]
            cursor.execute(
                """
                SELECT id FROM isp_mikrotik_health_events
                WHERE client_id = %s AND device_id = %s AND subject = %s AND ended_at IS NULL
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (client_id, device_id, subject),
            )
            open_event = cursor.fetchone()
            if reason and not open_event:
                cursor.execute(
                    """
                    INSERT INTO isp_mikrotik_health_events (id, client_id, device_id, subject, reason, started_at)
                    VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    """,
                    (str(uuid.uuid4()), client_id, device_id, subject, str(reason)[:160]),
                )
                notify_push_now()
            elif reason is None and open_event:
                cursor.execute(
                    "UPDATE isp_mikrotik_health_events SET ended_at = CURRENT_TIMESTAMP WHERE id = %s",
                    (open_event["id"],),
                )
        cursor.execute(
            """
            SELECT subject, reason, started_at, ended_at
            FROM isp_mikrotik_health_events
            WHERE client_id = %s AND device_id = %s
            ORDER BY started_at DESC
            LIMIT 12
            """,
            (client_id, device_id),
        )
        now = datetime.now()
        drops = []
        for event in cursor.fetchall():
            ended = event["ended_at"]
            started = event["started_at"]
            drops.append(
                {
                    "subject": event["subject"],
                    "reason": event["reason"],
                    "startedAt": started.isoformat(sep=" ", timespec="seconds"),
                    "endedAt": ended.isoformat(sep=" ", timespec="seconds") if ended else None,
                    "duration": routeros_api.duration_label(started, ended, now),
                    "open": ended is None,
                }
            )
        spans = self.health_spans(cursor, client_id, device_id, now - timedelta(hours=1))
        return {"drops": drops, "trend": routeros_api.trend_series(spans, now, "live")}

    def health_spans(self, cursor, client_id, device_id, since):
        cursor.execute(
            """
            SELECT started_at, ended_at
            FROM isp_mikrotik_health_events
            WHERE client_id = %s AND device_id = %s AND started_at >= %s
            ORDER BY started_at DESC
            LIMIT 400
            """,
            (client_id, device_id, since),
        )
        rows = list(cursor.fetchall())
        cursor.execute(
            """
            SELECT started_at, ended_at
            FROM isp_mikrotik_health_events
            WHERE client_id = %s AND device_id = %s AND ended_at IS NULL AND started_at < %s
            LIMIT 20
            """,
            (client_id, device_id, since),
        )
        rows.extend(cursor.fetchall())
        return [(event["started_at"], event["ended_at"]) for event in rows]

    def router_health_trend(self, cursor, device_id, token, scale):
        client_id = self.require_client(cursor, token)
        self.mikrotik_row(cursor, device_id, client_id)
        if scale not in routeros_api.TREND_SCALES:
            scale = "live"
        now = datetime.now().replace(microsecond=0)
        spans = self.health_spans(cursor, client_id, device_id, routeros_api.trend_since(scale, now))
        return routeros_api.trend_series(spans, now, scale)

    def require_communication_client(self, cursor, token):
        client_id = session_account_id(cursor, token, "client")
        if not client_id:
            raise ApiError(401, "Sign in to the ISP client account before managing communication settings.")
        if not approved_account(cursor, "isp_clients", client_id):
            raise ApiError(403, "That account is still waiting for approval.")
        return client_id

    def communication_rows(self, cursor, client_id):
        cursor.execute(
            """
            SELECT channel, endpoint, sender, api_key, details
            FROM isp_communication_settings
            WHERE client_id = %s
            """,
            (client_id,),
        )
        return {row["channel"]: row for row in cursor.fetchall()}

    def communication_modes(self, cursor, client_id):
        cursor.execute(
            "SELECT channel, mode FROM isp_communication_preferences WHERE client_id = %s",
            (client_id,),
        )
        return {row["channel"]: row["mode"] for row in cursor.fetchall()}

    def read_communications(self, cursor, token):
        client_id = self.require_communication_client(cursor, token)
        rows = self.communication_rows(cursor, client_id)
        shared = self.company_communication_rows(cursor)
        modes = self.communication_modes(cursor, client_id)
        return {
            channel: {
                "mode": modes.get(channel) or "own",
                "own": public_communication(rows.get(channel)),
                "company": public_communication(shared.get(channel)),
            }
            for channel in ("sms", "whatsapp", "email")
        }

    def save_communication(self, cursor, payload, token):
        client_id = self.require_communication_client(cursor, token)
        channel = str(payload.get("channel", "")).strip()
        if channel not in {"sms", "whatsapp", "email"}:
            raise ApiError(400, "Choose the SMS, WhatsApp, or email API.")
        mode = str(payload.get("mode", "")).strip() or "own"
        if mode not in {"own", "company"}:
            raise ApiError(400, "Choose your own API or the company API.")
        if mode == "own":
            rows = self.communication_rows(cursor, client_id)
            fields = clean_communication(payload, rows.get(channel))
            cursor.execute(
                """
                INSERT INTO isp_communication_settings (client_id, channel, endpoint, sender, api_key, details)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                  endpoint = VALUES(endpoint),
                  sender = VALUES(sender),
                  api_key = VALUES(api_key),
                  details = VALUES(details)
                """,
                (client_id, fields["channel"], fields["endpoint"], fields["sender"], seal_secret(open_secret(fields["api_key"])), fields["details"]),
            )
        cursor.execute(
            """
            INSERT INTO isp_communication_preferences (client_id, channel, mode)
            VALUES (%s, %s, %s)
            ON DUPLICATE KEY UPDATE mode = VALUES(mode)
            """,
            (client_id, channel, mode),
        )
        return self.read_communications(cursor, token)

    def test_communication(self, cursor, payload, token):
        client_id = self.require_communication_client(cursor, token)
        channel = str(payload.get("channel", "")).strip()
        if channel not in {"sms", "whatsapp", "email"}:
            raise ApiError(400, "Choose the SMS, WhatsApp, or email API.")
        source = str(payload.get("source", "")).strip()
        if source not in {"own", "company"}:
            raise ApiError(400, "Choose your own API or the company API.")
        if source == "company":
            row = self.company_communication_rows(cursor).get(channel)
        else:
            row = self.communication_rows(cursor, client_id).get(channel)
        # Probe the saved endpoint only — an arbitrary URL here would make the
        # server an unauthenticated network-reachability oracle.
        return probe_communication(channel, row)

    def communication_status(self, cursor, token):
        client_id = self.require_communication_client(cursor, token)
        channels = self.read_communications(cursor, token)
        cursor.execute(
            """
            SELECT id, channel, source, recipient, subject, detail, ok, reason,
                   employee, client, created_at
            FROM isp_communication_dispatches
            WHERE client_id = %s
            ORDER BY created_at DESC
            LIMIT 100
            """,
            (client_id,),
        )
        dispatches = [
            {
                "id": row["id"],
                "channel": row["channel"],
                "source": row["source"],
                "recipient": row["recipient"],
                "subject": row["subject"],
                "detail": row["detail"],
                "ok": bool(row["ok"]),
                "reason": row["reason"],
                "employee": row["employee"],
                "client": row["client"],
                "at": stamp(row["created_at"]),
            }
            for row in cursor.fetchall()
        ]
        tag_dispatch_recipients(cursor, client_id, dispatches)
        cursor.execute(
            """
            SELECT id, channel, service, subject, message, recipient_count, scheduled_at, status
            FROM isp_scheduled_messages
            WHERE client_id = %s AND status IN ('pending', 'sending')
            ORDER BY scheduled_at
            LIMIT 20
            """,
            (client_id,),
        )
        scheduled = [
            {
                "id": row["id"],
                "channel": row["channel"],
                "service": row["service"],
                "subject": row["subject"],
                "message": row["message"],
                "recipients": int(row["recipient_count"] or 0),
                "at": stamp(row["scheduled_at"]),
                "sending": row["status"] == "sending",
            }
            for row in cursor.fetchall()
        ]
        return {"channels": channels, "dispatches": dispatches, "scheduled": scheduled}

    def failed_dispatch_row(self, cursor, dispatch_id, client_id=None, source=None):
        dispatch_id = str(dispatch_id or "").strip()
        if not dispatch_id:
            raise ApiError(400, "Choose the failed notification to resend.")
        clauses = ["id = %s"]
        params = [dispatch_id]
        if client_id:
            clauses.append("client_id = %s")
            params.append(client_id)
        if source:
            clauses.append("source = %s")
            params.append(source)
        cursor.execute(
            f"""
            SELECT id, client_id, channel, recipient, subject, detail, ok, employee, client, ref
            FROM isp_communication_dispatches
            WHERE {" AND ".join(clauses)}
            """,
            params,
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That notification was not found.")
        if row["ok"]:
            raise ApiError(400, "Only failed notifications can be resent.")
        if row["channel"] not in {"sms", "whatsapp", "email"}:
            raise ApiError(400, "Only SMS, WhatsApp, and email notifications can be resent.")
        return row

    @staticmethod
    def deliver_dispatch(channel, row, dispatch):
        if channel == "sms":
            return send_sms(row, dispatch["recipient"], dispatch["detail"])
        if channel == "whatsapp":
            return send_whatsapp(row, dispatch["recipient"], dispatch["detail"])
        return send_email(row, dispatch["recipient"], dispatch["subject"], dispatch["detail"])

    def resend_communication(self, cursor, payload, token):
        client_id = self.require_communication_client(cursor, token)
        dispatch = self.failed_dispatch_row(cursor, payload.get("id"), client_id=client_id)
        channel = dispatch["channel"]
        mode, row = load_active_channel(cursor, client_id, channel)
        outcome = self.deliver_dispatch(channel, row, dispatch)
        log_communication_dispatch(
            cursor, client_id, channel, mode, dispatch["recipient"],
            f"Resend · {dispatch['subject']}", dispatch["detail"], outcome,
            employee=dispatch["employee"], client=dispatch["client"], ref=dispatch.get("ref"),
        )
        return {"resend": {"ok": bool(outcome.get("ok")), "reason": str(outcome.get("reason") or "")}}

    def require_advert_client(self, cursor, token):
        client_id = session_account_id(cursor, token, "client")
        if not client_id:
            raise ApiError(401, "Sign in to the ISP client account before managing adverts.")
        cursor.execute("SELECT status, adverts_enabled FROM isp_clients WHERE id = %s", (client_id,))
        account = cursor.fetchone()
        if not account or account["status"] != "approved":
            raise ApiError(403, "That account is still waiting for approval.")
        if not int(account["adverts_enabled"]):
            raise ApiError(403, "Advertising is not enabled for this account.")
        return client_id

    def isp_advert_row(self, cursor, client_id, advert_id):
        cursor.execute(
            "SELECT * FROM isp_client_adverts WHERE id = %s AND client_id = %s",
            (advert_id, client_id),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That partner advert was not found.")
        return row

    def read_adverts(self, cursor, token):
        client_id = self.require_advert_client(cursor, token)
        cursor.execute(
            "SELECT * FROM isp_client_adverts WHERE client_id = %s ORDER BY category, partner_name",
            (client_id,),
        )
        adverts = [public_advert(row) for row in cursor.fetchall()]
        cursor.execute(
            """
            SELECT c.*, o.enabled AS client_enabled
            FROM company_adverts c
            LEFT JOIN isp_client_advert_overrides o
              ON o.advert_id = c.id AND o.client_id = %s
            WHERE c.enabled = 1
            ORDER BY c.category, c.partner_name
            """,
            (client_id,),
        )
        defaults = []
        for row in cursor.fetchall():
            advert = public_advert(row)
            if row.get("client_enabled") is not None:
                advert["enabled"] = bool(row["client_enabled"])
            defaults.append(advert)
        return {"adverts": adverts, "defaultAdverts": defaults}

    def create_advert(self, cursor, payload, token):
        client_id = self.require_advert_client(cursor, token)
        fields = clean_advert(payload)
        advert_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO isp_client_adverts (id, client_id, partner_name, category, website, image_data_url)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (advert_id, client_id, fields["name"], fields["category"], fields["website"], fields["image"]),
        )
        return public_advert(self.isp_advert_row(cursor, client_id, advert_id))

    def change_advert(self, cursor, advert_path, payload, token):
        client_id = self.require_advert_client(cursor, token)
        if advert_path.startswith("default/"):
            return self.change_default_advert(cursor, advert_path.removeprefix("default/"), client_id)
        advert_id, _, action = advert_path.partition("/")
        self.isp_advert_row(cursor, client_id, advert_id)
        if action == "edit":
            fields = clean_advert(payload)
            cursor.execute(
                """
                UPDATE isp_client_adverts
                SET partner_name = %s, category = %s, website = %s, image_data_url = %s
                WHERE id = %s AND client_id = %s
                """,
                (fields["name"], fields["category"], fields["website"], fields["image"], advert_id, client_id),
            )
            return {"advert": public_advert(self.isp_advert_row(cursor, client_id, advert_id))}, None
        if action in ("enable", "disable"):
            cursor.execute(
                "UPDATE isp_client_adverts SET enabled = %s WHERE id = %s AND client_id = %s",
                (1 if action == "enable" else 0, advert_id, client_id),
            )
            return {"advert": public_advert(self.isp_advert_row(cursor, client_id, advert_id))}, None
        if action == "delete":
            cursor.execute(
                "DELETE FROM isp_client_adverts WHERE id = %s AND client_id = %s",
                (advert_id, client_id),
            )
            return {"ok": True}, None
        raise ApiError(404, "That account request was not found.")

    def change_default_advert(self, cursor, advert_path, client_id):
        advert_id, _, action = advert_path.partition("/")
        if action not in ("enable", "disable"):
            raise ApiError(404, "That account request was not found.")
        cursor.execute(
            "SELECT * FROM company_adverts WHERE id = %s AND enabled = 1",
            (advert_id,),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That partner advert was not found.")
        cursor.execute(
            """
            INSERT INTO isp_client_advert_overrides (client_id, advert_id, enabled)
            VALUES (%s, %s, %s)
            ON DUPLICATE KEY UPDATE enabled = VALUES(enabled)
            """,
            (client_id, advert_id, 1 if action == "enable" else 0),
        )
        advert = public_advert(row)
        advert["enabled"] = action == "enable"
        return {"advert": advert}, None

    def require_notification_client(self, cursor, token):
        client_id = session_account_id(cursor, token, "client")
        if not client_id:
            raise ApiError(401, "Sign in to the ISP client account before managing notification settings.")
        if not approved_account(cursor, "isp_clients", client_id):
            raise ApiError(403, "That account is still waiting for approval.")
        return client_id

    def isp_notification_row(self, cursor, client_id):
        cursor.execute("SELECT * FROM isp_notification_settings WHERE client_id = %s", (client_id,))
        return cursor.fetchone()

    def isp_client_notification_row(self, cursor, client_id):
        cursor.execute("SELECT * FROM isp_client_notification_settings WHERE client_id = %s", (client_id,))
        return cursor.fetchone()

    def isp_hotspot_notification_row(self, cursor, client_id):
        cursor.execute("SELECT * FROM isp_hotspot_notification_settings WHERE client_id = %s", (client_id,))
        return cursor.fetchone()

    def isp_employee_notification_rows(self, cursor, client_id):
        cursor.execute(
            "SELECT * FROM isp_employee_notification_settings WHERE client_id = %s",
            (client_id,),
        )
        return {row["role"]: row for row in cursor.fetchall()}

    def read_notifications(self, cursor, token):
        client_id = self.require_notification_client(cursor, token)
        settings_row = self.isp_notification_row(cursor, client_id) or {}
        return {
            "notifications": public_notification_settings(
                settings_row, ISP_NOTIFICATION_TOGGLES
            ),
            "notificationOptions": {
                "massDisconnect": {
                    "count": int(settings_row.get("mass_disconnect_count") or 5),
                    "windowMinutes": int(settings_row.get("mass_disconnect_minutes") or 5),
                }
            },
            "clientNotifications": public_notification_settings(
                self.isp_client_notification_row(cursor, client_id), ISP_CLIENT_NOTIFICATION_TOGGLES
            ),
            "hotspotNotifications": public_notification_settings(
                self.isp_hotspot_notification_row(cursor, client_id), ISP_HOTSPOT_NOTIFICATION_TOGGLES
            ),
            "employeeNotifications": {
                role: public_notification_settings(
                    self.isp_employee_notification_rows(cursor, client_id).get(role),
                    ISP_EMPLOYEE_NOTIFICATION_TOGGLES,
                )
                for role in CLIENT_STAFF_ROLE_LABELS
            },
            "notificationMessages": load_notification_messages(
                cursor, ISP_NOTIFICATION_DEFAULT_MESSAGES, client_id=client_id, audience="me"
            ),
            "clientNotificationMessages": load_notification_messages(
                cursor, ISP_CLIENT_NOTIFICATION_DEFAULT_MESSAGES, client_id=client_id, audience="client"
            ),
            "hotspotNotificationMessages": load_notification_messages(
                cursor, ISP_HOTSPOT_NOTIFICATION_DEFAULT_MESSAGES, client_id=client_id, audience="hotspot"
            ),
            "employeeNotificationMessages": load_notification_messages(
                cursor, ISP_EMPLOYEE_NOTIFICATION_DEFAULT_MESSAGES, client_id=client_id, audience="employee"
            ),
        }

    def save_notification_message(self, cursor, payload, token):
        client_id = self.require_notification_client(cursor, token)
        audience = str(payload.get("audience") or "").strip()
        key = str(payload.get("key") or "").strip()
        defaults = ISP_NOTIFICATION_MESSAGE_DEFAULTS.get(audience)
        if defaults is None:
            raise ApiError(400, "Choose the me, client, hotspot, or employee notification audience.")
        save_notification_message_row(
            cursor,
            key,
            payload.get("message"),
            defaults,
            client_id=client_id,
            audience=audience,
        )
        return self.read_notifications(cursor, token)

    def save_notifications(self, cursor, payload, token):
        client_id = self.require_notification_client(cursor, token)
        settings_row = self.isp_notification_row(cursor, client_id) or {}
        current = public_notification_settings(settings_row, ISP_NOTIFICATION_TOGGLES)
        submitted = payload.get("notifications") or {}
        fields = {key: 1 if bool(submitted.get(key, current[key])) else 0 for key in ISP_NOTIFICATION_TOGGLES}
        options = (payload.get("notificationOptions") or {}).get("massDisconnect") or {}
        mass_count = int(settings_row.get("mass_disconnect_count") or 5)
        mass_minutes = int(settings_row.get("mass_disconnect_minutes") or 5)
        if "count" in options:
            try:
                mass_count = int(options["count"])
            except (TypeError, ValueError):
                raise ApiError(400, "Choose how many client routers count as a mass disconnect.")
            if not 2 <= mass_count <= 500:
                raise ApiError(400, "Choose between 2 and 500 client routers for the mass disconnect alert.")
        if "windowMinutes" in options:
            try:
                mass_minutes = int(options["windowMinutes"])
            except (TypeError, ValueError):
                raise ApiError(400, "Choose the minutes window for the mass disconnect alert.")
            if not 1 <= mass_minutes <= 60:
                raise ApiError(400, "Choose a mass disconnect window between 1 and 60 minutes.")
        cursor.execute(
            """
            INSERT INTO isp_notification_settings (
              client_id, mikrotik_onboarded, mikrotik_unreachable, mikrotik_no_internet, client_cannot_surf,
              clients_moved, mass_disconnect, mass_disconnect_count, mass_disconnect_minutes,
              uplink_renewal_near, usage_limit_hit, subscription_ending, communications_failed,
              payments_failed, server_unreachable
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              mikrotik_onboarded = VALUES(mikrotik_onboarded),
              mikrotik_unreachable = VALUES(mikrotik_unreachable),
              mikrotik_no_internet = VALUES(mikrotik_no_internet),
              client_cannot_surf = VALUES(client_cannot_surf),
              clients_moved = VALUES(clients_moved),
              mass_disconnect = VALUES(mass_disconnect),
              mass_disconnect_count = VALUES(mass_disconnect_count),
              mass_disconnect_minutes = VALUES(mass_disconnect_minutes),
              uplink_renewal_near = VALUES(uplink_renewal_near),
              usage_limit_hit = VALUES(usage_limit_hit),
              subscription_ending = VALUES(subscription_ending),
              communications_failed = VALUES(communications_failed),
              payments_failed = VALUES(payments_failed),
              server_unreachable = VALUES(server_unreachable)
            """,
            (
                client_id,
                fields["mikrotikOnboarded"],
                fields["mikrotikUnreachable"],
                fields["mikrotikNoInternet"],
                fields["clientCannotSurf"],
                fields["clientsMoved"],
                fields["massDisconnect"],
                mass_count,
                mass_minutes,
                fields["uplinkRenewalNear"],
                fields["usageLimitHit"],
                fields["subscriptionEnding"],
                fields["communicationsFailed"],
                fields["paymentsFailed"],
                fields["serverUnreachable"],
            ),
        )
        if "clientNotifications" in payload:
            client_current = public_notification_settings(
                self.isp_client_notification_row(cursor, client_id), ISP_CLIENT_NOTIFICATION_TOGGLES
            )
            client_submitted = payload.get("clientNotifications") or {}
            client_fields = {
                key: 1 if bool(client_submitted.get(key, client_current[key])) else 0
                for key in ISP_CLIENT_NOTIFICATION_TOGGLES
            }
            cursor.execute(
                """
                INSERT INTO isp_client_notification_settings (
                  client_id, account_created, ticket_received, technician_assigned, ticket_updated,
                  ticket_resolved, ticket_failed,
                  subscription_ending, subscription_expired,
                  payment_received, account_activated, account_paused, access_adjusted, maintenance
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                  account_created = VALUES(account_created),
                  ticket_received = VALUES(ticket_received),
                  technician_assigned = VALUES(technician_assigned),
                  ticket_updated = VALUES(ticket_updated),
                  ticket_resolved = VALUES(ticket_resolved),
                  ticket_failed = VALUES(ticket_failed),
                  subscription_ending = VALUES(subscription_ending),
                  subscription_expired = VALUES(subscription_expired),
                  payment_received = VALUES(payment_received),
                  account_activated = VALUES(account_activated),
                  account_paused = VALUES(account_paused),
                  access_adjusted = VALUES(access_adjusted),
                  maintenance = VALUES(maintenance)
                """,
                (
                    client_id,
                    client_fields["accountCreated"],
                    client_fields["ticketReceived"],
                    client_fields["technicianAssigned"],
                    client_fields["ticketUpdated"],
                    client_fields["ticketResolved"],
                    client_fields["ticketFailed"],
                    client_fields["subscriptionEnding"],
                    client_fields["subscriptionExpired"],
                    client_fields["paymentReceived"],
                    client_fields["accountActivated"],
                    client_fields["accountPaused"],
                    client_fields["accessAdjusted"],
                    client_fields["maintenance"],
                ),
            )
        if "hotspotNotifications" in payload:
            hotspot_current = public_notification_settings(
                self.isp_hotspot_notification_row(cursor, client_id), ISP_HOTSPOT_NOTIFICATION_TOGGLES
            )
            hotspot_submitted = payload.get("hotspotNotifications") or {}
            hotspot_fields = {
                key: 1 if bool(hotspot_submitted.get(key, hotspot_current[key])) else 0
                for key in ISP_HOTSPOT_NOTIFICATION_TOGGLES
            }
            cursor.execute(
                """
                INSERT INTO isp_hotspot_notification_settings (
                  client_id, session_ending, session_expired, payment_received,
                  voucher_activated, maintenance
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                  session_ending = VALUES(session_ending),
                  session_expired = VALUES(session_expired),
                  payment_received = VALUES(payment_received),
                  voucher_activated = VALUES(voucher_activated),
                  maintenance = VALUES(maintenance)
                """,
                (
                    client_id,
                    hotspot_fields["sessionEnding"],
                    hotspot_fields["sessionExpired"],
                    hotspot_fields["paymentReceived"],
                    hotspot_fields["voucherActivated"],
                    hotspot_fields["maintenance"],
                ),
            )
        if "employeeNotifications" in payload:
            employee_rows = self.isp_employee_notification_rows(cursor, client_id)
            employee_submitted = payload.get("employeeNotifications") or {}
            for role in CLIENT_STAFF_ROLE_LABELS:
                role_current = public_notification_settings(
                    employee_rows.get(role), ISP_EMPLOYEE_NOTIFICATION_TOGGLES
                )
                role_submitted = employee_submitted.get(role) or {}
                employee_fields = {
                    key: 1 if bool(role_submitted.get(key, role_current[key])) else 0
                    for key in ISP_EMPLOYEE_NOTIFICATION_TOGGLES
                }
                cursor.execute(
                    """
                    INSERT INTO isp_employee_notification_settings (
                      client_id, role, ticket_assigned, ticket_updated, client_online,
                      client_cannot_surf, client_expired
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                      ticket_assigned = VALUES(ticket_assigned),
                      ticket_updated = VALUES(ticket_updated),
                      client_online = VALUES(client_online),
                      client_cannot_surf = VALUES(client_cannot_surf),
                      client_expired = VALUES(client_expired)
                    """,
                    (
                        client_id,
                        role,
                        employee_fields["ticketAssigned"],
                        employee_fields["ticketUpdated"],
                        employee_fields["clientOnline"],
                        employee_fields["clientCannotSurf"],
                        employee_fields["clientExpired"],
                    ),
                )
        return self.read_notifications(cursor, token)

    def active_sms_row(self, cursor, client_id):
        return load_active_sms(cursor, client_id)

    def _group_message_recipients(self, rows, id_key, name_fn, router_id_key="router_id", router_name_key="router_name"):
        groups = {}
        order = []
        for row in rows:
            router_id = row.get(router_id_key) or "none"
            if router_id not in groups:
                groups[router_id] = {
                    "id": str(router_id),
                    "name": row.get(router_name_key) or "No MikroTik",
                    "clients": [],
                }
                order.append(router_id)
            groups[router_id]["clients"].append(
                {
                    "id": row[id_key],
                    "name": name_fn(row),
                    "phone": row["phone"],
                }
            )
        return [groups[key] for key in order]

    def message_recipients(self, cursor, token):
        client_id = self.require_notification_client(cursor, token)
        cursor.execute(
            """
            SELECT s.id, s.first_name, s.last_name, s.phone, s.router_id,
                   COALESCE(d.name, 'No MikroTik') AS router_name
            FROM pppoe_subscribers s
            LEFT JOIN isp_mikrotik_devices d ON d.id = s.router_id AND d.client_id = s.client_id
            WHERE s.client_id = %s
              AND COALESCE(s.service, 'pppoe') = 'pppoe'
              AND s.phone IS NOT NULL
              AND s.phone <> ''
            ORDER BY router_name, s.first_name, s.last_name
            """,
            (client_id,),
        )
        pppoe_routers = self._group_message_recipients(
            cursor.fetchall(),
            "id",
            lambda row: f"{row['first_name']} {row['last_name']}".strip(),
        )
        # One SMS target per paying phone on each hotspot router — repeat
        # purchases for the same number must not create duplicate recipients.
        cursor.execute(
            """
            SELECT MIN(h.id) AS id, h.phone, h.device_id AS router_id,
                   COALESCE(d.name, 'No MikroTik') AS router_name
            FROM hotspot_purchases h
            LEFT JOIN isp_mikrotik_devices d ON d.id = h.device_id AND d.client_id = h.client_id
            WHERE h.client_id = %s
              AND COALESCE(h.deleted, 0) = 0
              AND h.phone IS NOT NULL
              AND h.phone <> ''
            GROUP BY h.device_id, h.phone, d.name
            ORDER BY router_name, h.phone
            """,
            (client_id,),
        )
        hotspot_routers = self._group_message_recipients(
            cursor.fetchall(),
            "id",
            lambda row: f"Hotspot {row['phone']}",
        )
        mode, sms = self.active_sms_row(cursor, client_id)
        details = communication_details((sms or {}).get("details"))
        channels = {}
        for channel in ("sms", "whatsapp", "email"):
            channel_mode, row = load_active_channel(cursor, client_id, channel)
            channel_details = communication_details((row or {}).get("details"))
            enabled = bool(channel_details.get("enabled", True))
            endpoint = bool((row or {}).get("endpoint"))
            sender = str((row or {}).get("sender") or "").strip()
            if channel == "email":
                ready = bool(row and enabled and endpoint and sender)
            else:
                ready = bool(row and enabled and endpoint and (row or {}).get("api_key"))
                if channel == "whatsapp":
                    ready = ready and bool(sender)
            channels[channel] = {
                "ready": ready,
                "mode": channel_mode,
                "sender": sender,
            }
        channels["sms"]["provider"] = clean_sms_provider(details.get("provider"), (sms or {}).get("endpoint"))
        return {
            "pppoe": {"routers": pppoe_routers},
            "hotspot": {"routers": hotspot_routers},
            "routers": pppoe_routers,
            "channels": channels,
            "sms": {
                "ready": bool(sms and details.get("enabled", True) and sms.get("endpoint") and sms.get("api_key")),
                "mode": mode,
                "provider": clean_sms_provider(details.get("provider"), (sms or {}).get("endpoint")),
                "sender": (sms or {}).get("sender") or "",
            },
        }

    def send_client_message(self, cursor, payload, token):
        client_id = self.require_notification_client(cursor, token)
        message = str(payload.get("message") or "").strip()
        if not message or len(message) > 640:
            raise ApiError(400, "Enter a message of up to 640 characters.")
        if any(ord(character) < 9 or ord(character) in {11, 12} or 14 <= ord(character) < 32 for character in message):
            raise ApiError(400, "The message contains characters that cannot be sent.")
        channel = str(payload.get("channel") or "sms").strip().lower()
        if channel not in {"sms", "whatsapp", "email"}:
            raise ApiError(400, "Choose SMS, WhatsApp, or email.")
        service = str(payload.get("service") or "pppoe").strip().lower()
        if service not in {"pppoe", "hotspot"}:
            raise ApiError(400, "Choose PPPoE or hotspot clients.")
        if service == "hotspot" and channel == "email":
            raise ApiError(400, "Hotspot clients cannot receive email — pick SMS or WhatsApp.")
        subject = str(payload.get("subject") or "").strip() or "A message from your ISP"
        raw_ids = payload.get("subscriberIds") or []
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ApiError(400, "Select at least one client to message.")
        if len(raw_ids) > 200:
            raise ApiError(400, "Send to at most 200 clients at a time.")
        ids = []
        seen = set()
        for item in raw_ids:
            value = str(item or "").strip()
            if value and value not in seen:
                seen.add(value)
                ids.append(value)
        scheduled_at = self._scheduled_send_time(payload.get("scheduledAt"))
        if scheduled_at:
            # Same channel gate as an immediate send — scheduling onto a
            # channel that cannot deliver fails here, not silently at send time.
            _mode, channel_row = load_active_channel(cursor, client_id, channel)
            labels = {"sms": "SMS", "whatsapp": "WhatsApp", "email": "email"}
            if not channel_row:
                raise ApiError(
                    400, f"Set up a {labels[channel]} gateway under Communications before scheduling."
                )
            details = communication_details(channel_row.get("details"))
            if details.get("enabled") is False:
                raise ApiError(400, f"Turn on the {labels[channel]} channel before scheduling.")
            message_id = str(uuid.uuid4())
            cursor.execute(
                """
                INSERT INTO isp_scheduled_messages
                  (id, client_id, channel, service, subject, message,
                   recipient_ids, recipient_count, scheduled_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    message_id, client_id, channel, service, subject, message,
                    json.dumps(ids), len(ids), scheduled_at,
                ),
            )
            return {
                "scheduled": {
                    "id": message_id,
                    "channel": channel,
                    "service": service,
                    "subject": subject,
                    "recipients": len(ids),
                    "at": scheduled_at.isoformat(sep=" "),
                }
            }
        return deliver_client_message(cursor, client_id, channel, service, subject, message, ids)

    @staticmethod
    def _scheduled_send_time(raw):
        text = str(raw or "").strip()
        if not text:
            return None
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ApiError(400, "Pick a valid date and time for the scheduled message.")
        if moment.tzinfo is not None:
            moment = moment.astimezone().replace(tzinfo=None)
        if moment <= datetime.now():
            raise ApiError(400, "Pick a time in the future for the scheduled message.")
        if moment > datetime.now() + timedelta(days=366):
            raise ApiError(400, "Schedule at most a year ahead.")
        return moment.replace(second=0, microsecond=0)

    def cancel_scheduled_message(self, cursor, payload, token):
        client_id = self.require_notification_client(cursor, token)
        message_id = str(payload.get("id") or "").strip()
        if not message_id:
            raise ApiError(400, "Choose the scheduled message to cancel.")
        cursor.execute(
            """
            UPDATE isp_scheduled_messages SET status = 'cancelled'
            WHERE id = %s AND client_id = %s AND status = 'pending'
            """,
            (message_id, client_id),
        )
        if cursor.rowcount == 0:
            raise ApiError(404, "That scheduled message was not found or already sent.")
        return {"cancelled": True}

    def notification_feed(self, cursor, token):
        client_id = self.require_notification_client(cursor, token)
        items = client_notification_items(cursor, client_id)
        cursor.execute(
            "SELECT item_id FROM isp_notification_reads WHERE client_id = %s",
            (client_id,),
        )
        read = {row["item_id"] for row in cursor.fetchall()}
        for item in items:
            item["read"] = item["id"] in read
        return {"notifications": items[:50]}

    def mark_notifications_read(self, cursor, payload, token):
        client_id = self.require_notification_client(cursor, token)
        if payload.get("all"):
            ids = [item["id"] for item in client_notification_items(cursor, client_id)]
        else:
            ids = [str(item or "")[:96] for item in (payload.get("itemIds") or []) if str(item or "")]
        for item_id in ids[:200]:
            cursor.execute(
                "INSERT IGNORE INTO isp_notification_reads (client_id, item_id) VALUES (%s, %s)",
                (client_id, item_id),
            )
        return self.notification_feed(cursor, token)

    def read_client_push(self, cursor, token):
        client_id = self.require_notification_client(cursor, token)
        public, _ = vapid_keys(cursor)
        cursor.execute(
            "SELECT COUNT(*) AS devices FROM isp_push_subscriptions WHERE client_id = %s",
            (client_id,),
        )
        return {
            "push": {
                "vapidPublicKey": public,
                "devices": int((cursor.fetchone() or {}).get("devices") or 0),
            }
        }

    def save_client_push_subscription(self, cursor, payload, token):
        client_id = self.require_notification_client(cursor, token)
        endpoint = str(payload.get("endpoint", "")).strip()
        keys = payload.get("keys") or {}
        p256dh = str(keys.get("p256dh", "")).strip()
        auth = str(keys.get("auth", "")).strip()
        if not endpoint.startswith("https://") or len(endpoint) > 500:
            raise ApiError(400, "The push subscription endpoint is not valid.")
        if not p256dh or len(p256dh) > 255 or not auth or len(auth) > 64:
            raise ApiError(400, "The push subscription keys are not valid.")
        cursor.execute(
            """
            INSERT INTO isp_push_subscriptions (endpoint, client_id, p256dh, auth, user_agent)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              client_id = VALUES(client_id),
              p256dh = VALUES(p256dh),
              auth = VALUES(auth),
              user_agent = VALUES(user_agent)
            """,
            (endpoint, client_id, p256dh, auth, str(payload.get("userAgent", ""))[:250]),
        )
        return self.read_client_push(cursor, token)

    def delete_client_push_subscription(self, cursor, payload, token):
        self.require_notification_client(cursor, token)
        endpoint = str(payload.get("endpoint", "")).strip()
        if endpoint:
            cursor.execute("DELETE FROM isp_push_subscriptions WHERE endpoint = %s", (endpoint,))
        return self.read_client_push(cursor, token)

    def test_client_push(self, cursor, payload, token):
        client_id = self.require_notification_client(cursor, token)
        endpoint = str(payload.get("endpoint", "")).strip()
        cursor.execute(
            "SELECT p256dh, auth FROM isp_push_subscriptions WHERE endpoint = %s AND client_id = %s",
            (endpoint, client_id),
        )
        sub = cursor.fetchone()
        if not sub:
            raise ApiError(404, "This gadget is not subscribed for sound alerts yet.")
        public, private = vapid_keys(cursor)
        message = json.dumps(
            {
                "title": "Test alert",
                "body": "Sound alerts are working on this device.",
                "tag": "test-alert",
                "url": "/account/settings/isp-notifications",
            }
        )
        code, detail = webpush.send_push(
            endpoint, sub["p256dh"], sub["auth"], message, public, private, push_contact(cursor)
        )
        if code in (404, 410):
            cursor.execute("DELETE FROM isp_push_subscriptions WHERE endpoint = %s", (endpoint,))
            raise ApiError(410, "This gadget's subscription expired — turn alerts off and on again.")
        if code is None or code >= 400:
            raise ApiError(502, f"The push service could not be reached ({detail or 'network error'}).")
        return {"test": {"connected": True, "reason": "The push service accepted the test alert."}}

    def require_company_client(self, cursor, token):
        client_id = session_account_id(cursor, token, "client")
        if not client_id:
            raise ApiError(401, "Sign in to the ISP client account before managing company details.")
        if not approved_account(cursor, "isp_clients", client_id):
            raise ApiError(403, "That account is still waiting for approval.")
        return client_id

    def read_company(self, cursor, token):
        client_id = self.require_company_client(cursor, token)
        cursor.execute(
            """
            SELECT company_name, email, phone, website, address, logo_data_url, updated_at
            FROM isp_company_settings
            WHERE client_id = %s
            """,
            (client_id,),
        )
        return {"company": public_company(cursor.fetchone())}

    def save_company(self, cursor, payload, token):
        client_id = self.require_company_client(cursor, token)
        fields = clean_company(payload)
        cursor.execute(
            """
            INSERT INTO isp_company_settings (client_id, company_name, email, phone, website, address, logo_data_url)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              company_name = VALUES(company_name),
              email = VALUES(email),
              phone = VALUES(phone),
              website = VALUES(website),
              address = VALUES(address),
              logo_data_url = VALUES(logo_data_url)
            """,
            (
                client_id,
                fields["name"],
                fields["email"],
                fields["phone"],
                fields["website"],
                fields["address"],
                fields["logo"],
            ),
        )
        return self.read_company(cursor, token)

    def require_payment_client(self, cursor, token):
        client_id = session_account_id(cursor, token, "client")
        if not client_id:
            raise ApiError(401, "Sign in to the ISP client account before managing payment settings.")
        if not approved_account(cursor, "isp_clients", client_id):
            raise ApiError(403, "That account is still waiting for approval.")
        return client_id

    def payment_rows(self, cursor, client_id):
        cursor.execute(
            """
            SELECT scope, environment, account_type, short_code, consumer_key, consumer_secret, passkey,
                   callback_url, confirmation_url, validation_url, initiator_name, security_credential, updated_at
            FROM isp_payment_settings
            WHERE client_id = %s
            """,
            (client_id,),
        )
        return {row["scope"]: row for row in cursor.fetchall()}

    def read_payments(self, cursor, token):
        client_id = self.require_payment_client(cursor, token)
        cursor.execute("SELECT mode FROM isp_payment_preferences WHERE client_id = %s", (client_id,))
        preference = cursor.fetchone()
        rows = self.payment_rows(cursor, client_id)
        owner_view = owner_session_view(cursor, token)
        return {
            "mode": preference["mode"] if preference else None,
            "own": public_payment(rows.get("own"), mask_urls=not owner_view),
            "company": public_payment(rows.get("company"), mask_urls=not owner_view),
            "c2b": isp_c2b.health(cursor, client_id, rows.get("own"), reveal_secret=owner_view),
        }

    def read_isp_c2b(self, cursor, token):
        client_id = self.require_payment_client(cursor, token)
        row = self.payment_rows(cursor, client_id).get("own")
        owner_view = owner_session_view(cursor, token)
        return {"c2b": isp_c2b.health(cursor, client_id, row, reveal_secret=owner_view)}

    def save_isp_c2b(self, cursor, payload, token):
        client_id = require_owner_client(cursor, token, "payment settings")
        enabled = bool(payload.get("enabled"))
        isp_c2b.set_enabled(cursor, client_id, enabled)
        row = self.payment_rows(cursor, client_id).get("own")
        return {"c2b": isp_c2b.health(cursor, client_id, row, reveal_secret=True)}

    def register_isp_c2b(self, cursor, token):
        client_id = require_owner_client(cursor, token, "payment settings")
        row = self.payment_rows(cursor, client_id).get("own")
        if not row:
            raise ApiError(400, "Save your Daraja Paybill credentials first.")
        connection = cursor.connection
        connection.autocommit(False)
        try:
            result, error = isp_c2b.register(cursor, client_id, row, open_secret)
            if error:
                connection.commit()
                raise ApiError(400, error)
            connection.commit()
        except ApiError:
            raise
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.autocommit(True)
        return result

    def rotate_isp_c2b_secret(self, cursor, token):
        client_id = require_owner_client(cursor, token, "payment settings")
        if not isp_c2b.rotate_secret(cursor, client_id):
            raise ApiError(400, "Enable manual Paybill recognition first.")
        row = self.payment_rows(cursor, client_id).get("own")
        return {"c2b": isp_c2b.health(cursor, client_id, row, reveal_secret=True)}

    def retry_isp_c2b_payment(self, cursor, payload, token):
        client_id = require_owner_client(cursor, token, "payment settings")
        connection = cursor.connection
        connection.autocommit(False)
        try:
            result, error = isp_c2b.retry_credit(
                cursor, client_id, str(payload.get("paymentId") or "")
            )
            if error:
                connection.commit()
                raise ApiError(400, error)
            connection.commit()
        except ApiError:
            raise
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.autocommit(True)
        return {"payment": result}

    def save_payments(self, cursor, payload, token):
        client_id = require_owner_client(cursor, token, "payment settings")
        mode = str(payload.get("mode", "")).strip()
        if mode not in {"own", "company"}:
            raise ApiError(400, "Choose your Daraja API or the company payment settings.")
        rows = self.payment_rows(cursor, client_id)
        fields = clean_daraja(payload.get(mode) or {}, rows.get(mode))
        cursor.execute(
            """
            INSERT INTO isp_payment_settings (
              client_id, scope, environment, account_type, short_code, consumer_key, consumer_secret, passkey,
              callback_url, confirmation_url, validation_url, initiator_name, security_credential
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              environment = VALUES(environment),
              account_type = VALUES(account_type),
              short_code = VALUES(short_code),
              consumer_key = VALUES(consumer_key),
              consumer_secret = VALUES(consumer_secret),
              passkey = VALUES(passkey),
              callback_url = VALUES(callback_url),
              confirmation_url = VALUES(confirmation_url),
              validation_url = VALUES(validation_url),
              initiator_name = VALUES(initiator_name),
              security_credential = VALUES(security_credential)
            """,
            (
                client_id,
                mode,
                fields["environment"],
                fields["account_type"],
                fields["short_code"],
                fields["consumer_key"],
                seal_secret(open_secret(fields["consumer_secret"])),
                seal_secret(open_secret(fields["passkey"])),
                fields["callback_url"],
                fields["confirmation_url"],
                fields["validation_url"],
                fields["initiator_name"],
                seal_secret(open_secret(fields["security_credential"])),
            ),
        )
        cursor.execute(
            """
            INSERT INTO isp_payment_preferences (client_id, mode) VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE mode = VALUES(mode)
            """,
            (client_id, mode),
        )
        # Credentials saved through this page are the ISP's own stored rows —
        # keep gateway_mode on own_daraja so the portal keeps collecting with
        # them exactly as before. A company_gateway opt-in is never downgraded
        # here; it changes only through the payout settings flow.
        cursor.execute(
            """
            INSERT INTO isp_payout_settings (client_id, gateway_mode) VALUES (%s, 'own_daraja')
            ON DUPLICATE KEY UPDATE
              gateway_mode = IF(gateway_mode = 'company_gateway', gateway_mode, 'own_daraja')
            """,
            (client_id,),
        )
        # An armed own-shortcode keeps its STK callback on the per-ISP
        # endpoint — a re-save must not strand it on a stale pasted URL.
        isp_c2b.sync_stk_url(cursor, client_id)
        return self.read_payments(cursor, token)

    def test_payments(self, cursor, payload, token):
        client_id = self.require_payment_client(cursor, token)
        mode = str(payload.get("mode", "")).strip()
        if mode not in {"own", "company"}:
            raise ApiError(400, "Choose your Daraja API or the company payment settings.")
        row = self.payment_rows(cursor, client_id).get(mode) or {}
        submitted = payload.get(mode) or {}

        def field(name, column):
            text = str(submitted.get(name) or "").strip()
            if text and not text.startswith("••••"):
                return text
            return str(row.get(column) or "")

        environment = str(submitted.get("environment") or "").strip()
        if environment not in {"sandbox", "live"}:
            environment = str(row.get("environment") or "")
        if environment not in {"sandbox", "live"}:
            return {"connected": False, "reason": "Choose whether these are sandbox or live credentials."}
        key = field("consumerKey", "consumer_key")
        secret = open_secret(field("consumerSecret", "consumer_secret"))
        if not key or not secret:
            return {"connected": False, "reason": "Enter the consumer key and secret, or save the Daraja details first."}
        return daraja_oauth_probe(environment, key, secret)

    def require_package_client(self, cursor, token):
        client_id = session_account_id(cursor, token, "client")
        if not client_id:
            raise ApiError(401, "Sign in to the ISP client account before managing packages.")
        if not approved_account(cursor, "isp_clients", client_id):
            raise ApiError(403, "That account is still waiting for approval.")
        return client_id

    def public_package_routers(self, cursor, client_id):
        if client_id:
            cursor.execute(
                """
                SELECT d.id, d.name, d.site, c.first_name, c.last_name
                FROM isp_mikrotik_devices d
                JOIN isp_clients c ON c.id = d.client_id
                WHERE d.client_id = %s
                ORDER BY d.name
                """,
                (client_id,),
            )
        else:
            cursor.execute(
                """
                SELECT d.id, d.name, d.site, c.first_name, c.last_name
                FROM isp_mikrotik_devices d
                JOIN isp_clients c ON c.id = d.client_id
                ORDER BY c.first_name, c.last_name, d.name
                """
            )
        routers = []
        for row in cursor.fetchall():
            routers.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "site": row["site"],
                    "clientName": f"{row['first_name']} {row['last_name']}".strip(),
                }
            )
        return routers

    def package_router_ids(self, cursor, client_id, payload, message):
        allowed = {item["id"] for item in self.public_package_routers(cursor, client_id)}
        return json.dumps(clean_router_ids(payload.get("routers"), allowed, message))

    def package_row(self, cursor, package_id, client_id):
        cursor.execute(
            f"""
            SELECT {ISP_PACKAGE_COLUMNS}
            FROM isp_packages
            WHERE id = %s AND client_id = %s
            """,
            (package_id, client_id),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That package was not found.")
        return row

    def list_packages(self, cursor, token):
        client_id = self.require_package_client(cursor, token)
        cursor.execute(
            f"""
            SELECT {ISP_PACKAGE_COLUMNS}
            FROM isp_packages
            WHERE client_id = %s
            ORDER BY name
            """,
            (client_id,),
        )
        return [public_package(row) for row in cursor.fetchall()]

    def create_package(self, cursor, payload, token):
        client_id = self.require_package_client(cursor, token)
        fields = clean_package_fields(payload)
        if fields["status"] == "suspended":
            raise ApiError(400, "Choose draft, active, or archived.")
        image = optional_package_image(payload.get("imageDataUrl"))
        routers = self.package_router_ids(cursor, client_id, payload, "Select routers linked to your account.")
        cursor.execute(
            "SELECT id FROM isp_packages WHERE client_id = %s AND name = %s",
            (client_id, fields["name"]),
        )
        if cursor.fetchone():
            raise ApiError(409, "A package with that name is already registered.")
        package_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO isp_packages (
              id, client_id, name, service_type, link_kind, price, billing_model, download_mbps, upload_mbps,
              burst_enabled, burst_time_seconds,
              validity_amount, validity_unit,
              data_allowance_amount, data_allowance_unit, data_allowance_action,
              data_throttle_download, data_throttle_upload, data_reset_amount, data_reset_unit,
              fair_use_amount, fair_use_unit, fair_use_policy, fair_use_action,
              fair_throttle_download, fair_throttle_upload, fair_reset_amount, fair_reset_unit,
              simultaneous_devices, extra_device_price, extra_period_price, grace_amount, grace_unit,
              status, availability_routers, image_data_url
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s, %s, %s,
              %s, %s,
              %s, %s,
              %s, %s, %s,
              %s, %s, %s, %s,
              %s, %s, %s, %s,
              %s, %s, %s, %s,
              %s, %s, %s, %s, %s,
              %s, %s, %s
            )
            """,
            (
                package_id,
                client_id,
                fields["name"],
                fields["service_type"],
                fields["link_kind"],
                fields["price"],
                fields["billing_model"],
                fields["download"],
                fields["upload"],
                fields["burst_enabled"],
                fields["burst_seconds"],
                fields["validity_amount"],
                fields["validity_unit"],
                fields["data_amount"],
                fields["data_unit"],
                fields["data_action"],
                fields["data_down"],
                fields["data_up"],
                fields["data_reset_amount"],
                fields["data_reset_unit"],
                fields["fair_amount"],
                fields["fair_unit"],
                fields["fair_policy"] or None,
                fields["fair_action"],
                fields["fair_down"],
                fields["fair_up"],
                fields["fair_reset_amount"],
                fields["fair_reset_unit"],
                fields["devices"],
                fields["extra_device"],
                fields["extra_period"],
                fields["grace_amount"],
                fields["grace_unit"],
                fields["status"],
                routers,
                image or None,
            ),
        )
        return public_package(self.package_row(cursor, package_id, client_id))

    def change_package(self, cursor, package_path, payload, token):
        client_id = self.require_package_client(cursor, token)
        package_id, _, action = package_path.partition("/")
        row = self.package_row(cursor, package_id, client_id)
        if action == "edit":
            fields = clean_package_fields(payload)
            if fields["status"] == "suspended" and row["status"] != "suspended":
                raise ApiError(400, "Choose draft, active, or archived.")
            image = optional_package_image(payload.get("imageDataUrl"))
            routers = self.package_router_ids(cursor, client_id, payload, "Select routers linked to your account.")
            cursor.execute(
                "SELECT id FROM isp_packages WHERE client_id = %s AND name = %s AND id <> %s",
                (client_id, fields["name"], package_id),
            )
            if cursor.fetchone():
                raise ApiError(409, "A package with that name is already registered.")
            cursor.execute(
                """
                UPDATE isp_packages
                SET name = %s, service_type = %s, link_kind = %s, price = %s, billing_model = %s,
                    download_mbps = %s, upload_mbps = %s, burst_enabled = %s, burst_time_seconds = %s,
                    validity_amount = %s, validity_unit = %s,
                    data_allowance_amount = %s, data_allowance_unit = %s, data_allowance_action = %s,
                    data_throttle_download = %s, data_throttle_upload = %s,
                    data_reset_amount = %s, data_reset_unit = %s,
                    fair_use_amount = %s, fair_use_unit = %s, fair_use_policy = %s, fair_use_action = %s,
                    fair_throttle_download = %s, fair_throttle_upload = %s,
                    fair_reset_amount = %s, fair_reset_unit = %s,
                    simultaneous_devices = %s, extra_device_price = %s, extra_period_price = %s,
                    grace_amount = %s, grace_unit = %s,
                    status = %s, availability_routers = %s, image_data_url = %s, customized = 1
                WHERE id = %s AND client_id = %s
                """,
                (
                    fields["name"],
                    fields["service_type"],
                    fields["link_kind"],
                    fields["price"],
                    fields["billing_model"],
                    fields["download"],
                    fields["upload"],
                    fields["burst_enabled"],
                    fields["burst_seconds"],
                    fields["validity_amount"],
                    fields["validity_unit"],
                    fields["data_amount"],
                    fields["data_unit"],
                    fields["data_action"],
                    fields["data_down"],
                    fields["data_up"],
                    fields["data_reset_amount"],
                    fields["data_reset_unit"],
                    fields["fair_amount"],
                    fields["fair_unit"],
                    fields["fair_policy"] or None,
                    fields["fair_action"],
                    fields["fair_down"],
                    fields["fair_up"],
                    fields["fair_reset_amount"],
                    fields["fair_reset_unit"],
                    fields["devices"],
                    fields["extra_device"],
                    fields["extra_period"],
                    fields["grace_amount"],
                    fields["grace_unit"],
                    fields["status"],
                    routers,
                    image or None,
                    package_id,
                    client_id,
                ),
            )
            cursor.execute(
                "UPDATE pppoe_subscriptions SET price = %s WHERE package_id = %s",
                (fields["price"], package_id),
            )
            return {"package": public_package(self.package_row(cursor, package_id, client_id))}, None
        if action == "suspend":
            if row["status"] == "suspended":
                raise ApiError(400, "That package is already suspended.")
            cursor.execute(
                "UPDATE isp_packages SET status = 'suspended', customized = 1 WHERE id = %s AND client_id = %s",
                (package_id, client_id),
            )
            return {"package": public_package(self.package_row(cursor, package_id, client_id))}, None
        if action == "unsuspend":
            if row["status"] == "active":
                raise ApiError(400, "That package is already active.")
            cursor.execute(
                "UPDATE isp_packages SET status = 'active', customized = 1 WHERE id = %s AND client_id = %s",
                (package_id, client_id),
            )
            return {"package": public_package(self.package_row(cursor, package_id, client_id))}, None
        if action == "delete":
            cursor.execute("SELECT id FROM pppoe_subscribers WHERE package_id = %s LIMIT 1", (package_id,))
            if cursor.fetchone():
                raise ApiError(400, "That package is assigned to a PPPoE client.")
            cursor.execute("DELETE FROM isp_packages WHERE id = %s AND client_id = %s", (package_id, client_id))
            return {"ok": True}, None
        raise ApiError(404, "That account request was not found.")

    def require_company_employee(self, cursor, token, subject="company packages", write=False):
        employee_id = session_account_id(cursor, token, "employee")
        if not employee_id:
            raise ApiError(401, f"Sign in to the employee account before managing {subject}.")
        cursor.execute("SELECT status, role FROM isp_employees WHERE id = %s", (employee_id,))
        employee = cursor.fetchone()
        if not employee or employee["status"] != "approved":
            raise ApiError(403, f"An approved employee account is required to manage {subject}.")
        if write and (employee["role"] or "") not in ("director", "supervisor", "it-support"):
            raise ApiError(403, f"A director, supervisor or IT-support role is required to change {subject}.")
        return employee_id

    def company_daraja_row(self, cursor):
        cursor.execute(
            """
            SELECT environment, account_type, short_code, consumer_key, consumer_secret, passkey,
                   initiator_name, initiator_password_enc, payout_shortcode, certificate, updated_at
            FROM company_daraja_settings
            WHERE id = 1
            """
        )
        return cursor.fetchone()

    def company_other_gateway_row(self, cursor):
        cursor.execute(
            """
            SELECT provider, environment, endpoint, public_key, secret_key
            FROM company_other_gateway
            WHERE id = 1
            """
        )
        return cursor.fetchone()

    def read_company_payments(self, cursor, token):
        require_director(cursor, token, "company payments")
        # Learning the public base is deliberately director-only: a
        # lower-privileged session must never steer callback URLs — and the
        # callback secret they carry — toward a forged Host.
        gateway_store.remember_public_base(cursor, self.learned_public_base())
        daraja_row = self.company_daraja_row(cursor)
        daraja = public_payment(daraja_row)
        base = gateway_store.public_base(cursor)
        if daraja is not None:
            # The callback secret is shown only here — the only endpoint a
            # director can reach — never on any other settings read.
            secret = gateway_store.ensure_callback_secret(cursor)
            prefix = f"{base}/api/daraja/{secret}" if base else ""
            daraja["callbackSecret"] = secret
            daraja["callbackBase"] = base
            daraja["callbackBaseSource"] = (
                "environment"
                if (os.environ.get("ISP_GATEWAY_PUBLIC_URL") or "").strip()
                else "learned" if base else ""
            )
            daraja["callbackUrls"] = {
                name: f"{prefix}/{path}" if prefix else ""
                for name, path in (
                    ("stk", "stk"),
                    ("c2bValidation", "c2b/validation"),
                    ("c2bConfirmation", "c2b/confirmation"),
                    ("b2cResult", "b2c/result"),
                    ("b2cTimeout", "b2c/timeout"),
                    ("b2bResult", "b2b/result"),
                    ("b2bTimeout", "b2b/timeout"),
                    ("accountBalance", "account-balance"),
                )
            }
            daraja["certificateSource"] = (
                "saved"
                if (daraja_row or {}).get("certificate")
                else "environment"
                if env_certificate((daraja_row or {}).get("environment"))
                else "builtin"
            )
        return {
            "daraja": daraja,
            "other": public_other_gateway(self.company_other_gateway_row(cursor)),
            "checklist": daraja_checklist(daraja_row or {}, base),
            "c2b": gateway_store.c2b_health(cursor),
        }

    def save_company_payments(self, cursor, payload, token):
        require_director(cursor, token, "company payments")
        gateway = str(payload.get("gateway", "")).strip()
        if gateway == "daraja":
            import daraja_client

            previous = self.company_daraja_row(cursor)
            fields = clean_daraja(payload.get("daraja") or {}, previous)
            daraja = payload.get("daraja") or {}
            initiator_name = optional_text(
                daraja.get("initiatorName"), "Enter the Daraja initiator name.", 60
            )
            initiator_password = keep_optional_secret(
                daraja.get("initiatorPassword"),
                (previous or {}).get("initiator_password_enc"),
                "Enter the Daraja initiator password.",
                8,
                255,
            )
            payout_shortcode = str(daraja.get("payoutShortcode") or "").strip()
            if payout_shortcode:
                try:
                    payout_shortcode = daraja_client.validate_shortcode(
                        payout_shortcode, "payout shortcode"
                    )
                except daraja_client.DarajaError as error:
                    raise ApiError(400, str(error))
            certificate = (
                ""
                if daraja.get("certificateReset")
                else clean_certificate(
                    daraja.get("certificate"), (previous or {}).get("certificate")
                )
            )
            cursor.execute(
                """
                INSERT INTO company_daraja_settings (
                  id, environment, account_type, short_code, consumer_key, consumer_secret, passkey,
                  initiator_name, initiator_password_enc, payout_shortcode, certificate
                ) VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                  environment = VALUES(environment),
                  account_type = VALUES(account_type),
                  short_code = VALUES(short_code),
                  consumer_key = VALUES(consumer_key),
                  consumer_secret = VALUES(consumer_secret),
                  passkey = VALUES(passkey),
                  initiator_name = VALUES(initiator_name),
                  initiator_password_enc = VALUES(initiator_password_enc),
                  payout_shortcode = VALUES(payout_shortcode),
                  certificate = VALUES(certificate)
                """,
                (
                    fields["environment"],
                    fields["account_type"],
                    fields["short_code"],
                    fields["consumer_key"],
                    seal_secret(open_secret(fields["consumer_secret"])),
                    seal_secret(open_secret(fields["passkey"])),
                    initiator_name,
                    seal_secret(open_secret(initiator_password)),
                    payout_shortcode,
                    certificate,
                ),
            )
            return self.read_company_payments(cursor, token)
        if gateway == "other":
            fields = clean_other_gateway(payload.get("other") or {}, self.company_other_gateway_row(cursor))
            cursor.execute(
                """
                INSERT INTO company_other_gateway (
                  id, provider, environment, endpoint, public_key, secret_key
                ) VALUES (1, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                  provider = VALUES(provider),
                  environment = VALUES(environment),
                  endpoint = VALUES(endpoint),
                  public_key = VALUES(public_key),
                  secret_key = VALUES(secret_key)
                """,
                (
                    fields["provider"],
                    fields["environment"],
                    fields["endpoint"],
                    fields["public_key"],
                    seal_secret(open_secret(fields["secret_key"])),
                ),
            )
            return self.read_company_payments(cursor, token)
        raise ApiError(400, "Choose the company Daraja API or the other payment gateway.")

    def test_company_payments(self, cursor, payload, token):
        require_director(cursor, token, "company payments")
        row = self.company_daraja_row(cursor) or {}
        submitted = payload.get("daraja") or {}

        def field(name, column):
            text = str(submitted.get(name) or "").strip()
            if text and not text.startswith("••••"):
                return text
            return str(row.get(column) or "")

        environment = str(submitted.get("environment") or "").strip()
        if environment not in {"sandbox", "live"}:
            environment = str(row.get("environment") or "")
        if environment not in {"sandbox", "live"}:
            return {"connected": False, "reason": "Choose whether these are sandbox or live credentials."}
        key = field("consumerKey", "consumer_key")
        secret = open_secret(field("consumerSecret", "consumer_secret"))
        if not key or not secret:
            return {"connected": False, "reason": "Enter the consumer key and secret, or save the Daraja details first."}
        return daraja_oauth_probe(environment, key, secret)

    def read_company_c2b(self, cursor, token):
        require_director(cursor, token, "company payments")
        gateway_store.remember_public_base(cursor, self.learned_public_base())
        gateway_store.ensure_callback_secret(cursor)
        return {"c2b": gateway_store.c2b_health(cursor)}

    def register_company_c2b(self, cursor, payload, token):
        employee_id = require_director(cursor, token, "company payments")
        gateway_store.remember_public_base(cursor, self.learned_public_base())
        gateway_store.ensure_callback_secret(cursor)
        connection = cursor.connection
        connection.autocommit(False)
        try:
            if (payload or {}).get("external"):
                result, error = gateway_api.mark_c2b_external(cursor, employee_id)
            else:
                result, error = gateway_api.register_c2b(cursor, employee_id)
            if error:
                connection.commit()  # persist failed registration stamp
                raise ApiError(400, error)
            connection.commit()
        except ApiError:
            raise
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.autocommit(True)
        return result

    # --- Company gateway (director-only custody & ops) ---------------------------

    def company_gateway(self, cursor, method, path, payload, query, token):
        """/api/employee/company/gateway/* — every route needs a director
        session; there is no employee-readable variant of pooled money."""
        employee_id = require_director(cursor, token.get("isp_employee_session"))
        leaf = path.removeprefix("/api/employee/company/gateway").strip("/")
        if method == "GET":
            handlers = {
                "overview": lambda: gateway_api.overview(cursor),
                "clients": lambda: gateway_api.clients(cursor),
                "payments": lambda: gateway_api.payments(cursor, query),
                "payouts": lambda: gateway_api.payouts(cursor, query),
                "batches": lambda: gateway_api.batches(cursor, query),
                "ledger": lambda: gateway_api.ledger(cursor, query),
                "suspense": lambda: gateway_api.suspense(cursor),
                "suspense/subscribers": lambda: gateway_api.subscriber_options(
                    cursor, (query.get("client") or [""])[0]),
                "pending-changes": lambda: gateway_api.pending_changes(cursor),
                "audit": lambda: gateway_api.audit(cursor, query),
                "notifications": lambda: gateway_api.notifications(cursor, query),
                "settings": lambda: gateway_api.settings_view(cursor),
                "charges": lambda: gateway_api.charges_view(cursor),
                "client-settings": lambda: gateway_api.client_restrictions(cursor),
            }
            if leaf == "export":
                kind = (query.get("kind") or [""])[0]
                result, error = gateway_api.export_csv(cursor, kind, query)
                if error:
                    raise ApiError(400, error)
                return result
            handler = handlers.get(leaf)
            if handler:
                return handler()
        if method == "POST" and leaf in (
            "suspense/assign", "suspense/approve", "suspense/reject", "payments/retry-credit"
        ):
            # Suspense attribution is maker-checker: assign only stages it,
            # a different director approves before money joins the pool.
            # Multi-statement, so one transaction wraps stage/approve/reject.
            connection = cursor.connection
            connection.autocommit(False)
            try:
                payment_id = str(payload.get("paymentId") or "")
                if leaf == "suspense/assign":
                    result, error = gateway_api.assign_suspense(
                        cursor, payment_id, payload, employee_id)
                elif leaf == "suspense/approve":
                    result, error = gateway_api.approve_suspense(
                        cursor, payment_id, employee_id)
                elif leaf == "payments/retry-credit":
                    result, error = gateway_api.retry_payment_credit(
                        cursor, payment_id, employee_id)
                else:
                    result, error = gateway_api.reject_suspense(
                        cursor, payment_id, employee_id)
                if error:
                    raise ApiError(400, error)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.autocommit(True)
            return result
        if method == "POST" and leaf in ("settings", "payouts/check", "payouts/mark-failed", "charges", "transfer", "client-settings"):
            # Gateway ops writes — one transaction wraps the update + audit.
            connection = cursor.connection
            connection.autocommit(False)
            try:
                if leaf == "settings":
                    result, error = gateway_api.save_company_gateway(
                        cursor, payload, employee_id)
                elif leaf == "charges":
                    result, error = gateway_api.save_charges(
                        cursor, payload, employee_id)
                elif leaf == "client-settings":
                    result, error = gateway_api.save_client_restrictions(
                        cursor, payload, employee_id)
                elif leaf == "transfer":
                    result, error = gateway_api.manual_transfer(
                        cursor, payload, employee_id)
                elif leaf == "payouts/check":
                    result, error = gateway_api.check_payout(
                        cursor, str(payload.get("payoutId") or ""), employee_id)
                else:
                    result, error = gateway_api.mark_payout_failed(
                        cursor, str(payload.get("payoutId") or ""), employee_id)
                if error:
                    raise ApiError(400, error)
                connection.commit()
                if leaf == "transfer":
                    # Best effort: submit the queued payouts now instead of
                    # waiting for the next minute-tick. Anything that can't
                    # go (no callback URL, Daraja down) stays queued safely.
                    try:
                        company = gateway_settle.company_gateway_settings(cursor)
                        gateway_settle.execute_payouts(
                            connection, cursor, gateway_settle.company_client(company))
                    except Exception:
                        pass
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.autocommit(True)
            return result
        raise ApiError(404, "Not found.")

    # --- ISP gateway (own ledger portal) --------------------------------------------

    def isp_gateway(self, cursor, method, path, payload, query, token):
        """/api/gateway/* — the ISP's own custody view. Reads need any
        approved client session; the settings write is owner-only and needs
        the account password again."""
        client_id = self.require_payment_client(cursor, token.get("isp_client_session"))
        leaf = path.removeprefix("/api/gateway").strip("/")
        if method == "GET":
            handlers = {
                "summary": lambda: gateway_api.isp_summary(cursor, client_id),
                "settings": lambda: {
                    **gateway_api.isp_settings(cursor, client_id),
                    "readOnly": bool(session_opened_by(cursor, token.get("isp_client_session"))),
                },
                "settings/check": lambda: gateway_precheck(cursor),
                "fees": lambda: gateway_api.isp_fees(cursor),
                "payments": lambda: gateway_api.isp_payments(cursor, client_id, query),
                "payouts": lambda: gateway_api.isp_payouts(cursor, client_id, query),
                "ledger": lambda: gateway_api.isp_ledger(cursor, client_id, query),
                "notifications": lambda: gateway_api.isp_notifications(cursor, client_id, query),
            }
            handler = handlers.get(leaf)
            if handler:
                return handler()
        if method == "POST" and leaf == "settings":
            require_owner_client(cursor, token.get("isp_client_session"), "payout settings")
            password = str(payload.get("password") or "")
            cursor.execute(
                "SELECT password_salt, password_hash FROM isp_clients WHERE id = %s",
                (client_id,),
            )
            account = cursor.fetchone() or {}
            if not password or not verify_password(
                password, account.get("password_salt") or "0" * 32,
                account.get("password_hash") or "",
            ):
                raise ApiError(403, "Re-enter the account password to change payout settings.")
            changing = any(key not in ("password", "code") for key in payload)
            code = digits(str(payload.get("code") or ""))[:6]
            if code:
                consume_settings_verification(cursor, client_id, "gateway-settings", code)
            elif not changing:
                return {
                    "verificationRequired": True,
                    "delivery": issue_settings_verification(cursor, client_id),
                }
            elif not settings_verified_recently(cursor, client_id):
                raise ApiError(
                    403,
                    "Verify with the 6-digit code sent to your email or phone before saving payout settings.",
                )
            connection = cursor.connection
            connection.autocommit(False)
            try:
                result, error = gateway_api.save_isp_settings(
                    cursor, client_id, payload, actor_id=client_id,
                    public_base=self.request_public_base(cursor))
                if error:
                    raise ApiError(400, error)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.autocommit(True)
            return result
        raise ApiError(404, "Not found.")

    def company_communication_rows(self, cursor):
        cursor.execute("SELECT channel, endpoint, sender, api_key, details FROM company_communication_settings")
        return {row["channel"]: row for row in cursor.fetchall()}

    def read_company_communications(self, cursor, token):
        self.require_company_employee(cursor, token, "company communications")
        rows = self.company_communication_rows(cursor)
        return {
            "sms": public_communication(rows.get("sms")),
            "whatsapp": public_communication(rows.get("whatsapp")),
            "email": public_communication(rows.get("email")),
        }

    def save_company_communication(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company communications", write=True)
        channel = str(payload.get("channel", "")).strip()
        rows = self.company_communication_rows(cursor)
        fields = clean_communication(payload, rows.get(channel) if channel in rows else None)
        cursor.execute(
            """
            INSERT INTO company_communication_settings (channel, endpoint, sender, api_key, details)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              endpoint = VALUES(endpoint),
              sender = VALUES(sender),
              api_key = VALUES(api_key),
              details = VALUES(details)
            """,
            (fields["channel"], fields["endpoint"], fields["sender"], seal_secret(open_secret(fields["api_key"])), fields["details"]),
        )
        return self.read_company_communications(cursor, token)

    def test_company_communication(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company communications")
        channel = str(payload.get("channel", "")).strip()
        if channel not in {"sms", "whatsapp", "email"}:
            raise ApiError(400, "Choose the SMS, WhatsApp, or email API.")
        row = self.company_communication_rows(cursor).get(channel)
        return probe_communication(channel, row)

    def company_communication_status(self, cursor, token):
        self.require_company_employee(cursor, token, "company communications")
        channels = self.read_company_communications(cursor, token)
        cursor.execute(
            """
            SELECT d.id, d.channel, d.source, d.recipient, d.subject, d.detail, d.ok, d.reason,
                   d.created_at, c.first_name, c.last_name
            FROM isp_communication_dispatches d
            LEFT JOIN isp_clients c ON c.id = d.client_id
            WHERE d.source = 'company'
            ORDER BY d.created_at DESC
            LIMIT 100
            """,
        )
        dispatches = [
            {
                "id": row["id"],
                "channel": row["channel"],
                "source": row["source"],
                "recipient": row["recipient"],
                "subject": row["subject"],
                "detail": row["detail"],
                "ok": bool(row["ok"]),
                "reason": row["reason"],
                "at": stamp(row["created_at"]),
                "client": f"{row['first_name'] or ''} {row['last_name'] or ''}".strip(),
            }
            for row in cursor.fetchall()
        ]
        return {"channels": channels, "dispatches": dispatches}

    def resend_company_communication(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company communications", write=True)
        dispatch = self.failed_dispatch_row(cursor, payload.get("id"), source="company")
        channel = dispatch["channel"]
        row = self.company_communication_rows(cursor).get(channel)
        outcome = self.deliver_dispatch(channel, row, dispatch)
        log_communication_dispatch(
            cursor, dispatch["client_id"], channel, "company", dispatch["recipient"],
            f"Resend · {dispatch['subject']}", dispatch["detail"], outcome,
            employee=dispatch["employee"], client=dispatch["client"], ref=dispatch.get("ref"),
        )
        return {"resend": {"ok": bool(outcome.get("ok")), "reason": str(outcome.get("reason") or "")}}

    def company_profile_row(self, cursor):
        cursor.execute(
            """
            SELECT company_name, email, phone, website, address, logo_data_url, updated_at
            FROM company_profile_settings
            WHERE id = 1
            """
        )
        return cursor.fetchone()

    def read_company_profile(self, cursor, token):
        self.require_company_employee(cursor, token, "company profile")
        return {"company": public_company(self.company_profile_row(cursor))}

    def save_company_profile(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company profile", write=True)
        fields = clean_company(payload)
        cursor.execute(
            """
            INSERT INTO company_profile_settings (id, company_name, email, phone, website, address, logo_data_url)
            VALUES (1, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              company_name = VALUES(company_name),
              email = VALUES(email),
              phone = VALUES(phone),
              website = VALUES(website),
              address = VALUES(address),
              logo_data_url = VALUES(logo_data_url)
            """,
            (
                fields["name"],
                fields["email"],
                fields["phone"],
                fields["website"],
                fields["address"],
                fields["logo"],
            ),
        )
        return self.read_company_profile(cursor, token)

    def company_advert_row(self, cursor, advert_id):
        cursor.execute("SELECT * FROM company_adverts WHERE id = %s", (advert_id,))
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That partner advert was not found.")
        return row

    def read_company_adverts(self, cursor, token):
        self.require_company_employee(cursor, token, "company adverts")
        cursor.execute("SELECT * FROM company_adverts ORDER BY category, partner_name")
        adverts = [public_advert(row) for row in cursor.fetchall()]
        cursor.execute(
            """
            SELECT id, first_name, last_name, status, adverts_enabled
            FROM isp_clients
            ORDER BY first_name, last_name
            """
        )
        clients = [
            {
                "id": row["id"],
                "name": f"{row['first_name']} {row['last_name']}".strip(),
                "status": row["status"],
                "advertsEnabled": bool(row.get("adverts_enabled")),
            }
            for row in cursor.fetchall()
        ]
        return {"adverts": adverts, "clients": clients}

    def create_company_advert(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company adverts", write=True)
        fields = clean_advert(payload)
        advert_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO company_adverts (id, partner_name, category, website, image_data_url)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (advert_id, fields["name"], fields["category"], fields["website"], fields["image"]),
        )
        return public_advert(self.company_advert_row(cursor, advert_id))

    def change_company_advert(self, cursor, advert_path, payload, token):
        self.require_company_employee(cursor, token, "company adverts", write=True)
        advert_id, _, action = advert_path.partition("/")
        self.company_advert_row(cursor, advert_id)
        if action == "edit":
            fields = clean_advert(payload)
            cursor.execute(
                """
                UPDATE company_adverts
                SET partner_name = %s, category = %s, website = %s, image_data_url = %s
                WHERE id = %s
                """,
                (fields["name"], fields["category"], fields["website"], fields["image"], advert_id),
            )
            return {"advert": public_advert(self.company_advert_row(cursor, advert_id))}, None
        if action in ("enable", "disable"):
            cursor.execute(
                "UPDATE company_adverts SET enabled = %s WHERE id = %s",
                (1 if action == "enable" else 0, advert_id),
            )
            return {"advert": public_advert(self.company_advert_row(cursor, advert_id))}, None
        if action == "delete":
            cursor.execute("DELETE FROM company_adverts WHERE id = %s", (advert_id,))
            return {"ok": True}, None
        raise ApiError(404, "That account request was not found.")

    def save_advert_client(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company adverts", write=True)
        client_id = str(payload.get("clientId", "")).strip()
        cursor.execute("SELECT id FROM isp_clients WHERE id = %s", (client_id,))
        if cursor.fetchone() is None:
            raise ApiError(404, "That ISP client was not found.")
        cursor.execute(
            "UPDATE isp_clients SET adverts_enabled = %s WHERE id = %s",
            (1 if payload.get("enabled") else 0, client_id),
        )
        return self.read_company_adverts(cursor, token)

    def company_notification_row(self, cursor):
        cursor.execute("SELECT * FROM company_notification_settings WHERE id = 1")
        return cursor.fetchone()

    def read_company_notifications(self, cursor, token):
        self.require_company_employee(cursor, token, "company notifications")
        return {
            "notifications": public_notification_settings(self.company_notification_row(cursor), NOTIFICATION_TOGGLES),
            "notificationMessages": load_notification_messages(cursor, COMPANY_NOTIFICATION_DEFAULT_MESSAGES),
        }

    def save_company_notifications(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company notifications", write=True)
        current = public_notification_settings(self.company_notification_row(cursor), NOTIFICATION_TOGGLES)
        submitted = payload.get("notifications") or {}
        fields = {key: 1 if bool(submitted.get(key, current[key])) else 0 for key in NOTIFICATION_TOGGLES}
        cursor.execute(
            """
            INSERT INTO company_notification_settings (
              id, server_unreachable, mikrotik_unreachable, mikrotik_added, isp_registered,
              system_performance, communications_failed, payments_failed
            ) VALUES (1, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              server_unreachable = VALUES(server_unreachable),
              mikrotik_unreachable = VALUES(mikrotik_unreachable),
              mikrotik_added = VALUES(mikrotik_added),
              isp_registered = VALUES(isp_registered),
              system_performance = VALUES(system_performance),
              communications_failed = VALUES(communications_failed),
              payments_failed = VALUES(payments_failed)
            """,
            (
                fields["serverUnreachable"],
                fields["mikrotikUnreachable"],
                fields["mikrotikAdded"],
                fields["ispRegistered"],
                fields["systemPerformance"],
                fields["communicationsFailed"],
                fields["paymentsFailed"],
            ),
        )
        return self.read_company_notifications(cursor, token)

    def save_company_notification_message(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company notifications", write=True)
        key = str(payload.get("key") or "").strip()
        save_notification_message_row(
            cursor,
            key,
            payload.get("message"),
            COMPANY_NOTIFICATION_DEFAULT_MESSAGES,
        )
        return self.read_company_notifications(cursor, token)

    def company_notification_feed(self, cursor, token):
        employee_id = self.require_company_employee(cursor, token, "company notifications")
        items = company_notification_items(cursor)
        cursor.execute(
            "SELECT item_id FROM employee_notification_reads WHERE employee_id = %s",
            (employee_id,),
        )
        read = {row["item_id"] for row in cursor.fetchall()}
        for item in items:
            item["read"] = item["id"] in read
        return {"notifications": items[:80]}

    def mark_company_notifications_read(self, cursor, payload, token):
        employee_id = self.require_company_employee(cursor, token, "company notifications")
        if payload.get("all"):
            ids = [item["id"] for item in company_notification_items(cursor)]
        else:
            ids = [str(item or "")[:96] for item in (payload.get("itemIds") or []) if str(item or "")]
        for item_id in ids[:200]:
            cursor.execute(
                "INSERT IGNORE INTO employee_notification_reads (employee_id, item_id) VALUES (%s, %s)",
                (employee_id, item_id),
            )
        return self.company_notification_feed(cursor, token)

    def read_company_push(self, cursor, token):
        employee_id = self.require_company_employee(cursor, token, "company notifications")
        public, _ = vapid_keys(cursor)
        cursor.execute(
            "SELECT COUNT(*) AS devices FROM employee_push_subscriptions WHERE employee_id = %s",
            (employee_id,),
        )
        return {
            "push": {
                "vapidPublicKey": public,
                "devices": int((cursor.fetchone() or {}).get("devices") or 0),
            }
        }

    def save_company_push_subscription(self, cursor, payload, token):
        employee_id = self.require_company_employee(cursor, token, "company notifications")
        endpoint = str(payload.get("endpoint", "")).strip()
        keys = payload.get("keys") or {}
        p256dh = str(keys.get("p256dh", "")).strip()
        auth = str(keys.get("auth", "")).strip()
        if not endpoint.startswith("https://") or len(endpoint) > 500:
            raise ApiError(400, "The push subscription endpoint is not valid.")
        if not p256dh or len(p256dh) > 255 or not auth or len(auth) > 64:
            raise ApiError(400, "The push subscription keys are not valid.")
        cursor.execute(
            """
            INSERT INTO employee_push_subscriptions (endpoint, employee_id, p256dh, auth, user_agent)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              employee_id = VALUES(employee_id),
              p256dh = VALUES(p256dh),
              auth = VALUES(auth),
              user_agent = VALUES(user_agent)
            """,
            (endpoint, employee_id, p256dh, auth, str(payload.get("userAgent", ""))[:250]),
        )
        return self.read_company_push(cursor, token)

    def delete_company_push_subscription(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company notifications")
        endpoint = str(payload.get("endpoint", "")).strip()
        if endpoint:
            cursor.execute("DELETE FROM employee_push_subscriptions WHERE endpoint = %s", (endpoint,))
        return self.read_company_push(cursor, token)

    def test_company_push(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company notifications")
        endpoint = str(payload.get("endpoint", "")).strip()
        cursor.execute(
            "SELECT p256dh, auth FROM employee_push_subscriptions WHERE endpoint = %s",
            (endpoint,),
        )
        sub = cursor.fetchone()
        if not sub:
            raise ApiError(404, "This gadget is not subscribed for sound alerts yet.")
        public, private = vapid_keys(cursor)
        message = json.dumps(
            {
                "title": "Test alert",
                "body": "Sound alerts are working on this device.",
                "tag": "test-alert",
                "url": "/employee/company-settings/notifications",
            }
        )
        code, detail = webpush.send_push(
            endpoint, sub["p256dh"], sub["auth"], message, public, private, push_contact(cursor)
        )
        if code in (404, 410):
            cursor.execute("DELETE FROM employee_push_subscriptions WHERE endpoint = %s", (endpoint,))
            raise ApiError(410, "This gadget's subscription expired — turn alerts off and on again.")
        if code is None or code >= 400:
            raise ApiError(502, f"The push service could not be reached ({detail or 'network error'}).")
        return {"test": {"connected": True, "reason": "The push service accepted the test alert."}}

    def public_package_clients(self, cursor):
        cursor.execute(
            """
            SELECT c.id, c.first_name, c.last_name, COUNT(d.id) AS router_count
            FROM isp_clients c
            LEFT JOIN isp_mikrotik_devices d ON d.client_id = c.id
            WHERE c.status = 'approved'
            GROUP BY c.id, c.first_name, c.last_name
            ORDER BY c.first_name, c.last_name
            """
        )
        clients = []
        for row in cursor.fetchall():
            clients.append(
                {
                    "id": row["id"],
                    "name": f"{row['first_name']} {row['last_name']}".strip(),
                    "routerCount": int(row["router_count"]),
                }
            )
        return clients

    def client_router_ids(self, cursor, client_ids):
        chosen = []
        for client_id in client_ids:
            for router in self.public_package_routers(cursor, client_id):
                if router["id"] not in chosen:
                    chosen.append(router["id"])
        return json.dumps(chosen)

    def publish_company_package(self, cursor, row):
        client_ids = load_offer_names(row.get("availability_clients"))
        if int(row.get("applies_to_all") or 0) and not client_ids:
            client_ids = [item["id"] for item in self.public_package_clients(cursor)]
        live = row["status"] in {"active", "suspended"}
        isp_status = "active" if row["status"] == "active" else "suspended"
        cursor.execute(
            "SELECT id, client_id, customized FROM isp_packages WHERE company_package_id = %s",
            (row["id"],),
        )
        linked = {item["client_id"]: item for item in cursor.fetchall()}
        selected = set(client_ids)
        for client_id in client_ids:
            routers = json.dumps([item["id"] for item in self.public_package_routers(cursor, client_id)])
            current = linked.get(client_id)
            if not live:
                if current and not int(current["customized"]):
                    cursor.execute("DELETE FROM isp_packages WHERE id = %s", (current["id"],))
                continue
            if current:
                if int(current["customized"]):
                    continue
                cursor.execute(
                    "SELECT id FROM isp_packages WHERE client_id = %s AND name = %s AND id <> %s",
                    (client_id, row["name"], current["id"]),
                )
                if cursor.fetchone():
                    continue
                cursor.execute(
                    """
                    UPDATE isp_packages
                    SET name = %s, service_type = %s, link_kind = %s, price = %s, billing_model = %s,
                        download_mbps = %s, upload_mbps = %s, burst_enabled = %s, burst_time_seconds = %s,
                        validity_amount = %s, validity_unit = %s,
                        data_allowance_amount = %s, data_allowance_unit = %s, data_allowance_action = %s,
                        data_throttle_download = %s, data_throttle_upload = %s,
                        data_reset_amount = %s, data_reset_unit = %s,
                        fair_use_amount = %s, fair_use_unit = %s, fair_use_policy = %s, fair_use_action = %s,
                        fair_throttle_download = %s, fair_throttle_upload = %s,
                        fair_reset_amount = %s, fair_reset_unit = %s,
                        simultaneous_devices = %s, extra_device_price = %s, extra_period_price = %s,
                        grace_amount = %s, grace_unit = %s,
                        status = %s, availability_routers = %s, image_data_url = %s
                    WHERE id = %s
                    """,
                    (
                        row["name"],
                        row.get("service_type") or "pppoe",
                        row.get("link_kind") or "retail",
                        row["price"],
                        row.get("billing_model") or "recurring",
                        row["download_mbps"],
                        row["upload_mbps"],
                        int(row.get("burst_enabled") or 0),
                        int(row.get("burst_time_seconds") or pppoe_service.DEFAULT_BURST_SECONDS),
                        int(row.get("validity_amount") or 1),
                        row.get("validity_unit") or "months",
                        row.get("data_allowance_amount"),
                        row.get("data_allowance_unit"),
                        row.get("data_allowance_action"),
                        row.get("data_throttle_download"),
                        row.get("data_throttle_upload"),
                        row.get("data_reset_amount"),
                        row.get("data_reset_unit"),
                        row.get("fair_use_amount"),
                        row.get("fair_use_unit"),
                        row.get("fair_use_policy") or None,
                        row.get("fair_use_action"),
                        row.get("fair_throttle_download"),
                        row.get("fair_throttle_upload"),
                        row.get("fair_reset_amount"),
                        row.get("fair_reset_unit"),
                        int(row["simultaneous_devices"]) if row.get("simultaneous_devices") is not None else 1,
                        row.get("extra_device_price"),
                        row.get("extra_period_price"),
                        row.get("grace_amount"),
                        row.get("grace_unit"),
                        isp_status,
                        routers,
                        row.get("image_data_url") or None,
                        current["id"],
                    ),
                )
                cursor.execute(
                    "UPDATE pppoe_subscriptions SET price = %s WHERE package_id = %s",
                    (row["price"], current["id"]),
                )
                continue
            cursor.execute(
                "SELECT id FROM isp_packages WHERE client_id = %s AND name = %s",
                (client_id, row["name"]),
            )
            if cursor.fetchone():
                continue
            cursor.execute(
                """
                INSERT INTO isp_packages (
                  id, client_id, name, service_type, link_kind, price, billing_model, download_mbps, upload_mbps,
                  burst_enabled, burst_time_seconds,
                  validity_amount, validity_unit,
                  data_allowance_amount, data_allowance_unit, data_allowance_action,
                  data_throttle_download, data_throttle_upload, data_reset_amount, data_reset_unit,
                  fair_use_amount, fair_use_unit, fair_use_policy, fair_use_action,
                  fair_throttle_download, fair_throttle_upload, fair_reset_amount, fair_reset_unit,
                  simultaneous_devices, extra_device_price, extra_period_price, grace_amount, grace_unit,
                  status, availability_routers, company_package_id, customized, image_data_url
                ) VALUES (
                  %s, %s, %s, %s, %s, %s, %s, %s, %s,
                  %s, %s,
                  %s, %s,
                  %s, %s, %s,
                  %s, %s, %s, %s,
                  %s, %s, %s, %s,
                  %s, %s, %s, %s,
                  %s, %s, %s, %s, %s,
                  %s, %s, %s, 0, %s
                )
                """,
                (
                    str(uuid.uuid4()),
                    client_id,
                    row["name"],
                    row.get("service_type") or "pppoe",
                    row.get("link_kind") or "retail",
                    row["price"],
                    row.get("billing_model") or "recurring",
                    row["download_mbps"],
                    row["upload_mbps"],
                    int(row.get("burst_enabled") or 0),
                    int(row.get("burst_time_seconds") or pppoe_service.DEFAULT_BURST_SECONDS),
                    int(row.get("validity_amount") or 1),
                    row.get("validity_unit") or "months",
                    row.get("data_allowance_amount"),
                    row.get("data_allowance_unit"),
                    row.get("data_allowance_action"),
                    row.get("data_throttle_download"),
                    row.get("data_throttle_upload"),
                    row.get("data_reset_amount"),
                    row.get("data_reset_unit"),
                    row.get("fair_use_amount"),
                    row.get("fair_use_unit"),
                    row.get("fair_use_policy") or None,
                    row.get("fair_use_action"),
                    row.get("fair_throttle_download"),
                    row.get("fair_throttle_upload"),
                    row.get("fair_reset_amount"),
                    row.get("fair_reset_unit"),
                    int(row["simultaneous_devices"]) if row.get("simultaneous_devices") is not None else 1,
                    row.get("extra_device_price"),
                    row.get("extra_period_price"),
                    row.get("grace_amount"),
                    row.get("grace_unit"),
                    isp_status,
                    routers,
                    row["id"],
                    row.get("image_data_url") or None,
                ),
            )
        for client_id, current in linked.items():
            if client_id not in selected and not int(current["customized"]):
                cursor.execute("DELETE FROM isp_packages WHERE id = %s", (current["id"],))

    def copy_default_packages_to_client(self, cursor, client_id):
        cursor.execute(
            """
            SELECT id, availability_clients
            FROM company_packages
            WHERE applies_to_all = 1 AND status IN ('active', 'suspended')
            """
        )
        for item in cursor.fetchall():
            clients = load_offer_names(item["availability_clients"])
            if client_id not in clients:
                clients.append(client_id)
                cursor.execute(
                    "UPDATE company_packages SET availability_clients = %s WHERE id = %s",
                    (json.dumps(clients), item["id"]),
                )
            self.publish_company_package(cursor, self.company_package_row(cursor, item["id"]))

    def release_company_package(self, cursor, package_id):
        cursor.execute(
            "DELETE FROM isp_packages WHERE company_package_id = %s AND customized = 0",
            (package_id,),
        )
        cursor.execute(
            "UPDATE isp_packages SET company_package_id = NULL WHERE company_package_id = %s",
            (package_id,),
        )

    def company_package_row(self, cursor, package_id):
        cursor.execute(
            f"""
            SELECT {COMPANY_PACKAGE_COLUMNS}
            FROM company_packages
            WHERE id = %s
            """,
            (package_id,),
        )
        row = cursor.fetchone()
        if not row:
            raise ApiError(404, "That company package was not found.")
        return row

    def list_company_packages(self, cursor, token):
        self.require_company_employee(cursor, token)
        cursor.execute(
            f"""
            SELECT {COMPANY_PACKAGE_COLUMNS}
            FROM company_packages
            ORDER BY name
            """
        )
        return [public_company_package(row) for row in cursor.fetchall()]

    def create_company_package(self, cursor, payload, token):
        self.require_company_employee(cursor, token, "company packages", write=True)
        allowed_clients = {item["id"] for item in self.public_package_clients(cursor)}
        fields = clean_company_package(payload, allowed_clients)
        if fields["status"] == "suspended":
            raise ApiError(400, "Choose draft, active, or archived.")
        cursor.execute("SELECT id FROM company_packages WHERE name = %s", (fields["name"],))
        if cursor.fetchone():
            raise ApiError(409, "A company package with that name is already registered.")
        package_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO company_packages (
              id, name, service_type, link_kind, price, billing_model, download_mbps, upload_mbps,
              burst_enabled, burst_time_seconds,
              validity_amount, validity_unit, data_allowance_amount, data_allowance_unit,
              fair_use_amount, fair_use_unit, fair_use_policy, fair_use_action,
              fair_throttle_download, fair_throttle_upload, data_allowance_action,
              data_throttle_download, data_throttle_upload,
              data_reset_amount, data_reset_unit, fair_reset_amount, fair_reset_unit,
              simultaneous_devices, extra_device_price, extra_period_price,
              grace_amount, grace_unit, status, availability_routers, availability_locations,
              availability_service_areas, availability_clients, applies_to_all, image_data_url
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s, %s,
              %s, %s,
              %s, %s, %s, %s,
              %s, %s, %s, %s,
              %s, %s, %s,
              %s, %s, %s, %s, %s, %s,
              %s, %s, %s,
              %s, %s, %s, %s, %s,
              %s, %s, %s, %s
            )
            """,
            (
                package_id,
                fields["name"],
                fields["service_type"],
                fields["link_kind"],
                fields["price"],
                fields["billing_model"],
                fields["download"],
                fields["upload"],
                fields["burst_enabled"],
                fields["burst_seconds"],
                fields["validity_amount"],
                fields["validity_unit"],
                fields["data_amount"],
                fields["data_unit"],
                fields["fair_amount"],
                fields["fair_unit"],
                fields["fair_policy"] or None,
                fields["fair_action"],
                fields["fair_down"],
                fields["fair_up"],
                fields["data_action"],
                fields["data_down"],
                fields["data_up"],
                fields["data_reset_amount"],
                fields["data_reset_unit"],
                fields["fair_reset_amount"],
                fields["fair_reset_unit"],
                fields["devices"],
                fields["extra_device"],
                fields["extra_period"],
                fields["grace_amount"],
                fields["grace_unit"],
                fields["status"],
                self.client_router_ids(cursor, fields["clients"]),
                fields["locations"],
                fields["service_areas"],
                json.dumps(fields["clients"]),
                fields["applies_to_all"],
                fields["image"],
            ),
        )
        self.publish_company_package(cursor, self.company_package_row(cursor, package_id))
        return public_company_package(self.company_package_row(cursor, package_id))

    def change_company_package(self, cursor, package_path, payload, token):
        self.require_company_employee(cursor, token, "company packages", write=True)
        package_id, _, action = package_path.partition("/")
        row = self.company_package_row(cursor, package_id)
        if action == "edit":
            fields = clean_company_package(payload, {item["id"] for item in self.public_package_clients(cursor)})
            if fields["status"] == "suspended" and row["status"] != "suspended":
                raise ApiError(400, "Choose draft, active, or archived.")
            cursor.execute(
                "SELECT id FROM company_packages WHERE name = %s AND id <> %s",
                (fields["name"], package_id),
            )
            if cursor.fetchone():
                raise ApiError(409, "A company package with that name is already registered.")
            cursor.execute(
                """
                UPDATE company_packages
                SET name = %s, service_type = %s, link_kind = %s, price = %s, billing_model = %s,
                    download_mbps = %s, upload_mbps = %s, burst_enabled = %s, burst_time_seconds = %s,
                    validity_amount = %s, validity_unit = %s,
                    data_allowance_amount = %s, data_allowance_unit = %s,
                    fair_use_amount = %s, fair_use_unit = %s, fair_use_policy = %s,
                    fair_use_action = %s, fair_throttle_download = %s, fair_throttle_upload = %s,
                    data_allowance_action = %s, data_throttle_download = %s, data_throttle_upload = %s,
                    data_reset_amount = %s, data_reset_unit = %s, fair_reset_amount = %s, fair_reset_unit = %s,
                    simultaneous_devices = %s, extra_device_price = %s, extra_period_price = %s,
                    grace_amount = %s, grace_unit = %s, status = %s,
                    availability_routers = %s, availability_locations = %s, availability_service_areas = %s,
                    availability_clients = %s, applies_to_all = %s, image_data_url = %s
                WHERE id = %s
                """,
                (
                    fields["name"],
                    fields["service_type"],
                    fields["link_kind"],
                    fields["price"],
                    fields["billing_model"],
                    fields["download"],
                    fields["upload"],
                    fields["burst_enabled"],
                    fields["burst_seconds"],
                    fields["validity_amount"],
                    fields["validity_unit"],
                    fields["data_amount"],
                    fields["data_unit"],
                    fields["fair_amount"],
                    fields["fair_unit"],
                    fields["fair_policy"] or None,
                    fields["fair_action"],
                    fields["fair_down"],
                    fields["fair_up"],
                    fields["data_action"],
                    fields["data_down"],
                    fields["data_up"],
                    fields["data_reset_amount"],
                    fields["data_reset_unit"],
                    fields["fair_reset_amount"],
                    fields["fair_reset_unit"],
                    fields["devices"],
                    fields["extra_device"],
                    fields["extra_period"],
                    fields["grace_amount"],
                    fields["grace_unit"],
                    fields["status"],
                    self.client_router_ids(cursor, fields["clients"]),
                    fields["locations"],
                    fields["service_areas"],
                    json.dumps(fields["clients"]),
                    fields["applies_to_all"],
                    fields["image"],
                    package_id,
                ),
            )
            self.publish_company_package(cursor, self.company_package_row(cursor, package_id))
            return {"package": public_company_package(self.company_package_row(cursor, package_id))}, None
        if action == "suspend":
            if row["status"] == "suspended":
                raise ApiError(400, "That company package is already suspended.")
            cursor.execute("UPDATE company_packages SET status = 'suspended' WHERE id = %s", (package_id,))
            self.publish_company_package(cursor, self.company_package_row(cursor, package_id))
            return {"package": public_company_package(self.company_package_row(cursor, package_id))}, None
        if action == "unsuspend":
            if row["status"] == "active":
                raise ApiError(400, "That company package is already active.")
            cursor.execute("UPDATE company_packages SET status = 'active' WHERE id = %s", (package_id,))
            self.publish_company_package(cursor, self.company_package_row(cursor, package_id))
            return {"package": public_company_package(self.company_package_row(cursor, package_id))}, None
        if action == "delete":
            self.release_company_package(cursor, package_id)
            cursor.execute("DELETE FROM company_packages WHERE id = %s", (package_id,))
            return {"ok": True}, None
        raise ApiError(404, "That account request was not found.")

    def cookies(self):
        jar = {}
        for part in self.headers.get("Cookie", "").split(";"):
            if "=" in part:
                name, value = part.split("=", 1)
                jar[name.strip()] = value.strip()
        return jar

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            raise ApiError(400, "The account request could not be read.") from None
        if length > MAX_BODY:
            raise ApiError(413, "That request is too large.")
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError as error:
            raise ApiError(400, "The account request could not be read.") from error

    def security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")

    def secure_transport(self):
        # Cookies are only marked Secure when the request really arrived over
        # HTTPS through the local reverse proxy — never from a spoofable header
        # on a direct connection.
        if self.client_address[0] not in TRUSTED_PROXIES:
            return False
        return (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https"

    def learned_public_base(self):
        """The https origin this request arrived on through the trusted
        proxy — the public domain the dashboard was reached through, or ''.
        Only the Host header is trusted (nginx sets it from the connection);
        X-Forwarded-Host would pass client-supplied values straight through."""
        if not self.secure_transport():
            return ""
        host = (self.headers.get("Host") or "").strip().lower().rstrip(".")
        if (
            not host
            or len(host) > 253
            or ":" in host
            or all(part.isdigit() for part in host.split("."))
            or not PUBLIC_HOSTNAME.fullmatch(host)
        ):
            return ""
        return f"https://{host}"

    def request_public_base(self, cursor):
        """Origin used in emailed confirmation links."""
        learned = self.learned_public_base()
        if learned:
            gateway_store.remember_public_base(cursor, learned)
            return learned
        remembered = gateway_store.public_base(cursor)
        if remembered:
            return remembered
        env_base = (os.environ.get("ISP_PUBLIC_URL") or os.environ.get("ISP_GATEWAY_PUBLIC_URL") or "").strip().rstrip("/")
        if env_base:
            return env_base
        # Last resort: current request host (covers local/dev without a public URL).
        host = (self.headers.get("Host") or "").strip()
        if host and len(host) <= 253:
            scheme = "https" if self.secure_transport() else "http"
            return f"{scheme}://{host}"
        return ""

    def send_json(self, status, body, cookie=None):
        encoded = json.dumps(body, default=jsonable).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.security_headers()
        if cookie:
            name, value, max_age = cookie
            secure = "; Secure" if self.secure_transport() else ""
            self.send_header(
                "Set-Cookie",
                f"{name}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}",
            )
        self.end_headers()
        self.wfile.write(encoded)

    def send_html(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.security_headers()
        self.end_headers()
        self.wfile.write(body)

    def serve_static(self, path):
        root = web_root()
        if root is None:
            self.send_json(404, {"error": "The web app is not built on this server."})
            return 404
        try:
            candidate = (root / unquote(path).lstrip("/")).resolve()
        except (OSError, ValueError):
            self.send_json(400, {"error": "That page could not be read."})
            return 400
        if candidate != root and root not in candidate.parents:
            self.send_json(404, {"error": "That page was not found."})
            return 404
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            if Path(path).suffix:
                self.send_json(404, {"error": "That page was not found."})
                return 404
            candidate = root / "index.html"
            if not candidate.is_file():
                self.send_json(404, {"error": "The web app is not built on this server."})
                return 404
        body = cached_static(candidate)
        if body is None:
            self.send_json(404, {"error": "That page was not found."})
            return 404
        content_type = STATIC_TYPES.get(candidate.suffix.lower()) or mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if content_type.startswith("text/"):
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if candidate.parent.name == "assets":
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        else:
            self.send_header("Cache-Control", "no-cache")
        self.security_headers()
        self.end_headers()
        self.wfile.write(body)
        return 200

    def manifest_app_name(self, cursor):
        """The install name for this browser — the signed-in ISP's company
        name, or the platform company for employee sessions."""
        jar = self.cookies()
        client_id = session_account_id(cursor, jar.get("isp_client_session"), "client")
        if client_id:
            cursor.execute(
                "SELECT company_name FROM isp_company_settings WHERE client_id = %s",
                (client_id,),
            )
            row = cursor.fetchone()
            if row and str(row["company_name"] or "").strip():
                return str(row["company_name"]).strip()
            return None
        if session_account_id(cursor, jar.get("isp_employee_session"), "employee"):
            cursor.execute("SELECT company_name FROM company_profile_settings WHERE id = 1")
            row = cursor.fetchone()
            if row and str(row["company_name"] or "").strip():
                return str(row["company_name"]).strip()
        return None

    def serve_manifest(self):
        """The PWA manifest, personalised: the installed app carries the
        signed-in ISP's company name instead of the platform name. The link
        tag opts into credentials (crossorigin=use-credentials) so the
        session cookie arrives here; Vary keeps shared caches honest."""
        manifest = None
        root = web_root()
        if root is not None:
            body = cached_static(root / "manifest.webmanifest")
            if body:
                try:
                    manifest = json.loads(body)
                except (ValueError, UnicodeDecodeError):
                    manifest = None
        if not isinstance(manifest, dict):
            manifest = dict(DEFAULT_MANIFEST)
        app_name = None
        try:
            with connect() as db:
                with db.cursor() as cursor:
                    app_name = self.manifest_app_name(cursor)
        except pymysql.MySQLError:
            app_name = None
        if app_name:
            manifest["name"] = app_name
            words = app_name.split()
            manifest["short_name"] = (
                app_name if len(app_name) <= 12
                else words[0] if words and 3 <= len(words[0]) <= 12
                else app_name[:12].rstrip()
            )
        # Listing our own webapp lets getInstalledRelatedApps() report "this
        # app is already installed" to a browser-tab session.
        host = (self.headers.get("Host") or "").strip()
        if host and len(host) <= 253:
            scheme = "https" if self.secure_transport() else "http"
            manifest["related_applications"] = [
                {"platform": "webapp", "url": f"{scheme}://{host}/manifest.webmanifest"}
            ]
        body = json.dumps(manifest, ensure_ascii=False, default=jsonable).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Vary", "Cookie")
        self.security_headers()
        self.end_headers()
        self.wfile.write(body)
        return 200


# Fallback when the built manifest cannot be read — mirrors
# frontend/public/manifest.webmanifest so installs still work.
DEFAULT_MANIFEST = {
    "name": "ISP CENTRIC — ISP Billing and Network Management",
    "short_name": "ISP CENTRIC",
    "description": "Manage subscribers, tickets, billing, and network operations — now with a chat-style assistant.",
    "id": "/",
    "start_url": "/login",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#080D18",
    "theme_color": "#0B1220",
    "categories": ["business", "productivity", "utilities"],
    "icons": [
        {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
        {"src": "/icons/icon-maskable-192.png", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
        {"src": "/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}

STATIC_CACHE = {}
STATIC_CACHE_LOCK = threading.Lock()
STATIC_CACHE_BYTES = 12 * 1024 * 1024


def cached_static(candidate):
    """Serve built assets from memory; the cache is keyed on mtime+size so a
    fresh frontend build always wins and dev edits are picked up at once."""
    try:
        stat = candidate.stat()
    except OSError:
        return None
    key = str(candidate)
    with STATIC_CACHE_LOCK:
        entry = STATIC_CACHE.get(key)
        if entry and entry[0] == stat.st_mtime_ns and entry[1] == stat.st_size:
            return entry[2]
    try:
        body = candidate.read_bytes()
    except OSError:
        return None
    if len(body) <= STATIC_CACHE_BYTES // 4:
        with STATIC_CACHE_LOCK:
            STATIC_CACHE[key] = (stat.st_mtime_ns, stat.st_size, body)
            total = sum(item[1] for item in STATIC_CACHE.values())
            while total > STATIC_CACHE_BYTES and len(STATIC_CACHE) > 1:
                victim = next((name for name in STATIC_CACHE if name != key), None)
                if victim is None:
                    break
                total -= STATIC_CACHE.pop(victim)[1]
    return body


def remote_access_peer_rows():
    with connect() as db:
        with db.cursor() as cursor:
            cursor.execute("SELECT public_key, tunnel_ip FROM isp_mikrotik_devices")
            return cursor.fetchall()


def remote_access_orphan_clear():
    """After restart, drop leftover CPE forwards so dead sessions cannot linger."""
    time.sleep(2)
    try:
        with connect() as db:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT tunnel_ip, api_secret FROM isp_mikrotik_devices
                    WHERE status = 'active' AND tunnel_status = 'up'
                      AND tunnel_ip <> '' AND api_secret IS NOT NULL AND api_secret <> ''
                    """
                )
                devices = cursor.fetchall()
    except pymysql.MySQLError as error:
        print(f"event=remote-access orphan-clear error={error}", flush=True)
        return
    cleared = 0
    for device in devices:
        try:
            password = routeros_api.open_password(device["api_secret"])
        except routeros_api.RouterError:
            continue
        if remote_access.clear_orphaned_on_router(device["tunnel_ip"], password):
            cleared += 1
    if cleared:
        print(f"event=remote-access orphan-clear routers={cleared}", flush=True)


def publish_tunnel_peers_later():
    try:
        with connect() as db:
            with db.cursor() as cursor:
                publish_tunnel_peers(cursor)
    except pymysql.MySQLError as error:
        print(f"event=wireguard error={error}", flush=True)


def pppoe_sweep_loop():
    # Enforce expiry/suspend on the background only — list/status polls stay read-only.
    interval = max(60, int(os.environ.get("ISP_PPPOE_SWEEP_SECONDS", "120")))
    while True:
        time.sleep(interval)
        try:
            pppoe_store.reconcile_all(connect)
        except Exception as error:
            print(f"event=pppoe-sweep error={error}", flush=True)


def reconcile_loop():
    # Faster "up" detection; down still needs ISP_TUNNEL_DOWN_AFTER failures.
    interval = max(15, int(os.environ.get("ISP_RECONCILE_SECONDS", "30")))
    while True:
        time.sleep(interval)
        try:
            reconcile_all(connect)
        except Exception as error:
            print(f"event=reconcile error={error}", flush=True)


# Session stops caused by the network itself (redials displaced by a new
# login, our own PoD/CoA kicks, billing timeouts) never count toward a mass
# disconnect — only links that dropped on the wire do.
MASS_DROP_IGNORED_CAUSES = (
    "superseded",
    "admin-reset",
    "nas-request",
    "host-request",
    "session-timeout",
    "idle-timeout",
    "user-error",
    "callback",
    "port-preempted",
)
MASS_DROP_LOOKBACK_MINUTES = 60


def detect_mass_disconnects(connect):
    """Alert an ISP when many PPPoE sessions drop inside a short window.

    Stops are clustered per client account: a burst begins at its first stop
    and absorbs every stop within `mass_disconnect_minutes` of it. Reaching
    `mass_disconnect_count` distinct accounts writes one deduped gateway
    notice — a single CPE bouncing, or drops spread over time, stays silent.
    """
    db = connect()
    try:
        with db.cursor() as cursor:
            cursor.execute(
                """
                SELECT client_id, mass_disconnect, mass_disconnect_count, mass_disconnect_minutes
                FROM isp_notification_settings
                """
            )
            prefs = {row["client_id"]: row for row in cursor.fetchall()}
            marks = ", ".join(["%s"] * len(MASS_DROP_IGNORED_CAUSES))
            cursor.execute(
                f"""
                SELECT a.username, a.acctstoptime, s.client_id,
                       COALESCE(d.name, a.nasipaddress) AS router_name
                FROM radacct a
                JOIN pppoe_subscribers s
                  ON s.pppoe_username = a.username AND s.deleted = 0
                LEFT JOIN isp_mikrotik_devices d
                  ON d.tunnel_ip = a.nasipaddress AND d.client_id = s.client_id
                WHERE a.acctstoptime IS NOT NULL
                  AND a.acctstoptime >= DATE_SUB(NOW(), INTERVAL %s MINUTE)
                  AND (a.acctterminatecause IS NULL
                       OR a.acctterminatecause NOT IN ({marks}))
                ORDER BY a.acctstoptime
                """,
                [MASS_DROP_LOOKBACK_MINUTES, *MASS_DROP_IGNORED_CAUSES],
            )
            stops_by_client = {}
            for row in cursor.fetchall():
                if row["acctstoptime"]:
                    stops_by_client.setdefault(row["client_id"], []).append(row)
            for client_id, stops in stops_by_client.items():
                pref = prefs.get(client_id) or {}
                if pref and not pref.get("mass_disconnect", 1):
                    continue
                minimum = max(2, int(pref.get("mass_disconnect_count") or 5))
                minutes = min(
                    MASS_DROP_LOOKBACK_MINUTES,
                    max(1, int(pref.get("mass_disconnect_minutes") or 5)),
                )
                window = timedelta(minutes=minutes)
                clusters = []
                for stop in stops:
                    if clusters and stop["acctstoptime"] - clusters[-1][0] <= window:
                        clusters[-1][1].append(stop)
                    else:
                        clusters.append((stop["acctstoptime"], [stop]))
                template = None
                for start, cluster in clusters:
                    users = {stop["username"] for stop in cluster}
                    if len(users) < minimum:
                        continue
                    routers = sorted({stop["router_name"] for stop in cluster if stop["router_name"]})
                    routers_text = (
                        ", ".join(routers[:3]) + f" +{len(routers) - 3} more"
                        if len(routers) > 3
                        else ", ".join(routers) or "the network"
                    )
                    if template is None:
                        template = resolve_notification_message(
                            cursor,
                            ISP_NOTIFICATION_DEFAULT_MESSAGES,
                            "massDisconnect",
                            client_id=client_id,
                            audience="me",
                        )
                    subject = f"{len(users)} clients dropped at once"
                    detail = fill_notification_message(
                        template,
                        {"count": len(users), "routers": routers_text, "minutes": minutes},
                    )
                    item = gateway_notify.notice(
                        "client", "massDisconnect", subject, detail, client_id=client_id
                    )
                    # A deterministic id per burst keeps the repeat sweeps that
                    # re-derive this cluster from alerting twice.
                    item["id"] = str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"isp-mass-drop:{client_id}:{start.strftime('%Y-%m-%d %H:%M:%S')}",
                        )
                    )
                    try:
                        gateway_notify.send(cursor, item)
                    except pymysql.err.IntegrityError:
                        # Burst already alerted — refresh subject/detail so the
                        # feed reflects the cluster's full size as it grows.
                        cursor.execute(
                            "UPDATE gateway_notifications SET subject = %s, detail = %s WHERE id = %s",
                            (subject, detail, item["id"]),
                        )
    finally:
        db.close()


def radius_sweep_loop():
    """Retire radacct rows whose NAS stopped accounting — a powered-off router
    never sends Stop, and without a sweep stale rows pin subscribers 'surfing'."""
    interval = max(15, int(os.environ.get("ISP_RADIUS_SWEEP_SECONDS", "60")))
    while True:
        time.sleep(interval)
        try:
            radius_server.sweep_stale_sessions(connect)
        except Exception as error:
            print(f"event=radius-sweep error={error}", flush=True)
        try:
            detect_mass_disconnects(connect)
        except Exception as error:
            print(f"event=mass-disconnect error={error}", flush=True)
        try:
            deliver_scheduled_messages(connect)
        except Exception as error:
            print(f"event=scheduled-messages error={error}", flush=True)


def deliver_scheduled_messages(connect):
    """Fire due composed broadcasts — each pending row is claimed atomically
    (pending → sending), then pushed through the same delivery path as an
    immediate client message, so outcomes land in the dispatch ledger."""
    with connect() as db:
        with db.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, client_id, channel, service, subject, message, recipient_ids
                FROM isp_scheduled_messages
                WHERE status = 'pending' AND scheduled_at <= NOW()
                ORDER BY scheduled_at
                LIMIT 25
                """
            )
            due = cursor.fetchall()
    for row in due:
        try:
            ids = [str(item) for item in (json.loads(row["recipient_ids"] or "[]") or [])]
        except ValueError:
            ids = []
        try:
            with connect() as db:
                with db.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE isp_scheduled_messages SET status = 'sending'
                        WHERE id = %s AND status = 'pending'
                        """,
                        (row["id"],),
                    )
                    if cursor.rowcount == 0:
                        continue
                    try:
                        result = deliver_client_message(
                            cursor, row["client_id"], row["channel"], row["service"],
                            row["subject"], row["message"], ids,
                        )
                        cursor.execute(
                            """
                            UPDATE isp_scheduled_messages
                            SET status = %s, sent = %s, failed = %s, delivered_at = NOW()
                            WHERE id = %s
                            """,
                            (
                                "sent" if result["sent"] else "failed",
                                result["sent"], result["failed"], row["id"],
                            ),
                        )
                    except Exception as error:
                        reason = str(error)[:400] or "The scheduled message could not be sent."
                        log_communication_dispatch(
                            cursor, row["client_id"], row["channel"], "own", "",
                            f"Scheduled message · {row['subject']}",
                            str(row["message"] or "")[:300],
                            {"ok": False, "reason": reason},
                        )
                        cursor.execute(
                            """
                            UPDATE isp_scheduled_messages
                            SET status = 'failed', delivered_at = NOW() WHERE id = %s
                            """,
                            (row["id"],),
                        )
        except Exception as error:
            print(f"event=scheduled-message id={row['id']} error={error}", flush=True)


def gateway_sweep_loop():
    """Resolve pooled STK payments whose phones stopped polling — verify with
    Daraja, credit the confirmed ones, expire the abandoned ones."""
    interval = max(30, int(os.environ.get("ISP_GATEWAY_SWEEP_SECONDS", "60")))
    while True:
        time.sleep(interval)
        try:
            gateway_callbacks.sweep(connect)
        except Exception as error:
            print(f"event=gateway-sweep error={error}", flush=True)
        try:
            # Parked c2b refs get another look — a subscriber registered
            # after paying should not need a manual assign to credit.
            gateway_callbacks.retry_unmatched_c2b(connect)
            isp_c2b.retry_unmatched(connect)
        except Exception as error:
            print(f"event=gateway-c2b-retry error={error}", flush=True)


def hotspot_limit_loop():
    """Byte-rule enforcement for hotspot guests — the router caps speed and
    session time natively at grant; this sweep applies the data-allowance and
    fair-use outcomes (throttle, disconnect, reset windows) the router cannot
    express on its own."""
    interval = max(15, int(os.environ.get("ISP_HOTSPOT_LIMIT_SECONDS", "60")))
    while True:
        time.sleep(interval)
        try:
            portal_server.expire_hotspot_grants(connect)
        except Exception as error:
            print(f"event=hotspot-expire error={error}", flush=True)
        try:
            portal_server.enforce_hotspot_limits(connect)
        except Exception as error:
            print(f"event=hotspot-limit error={error}", flush=True)


def gateway_settlement_loop():
    """Turn confirmed pooled collections into queued settlement payouts —
    one run per minute, one instance at a time via a MySQL GET_LOCK."""
    interval = max(15, int(os.environ.get("ISP_GATEWAY_SETTLE_SECONDS", "60")))
    while True:
        time.sleep(interval)
        try:
            gateway_settle.settlement_tick(
                connect, client_factory=gateway_settle.company_client
            )
        except Exception as error:
            print(f"event=gateway-settle error={error}", flush=True)


_BOOT_STAMP = datetime.now().isoformat(sep=" ", timespec="seconds")


def dispatch_company_pushes():
    """Diff the company feed against sent items and push fresh ones to every
    subscribed gadget. The first run seeds older rows silently — only events
    newer than this process are pushed, so a restart never spams old news."""
    with connect() as db:
        with db.cursor() as cursor:
            items = company_notification_items(cursor)
            if not items:
                return
            cursor.execute("SELECT COUNT(*) AS seen FROM company_push_dispatches")
            seeded = bool((cursor.fetchone() or {}).get("seen"))
            fresh = []
            for item in reversed(items):
                cursor.execute(
                    "INSERT IGNORE INTO company_push_dispatches (item_id) VALUES (%s)",
                    (item["id"],),
                )
                if cursor.rowcount == 1 and (seeded or (item["at"] or "") >= _BOOT_STAMP):
                    fresh.append(item)
            if not fresh:
                return
            cursor.execute("SELECT endpoint, p256dh, auth FROM employee_push_subscriptions")
            subscriptions = list(cursor.fetchall())
            if not subscriptions:
                return
            public, private = vapid_keys(cursor)
            subject = push_contact(cursor)
            for item in fresh[-3:]:
                message = json.dumps(
                    {
                        "title": item["subject"],
                        "body": item.get("detail") or "",
                        "tag": item["id"],
                        "url": "/employee/company-settings/notifications",
                    }
                )
                for sub in subscriptions:
                    try:
                        code, detail = webpush.send_push(
                            sub["endpoint"], sub["p256dh"], sub["auth"],
                            message, public, private, subject,
                        )
                    except Exception as error:
                        print(f"event=push item={item['id']} error={error}", flush=True)
                        continue
                    if code in (404, 410):
                        cursor.execute(
                            "DELETE FROM employee_push_subscriptions WHERE endpoint = %s",
                            (sub["endpoint"],),
                        )
                    elif code is None or code >= 400:
                        print(f"event=push item={item['id']} status={code} detail={detail}", flush=True)


def dispatch_client_pushes():
    """Per-ISP-client mirror of dispatch_company_pushes: each subscribed
    client's feed is diffed against its own isp_push_dispatches rows, so one
    client's already-pushed items never mute another's."""
    with connect() as db:
        with db.cursor() as cursor:
            cursor.execute("SELECT DISTINCT client_id FROM isp_push_subscriptions")
            client_ids = [row["client_id"] for row in cursor.fetchall()]
            if not client_ids:
                return
            public, private = vapid_keys(cursor)
            subject = push_contact(cursor)
            for client_id in client_ids:
                items = client_notification_items(cursor, client_id)
                if not items:
                    continue
                cursor.execute(
                    "SELECT COUNT(*) AS seen FROM isp_push_dispatches WHERE client_id = %s",
                    (client_id,),
                )
                seeded = bool((cursor.fetchone() or {}).get("seen"))
                fresh = []
                for item in reversed(items):
                    cursor.execute(
                        "INSERT IGNORE INTO isp_push_dispatches (client_id, item_id) VALUES (%s, %s)",
                        (client_id, item["id"]),
                    )
                    if cursor.rowcount == 1 and (seeded or (item["at"] or "") >= _BOOT_STAMP):
                        fresh.append(item)
                if not fresh:
                    continue
                cursor.execute(
                    "SELECT endpoint, p256dh, auth FROM isp_push_subscriptions WHERE client_id = %s",
                    (client_id,),
                )
                subscriptions = list(cursor.fetchall())
                for item in fresh[-3:]:
                    message = json.dumps(
                        {
                            "title": item["subject"],
                            "body": item.get("detail") or "",
                            "tag": item["id"],
                            "url": "/account/settings/isp-notifications",
                        }
                    )
                    for sub in subscriptions:
                        try:
                            code, detail = webpush.send_push(
                                sub["endpoint"], sub["p256dh"], sub["auth"],
                                message, public, private, subject,
                            )
                        except Exception as error:
                            print(f"event=push item={item['id']} error={error}", flush=True)
                            continue
                        if code in (404, 410):
                            cursor.execute(
                                "DELETE FROM isp_push_subscriptions WHERE endpoint = %s",
                                (sub["endpoint"],),
                            )
                        elif code is None or code >= 400:
                            print(f"event=push item={item['id']} status={code} detail={detail}", flush=True)


_push_wake = threading.Event()


def notify_push_now():
    """Wake the push dispatcher immediately — called by producers right after
    writing a notification-worthy row so alerts go out on trigger, not on the
    next sweep."""
    _push_wake.set()


def push_dispatch_loop():
    """Event-driven dispatcher: producers set _push_wake for instant delivery;
    the interval is only a safety net for writers that don't signal."""
    interval = max(15, int(os.environ.get("ISP_PUSH_DISPATCH_SECONDS", "30")))
    while True:
        _push_wake.wait(interval)
        _push_wake.clear()
        try:
            dispatch_company_pushes()
        except Exception as error:
            print(f"event=push-dispatch error={error}", flush=True)
        try:
            dispatch_client_pushes()
        except Exception as error:
            print(f"event=push-dispatch-client error={error}", flush=True)


def reconcile_all(connect):
    reap_stale_onboardings(connect)
    with connect() as db:
        with db.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, client_id, name, tunnel_ip, api_secret, pppoe_interface, port_plan,
                       pppoe_enforced, hotspot_enabled, hotspot_block_sharing
                FROM isp_mikrotik_devices
                WHERE status = 'active' AND api_secret IS NOT NULL AND tunnel_ip IS NOT NULL
                """
            )
            devices = list(cursor.fetchall())
    for device in devices:
        reconcile_device(connect, device)


# A device row must exist while the paste is attempted — it owns the WireGuard
# peer and the sealed API password the observe poll logs in with. So a failed
# onboarding is cleaned up instead of never being written: any identity/waiting
# row still not active this long after its last step is torn down.
_ONBOARDING_TTL = max(300, int(os.environ.get("ISP_ONBOARDING_TTL_SECONDS", "1800")))


def reap_stale_onboardings(connect):
    stale = []
    try:
        with connect() as db:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, client_id, name FROM isp_mikrotik_devices
                    WHERE status IN ('identity', 'waiting')
                      AND COALESCE(authorized_at, created_at) < (NOW() - INTERVAL %s SECOND)
                    """,
                    (_ONBOARDING_TTL,),
                )
                stale = cursor.fetchall()
                for row in stale:
                    delete_mikrotik_records(cursor, row["client_id"], row["id"], row["name"])
    except Exception as error:
        print(f"event=onboarding-reap error={error}", flush=True)
        return
    for row in stale:
        print(f"event=onboarding-reap router={row['name']} id={row['id']}", flush=True)


def _mark_tunnel(connect, device, status):
    with connect() as db:
        with db.cursor() as cursor:
            if status == "up":
                _record_tunnel_up(cursor, device["client_id"], device["id"])
            else:
                _record_tunnel_down(cursor, device["client_id"], device["id"])


_PROBE_FAILURES = {}
_PROBE_DOWN_AFTER = max(2, int(os.environ.get("ISP_TUNNEL_DOWN_AFTER", "3")))
# A flap only counts as an outage once failures span this long — a WireGuard
# re-handshake, watchdog peer bounce, or busy router clears in seconds and
# must not page the operator.
_PROBE_DOWN_SECONDS = max(45, int(os.environ.get("ISP_TUNNEL_DOWN_SECONDS", "120")))
_LIST_PROBE_TIMEOUT = max(0.4, float(os.environ.get("ISP_TUNNEL_LIST_PROBE_TIMEOUT", "2.0")))

# Re-verify the on-router isp-centric-watch script at most this often per
# device — routers onboarded before the handshake-gated watchdog get it
# pushed automatically instead of needing a WinBox re-paste.
_WATCHDOG_CHECKED = {}
_WATCHDOG_REFRESH = max(300, int(os.environ.get("ISP_WATCHDOG_REFRESH_SECONDS", "1800")))


def _probe_failed(device_id):
    """True only after _PROBE_DOWN_AFTER failures spanning _PROBE_DOWN_SECONDS.

    List polls run every ~10s while a dashboard is open, so a pure count trips
    on a sub-minute blip; requiring a sustained window filters real flaps."""
    now = time.monotonic()
    entry = _PROBE_FAILURES.get(device_id)
    if entry is None:
        _PROBE_FAILURES[device_id] = [1, now]
        return False
    entry[0] += 1
    return entry[0] >= _PROBE_DOWN_AFTER and now - entry[1] >= _PROBE_DOWN_SECONDS


def _record_tunnel_down(cursor, client_id, device_id):
    """Mark the tunnel down and open the outage event once — independent of
    which probe path got here first."""
    cursor.execute(
        "UPDATE isp_mikrotik_devices SET tunnel_status = 'down' WHERE id = %s AND client_id = %s AND tunnel_status <> 'down'",
        (device_id, client_id),
    )
    cursor.execute(
        """
        SELECT id FROM isp_mikrotik_health_events
        WHERE client_id = %s AND device_id = %s AND subject = 'Management tunnel' AND ended_at IS NULL
        LIMIT 1
        """,
        (client_id, device_id),
    )
    if cursor.fetchone():
        return
    cursor.execute(
        """
        INSERT INTO isp_mikrotik_health_events (id, client_id, device_id, subject, reason, started_at)
        VALUES (%s, %s, %s, 'Management tunnel', 'The management tunnel did not answer.', CURRENT_TIMESTAMP)
        """,
        (str(uuid.uuid4()), client_id, device_id),
    )
    notify_push_now()


def _record_tunnel_up(cursor, client_id, device_id):
    cursor.execute(
        "UPDATE isp_mikrotik_devices SET tunnel_status = 'up', last_seen_at = CURRENT_TIMESTAMP WHERE id = %s AND client_id = %s AND tunnel_status <> 'up'",
        (device_id, client_id),
    )
    cursor.execute(
        "UPDATE isp_mikrotik_health_events SET ended_at = CURRENT_TIMESTAMP WHERE client_id = %s AND device_id = %s AND subject = 'Management tunnel' AND ended_at IS NULL",
        (client_id, device_id),
    )


def _tcp_reachable(host, port=8728, timeout=_LIST_PROBE_TIMEOUT):
    """True when the management API port answers a TCP connect — no login."""
    if not host:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _merged_downtime_seconds(spans, since, now):
    intervals = []
    for started, ended in spans:
        start = max(started, since)
        finish = min(ended or now, now)
        if finish > start:
            intervals.append((start, finish))
    if not intervals:
        return 0
    intervals.sort()
    merged = [intervals[0]]
    for start, finish in intervals[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, finish))
        else:
            merged.append((start, finish))
    return sum((finish - start).total_seconds() for start, finish in merged)


def mikrotik_health_percents(cursor, client_id, device_ids, window_hours=24):
    """Uptime share over the recent window, as a 0–100 health percentage."""
    scores = {device_id: 100 for device_id in device_ids}
    if not device_ids:
        return scores
    now = datetime.now().replace(microsecond=0)
    since = now - timedelta(hours=window_hours)
    window = max(1.0, (now - since).total_seconds())
    placeholders = ", ".join(["%s"] * len(device_ids))
    cursor.execute(
        f"""
        SELECT device_id, started_at, ended_at
        FROM isp_mikrotik_health_events
        WHERE client_id = %s
          AND device_id IN ({placeholders})
          AND (ended_at IS NULL OR ended_at >= %s OR started_at >= %s)
        """,
        (client_id, *device_ids, since, since),
    )
    spans = {}
    for event in cursor.fetchall():
        spans.setdefault(event["device_id"], []).append((event["started_at"], event["ended_at"]))
    for device_id, events in spans.items():
        down = min(window, _merged_downtime_seconds(events, since, now))
        scores[device_id] = max(0, min(100, int(round(100 * (1 - down / window)))))
    return scores


def probe_mikrotik_tunnels(cursor, client_id, rows):
    """Update tunnel_status from a cheap TCP probe. Never authenticates or
    applies router config — safe for frequent list polling."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    targets = [row for row in rows if row.get("tunnel_ip") and row.get("status") == "active"]
    if not targets:
        return
    results = {}
    workers = min(8, len(targets))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_tcp_reachable, row["tunnel_ip"]): row["id"] for row in targets}
        for future in as_completed(futures):
            results[futures[future]] = bool(future.result())
    for row in rows:
        device_id = row["id"]
        if device_id not in results:
            continue
        if results[device_id]:
            _PROBE_FAILURES.pop(device_id, None)
            if (row.get("tunnel_status") or "") != "up":
                _record_tunnel_up(cursor, client_id, device_id)
                row["tunnel_status"] = "up"
                row["last_seen_at"] = datetime.now()
            continue
        if not _probe_failed(device_id):
            continue
        _record_tunnel_down(cursor, client_id, device_id)
        row["tunnel_status"] = "down"


def reconcile_device(connect, device):
    """Re-assert enabled features after a deploy, reboot, or tunnel outage.

    Reads the router first and only pushes what is missing, so a healthy
    router is never touched and live PPP sessions are not kicked needlessly.
    tunnel_status only flips to 'down' after several consecutive failed loops —
    one congested interval must not reap radacct rows or mark clients offline.
    """
    try:
        password = routeros_api.open_password(device["api_secret"])
    except routeros_api.RouterError:
        return
    state = None
    probe_timeout = max(4, int(os.environ.get("ISP_TUNNEL_PROBE_TIMEOUT", "8")))
    for _ in range(2):
        try:
            state = routeros_api.inspect_access(
                device["tunnel_ip"],
                password,
                radius_address=os.environ.get("ISP_RADIUS_HOST") or wg_host.HOST_IP,
                timeout=probe_timeout,
            )
            break
        except routeros_api.RouterError as error:
            if str(error) != "The management tunnel did not answer.":
                # The router answered but rejected us — a credential or RouterOS
                # problem, not a dead tunnel. The transport clearly works.
                _PROBE_FAILURES.pop(device["id"], None)
                _mark_tunnel(connect, device, "up")
                print(f"event=reconcile device={device['name']} api-error={error}", flush=True)
                return
        except OSError as error:
            # The TCP connect succeeded but the session dropped — the tunnel
            # transport is alive; the router's API is just busy. Must not
            # escape: it would abort the whole reconcile round.
            _PROBE_FAILURES.pop(device["id"], None)
            _mark_tunnel(connect, device, "up")
            print(f"event=reconcile device={device['name']} api-busy={error}", flush=True)
            return
    if state is None:
        if _probe_failed(device["id"]):
            _mark_tunnel(connect, device, "down")
        return
    _PROBE_FAILURES.pop(device["id"], None)
    _mark_tunnel(connect, device, "up")
    if state.get("read_failed"):
        # /login answered but a /print did not — the "missing" features cannot
        # be trusted, and re-applying enforcement would flush every live PPP
        # session. Leave the state for the next loop instead.
        return
    changes = []
    endpoint = os.environ.get("ISP_WG_ENDPOINT", "").strip()
    if endpoint and time.monotonic() - _WATCHDOG_CHECKED.get(device["id"], 0) >= _WATCHDOG_REFRESH:
        try:
            if routeros_api.ensure_tunnel_watchdog(
                device["tunnel_ip"],
                password,
                endpoint,
                int(os.environ.get("ISP_WG_PORT") or 51820),
                wg_host.HOST_IP,
            ):
                changes.append("watchdog")
            _WATCHDOG_CHECKED[device["id"]] = time.monotonic()
        except routeros_api.RouterError as error:
            print(f"event=reconcile device={device['name']} change=watchdog error={error}", flush=True)
    if device.get("pppoe_enforced") and not state["pppoe"]:
        try:
            secret = ""
            with connect() as db:
                with db.cursor() as cursor:
                    pppoe_store.sync_router_access(cursor, device["client_id"], device["id"])
                    cursor.execute(
                        "SELECT id, name, tunnel_ip FROM isp_mikrotik_devices WHERE id = %s AND client_id = %s",
                        (device["id"], device["client_id"]),
                    )
                    pppoe_store.ensure_nas(cursor, cursor.fetchone())
                    cursor.execute("SELECT secret_sealed FROM isp_radius_nas WHERE router_id = %s", (device["id"],))
                    nas = cursor.fetchone()
            if nas and nas.get("secret_sealed"):
                secret = routeros_api.open_password(nas["secret_sealed"])
            plan = {}
            try:
                loaded = json.loads(device.get("port_plan") or "")
                if isinstance(loaded, dict):
                    plan = loaded
            except (TypeError, json.JSONDecodeError):
                pass
            access = (device.get("pppoe_interface") or "") or next(
                (name for name, uses in plan.items() if isinstance(uses, list) and "pppoe" in uses),
                "",
            )
            routeros_api.apply_pppoe_enforcement(
                device["tunnel_ip"],
                password,
                True,
                radius={
                    "address": os.environ.get("ISP_RADIUS_HOST") or wg_host.HOST_IP,
                    "secret": secret,
                    "source": device["tunnel_ip"],
                },
                access=access or None,
                heal=True,
            )
            changes.append("pppoe(" + ",".join(state.get("pppoe_missing") or []) + ")")
        except routeros_api.RouterError as error:
            print(f"event=reconcile device={device['name']} change=pppoe error={error}", flush=True)
    block = bool(device.get("hotspot_block_sharing"))
    if device.get("hotspot_enabled") and not state["hotspot"]:
        try:
            routeros_api.apply_hotspot_access(device["tunnel_ip"], password, True, block_sharing=block)
            changes.append("hotspot")
        except routeros_api.RouterError as error:
            print(f"event=reconcile device={device['name']} change=hotspot error={error}", flush=True)
    elif (
        device.get("hotspot_enabled")
        and state.get("sharing_blocked") is not None
        and state["sharing_blocked"] != block
    ):
        try:
            routeros_api.apply_hotspot_sharing(device["tunnel_ip"], password, block)
            changes.append("sharing")
        except routeros_api.RouterError as error:
            print(f"event=reconcile device={device['name']} change=sharing error={error}", flush=True)
    if changes:
        print(f"event=reconcile device={device['name']} applied={'+'.join(changes)}", flush=True)


def main():
    if os.environ.get("ISP_ENV") == "production" and not (
        os.environ.get("ISP_ROUTER_SECRET") or os.environ.get("ISP_ACCOUNT_CODE_SECRET")
    ):
        print(
            "WARNING: no sealing secret is set — router and payment credentials are "
            "sealed with the built-in fallback key. Set ISP_ROUTER_SECRET in .env.",
            flush=True,
        )
    ensure_schema()
    try:
        resealed = gateway_store.reseal_stored_secrets(connect)
        if resealed:
            print(f"event=gateway-reseal updated={resealed}", flush=True)
    except Exception as error:
        # Non-fatal — readers open both formats; the next start retries.
        print(f"event=gateway-reseal error={type(error).__name__} {error}", flush=True)
    import threading
    import wg_host

    wg_host.ensure_server()
    gateway_notify.on_send(notify_push_now)
    threading.Thread(target=publish_tunnel_peers_later, daemon=True).start()
    threading.Thread(target=pppoe_sweep_loop, daemon=True, name="pppoe-sweep").start()
    threading.Thread(target=reconcile_loop, daemon=True, name="reconcile").start()
    threading.Thread(target=radius_sweep_loop, daemon=True, name="radius-sweep").start()
    threading.Thread(target=gateway_sweep_loop, daemon=True, name="gateway-sweep").start()
    threading.Thread(target=hotspot_limit_loop, daemon=True, name="hotspot-limit").start()
    threading.Thread(target=gateway_settlement_loop, daemon=True, name="gateway-settle").start()
    threading.Thread(target=push_dispatch_loop, daemon=True, name="push-dispatch").start()
    remote_access._start_sweeper()
    wg_host.set_peer_loader(remote_access_peer_rows)
    threading.Thread(target=remote_access_orphan_clear, daemon=True, name="remote-access-orphan").start()
    router_jobs.start_worker(connect)
    radius_server.start(connect)
    try:
        portal_server.start(connect)
    except OSError as error:
        portal_server.STATUS["portal"] = "bind-failed"
        print(f"event=portal port={portal_server.PORTAL_PORT} status=bind-failed error={error}", flush=True)
    try:
        server = ApiServer((HOST, PORT), Handler)
    except OSError as error:
        print(f"event=api port={PORT} status=bind-failed error={error}", flush=True)
        raise SystemExit(1)
    print(f"ISP account API listening on http://{HOST}:{PORT}", flush=True)
    if web_root():
        print(f"event=web root={web_root()} status=serving", flush=True)
    else:
        print("event=web status=not-built", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
