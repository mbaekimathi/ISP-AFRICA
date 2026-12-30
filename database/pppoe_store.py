"""Saved PPPoE subscribers, billing rows, and FreeRADIUS SQL tables."""

import hashlib
import hmac
import json
import secrets
import socket
import time
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import oui
import pppoe_service
import remote_access
import routeros_api

CHECKS = {}

# Fleet default for client router (CPE) admin logins. ISPs override these on
# the Company settings page; stored per account in isp_company_settings.
CPE_DEFAULT_USER = "telecomadmin"
CPE_DEFAULT_PASSWORD = "admintelecom"


class PppoeError(Exception):
    def __init__(self, status, message, details=None):
        super().__init__(message)
        self.status = status
        self.details = details or {}


def ensure_schema(cursor):
    for column, definition in (
        ("ip_pool_start", "ip_pool_start VARCHAR(15) NULL"),
        ("ip_pool_end", "ip_pool_end VARCHAR(15) NULL"),
        ("pppoe_interface", "pppoe_interface VARCHAR(32) NULL"),
    ):
        cursor.execute("SHOW COLUMNS FROM isp_mikrotik_devices LIKE %s", (column,))
        if cursor.fetchone() is None:
            cursor.execute(f"ALTER TABLE isp_mikrotik_devices ADD COLUMN {definition}")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS pppoe_subscribers (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          first_name VARCHAR(60) NOT NULL,
          last_name VARCHAR(60) NOT NULL,
          phone VARCHAR(20) NOT NULL,
          email VARCHAR(120) NOT NULL DEFAULT '',
          building_name VARCHAR(80) NOT NULL DEFAULT '',
          house_number VARCHAR(40) NOT NULL DEFAULT '',
          pppoe_username VARCHAR(64) NOT NULL,
          password_sealed VARCHAR(255) NOT NULL,
          router_id CHAR(36) NOT NULL,
          package_id CHAR(36) NOT NULL,
          router_serial VARCHAR(64) NULL,
          static_ip VARCHAR(15) NULL,
          session_limit INT NOT NULL DEFAULT 1,
          access_interface VARCHAR(32) NOT NULL DEFAULT '',
          mtu INT NOT NULL DEFAULT 1492,
          status ENUM('pending_activation','active','suspended','expired','disconnected','cancelled') NOT NULL DEFAULT 'pending_activation',
          service ENUM('pppoe','hotspot') NOT NULL DEFAULT 'pppoe',
          wifi_ssid VARCHAR(64) NOT NULL DEFAULT '',
          wifi_password VARCHAR(64) NOT NULL DEFAULT '',
          start_date DATE NULL,
          parent_id CHAR(36) NULL,
          created_by CHAR(36) NOT NULL,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
          UNIQUE KEY uq_pppoe_username (pppoe_username),
          UNIQUE KEY uq_pppoe_serial (router_serial),
          KEY idx_pppoe_client (client_id, status),
          KEY idx_pppoe_phone (client_id, phone),
          KEY idx_pppoe_parent (parent_id)
        )
        """
    )
    cursor.execute("SHOW COLUMNS FROM pppoe_subscribers LIKE 'service'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_subscribers ADD COLUMN service ENUM('pppoe','hotspot') NOT NULL DEFAULT 'pppoe'")
    cursor.execute("SHOW COLUMNS FROM pppoe_subscribers LIKE 'deleted'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_subscribers ADD COLUMN deleted TINYINT NOT NULL DEFAULT 0")
    cursor.execute("SHOW COLUMNS FROM pppoe_subscribers LIKE 'pay_token'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_subscribers ADD COLUMN pay_token VARCHAR(32) NULL")
    try:
        cursor.execute("CREATE UNIQUE INDEX uq_pppoe_pay_token ON pppoe_subscribers (pay_token)")
    except Exception:
        pass
    cursor.execute("SHOW COLUMNS FROM pppoe_subscribers LIKE 'parent_id'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_subscribers ADD COLUMN parent_id CHAR(36) NULL")
    # The staff member who brought the client in — used for employee
    # notifications (their client online / cannot surf / expired).
    cursor.execute("SHOW COLUMNS FROM pppoe_subscribers LIKE 'staff_id'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_subscribers ADD COLUMN staff_id CHAR(36) NULL")
    # Phone uniqueness is per ISP account: the same subscriber can hold
    # accounts under different ISPs, and a repeated phone inside one account
    # becomes a sub-account (parent_id) rather than a conflict.
    cursor.execute("SHOW INDEX FROM pppoe_subscribers WHERE Key_name = 'uq_pppoe_phone'")
    if cursor.fetchone() is not None:
        cursor.execute("ALTER TABLE pppoe_subscribers DROP INDEX uq_pppoe_phone")
    for index, columns in (("idx_pppoe_phone", "(client_id, phone)"), ("idx_pppoe_parent", "(parent_id)"), ("idx_pppoe_staff", "(staff_id)")):
        cursor.execute("SHOW INDEX FROM pppoe_subscribers WHERE Key_name = %s", (index,))
        if cursor.fetchone() is None:
            cursor.execute(f"CREATE INDEX {index} ON pppoe_subscribers {columns}")
    # Wholesale handoff: a downstream ISP on its own billing system gets a
    # routed block delivered by Framed-Route through the link's static IP.
    for column, definition in (
        ("link_kind", "link_kind ENUM('retail','wholesale') NOT NULL DEFAULT 'retail'"),
        ("link_label", "link_label VARCHAR(80) NOT NULL DEFAULT ''"),
        ("routed_prefix", "routed_prefix VARCHAR(24) NULL"),
        ("wifi_ssid", "wifi_ssid VARCHAR(64) NOT NULL DEFAULT ''"),
        ("wifi_password", "wifi_password VARCHAR(64) NOT NULL DEFAULT ''"),
    ):
        cursor.execute("SHOW COLUMNS FROM pppoe_subscribers LIKE %s", (column,))
        if cursor.fetchone() is None:
            cursor.execute(f"ALTER TABLE pppoe_subscribers ADD COLUMN {definition}")
    try:
        cursor.execute("CREATE UNIQUE INDEX uq_pppoe_routed_prefix ON pppoe_subscribers (routed_prefix)")
    except Exception:
        pass
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS pppoe_subscriptions (
          id CHAR(36) NOT NULL PRIMARY KEY,
          subscriber_id CHAR(36) NOT NULL,
          package_id CHAR(36) NOT NULL,
          price DECIMAL(10,2) NOT NULL,
          billing_cycle ENUM('weekly','monthly','quarterly','custom') NOT NULL DEFAULT 'monthly',
          cycle_days INT NOT NULL DEFAULT 30,
          start_date DATE NULL,
          next_due_date DATE NULL,
          expiry_date DATE NULL,
          grace_days INT NOT NULL DEFAULT 0,
          auto_renew TINYINT NOT NULL DEFAULT 1,
          billing_status ENUM('pending','paid','overdue','suspended','cancelled') NOT NULL DEFAULT 'pending',
          discount DECIMAL(10,2) NOT NULL DEFAULT 0,
          discount_reason VARCHAR(160) NOT NULL DEFAULT '',
          ending_notice_on DATE NULL,
          expired_notice_on DATE NULL,
          UNIQUE KEY uq_pppoe_subscription (subscriber_id)
        )
        """
    )
    cursor.execute("SHOW COLUMNS FROM pppoe_subscriptions LIKE 'grace_days'")
    column = cursor.fetchone() or {}
    if str(column.get("Default") or "0") != "0":
        # One-time cleanup for rows created under the old 3-day default:
        # expiry carried the grace, so recompute it from the due date. The
        # ALTER below commits this UPDATE (DDL flushes pending writes).
        cursor.execute("UPDATE pppoe_subscriptions SET grace_days = 0, expiry_date = next_due_date WHERE grace_days = 3")
        cursor.execute("ALTER TABLE pppoe_subscriptions MODIFY COLUMN grace_days INT NOT NULL DEFAULT 0")
    cursor.execute("SHOW COLUMNS FROM pppoe_subscriptions LIKE 'ending_notice_on'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_subscriptions ADD COLUMN ending_notice_on DATE NULL")
    cursor.execute("SHOW COLUMNS FROM pppoe_subscriptions LIKE 'expired_notice_on'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_subscriptions ADD COLUMN expired_notice_on DATE NULL")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS pppoe_invoices (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          subscriber_id CHAR(36) NOT NULL,
          amount DECIMAL(10,2) NOT NULL,
          purpose VARCHAR(40) NOT NULL,
          status ENUM('pending','paid','void') NOT NULL DEFAULT 'pending',
          mpesa_reference VARCHAR(40) NULL,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          KEY idx_pppoe_invoice (subscriber_id, status)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS pppoe_payments (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          subscriber_id CHAR(36) NOT NULL,
          invoice_id CHAR(36) NULL,
          amount DECIMAL(10,2) NOT NULL,
          method VARCHAR(20) NOT NULL,
          mpesa_reference VARCHAR(40) NULL,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          KEY idx_pppoe_payment (subscriber_id, created_at)
        )
        """
    )
    # The access window the money bought (renew anchor -> new due date) so the
    # billings receipt can answer "what period did this payment cover".
    for table in ("pppoe_invoices", "pppoe_payments"):
        for column in ("covers_from", "covers_to"):
            cursor.execute(f"SHOW COLUMNS FROM {table} LIKE '{column}'")
            if cursor.fetchone() is None:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} DATETIME NULL")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS pppoe_stk_requests (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          subscriber_id CHAR(36) NOT NULL,
          package_id CHAR(36) NOT NULL,
          package_price DECIMAL(10,2) NOT NULL,
          amount DECIMAL(10,2) NOT NULL,
          phone VARCHAR(20) NOT NULL,
          checkout_id VARCHAR(64) NOT NULL,
          status ENUM('pending','processing','paid','failed') NOT NULL DEFAULT 'pending',
          last_error VARCHAR(255) NOT NULL DEFAULT '',
          paid_at TIMESTAMP NULL,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE KEY uq_stk_checkout (checkout_id),
          KEY idx_stk_subscriber (subscriber_id, status)
        )
        """
    )
    cursor.execute("SHOW COLUMNS FROM pppoe_stk_requests LIKE 'mpesa_code'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_stk_requests ADD COLUMN mpesa_code VARCHAR(20) NOT NULL DEFAULT ''")
    cursor.execute("SHOW COLUMNS FROM pppoe_stk_requests LIKE 'last_verified_at'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_stk_requests ADD COLUMN last_verified_at DATETIME NULL")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS pppoe_vouchers (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          subscriber_id CHAR(36) NOT NULL,
          stk_request_id CHAR(36) NULL,
          package_id CHAR(36) NULL,
          package_name VARCHAR(80) NOT NULL DEFAULT '',
          code VARCHAR(20) NOT NULL,
          amount DECIMAL(10,2) NOT NULL,
          days INT NULL,
          checkout_id VARCHAR(64) NULL,
          status ENUM('issued','used','void') NOT NULL DEFAULT 'issued',
          issued_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          used_at TIMESTAMP NULL,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE KEY uq_voucher_code (code),
          UNIQUE KEY uq_voucher_checkout (checkout_id),
          KEY idx_voucher_subscriber (subscriber_id, status)
        )
        """
    )
    cursor.execute("SHOW COLUMNS FROM pppoe_vouchers LIKE 'days'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE pppoe_vouchers ADD COLUMN days INT NULL")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS pppoe_events (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          subscriber_id CHAR(36) NOT NULL,
          actor_id CHAR(36) NOT NULL,
          action VARCHAR(40) NOT NULL,
          reason VARCHAR(160) NOT NULL DEFAULT '',
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          KEY idx_pppoe_event (subscriber_id, created_at)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS pppoe_move_notices (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          transfer_id CHAR(36) NOT NULL,
          from_router VARCHAR(120) NOT NULL DEFAULT '',
          to_router VARCHAR(120) NOT NULL DEFAULT '',
          moved_count INT NOT NULL DEFAULT 0,
          failed_count INT NOT NULL DEFAULT 0,
          detail VARCHAR(255) NOT NULL DEFAULT '',
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
          UNIQUE KEY uq_move_transfer (client_id, transfer_id),
          KEY idx_move_client (client_id, created_at)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS isp_radius_nas (
          router_id CHAR(36) NOT NULL PRIMARY KEY,
          nasname VARCHAR(128) NOT NULL,
          secret_sealed VARCHAR(255) NOT NULL,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS radcheck (
          id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
          username VARCHAR(64) NOT NULL DEFAULT '',
          attribute VARCHAR(64) NOT NULL DEFAULT '',
          op CHAR(2) NOT NULL DEFAULT '==',
          value VARCHAR(253) NOT NULL DEFAULT '',
          KEY username (username(32))
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS radreply (
          id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
          username VARCHAR(64) NOT NULL DEFAULT '',
          attribute VARCHAR(64) NOT NULL DEFAULT '',
          op CHAR(2) NOT NULL DEFAULT ':=',
          value VARCHAR(253) NOT NULL DEFAULT '',
          KEY username (username(32))
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS radusergroup (
          username VARCHAR(64) NOT NULL DEFAULT '',
          groupname VARCHAR(64) NOT NULL DEFAULT '',
          priority INT NOT NULL DEFAULT 1,
          KEY username (username(32))
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS radgroupreply (
          id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
          groupname VARCHAR(64) NOT NULL DEFAULT '',
          attribute VARCHAR(64) NOT NULL DEFAULT '',
          op CHAR(2) NOT NULL DEFAULT ':=',
          value VARCHAR(253) NOT NULL DEFAULT '',
          KEY groupname (groupname(32))
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS radacct (
          radacctid BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
          acctsessionid VARCHAR(64) NOT NULL DEFAULT '',
          acctuniqueid VARCHAR(32) NOT NULL DEFAULT '',
          username VARCHAR(64) NOT NULL DEFAULT '',
          nasipaddress VARCHAR(15) NOT NULL DEFAULT '',
          acctstarttime DATETIME NULL,
          acctupdatetime DATETIME NULL,
          acctstoptime DATETIME NULL,
          acctsessiontime INT UNSIGNED NULL,
          acctinputoctets BIGINT NULL,
          acctoutputoctets BIGINT NULL,
          callingstationid VARCHAR(50) NULL,
          acctterminatecause VARCHAR(32) NULL,
          framedipaddress VARCHAR(15) NULL,
          KEY username (username),
          KEY acctstoptime (acctstoptime),
          KEY idx_radacct_framed (framedipaddress, acctstoptime)
        )
        """
    )
    # The portal's captive-page lookup filters radacct by framedipaddress on
    # every request; without this index each hit scans the whole table.
    cursor.execute("SHOW INDEX FROM radacct WHERE Key_name = 'idx_radacct_framed'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE radacct ADD KEY idx_radacct_framed (framedipaddress, acctstoptime)")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS nas (
          id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
          nasname VARCHAR(128) NOT NULL,
          shortname VARCHAR(32) NULL,
          type VARCHAR(30) NULL DEFAULT 'mikrotik',
          ports INT NULL,
          secret VARCHAR(255) NOT NULL DEFAULT '',
          description VARCHAR(200) NULL,
          UNIQUE KEY nasname (nasname)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS isp_expenses (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          kind ENUM('expense','stock') NOT NULL DEFAULT 'expense',
          detail VARCHAR(160) NOT NULL,
          quantity VARCHAR(60) NOT NULL DEFAULT '',
          supplier VARCHAR(120) NOT NULL DEFAULT '',
          supplier_phone VARCHAR(32) NOT NULL DEFAULT '',
          amount DECIMAL(12,2) NOT NULL,
          status ENUM('paid','unpaid') NOT NULL DEFAULT 'paid',
          reference VARCHAR(80) NOT NULL DEFAULT '',
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          KEY idx_expense_client (client_id, kind, created_at)
        )
        """
    )
    cursor.execute("SHOW COLUMNS FROM isp_expenses LIKE 'supplier_phone'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE isp_expenses ADD COLUMN supplier_phone VARCHAR(32) NOT NULL DEFAULT ''")
    cursor.execute("SHOW COLUMNS FROM isp_expenses LIKE 'status'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE isp_expenses ADD COLUMN status ENUM('paid','unpaid') NOT NULL DEFAULT 'paid'")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS isp_stock_items (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          category VARCHAR(120) NOT NULL DEFAULT '',
          name VARCHAR(160) NOT NULL,
          description VARCHAR(255) NOT NULL DEFAULT '',
          image_data_url MEDIUMTEXT NULL,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          KEY idx_stock_item (client_id, name)
        )
        """
    )


def client_id_from(cursor, token):
    raw = (token or {}).get("isp_client_session")
    if not raw:
        raise PppoeError(401, "Sign in to the ISP client account before managing PPPoE clients.")
    cursor.execute(
        "SELECT account_id FROM isp_sessions WHERE token = %s AND account_kind = 'client'",
        (raw,),
    )
    row = cursor.fetchone()
    if not row:
        raise PppoeError(401, "Sign in to the ISP client account before managing PPPoE clients.")
    cursor.execute("SELECT status FROM isp_clients WHERE id = %s", (row["account_id"],))
    account = cursor.fetchone()
    if not account or account["status"] != "approved":
        raise PppoeError(403, "That account is still waiting for approval.")
    return row["account_id"]


def allow_username_check(client_id):
    now = time.time()
    if len(CHECKS) > 20000:
        for key, hits in list(CHECKS.items()):
            recent = [item for item in hits if now - item < 60]
            if recent:
                CHECKS[key] = recent
            else:
                del CHECKS[key]
    recent = [item for item in CHECKS.get(client_id, []) if now - item < 60]
    if len(recent) >= 30:
        return False
    recent.append(now)
    CHECKS[client_id] = recent
    return True


def stamp(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def as_day(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parsed = pppoe_service.parse_day(value)
    return None if parsed == "invalid" else parsed


def write_radius(cursor, username, plan):
    built = pppoe_service.radius_plan(plan)
    cursor.execute("DELETE FROM radcheck WHERE username = %s", (username,))
    cursor.execute("DELETE FROM radreply WHERE username = %s", (username,))
    cursor.execute("DELETE FROM radusergroup WHERE username = %s", (username,))
    for row in built["checks"]:
        cursor.execute(
            "INSERT INTO radcheck (username, attribute, op, value) VALUES (%s, %s, %s, %s)",
            (username, row["attribute"], row["op"], row["value"]),
        )
    for row in built["replies"]:
        cursor.execute(
            "INSERT INTO radreply (username, attribute, op, value) VALUES (%s, %s, %s, %s)",
            (username, row["attribute"], row["op"], row["value"]),
        )
    cursor.execute(
        "INSERT INTO radusergroup (username, groupname, priority) VALUES (%s, %s, 1)",
        (username, built["group"]),
    )
    cursor.execute("DELETE FROM radgroupreply WHERE groupname = %s", (built["group"],))
    for row in built["groupReplies"]:
        cursor.execute(
            "INSERT INTO radgroupreply (groupname, attribute, op, value) VALUES (%s, %s, %s, %s)",
            (built["group"], row["attribute"], row["op"], row["value"]),
        )
    return built


def ensure_nas(cursor, router):
    nasname = router.get("tunnel_ip") or router["id"]
    cursor.execute("SELECT secret_sealed FROM isp_radius_nas WHERE router_id = %s", (router["id"],))
    existing = cursor.fetchone()
    if existing:
        try:
            known = routeros_api.open_password(existing["secret_sealed"])
        except routeros_api.RouterError:
            return None
        cursor.execute(
            """
            INSERT INTO nas (nasname, shortname, type, secret, description)
            VALUES (%s, %s, 'mikrotik', %s, %s)
            ON DUPLICATE KEY UPDATE secret = VALUES(secret), description = VALUES(description)
            """,
            (nasname, str(router.get("name") or "")[:32], known, router["id"]),
        )
        cursor.execute("UPDATE isp_radius_nas SET nasname = %s WHERE router_id = %s", (nasname, router["id"]))
        _drop_nas_cache()
        return None
    secret = secrets.token_urlsafe(18)
    sealed = routeros_api.seal_password(secret)
    cursor.execute(
        "INSERT INTO isp_radius_nas (router_id, nasname, secret_sealed) VALUES (%s, %s, %s)",
        (router["id"], nasname, sealed),
    )
    cursor.execute(
        """
        INSERT INTO nas (nasname, shortname, type, secret, description)
        VALUES (%s, %s, 'mikrotik', %s, %s)
        ON DUPLICATE KEY UPDATE secret = VALUES(secret), description = VALUES(description)
        """,
        (nasname, str(router.get("name") or "")[:32], secret, router["id"]),
    )
    _drop_nas_cache()
    return secret


def _drop_nas_cache():
    # Deferred import: radius_server already imports this module at top level.
    try:
        import radius_server

        radius_server.nas_cache_clear()
    except Exception:
        pass


DISCONNECT_REQUEST = 40
COA_REQUEST = 43
MIKROTIK_VENDOR = 14988
MIKROTIK_RATE_LIMIT = 8


def send_disconnect(host, secret, username, session_id="", framed=""):
    return _send_dynamic(DISCONNECT_REQUEST, host, secret, username, session_id, framed)


def send_rate_change(host, secret, username, rate_limit, session_id="", framed=""):
    """CoA-Request (RFC 5176) that re-rates a live session in place."""
    rate = rate_limit.encode()
    inner = bytes([MIKROTIK_RATE_LIMIT, len(rate) + 2]) + rate
    vsa = MIKROTIK_VENDOR.to_bytes(4, "big") + inner
    return _send_dynamic(COA_REQUEST, host, secret, username, session_id, framed, bytes([26, len(vsa) + 2]) + vsa)


def _send_dynamic(code, host, secret, username, session_id="", framed="", extra=b""):
    if not host or not secret:
        return "queued"
    identifier = secrets.randbelow(256)
    user = username.encode()
    attributes = bytes([1, len(user) + 2]) + user
    if session_id:
        sid = session_id.encode()
        attributes += bytes([44, len(sid) + 2]) + sid
    if framed:
        try:
            attributes += bytes([8, 6]) + socket.inet_aton(framed)
        except OSError:
            pass
    attributes += extra
    length = 20 + len(attributes)
    head = bytes([code, identifier, length >> 8, length & 255])
    authenticator = hashlib.md5(head + bytes(16) + attributes + secret.encode()).digest()
    packet = head + authenticator + attributes
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # PoD ACKs over the tunnel answer in tens of milliseconds — 0.8s is a
        # generous wait and keeps a silent NAS from stalling the API for 2s.
        sock.settimeout(0.8)
        sock.sendto(packet, (host, 3799))
        try:
            data, _source = sock.recvfrom(4096)
            # ACK is code + 1 (41 / 44), NAK is code + 2 (42 / 45).
            if data and data[0] == code + 1:
                return "sent"
            if data and data[0] == code + 2:
                return "refused"
        except socket.timeout:
            return "no-answer"
        finally:
            sock.close()
    except OSError:
        return "queued"


def log_event(cursor, client_id, subscriber_id, actor_id, action, reason=""):
    cursor.execute(
        """
        INSERT INTO pppoe_events (id, client_id, subscriber_id, actor_id, action, reason)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (str(uuid.uuid4()), client_id, subscriber_id, actor_id, action, reason[:160]),
    )


def load_router(cursor, client_id, router_id):
    cursor.execute(
        """
        SELECT id, name, site, status, tunnel_status, tunnel_ip, ip_pool_start, ip_pool_end, pppoe_interface
        FROM isp_mikrotik_devices
        WHERE id = %s AND client_id = %s
        """,
        (router_id, client_id),
    )
    row = cursor.fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "site": row["site"],
        "status": row["status"],
        "tunnelStatus": row["tunnel_status"],
        "tunnel_ip": row["tunnel_ip"],
        "poolStart": row.get("ip_pool_start"),
        "poolEnd": row.get("ip_pool_end"),
        "interface": row.get("pppoe_interface") or "",
    }


def load_package(cursor, client_id, package_id):
    cursor.execute(
        """
        SELECT id, name, link_kind, price, download_mbps, upload_mbps, status, availability_routers, simultaneous_devices,
               burst_enabled, burst_time_seconds
        FROM isp_packages
        WHERE id = %s AND client_id = %s
        """,
        (package_id, client_id),
    )
    row = cursor.fetchone()
    if not row:
        return None
    try:
        routers = json.loads(row["availability_routers"] or "[]")
    except json.JSONDecodeError:
        routers = []
    return {
        "id": row["id"],
        "name": row["name"],
        "linkKind": row.get("link_kind") or "retail",
        "price": format(Decimal(row["price"]), ".2f"),
        "downloadMbps": int(row["download_mbps"]),
        "uploadMbps": int(row["upload_mbps"]),
        "burstEnabled": bool(row.get("burst_enabled")),
        "burstTimeSeconds": int(row.get("burst_time_seconds") or pppoe_service.DEFAULT_BURST_SECONDS),
        "status": row["status"],
        "devices": int(row["simultaneous_devices"] or 0),
        "routers": routers if isinstance(routers, list) else [],
    }


def context_for(cursor, client_id, payload, ignore_id=None):
    cursor.execute("SELECT pppoe_username FROM pppoe_subscribers")
    names = {row["pppoe_username"] for row in cursor.fetchall()}
    cursor.execute("SELECT username FROM radcheck")
    names.update(row["username"] for row in cursor.fetchall())
    if ignore_id:
        cursor.execute("SELECT pppoe_username FROM pppoe_subscribers WHERE id = %s", (ignore_id,))
        own = cursor.fetchone()
        if own:
            names.discard(own["pppoe_username"])
    cursor.execute("SELECT router_serial FROM pppoe_subscribers WHERE router_serial IS NOT NULL AND router_serial <> ''")
    serials = {row["router_serial"] for row in cursor.fetchall()}
    # Phones only clash inside this ISP account: the same customer may hold
    # accounts under several ISPs. Owners map a shared phone to the primary
    # account so a repeat registers as a sub-account instead of an error.
    cursor.execute(
        """
        SELECT id, first_name, last_name, phone, parent_id
        FROM pppoe_subscribers
        WHERE client_id = %s AND deleted = 0 AND phone <> ''
        ORDER BY created_at
        """,
        (client_id,),
    )
    owners = {}
    for row in cursor.fetchall():
        if row["phone"] not in owners:
            owners[row["phone"]] = {
                "id": row["parent_id"] or row["id"],
                "name": f"{row['first_name'] or ''} {row['last_name'] or ''}".strip(),
            }
    phones = set(owners)
    router = load_router(cursor, client_id, str(payload.get("routerId") or ""))
    package = load_package(cursor, client_id, str(payload.get("packageId") or ""))
    cursor.execute("SELECT static_ip FROM pppoe_subscribers WHERE static_ip IS NOT NULL AND static_ip <> ''")
    used = {row["static_ip"] for row in cursor.fetchall()}
    cursor.execute("SELECT routed_prefix FROM pppoe_subscribers WHERE routed_prefix IS NOT NULL AND routed_prefix <> ''")
    prefixes = {row["routed_prefix"] for row in cursor.fetchall()}
    if ignore_id:
        cursor.execute("SELECT static_ip, routed_prefix FROM pppoe_subscribers WHERE id = %s", (ignore_id,))
        own = cursor.fetchone()
        if own:
            used.discard(own["static_ip"])
            prefixes.discard(own["routed_prefix"])
    # Networks a routed prefix may never swallow: the client PPPoE pool every
    # router shares, the portal netmap space, and the management tunnel itself.
    reserved = [routeros_api.PPPOE_NETWORK, f"{routeros_api.PORTAL_MAP_PREFIX}.0.0/16"]
    try:
        import wg_host

        reserved.append(str(wg_host.tunnel_network()))
    except Exception:
        pass
    pool = None
    interfaces = None
    if router and router.get("poolStart") and router.get("poolEnd"):
        pool = {"start": router["poolStart"], "end": router["poolEnd"]}
    if router and router.get("interface"):
        interfaces = [router["interface"]]
    return {
        "usernames": names,
        "serials": serials,
        "phones": phones,
        "phoneOwners": owners,
        "router": router,
        "package": package,
        "usedIps": used,
        "routedPrefixes": prefixes,
        "reservedNets": reserved,
        "interfaces": interfaces,
        "pool": pool,
    }


def begin(cursor):
    cursor.connection.begin()


def finish(cursor):
    cursor.connection.commit()


def abort(cursor):
    cursor.connection.rollback()


def create_invoice(cursor, client_id, subscriber_id, amount, purpose, status, reference=None, covers_from=None, covers_to=None):
    invoice_id = str(uuid.uuid4())
    cursor.execute(
        """
        INSERT INTO pppoe_invoices (id, client_id, subscriber_id, amount, purpose, status, mpesa_reference, covers_from, covers_to)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (invoice_id, client_id, subscriber_id, amount, purpose, status, reference, covers_from, covers_to),
    )
    return invoice_id


def create_payment(cursor, client_id, subscriber_id, invoice_id, amount, method, reference, covers_from=None, covers_to=None):
    cursor.execute(
        """
        INSERT INTO pppoe_payments (id, client_id, subscriber_id, invoice_id, amount, method, mpesa_reference, covers_from, covers_to)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (str(uuid.uuid4()), client_id, subscriber_id, invoice_id, amount, method, reference or None, covers_from, covers_to),
    )


VOUCHER_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ"


def voucher_code():
    """Short one-time voucher code: four digits and a letter, like 4821K.

    Fixed positions remove look-alike ambiguity — the last character is
    always a letter (I, L and O excluded), the rest always digits.
    """
    digits = "".join(secrets.choice("0123456789") for _ in range(4))
    return digits + secrets.choice(VOUCHER_LETTERS)


def issue_voucher(cursor, client_id, subscriber_id, payload):
    """Record the one-time voucher a successful recharge bought.

    Keyed by the Daraja checkout id so repeated calls for the same payment
    return the same voucher instead of minting duplicates.
    """
    checkout_id = str(payload.get("checkoutId") or "").strip()[:64] or None
    if checkout_id:
        cursor.execute(
            "SELECT id, code, status FROM pppoe_vouchers WHERE checkout_id = %s",
            (checkout_id,),
        )
        existing = cursor.fetchone()
        if existing:
            return existing
    amount = Decimal(str(payload.get("amount") or "0"))
    code = voucher_code()
    for _attempt in range(10):
        cursor.execute("SELECT id FROM pppoe_vouchers WHERE code = %s", (code,))
        if not cursor.fetchone():
            break
        code = voucher_code()
    voucher_id = str(uuid.uuid4())
    try:
        days = int(payload["days"])
    except (KeyError, TypeError, ValueError):
        days = None
    cursor.execute(
        """
        INSERT INTO pppoe_vouchers
          (id, client_id, subscriber_id, stk_request_id, package_id, package_name, code, amount, checkout_id, days)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            voucher_id,
            client_id,
            subscriber_id,
            str(payload.get("stkRequestId") or "")[:36] or None,
            str(payload.get("packageId") or "")[:36] or None,
            str(payload.get("packageName") or "")[:80],
            code,
            format(amount, ".2f"),
            checkout_id,
            days,
        ),
    )
    return {"id": voucher_id, "code": code, "status": "issued"}


def voucher_for_checkout(cursor, checkout_id):
    cursor.execute(
        "SELECT id, code, status FROM pppoe_vouchers WHERE checkout_id = %s",
        (str(checkout_id or "")[:64],),
    )
    return cursor.fetchone()


def voucher_detail(cursor, code, client_id=None):
    """Receipt details for the thank-you page, or None for an unknown code."""
    scope = " AND v.client_id = %s" if client_id else ""
    params = (str(code or "").strip().upper()[:20], client_id) if client_id else (str(code or "").strip().upper()[:20],)
    cursor.execute(
        f"""
        SELECT v.code, v.client_id, v.amount, v.days, v.status, v.issued_at, v.used_at,
               COALESCE(NULLIF(v.package_name, ''), p.name, 'Subscription') AS package_name,
               s.first_name, s.last_name, s.pppoe_username,
               sub.next_due_date, sub.expiry_date, sub.cycle_days, sub.price AS package_price,
               r.package_price AS quoted_price
        FROM pppoe_vouchers v
        JOIN pppoe_subscribers s ON s.id = v.subscriber_id
        LEFT JOIN isp_packages p ON p.id = v.package_id
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = v.subscriber_id
        LEFT JOIN pppoe_stk_requests r ON r.checkout_id = v.checkout_id
        WHERE v.code = %s{scope}
        """,
        params,
    )
    row = cursor.fetchone()
    if not row:
        return None
    price = row.get("quoted_price") if row.get("quoted_price") is not None else row.get("package_price")
    days = row.get("days")
    if days is None:
        days = pppoe_service.days_purchased(row.get("amount"), price, row.get("cycle_days") or 30)
    row["days_purchased"] = days
    return row


def mark_vouchers_used(cursor, usernames):
    """Consume a subscriber's issued vouchers once their session is live.

    A voucher is single-use by design: once RADIUS accounting shows the
    subscriber online it flips to 'used' and can never be applied again.
    """
    names = [str(name) for name in usernames if str(name or "").strip()]
    if not names:
        return 0
    marks = ", ".join(["%s"] * len(names))
    cursor.execute(
        f"""
        UPDATE pppoe_vouchers v
        JOIN pppoe_subscribers s ON s.id = v.subscriber_id
        SET v.status = 'used', v.used_at = NOW()
        WHERE v.status = 'issued' AND s.service = 'pppoe' AND s.pppoe_username IN ({marks})
        """,
        names,
    )
    return cursor.rowcount


def mark_hotspot_vouchers_used(cursor, usernames):
    """Consume issued hotspot vouchers whose login shows a live session."""
    names = [str(name) for name in usernames if str(name or "").strip()]
    if not names:
        return 0
    marks = ", ".join(["%s"] * len(names))
    cursor.execute(
        f"""
        UPDATE hotspot_vouchers
        SET status = 'used', used_at = NOW()
        WHERE status = 'issued' AND username IN ({marks})
        """,
        names,
    )
    return cursor.rowcount


def register_subscriber(cursor, client_id, payload):
    context = context_for(cursor, client_id, payload)
    checked = pppoe_service.validate_pppoe_provisioning(payload, context)
    if checked["errors"]:
        raise PppoeError(400, checked["errors"][0]["message"], {"errors": checked["errors"], "warnings": checked["warnings"]})
    plan = checked["normalized"]
    subscriber_id = str(uuid.uuid4())
    sealed = routeros_api.seal_password(plan["password"])
    net = Decimal(plan["price"]) - Decimal(plan["discount"])
    begin(cursor)
    try:
        cursor.execute(
            """
            INSERT INTO pppoe_subscribers (
              id, client_id, first_name, last_name, phone, email, building_name, house_number,
              pppoe_username, password_sealed, router_id, package_id, router_serial, static_ip,
              link_kind, link_label, routed_prefix, wifi_ssid, wifi_password,
              session_limit, access_interface, mtu, status, start_date, created_by, parent_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                subscriber_id,
                client_id,
                plan["firstName"],
                plan["lastName"],
                plan["phone"],
                plan["email"],
                plan["buildingName"],
                plan["houseNumber"],
                plan["username"],
                sealed,
                plan["routerId"],
                plan["packageId"],
                plan["serial"] or None,
                plan["staticIp"],
                plan["linkKind"],
                plan["linkLabel"],
                plan["routedPrefix"],
                plan["wifiName"],
                plan["wifiPassword"],
                plan["sessionLimit"],
                plan["accessInterface"],
                plan["mtu"],
                plan["status"],
                plan["startDate"],
                client_id,
                plan.get("parentId"),
            ),
        )
        billing = "paid" if Decimal(plan["initialPayment"]) >= net and net > 0 else "pending"
        cursor.execute(
            """
            INSERT INTO pppoe_subscriptions (
              id, subscriber_id, package_id, price, billing_cycle, cycle_days, start_date,
              next_due_date, expiry_date, grace_days, auto_renew, billing_status, discount, discount_reason
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                subscriber_id,
                plan["packageId"],
                plan["price"],
                plan["billingCycle"],
                plan["cycleDays"],
                plan["startDate"],
                plan["nextDueDate"],
                plan["expiryDate"],
                plan["graceDays"],
                1 if plan["autoRenew"] else 0,
                billing,
                plan["discount"],
                plan["discountReason"],
            ),
        )
        if net > 0:
            invoice_status = "paid" if Decimal(plan["initialPayment"]) >= net else "pending"
            invoice_id = create_invoice(
                cursor, client_id, subscriber_id, format(net, ".2f"), "subscription", invoice_status,
                covers_from=plan["startDate"], covers_to=plan["nextDueDate"],
            )
            if Decimal(plan["initialPayment"]) > 0:
                create_payment(
                    cursor, client_id, subscriber_id, invoice_id, plan["initialPayment"], "manual",
                    payload.get("mpesaReference"), covers_from=plan["startDate"], covers_to=plan["nextDueDate"],
                )
        write_radius(
            cursor,
            plan["username"],
            {
                **plan,
                "sessionLimit": effective_session_limit(plan["sessionLimit"], (context.get("package") or {}).get("devices")),
            },
        )
        issued = ensure_nas(cursor, context["router"])
        log_event(cursor, client_id, subscriber_id, client_id, "register", plan["status"])
        finish(cursor)
    except PppoeError:
        abort(cursor)
        raise
    except Exception as error:
        abort(cursor)
        reason = str(error)
        if plan["password"] and plan["password"] in reason:
            reason = "The PPPoE client could not be saved. Nothing was provisioned."
        raise PppoeError(400, reason or "The PPPoE client could not be saved. Nothing was provisioned.") from error
    body = subscriber_detail(cursor, client_id, subscriber_id)
    body["warnings"] = checked["warnings"]
    body["password"] = plan["password"]
    if issued:
        body["radiusSecret"] = issued
    try:
        import pppoe_notify

        pppoe_notify.notify_account_created(
            cursor,
            subscriber_id,
            paid=billing == "paid" or net <= 0,
            extra={"password": plan["password"]},
            ref=str(payload.get("ticketRef") or ""),
        )
    except Exception as error:
        print(f"event=pppoe-created-sms sub={subscriber_id} error={error}", flush=True)
        try:
            import api as api_mod

            api_mod.log_communication_dispatch(
                cursor, client_id, "sms", "own", plan["phone"], "Account created", "",
                {"ok": False, "reason": str(error)[:400]},
                client=f"{plan.get('firstName') or ''} {plan.get('lastName') or ''}".strip(),
                ref=str(payload.get("ticketRef") or ""),
            )
        except Exception:
            pass
    return body


def list_routers(cursor, client_id):
    cursor.execute(
        """
        SELECT id, name, site, status, tunnel_status
        FROM isp_mikrotik_devices
        WHERE client_id = %s AND status = 'active'
        ORDER BY name
        """,
        (client_id,),
    )
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "site": row["site"],
            "status": row["status"],
            "tunnelStatus": row["tunnel_status"],
        }
        for row in cursor.fetchall()
    ]


def packages_for_router(cursor, client_id, router_id):
    if not load_router(cursor, client_id, router_id):
        raise PppoeError(404, "That router was not found.")
    cursor.execute(
        """
        SELECT id, name, price, download_mbps, upload_mbps, status, availability_routers
        FROM isp_packages
        WHERE client_id = %s AND status = 'active'
        ORDER BY name
        """,
        (client_id,),
    )
    packages = []
    for row in cursor.fetchall():
        package = load_package(cursor, client_id, row["id"])
        if package and router_id in {str(item) for item in package["routers"]}:
            packages.append(
                {
                    "id": package["id"],
                    "name": package["name"],
                    "linkKind": package["linkKind"],
                    "price": package["price"],
                    "downloadMbps": package["downloadMbps"],
                    "uploadMbps": package["uploadMbps"],
                    "cycleDays": package_cycle_days(cursor, client_id, package["id"]),
                }
            )
    return packages


def username_taken(cursor, username, ignore_id=None):
    candidates = {username.lower()} | {alias.lower() for alias in pppoe_service.phone_variants(username)}
    marks = ", ".join(["%s"] * len(candidates))
    own = None
    if ignore_id:
        cursor.execute("SELECT pppoe_username FROM pppoe_subscribers WHERE id = %s", (ignore_id,))
        found = cursor.fetchone()
        own = found["pppoe_username"].lower() if found else None
    cursor.execute(
        f"SELECT id FROM pppoe_subscribers WHERE LOWER(pppoe_username) IN ({marks}) AND id <> %s",
        [*candidates, ignore_id or ""],
    )
    if cursor.fetchone() is not None:
        return True
    cursor.execute(
        f"SELECT id FROM radcheck WHERE LOWER(username) IN ({marks}) AND LOWER(username) <> %s",
        [*candidates, own or ""],
    )
    return cursor.fetchone() is not None


def check_username(cursor, client_id, username):
    if not allow_username_check(client_id):
        raise PppoeError(429, "Too many username checks. Wait a moment and try again.")
    text = pppoe_service.clean_username(username)
    return {"username": text, "available": not username_taken(cursor, text)}


def public_row(row):
    today = date.today()
    status = effective_subscriber_status(row["status"], row.get("start_date"), row.get("expiry_date"), today)
    billing = effective_billing_status(row.get("billing_status"), row.get("next_due_date"), today)
    return {
        "id": row["id"],
        "firstName": row["first_name"],
        "lastName": row["last_name"],
        "phone": row["phone"],
        "email": row["email"],
        "buildingName": row.get("building_name") or "",
        "houseNumber": row.get("house_number") or "",
        "username": row["pppoe_username"],
        "routerId": row["router_id"],
        "routerName": row.get("router_name") or "",
        "routerTunnelStatus": row.get("tunnel_status") or "unknown",
        "packageId": row["package_id"],
        "packageName": row.get("package_name") or "",
        "serial": row.get("router_serial") or "",
        "wifiName": row.get("wifi_ssid") or "",
        "wifiPassword": row.get("wifi_password") or "",
        "linkKind": row.get("package_link_kind") or row.get("link_kind") or "retail",
        "linkLabel": row.get("link_label") or "",
        "routedPrefix": row.get("routed_prefix") or "",
        "parentId": row.get("parent_id"),
        "status": status,
        "connection": pppoe_service.connection_label(
            int(row.get("open_sessions") or 0),
            int(row.get("any_sessions") or 0) > 0,
            row.get("tunnel_status") or "unknown",
        ),
        "routerStatus": pppoe_service.router_status(
            status,
            row.get("open_sessions") or 0,
            as_day(row.get("expiry_date")),
            today,
            row.get("last_action") or "",
            row.get("tunnel_status") or "unknown",
            int(row.get("any_sessions") or 0) > 0,
        ),
        "billingStatus": billing,
        "expiry": stamp(row.get("expiry_date")),
        "price": format(Decimal(row["price"]), ".2f") if row.get("price") is not None else None,
        "downloadMbps": None if row.get("download_mbps") is None else int(row["download_mbps"]),
        "uploadMbps": None if row.get("upload_mbps") is None else int(row["upload_mbps"]),
    }


def human_bytes(value):
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def subscriber_used_percent(row):
    """How much of the current paid period the client has used up, as a percent.

    Packages with a data allowance measure bytes against the cap; uncapped
    packages measure days elapsed inside the current billing window.
    """
    amount = row.get("data_allowance_amount")
    unit = str(row.get("data_allowance_unit") or "").upper()
    used_bytes = int(row.get("cycle_bytes") or 0)
    if amount is not None and unit in {"MB", "GB"}:
        allowance = Decimal(amount) * (1024 ** 2 if unit == "MB" else 1024 ** 3)
        if allowance > 0:
            pct = min(999, int(Decimal(used_bytes) * 100 // allowance))
            return pct, f"{human_bytes(used_bytes)} of {amount} {unit}"
    expiry = as_day(row.get("expiry_date"))
    if not expiry:
        return None, ""
    cycle = max(1, int(row.get("cycle_days") or 30))
    # expiry carries the grace days, so the paid window starts grace days
    # before expiry minus the cycle length.
    period_start = expiry - timedelta(days=cycle + int(row.get("grace_days") or 0))
    start = as_day(row.get("sub_start"))
    if start and start > period_start:
        period_start = start
    span = max(1, (expiry - period_start).days)
    elapsed = max(0, (date.today() - period_start).days)
    return min(100, elapsed * 100 // span), f"{min(elapsed, span)} of {span} days"


def effective_subscriber_status(status, start_date, expiry_date, today=None):
    """Status the UI should show right now — includes pending→active and
    active→expired even before the background sweep writes the row."""
    day = today or date.today()
    return pppoe_service.job_transition(status, as_day(start_date), as_day(expiry_date), day) or status


def effective_billing_status(billing_status, next_due_date, today=None):
    day = today or date.today()
    due = as_day(next_due_date)
    if billing_status == "pending" and due and day > due:
        return "overdue"
    return billing_status or "pending"


def list_subscribers(cursor, client_id, query, service="pppoe"):
    # Read-only list: never CoA / apply RADIUS here. Background reconcile
    # enforces; badges use effective_* so the UI does not wait for the sweep.
    where = ["s.client_id = %s", "s.service = %s", "s.deleted = 0"]
    args = [client_id, service]
    router = (query.get("router") or [""])[0]
    package = (query.get("package") or [""])[0]
    status = (query.get("status") or [""])[0]
    billing = (query.get("billing") or [""])[0]
    search = (query.get("q") or [""])[0].strip()
    if router:
        where.append("s.router_id = %s")
        args.append(router)
    if package:
        where.append("s.package_id = %s")
        args.append(package)
    router_states = {"surfing", "connected", "not_surfing", "expired", "expired_online", "suspended", "suspended_online", "disconnecting", "disconnected", "pending_activation"}
    if status in router_states or status in {"online", "offline", "unknown"}:
        pass
    elif status:
        where.append("s.status = %s")
        args.append(status)
    if billing:
        where.append("sub.billing_status = %s")
        args.append(billing)
    kind = (query.get("kind") or [""])[0]
    if kind in ("retail", "wholesale"):
        where.append("COALESCE(p.link_kind, s.link_kind) = %s")
        args.append(kind)
    if search:
        where.append("(s.first_name LIKE %s OR s.last_name LIKE %s OR s.phone LIKE %s OR s.pppoe_username LIKE %s OR s.router_serial LIKE %s)")
        like = f"%{search}%"
        args.extend([like, like, like, like, like])
    try:
        limit = min(1000, max(1, int((query.get("limit") or ["1000"])[0])))
        offset = max(0, int((query.get("offset") or ["0"])[0]))
    except ValueError as error:
        raise PppoeError(400, "Enter a valid page size.") from error
    sql = f"""
        SELECT s.*, sub.billing_status, sub.expiry_date, sub.price, sub.next_due_date,
               sub.cycle_days, sub.grace_days, sub.start_date AS sub_start,
               p.name AS package_name, p.link_kind AS package_link_kind, p.download_mbps, p.upload_mbps,
               p.data_allowance_amount, p.data_allowance_unit,
               d.name AS router_name, d.tunnel_status,
               (SELECT COUNT(*) FROM radacct a WHERE a.username = s.pppoe_username AND a.acctstoptime IS NULL) AS open_sessions,
               (SELECT COUNT(*) FROM radacct a WHERE a.username = s.pppoe_username) AS any_sessions,
               (SELECT e.action FROM pppoe_events e WHERE e.subscriber_id = s.id ORDER BY e.created_at DESC LIMIT 1) AS last_action,
               (SELECT COALESCE(SUM(a.acctinputoctets + a.acctoutputoctets), 0) FROM radacct a
                WHERE a.username = s.pppoe_username
                  AND a.acctstarttime >= GREATEST(COALESCE(sub.start_date, '1970-01-01'), DATE_SUB(COALESCE(sub.expiry_date, CURDATE()), INTERVAL COALESCE(sub.cycle_days, 30) DAY))
               ) AS cycle_bytes
        FROM pppoe_subscribers s
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        LEFT JOIN isp_packages p ON p.id = s.package_id
        LEFT JOIN isp_mikrotik_devices d ON d.id = s.router_id
        WHERE {' AND '.join(where)}
    """
    cursor.execute(sql, args)
    rows = []
    for row in cursor.fetchall():
        public = public_row(row)
        percent, detail = subscriber_used_percent(row)
        public["usedPercent"] = percent
        public["usedDetail"] = detail
        rows.append(public)
    # Keep each family together: a sub-account sorts under its parent's usage
    # position, listed right after the parent row.
    by_id = {row["id"]: row for row in rows}

    def sort_key(row):
        return (-1 if row["usedPercent"] is None else -row["usedPercent"], row["firstName"], row["lastName"])

    def family_key(row):
        anchor = by_id.get(row["parentId"] or "") or row
        return (*sort_key(anchor), 0 if anchor is row else 1, row["firstName"], row["lastName"])

    rows.sort(key=family_key)
    if status in router_states:
        # Match dashboard cards: expired covers online/offline expiry, and
        # disconnected covers suspended or offline (same as analysis_bucket).
        if status == "expired":
            wanted = {"expired", "expired_online"}
        elif status == "suspended":
            wanted = {"suspended", "suspended_online"}
        elif status == "disconnected":
            wanted = {"disconnecting", "disconnected", "suspended", "suspended_online"}
        elif status == "not_surfing":
            wanted = {"not_surfing", "pending_activation"}
        else:
            wanted = {status}
        rows = [row for row in rows if row["routerStatus"] in wanted]
    elif status in {"online", "offline", "unknown"}:
        rows = [row for row in rows if row["connection"] == status]
    total = len(rows)
    return {
        "subscribers": rows[offset:offset + limit],
        "total": total,
        "limit": limit,
        "offset": offset,
        "routers": list_routers(cursor, client_id),
        "packages": [
            {"id": item["id"], "name": item["name"]}
            for item in cursor_packages(cursor, client_id)
        ],
    }


def cursor_packages(cursor, client_id):
    cursor.execute(
        "SELECT id, name FROM isp_packages WHERE client_id = %s ORDER BY name",
        (client_id,),
    )
    return [{"id": row["id"], "name": row["name"]} for row in cursor.fetchall()]


def require_owned(cursor, client_id, subscriber_id):
    cursor.execute(
        """
        SELECT s.*, sub.id AS subscription_id, sub.billing_status, sub.expiry_date, sub.price, sub.next_due_date, sub.billing_cycle,
               sub.cycle_days, sub.grace_days, sub.auto_renew, sub.discount, sub.discount_reason, sub.start_date AS sub_start,
               p.name AS package_name, p.link_kind AS package_link_kind, p.download_mbps, p.upload_mbps, p.simultaneous_devices AS package_devices,
               p.burst_enabled, p.burst_time_seconds,
               d.name AS router_name, d.tunnel_status, d.tunnel_ip, d.api_secret,
               (SELECT e.action FROM pppoe_events e WHERE e.subscriber_id = s.id ORDER BY e.created_at DESC LIMIT 1) AS last_action
        FROM pppoe_subscribers s
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        LEFT JOIN isp_packages p ON p.id = s.package_id
        LEFT JOIN isp_mikrotik_devices d ON d.id = s.router_id
        WHERE s.id = %s AND s.client_id = %s AND s.deleted = 0
        """,
        (subscriber_id, client_id),
    )
    row = cursor.fetchone()
    if not row:
        raise PppoeError(404, "That PPPoE client was not found.")
    cursor.execute(
        "SELECT COUNT(*) AS open_sessions FROM radacct WHERE username = %s AND acctstoptime IS NULL",
        (row["pppoe_username"],),
    )
    row["open_sessions"] = cursor.fetchone()["open_sessions"]
    cursor.execute("SELECT COUNT(*) AS any_sessions FROM radacct WHERE username = %s", (row["pppoe_username"],))
    row["any_sessions"] = cursor.fetchone()["any_sessions"]
    return row


def remote_access_target(cursor, row):
    """NAS tunnel IP + CPE framed IP for a temporary management-side forward."""
    live = current_session(cursor, row["pppoe_username"])
    cpe_ip = ((live or {}).get("ip") or row.get("static_ip") or "").strip()
    tunnel_ip = (row.get("tunnel_ip") or "").strip()
    cursor.execute(
        """
        SELECT nasipaddress FROM radacct
        WHERE username = %s AND acctstoptime IS NULL
        ORDER BY acctstarttime DESC LIMIT 1
        """,
        (row["pppoe_username"],),
    )
    session = cursor.fetchone()
    nas = ((session or {}).get("nasipaddress") or "").strip()
    if nas:
        cursor.execute(
            "SELECT tunnel_ip, api_secret, tunnel_status FROM isp_mikrotik_devices WHERE tunnel_ip = %s LIMIT 1",
            (nas,),
        )
        device = cursor.fetchone()
        if device and device.get("tunnel_ip"):
            return {
                "cpeIp": cpe_ip,
                "tunnelIp": device["tunnel_ip"],
                "apiSecret": device.get("api_secret") or "",
                "tunnelStatus": device.get("tunnel_status") or "unknown",
            }
    return {
        "cpeIp": cpe_ip,
        "tunnelIp": tunnel_ip,
        "apiSecret": row.get("api_secret") or "",
        "tunnelStatus": row.get("tunnel_status") or "unknown",
    }


def remote_access_credentials(cursor, client_id):
    """Saved CPE admin login for this ISP account, with the fleet defaults."""
    try:
        cursor.execute(
            "SELECT cpe_user, cpe_secret FROM isp_company_settings WHERE client_id = %s",
            (client_id,),
        )
        saved = cursor.fetchone() or {}
    except Exception:
        saved = {}
    password = ""
    if saved.get("cpe_secret"):
        try:
            password = routeros_api.open_password(saved["cpe_secret"])
        except routeros_api.RouterError:
            password = ""
    return {
        "cpeUser": (saved.get("cpe_user") or "").strip() or CPE_DEFAULT_USER,
        "cpePassword": password or CPE_DEFAULT_PASSWORD,
    }


def save_remote_access_credentials(cursor, client_id, payload):
    user = str((payload or {}).get("cpeUser") or "").strip()[:64] or CPE_DEFAULT_USER
    password = str((payload or {}).get("cpePassword") or "")[:64] or CPE_DEFAULT_PASSWORD
    try:
        sealed = routeros_api.seal_password(password)
    except routeros_api.RouterError as error:
        raise PppoeError(400, str(error)) from error
    cursor.execute(
        """
        INSERT INTO isp_company_settings (client_id, company_name, cpe_user, cpe_secret)
        VALUES (%s, '', %s, %s)
        ON DUPLICATE KEY UPDATE cpe_user = VALUES(cpe_user), cpe_secret = VALUES(cpe_secret)
        """,
        (client_id, user, sealed),
    )
    return {"credentials": remote_access_credentials(cursor, client_id)}


def client_payment_settings(cursor, client_id):
    """Self-service payment rules — the smallest amount the client pay link
    and the recharge portal accept per M-Pesa prompt. Zero means no floor."""
    try:
        cursor.execute(
            "SELECT min_stk_amount FROM isp_company_settings WHERE client_id = %s",
            (client_id,),
        )
        saved = cursor.fetchone() or {}
    except Exception:
        saved = {}
    return {"minStkAmount": str(saved.get("min_stk_amount") or "0")}


def save_client_payment_settings(cursor, client_id, payload):
    raw = (payload or {}).get("minStkAmount")
    if raw in (None, ""):
        amount = Decimal("0")
    else:
        try:
            amount = Decimal(str(raw)).quantize(Decimal("0.01"))
        except InvalidOperation:
            raise PppoeError(400, "Enter the minimum M-Pesa payment amount.") from None
    if amount < 0 or amount > Decimal("99999999.99"):
        raise PppoeError(400, "The minimum amount must be between 0 and 99,999,999.")
    cursor.execute(
        """
        INSERT INTO isp_company_settings (client_id, company_name, min_stk_amount)
        VALUES (%s, '', %s)
        ON DUPLICATE KEY UPDATE min_stk_amount = VALUES(min_stk_amount)
        """,
        (client_id, format(amount, ".2f")),
    )
    return {"settings": client_payment_settings(cursor, client_id)}


def cpe_credentials(cursor, client_id, payload):
    """CPE admin login: an explicit entry wins, then the ISP's saved account
    credentials (isp_company_settings), then the fleet defaults."""
    user = str((payload or {}).get("username") or "").strip()[:64]
    password = str((payload or {}).get("password") or "")
    saved = remote_access_credentials(cursor, client_id)
    return user or saved["cpeUser"], password or saved["cpePassword"]


def remote_access_status(cursor, client_id, subscriber_id, row=None):
    """Tunnel + CPE readiness for the remote-access page (no live CPE probe)."""
    row = row or require_owned(cursor, client_id, subscriber_id)
    target = remote_access_target(cursor, row)
    connection = pppoe_service.connection_label(
        int(row.get("open_sessions") or 0),
        int(row.get("any_sessions") or 0) > 0,
        target.get("tunnelStatus") or row.get("tunnel_status") or "unknown",
    )
    session = remote_access.active_for_subscriber(subscriber_id)
    tunnel_status = target.get("tunnelStatus") or "unknown"
    cpe_ip = target.get("cpeIp") or ""
    tunnel_ip = target.get("tunnelIp") or ""
    if session:
        state, label = "session-open", "Session open"
    elif not tunnel_ip:
        state, label = "no-tunnel", "No management tunnel"
    elif tunnel_status != "up":
        state, label = "tunnel-down", "Tunnel down"
    elif not cpe_ip:
        state, label = "no-address", "No router IP"
    elif connection != "online":
        state, label = "client-offline", "Client offline"
    else:
        state, label = "ready", "Ready"
    return {
        "state": state,
        "label": label,
        "ready": state in {"ready", "session-open"},
        "tunnelStatus": tunnel_status,
        "tunnelIp": tunnel_ip,
        "cpeIp": cpe_ip,
        "connection": connection,
        "routerName": row.get("router_name") or "",
        "cpeUser": cpe_credentials(cursor, client_id, {})[0],
        "session": session,
    }


def open_remote_access(cursor, client_id, subscriber_id, payload):
    row = require_owned(cursor, client_id, subscriber_id)
    target = remote_access_target(cursor, row)
    if not target["cpeIp"]:
        raise PppoeError(400, "This client has no router address yet. Wait until their session is online.")
    if not target["tunnelIp"]:
        raise PppoeError(400, "This client is not on a MikroTik with a management tunnel.")
    if target["tunnelStatus"] != "up":
        raise PppoeError(503, "The management tunnel to this client's MikroTik is down.")
    try:
        api_password = routeros_api.open_password(target["apiSecret"]) if target["apiSecret"] else ""
    except routeros_api.RouterError as error:
        raise PppoeError(503, str(error)) from error
    cpe_user, cpe_password = cpe_credentials(cursor, client_id, payload)
    try:
        session = remote_access.open_session(
            client_id=client_id,
            subscriber_id=subscriber_id,
            tunnel_ip=target["tunnelIp"],
            api_password=api_password,
            cpe_ip=target["cpeIp"],
            cpe_user=cpe_user,
            cpe_password=cpe_password,
            cpe_port=int(payload.get("port") or 80),
        )
    except remote_access.RemoteAccessError as error:
        raise PppoeError(error.status, str(error)) from error
    except (TypeError, ValueError) as error:
        raise PppoeError(400, "Enter a valid CPE web port.") from error
    log_event(cursor, client_id, subscriber_id, client_id, "remote-access", target["cpeIp"])
    return {"remoteAccess": session}


def fetch_subscriber_wifi(cursor, client_id, subscriber_id, payload):
    """Read the client router's WiFi name/password and store them on the record.

    MikroTik CPEs only — the router's api service must be enabled and the CPE
    admin login supplied by staff must work. Uses the same temporary management
    path as remote access (WG /32 or dst-nat), pointed at the RouterOS API port.
    """
    row = require_owned(cursor, client_id, subscriber_id)
    target = remote_access_target(cursor, row)
    if not target["cpeIp"]:
        raise PppoeError(400, "This client has no router address yet. Wait until their session is online.")
    if not target["tunnelIp"]:
        raise PppoeError(400, "This client is not on a MikroTik with a management tunnel.")
    if target["tunnelStatus"] != "up":
        raise PppoeError(503, "The management tunnel to this client's MikroTik is down.")
    cpe_user, cpe_password = cpe_credentials(cursor, client_id, payload)
    try:
        api_password = routeros_api.open_password(target["apiSecret"]) if target["apiSecret"] else ""
    except routeros_api.RouterError as error:
        raise PppoeError(503, str(error)) from error

    import wg_host

    nas = target["tunnelIp"]
    cpe = target["cpeIp"]
    comment = routeros_api.remote_access_comment(secrets.token_hex(6))
    direct = wg_host.add_temporary_host(nas, cpe)
    listen_port = None if direct else remote_access.reserve_listen_port()
    api_host, api_port = (cpe, routeros_api.API_PORT) if direct else (nas, listen_port)
    try:
        # Same scoped rules remote access installs — masquerade + forward
        # accepts always; dst-nat only when the hosted path needs it.
        routeros_api.install_remote_access(
            nas,
            api_password,
            cpe,
            listen_port,
            comment,
            cpe_port=routeros_api.API_PORT,
            server_ip=wg_host.HOST_IP,
        )
        try:
            found = routeros_api.read_cpe_wifi(api_host, cpe_user, cpe_password, port=api_port)
        except routeros_api.CpeUnreachableError as error:
            # A NAS-side check narrows it down: ping proves the path, so a dead
            # API port means the CPE's api service is off or firewalled.
            hint = ""
            try:
                diag = routeros_api.diagnose_cpe_web(nas, api_password, cpe, cpe_port=80)
            except routeros_api.RouterError:
                diag = None
            if diag and diag.get("pingOk"):
                hint = " The router answers ping, so enable api in /ip services on the CPE and allow it from the ISP side."
            elif diag and not diag.get("pppActive"):
                hint = " Its PPPoE session is not live on the MikroTik right now — it may have dropped."
            raise PppoeError(502, str(error) + hint) from error
        except routeros_api.RouterError as error:
            raise PppoeError(502, str(error)) from error
    finally:
        try:
            routeros_api.clear_remote_access(nas, api_password, comment)
        except routeros_api.RouterError:
            pass
        if direct:
            wg_host.remove_temporary_host(nas, cpe)

    begin(cursor)
    try:
        cursor.execute(
            "UPDATE pppoe_subscribers SET wifi_ssid = %s, wifi_password = %s WHERE id = %s",
            (found["ssid"][:64], (found.get("password") or "")[:64], row["id"]),
        )
        log_event(cursor, client_id, subscriber_id, client_id, "wifi-fetch", cpe)
        finish(cursor)
    except Exception:
        abort(cursor)
        raise
    return {"wifiDetails": {"ssid": found["ssid"], "password": found.get("password") or "", "cpeIp": cpe}}


def remote_access_clients(cursor, client_id):
    """Every PPPoE client's router reachability through the management tunnel."""
    cursor.execute(
        """
        SELECT s.id, s.first_name, s.last_name, s.phone, s.pppoe_username, s.static_ip,
               d.name AS router_name, d.tunnel_ip, d.tunnel_status
        FROM pppoe_subscribers s
        LEFT JOIN isp_mikrotik_devices d ON d.id = s.router_id
        WHERE s.client_id = %s AND s.deleted = 0 AND s.service = 'pppoe'
        ORDER BY s.first_name, s.last_name
        """,
        (client_id,),
    )
    rows = cursor.fetchall()
    sessions = {}
    if rows:
        marks = ", ".join(["%s"] * len(rows))
        cursor.execute(
            f"SELECT username, framedipaddress, nasipaddress FROM radacct WHERE acctstoptime IS NULL AND username IN ({marks})",
            [row["pppoe_username"] for row in rows],
        )
        for session in cursor.fetchall():
            sessions[session["username"]] = session
    cursor.execute(
        "SELECT tunnel_ip, name, tunnel_status FROM isp_mikrotik_devices WHERE client_id = %s",
        (client_id,),
    )
    devices = {row["tunnel_ip"]: row for row in cursor.fetchall() if row.get("tunnel_ip")}
    clients = []
    for row in rows:
        session = sessions.get(row["pppoe_username"])
        nas_ip = ((session or {}).get("nasipaddress") or row.get("tunnel_ip") or "").strip()
        device = devices.get(nas_ip) or {}
        tunnel_ip = (device.get("tunnel_ip") or row.get("tunnel_ip") or "").strip()
        tunnel_status = (device.get("tunnel_status") or row.get("tunnel_status") or "unknown").strip()
        cpe_ip = ((session or {}).get("framedipaddress") or row.get("static_ip") or "").strip()
        online = session is not None
        if not tunnel_ip:
            state, label = "no-tunnel", "No management tunnel"
        elif tunnel_status != "up":
            state, label = "tunnel-down", "Tunnel down"
        elif not cpe_ip:
            state, label = "no-address", "No router IP"
        elif not online:
            state, label = "client-offline", "Client offline"
        else:
            state, label = "ready", "Ready"
        clients.append(
            {
                "id": row["id"],
                "name": f"{row['first_name']} {row['last_name']}".strip(),
                "username": row["pppoe_username"],
                "phone": row.get("phone") or "",
                "cpeIp": cpe_ip,
                "routerName": row.get("router_name") or device.get("name") or "",
                "tunnelStatus": tunnel_status,
                "connection": "online" if online else "offline",
                "state": state,
                "label": label,
                "ready": state == "ready",
            }
        )
    return {"clients": clients}


def remote_access_test(cursor, client_id, subscriber_id):
    """Live NAS-side probe for one client router: PPP session, ping, web UI.

    When the web port answers, a temporary scoped forward is installed just
    long enough to fingerprint the router (brand + login style) so staff know
    what they are connecting to before opening a session.
    """
    row = require_owned(cursor, client_id, subscriber_id)
    target = remote_access_target(cursor, row)
    if not target["cpeIp"]:
        raise PppoeError(400, "This client has no router address yet. Wait until their session is online.")
    if not target["tunnelIp"]:
        raise PppoeError(400, "This client is not on a MikroTik with a management tunnel.")
    if target["tunnelStatus"] != "up":
        raise PppoeError(503, "The management tunnel to this client's MikroTik is down.")
    try:
        api_password = routeros_api.open_password(target["apiSecret"]) if target["apiSecret"] else ""
        diag = routeros_api.diagnose_cpe_web(target["tunnelIp"], api_password, target["cpeIp"], cpe_port=80)
    except routeros_api.RouterError as error:
        raise PppoeError(502, str(error)) from error
    if diag["webOk"]:
        label = "Router page answers"
    elif diag["pingOk"]:
        label = "Router answers ping"
    elif diag["pppActive"]:
        label = "Session live, router not answering"
    else:
        label = "Not reachable"

    ident = {}
    if diag["webOk"]:
        import wg_host

        nas = target["tunnelIp"]
        cpe = target["cpeIp"]
        comment = routeros_api.remote_access_comment(secrets.token_hex(6))
        direct = wg_host.add_temporary_host(nas, cpe)
        listen_port = None if direct else remote_access.reserve_listen_port()
        host, port = (cpe, 80) if direct else (nas, listen_port)
        try:
            routeros_api.install_remote_access(
                nas, api_password, cpe, listen_port, comment, cpe_port=80, server_ip=wg_host.HOST_IP
            )
            if remote_access._probe_with_retries(host, port, attempts=2):
                ident = remote_access.identify_cpe(cpe, 80, host, port)
        except Exception:
            ident = {}
        finally:
            try:
                routeros_api.clear_remote_access(nas, api_password, comment)
            except routeros_api.RouterError:
                pass
            if direct:
                wg_host.remove_temporary_host(nas, cpe)
    return {
        "test": {
            **diag,
            "accessible": bool(diag["webOk"] or diag["pingOk"]),
            "label": label,
            "brand": ident.get("brand") or "",
            "brandLabel": ident.get("brandLabel") or "",
            "loginKind": ident.get("loginKind") or "",
            "title": ident.get("title") or "",
            "loginHint": remote_access.login_hint(ident) if ident else "",
        }
    }


def subscriber_detail(cursor, client_id, subscriber_id):
    row = require_owned(cursor, client_id, subscriber_id)
    body = public_row(row)
    body.update(
        {
            "buildingName": row["building_name"],
            "houseNumber": row["house_number"],
            "staticIp": row["static_ip"] or "",
            "sessionLimit": int(row["session_limit"]),
            "accessInterface": row["access_interface"],
            "mtu": int(row["mtu"]),
            "startDate": stamp(row["start_date"]),
            "nextDueDate": stamp(row["next_due_date"]),
            "graceDays": int(row["grace_days"] or 0),
            "autoRenew": bool(row["auto_renew"]),
            "discount": format(Decimal(row["discount"] or 0), ".2f"),
            "discountReason": row["discount_reason"] or "",
            "billingCycle": row["billing_cycle"] or "monthly",
            "rateLimit": pppoe_service.burst_limit(
                row["upload_mbps"], row["download_mbps"], row.get("burst_enabled"), row.get("burst_time_seconds")
            ),
        }
    )
    body["billing"] = billing_block(cursor, subscriber_id, row)
    body["usage"] = usage_block(cursor, row["pppoe_username"])
    body["sessions"] = session_rows(cursor, row["pppoe_username"], 10, 0)["sessions"]
    body["events"] = event_rows(cursor, subscriber_id)
    current = current_session(cursor, row["pppoe_username"])
    body["live"] = {
        "connection": body["connection"],
        "ip": (current or {}).get("ip") or row["static_ip"] or "",
        "mac": (current or {}).get("mac") or "",
        "uptime": (current or {}).get("uptime") or "",
        "router": row["router_name"],
        "lastSeen": (current or {}).get("lastSeen"),
        # Live rates and LAN gadgets ride the /status poll instead — keeping
        # router I/O out of this handler is what lets the page paint fast.
        "rates": None,
    }
    body["devices"] = device_rows(cursor, row)
    body["remoteAccess"] = remote_access_status(cursor, client_id, subscriber_id, row)
    body["parent"] = None
    if row.get("parent_id"):
        cursor.execute(
            "SELECT id, first_name, last_name, pppoe_username FROM pppoe_subscribers WHERE id = %s AND client_id = %s AND deleted = 0",
            (row["parent_id"], client_id),
        )
        parent = cursor.fetchone()
        if parent:
            body["parent"] = {
                "id": parent["id"],
                "name": f"{parent['first_name'] or ''} {parent['last_name'] or ''}".strip() or parent["pppoe_username"],
                "username": parent["pppoe_username"],
            }
    cursor.execute(
        """
        SELECT id, first_name, last_name, pppoe_username, status
        FROM pppoe_subscribers
        WHERE parent_id = %s AND client_id = %s AND deleted = 0
        ORDER BY created_at
        """,
        (subscriber_id, client_id),
    )
    body["subAccounts"] = [
        {
            "id": item["id"],
            "name": f"{item['first_name'] or ''} {item['last_name'] or ''}".strip() or item["pppoe_username"],
            "username": item["pppoe_username"],
            "status": item["status"],
        }
        for item in cursor.fetchall()
    ]
    return body


def current_session(cursor, username):
    cursor.execute(
        """
        SELECT framedipaddress, callingstationid, acctstarttime, acctupdatetime, acctinputoctets, acctoutputoctets
        FROM radacct
        WHERE username = %s AND acctstoptime IS NULL
        ORDER BY acctstarttime DESC
        LIMIT 1
        """,
        (username,),
    )
    row = cursor.fetchone()
    if not row:
        cursor.execute(
            """
            SELECT framedipaddress, callingstationid, acctstoptime
            FROM radacct WHERE username = %s ORDER BY COALESCE(acctstoptime, acctstarttime) DESC LIMIT 1
            """,
            (username,),
        )
        last = cursor.fetchone()
        if not last:
            return None
        return {"ip": last.get("framedipaddress") or "", "mac": last.get("callingstationid") or "", "uptime": "", "lastSeen": stamp(last.get("acctstoptime"))}
    started = row.get("acctstarttime")
    uptime = ""
    if isinstance(started, datetime):
        uptime = str(datetime.now() - started).split(".", 1)[0]
    return {
        "ip": row.get("framedipaddress") or "",
        "mac": row.get("callingstationid") or "",
        "uptime": uptime,
        "lastSeen": stamp(row.get("acctupdatetime") or row.get("acctstarttime")),
        "bytesIn": int(row.get("acctinputoctets") or 0),
        "bytesOut": int(row.get("acctoutputoctets") or 0),
    }


def session_device(cursor, row):
    """(host, api_secret) for the NAS actually holding the open session.

    Falls back to the assigned router when there is no live session — the
    subscriber's router_id can point at a deleted device.
    """
    host = row.get("tunnel_ip")
    secret = row.get("api_secret")
    username = row.get("pppoe_username")
    if not username:
        return host, secret
    cursor.execute(
        "SELECT nasipaddress FROM radacct WHERE username = %s AND acctstoptime IS NULL LIMIT 1",
        (username,),
    )
    session = cursor.fetchone()
    if session and session.get("nasipaddress"):
        cursor.execute(
            "SELECT tunnel_ip, api_secret FROM isp_mikrotik_devices WHERE tunnel_ip = %s LIMIT 1",
            (session["nasipaddress"],),
        )
        device = cursor.fetchone()
        if device and device.get("api_secret"):
            host, secret = device["tunnel_ip"], device["api_secret"]
    return host, secret


def live_view(cursor, row, timeout=4):
    """One router read of sessions + rates + LAN gadgets for this subscriber.

    None when the NAS has no usable API credentials or the management tunnel
    can't be reached, so callers fall back to accounting data instead of
    stalling. Everything travels on a single API session — the reads the
    client page used to pay for three times over.
    """
    username = row.get("pppoe_username")
    if not username:
        return None
    host, secret = session_device(cursor, row)
    if not host or not secret:
        return None
    try:
        return routeros_api.subscriber_live(
            host,
            routeros_api.open_password(secret),
            username,
            saved_access=str(row.get("access_interface") or "").strip(),
            timeout=timeout,
        )
    except Exception:
        return None


def purchase_gadgets(cursor, client_id, device_id, phone):
    """Gadget MACs this subscriber paid for on their router: hotspot bundle
    purchases and redeemed vouchers are recorded against the buyer's phone."""
    variants = sorted(pppoe_service.phone_variants(phone or ""))
    if not variants or not device_id:
        return []
    marks = ", ".join(["%s"] * len(variants))
    gadgets = []
    cursor.execute(
        f"""
        SELECT mac, ip, MAX(COALESCE(paid_at, created_at)) AS at_time
        FROM hotspot_purchases
        WHERE client_id = %s AND device_id = %s AND status = 'paid' AND mac <> '' AND phone IN ({marks})
        GROUP BY mac, ip
        """,
        (client_id, device_id, *variants),
    )
    for item in cursor.fetchall():
        gadgets.append({"mac": item["mac"], "ip": item.get("ip") or "", "lastSeen": stamp(item.get("at_time")), "via": "purchase"})
    cursor.execute(
        f"""
        SELECT v.redeemed_mac AS mac, v.redeemed_ip AS ip, v.used_at
        FROM hotspot_vouchers v
        JOIN hotspot_purchases h ON h.id = v.purchase_id
        WHERE h.client_id = %s AND h.device_id = %s AND h.phone IN ({marks})
          AND v.status = 'used' AND v.redeemed_mac <> ''
        """,
        (client_id, device_id, *variants),
    )
    for item in cursor.fetchall():
        gadgets.append({"mac": item["mac"], "ip": item.get("ip") or "", "lastSeen": stamp(item.get("used_at")), "via": "voucher"})
    return gadgets


def rates_for(gadget, session_rates):
    """Device-facing rates: down = toward the device, up = from it.

    A live PPPoE session's interface rates win; LAN gadgets carry the
    connection-tracked rates learned by lan_gadgets. None when there is
    nothing to report.
    """
    if session_rates:
        return {"downBps": int(session_rates.get("txBps") or 0), "upBps": int(session_rates.get("rxBps") or 0)}
    down = int((gadget or {}).get("downBps") or 0)
    up = int((gadget or {}).get("upBps") or 0)
    if not down and not up:
        return None
    return {"downBps": down, "upBps": up}


def device_rows(cursor, row, view=None):
    """Per-device view of a subscriber's sessions, keyed by the dialing MAC.

    Live sessions come from `view`, the subscriber_live snapshot the caller
    fetched from the NAS (real uptime + byte counters, LAN gadgets, and
    interface rates); radacct provides per-device history and lifetime
    totals. When the router is reachable it is the authority on which
    devices are online — a stale open radacct row is not enough to mark a
    device connected. `view=None` means the router was not read, so
    accounting state alone decides online flags.

    Gadgets behind the subscriber's router are merged in from the LAN side
    (DHCP leases, ARP, bridge and hotspot hosts). With an access interface
    saved on the subscriber only gadgets learned on that port count; without
    one, a live session narrows to the dialing CPE's bridge port so gadgets
    on that port still show while the session is up — never the whole bridge
    LAN. The MAC holding the open session is flagged kind=router — it is the
    dialing CPE, not an end device.
    """
    username = row.get("pppoe_username") or ""
    devices = []
    if not username:
        return devices
    cursor.execute(
        """
        SELECT callingstationid AS mac,
               COUNT(*) AS sessions,
               COALESCE(SUM(CASE WHEN acctstoptime IS NOT NULL THEN acctsessiontime ELSE 0 END), 0) AS seconds,
               COALESCE(SUM(CASE WHEN acctstoptime IS NOT NULL THEN acctinputoctets ELSE 0 END), 0) AS bytes_in,
               COALESCE(SUM(CASE WHEN acctstoptime IS NOT NULL THEN acctoutputoctets ELSE 0 END), 0) AS bytes_out,
               COALESCE(SUM(CASE WHEN acctstoptime IS NULL THEN acctsessiontime ELSE 0 END), 0) AS open_seconds,
               COALESCE(SUM(CASE WHEN acctstoptime IS NULL THEN acctinputoctets ELSE 0 END), 0) AS open_bytes_in,
               COALESCE(SUM(CASE WHEN acctstoptime IS NULL THEN acctoutputoctets ELSE 0 END), 0) AS open_bytes_out,
               MAX(COALESCE(acctstoptime, acctupdatetime, acctstarttime)) AS last_seen,
               MAX(acctstoptime IS NULL) AS is_online,
               MAX(CASE WHEN acctstoptime IS NULL THEN acctstarttime END) AS online_since,
               MAX(CASE WHEN acctstoptime IS NULL THEN framedipaddress END) AS ip
        FROM radacct
        WHERE username = %s AND callingstationid IS NOT NULL AND callingstationid <> ''
        GROUP BY callingstationid
        ORDER BY is_online DESC, last_seen DESC
        """,
        (username,),
    )
    rows = cursor.fetchall()
    # `view` is the caller's subscriber_live snapshot — the router decides
    # which devices are online; without it the accounting fallback applies.
    live = {}
    lan = {}
    peer_mac = ""
    router_seen = view is not None
    for session in (view or {}).get("sessions") or []:
        key = routeros_api.norm_mac(session.get("mac"))
        if not key:
            continue
        live[key] = session
        if not peer_mac:
            peer_mac = session["mac"]
    for gadget in (view or {}).get("gadgets") or []:
        key = routeros_api.norm_mac(gadget.get("mac"))
        if key:
            lan[key] = gadget
    session_rates = (view or {}).get("rates")
    saved_access = str(row.get("access_interface") or "").strip()
    # List unknown LAN neighbors only when the port was explicitly saved, or
    # when a live session yielded a safely scoped (non-empty) LAN read.
    lan_scoped = bool(saved_access) or (bool(peer_mac) and bool(lan))
    current = current_session(cursor, username) or {}
    router_key = routeros_api.norm_mac(current.get("mac"))
    now = datetime.now()
    index = {}
    seen = set()
    for item in rows:
        mac = item.get("mac") or ""
        key = routeros_api.norm_mac(mac)
        seen.add(key)
        seconds = int(item.get("seconds") or 0)
        bytes_in = int(item.get("bytes_in") or 0)
        bytes_out = int(item.get("bytes_out") or 0)
        since = item.get("online_since")
        ip = item.get("ip") or ""
        last_seen = item.get("last_seen")
        online = False
        online_for = ""
        current = live.get(key)
        if current is not None:
            online = True
            ip = current.get("ip") or ip
            online_for = current.get("uptime") or ""
            seconds += int(current.get("seconds") or 0)
            bytes_in += int(current.get("bytesIn") or 0)
            bytes_out += int(current.get("bytesOut") or 0)
            last_seen = now
        elif not router_seen and isinstance(since, datetime):
            # Router unreachable — trust the accounting state instead.
            online = True
            online_for = str(now - since).split(".", 1)[0]
            seconds += max(int(item.get("open_seconds") or 0), int((now - since).total_seconds()))
            bytes_in += int(item.get("open_bytes_in") or 0)
            bytes_out += int(item.get("open_bytes_out") or 0)
        gadget = lan.get(key) or {}
        device = {
            "mac": mac,
            "ip": ip or gadget.get("ip") or "",
            "name": gadget.get("name") or "",
            "vendor": oui.vendor_for(mac),
            "kind": "router" if key and key == router_key else "gadget",
            "via": "pppoe",
            "sessions": int(item.get("sessions") or 0),
            "seconds": seconds,
            "bytesIn": bytes_in,
            "bytesOut": bytes_out,
            "rates": rates_for(gadget, session_rates if key in live else None),
            "online": online or bool(gadget.get("online")),
            "onlineFor": online_for or gadget.get("uptime") or "",
            "lastSeen": stamp(last_seen),
        }
        index[key] = device
        devices.append(device)
    for key, current in live.items():
        if key in seen:
            continue
        seen.add(key)
        device = {
            "mac": current.get("mac") or "",
            "ip": current.get("ip") or "",
            "name": (lan.get(key) or {}).get("name") or "",
            "vendor": oui.vendor_for(current.get("mac")),
            "kind": "router" if key and key == router_key else "gadget",
            "via": "pppoe",
            "sessions": 1,
            "seconds": int(current.get("seconds") or 0),
            "bytesIn": int(current.get("bytesIn") or 0),
            "bytesOut": int(current.get("bytesOut") or 0),
            "rates": rates_for(lan.get(key) or {}, session_rates),
            "online": True,
            "onlineFor": current.get("uptime") or "",
            "lastSeen": stamp(now),
        }
        index[key] = device
        devices.insert(0, device)
    for gadget in purchase_gadgets(cursor, row["client_id"], row.get("router_id"), row.get("phone")):
        key = routeros_api.norm_mac(gadget["mac"])
        if not key or key in index:
            continue
        seen.add(key)
        sighting = lan.get(key) or {}
        device = {
            "mac": gadget["mac"],
            "ip": sighting.get("ip") or gadget["ip"],
            "name": sighting.get("name") or "",
            "vendor": oui.vendor_for(gadget["mac"]),
            "kind": "gadget",
            "via": gadget["via"],
            "sessions": 0,
            "seconds": int(sighting.get("seconds") or 0),
            "bytesIn": int(sighting.get("bytesIn") or 0),
            "bytesOut": int(sighting.get("bytesOut") or 0),
            "rates": rates_for(sighting, None),
            "online": bool(sighting.get("online")),
            "onlineFor": sighting.get("uptime") or "",
            "lastSeen": stamp(now) if sighting.get("online") else gadget["lastSeen"],
        }
        index[key] = device
        devices.append(device)
    if lan_scoped:
        # The access interface pins gadgets to this subscriber's router.
        for key, gadget in lan.items():
            if key in index:
                continue
            devices.append(
                {
                    "mac": gadget["mac"],
                    "ip": gadget["ip"],
                    "name": gadget["name"],
                    "vendor": oui.vendor_for(gadget["mac"]),
                    "kind": "router" if key and key == router_key else "gadget",
                    "via": gadget["via"],
                    "sessions": 0,
                    "seconds": int(gadget.get("seconds") or 0),
                    "bytesIn": int(gadget.get("bytesIn") or 0),
                    "bytesOut": int(gadget.get("bytesOut") or 0),
                    "rates": rates_for(gadget, None),
                    "online": bool(gadget.get("online")),
                    "onlineFor": gadget.get("uptime") or "",
                    "lastSeen": gadget.get("lastSeen") or (stamp(now) if gadget.get("online") else None),
                }
            )
    return devices


def session_rows(cursor, username, limit, offset):
    cursor.execute("SELECT COUNT(*) AS total FROM radacct WHERE username = %s", (username,))
    total = int(cursor.fetchone()["total"])
    cursor.execute(
        """
        SELECT acctstarttime, acctstoptime, acctsessiontime, framedipaddress, callingstationid,
               acctinputoctets, acctoutputoctets, acctterminatecause
        FROM radacct
        WHERE username = %s
        ORDER BY acctstarttime DESC
        LIMIT %s OFFSET %s
        """,
        (username, limit, offset),
    )
    sessions = []
    for row in cursor.fetchall():
        sessions.append(
            {
                "login": stamp(row["acctstarttime"]),
                "logout": stamp(row["acctstoptime"]),
                "duration": int(row["acctsessiontime"] or 0),
                "ip": row["framedipaddress"] or "",
                "mac": row["callingstationid"] or "",
                "bytesIn": int(row["acctinputoctets"] or 0),
                "bytesOut": int(row["acctoutputoctets"] or 0),
                "cause": row["acctterminatecause"] or "",
            }
        )
    return {"sessions": sessions, "total": total, "limit": limit, "offset": offset}


USAGE_BUCKETS = {
    "hour": "HOUR(a.acctstarttime)",
    "day": "DATE(a.acctstarttime)",
    "month": "DATE_FORMAT(a.acctstarttime, '%%Y-%%m')",
}


def usage_window(query):
    """Resolve ?view=day|period|month|year into a date range and bucket size.

    A day reports by hour, a period or month reports by day, and a year
    reports by month. `finish` is exclusive; every value falls back to a
    sensible default so an empty pick still renders the report.
    """
    mode = str((query.get("view") or [""])[0] or "month").strip().lower()
    today = date.today()
    if mode == "day":
        raw = str((query.get("date") or [""])[0]).strip()
        start = as_day(raw) if raw else today
        if start is None:
            raise PppoeError(400, "Pick a valid date.")
        finish = start + timedelta(days=1)
        return "day", start, finish, "hour", start.strftime("%d %b %Y")
    if mode == "period":
        raw_start = str((query.get("start") or [""])[0]).strip()
        raw_end = str((query.get("end") or [""])[0]).strip()
        start = as_day(raw_start) if raw_start else today - timedelta(days=29)
        finish = as_day(raw_end) if raw_end else today
        if raw_start and start is None:
            raise PppoeError(400, "Enter a valid start date.")
        if raw_end and finish is None:
            raise PppoeError(400, "Enter a valid end date.")
        if finish < start:
            raise PppoeError(400, "The end date cannot be before the start date.")
        if (finish - start).days > 366:
            raise PppoeError(400, "Pick a period of one year or less.")
        label = f"{start.strftime('%d %b %Y')} – {finish.strftime('%d %b %Y')}"
        return "period", start, finish + timedelta(days=1), "day", label
    if mode == "year":
        raw = str((query.get("year") or [""])[0]).strip()
        try:
            chosen = int(raw) if raw else today.year
        except ValueError:
            raise PppoeError(400, "Pick a valid year.") from None
        if chosen < 2000 or chosen > today.year:
            raise PppoeError(400, "Pick a year between 2000 and this year.")
        return "year", date(chosen, 1, 1), date(chosen + 1, 1, 1), "month", str(chosen)
    raw = str((query.get("month") or [""])[0]).strip()
    if raw:
        try:
            start = datetime.strptime(raw[:7], "%Y-%m").date().replace(day=1)
        except ValueError:
            raise PppoeError(400, "Pick a valid month.") from None
    else:
        start = today.replace(day=1)
    finish = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return "month", start, finish, "day", start.strftime("%B %Y")


def usage_slots(start, finish, granularity):
    """Zero-filled buckets so the trend chart shows the quiet stretches too."""
    if granularity == "hour":
        return [(f"{hour:02d}", f"{hour:02d}:00") for hour in range(24)]
    slots = []
    cursor_day = start
    while cursor_day < finish:
        if granularity == "month":
            slots.append((cursor_day.strftime("%Y-%m"), cursor_day.strftime("%b")))
            cursor_day = (cursor_day.replace(day=28) + timedelta(days=4)).replace(day=1)
        else:
            slots.append((cursor_day.isoformat(), cursor_day.strftime("%d %b")))
            cursor_day += timedelta(days=1)
    return slots


def usage_series(rows, start, finish, granularity):
    totals = {}
    for row in rows:
        key = row["bucket"]
        if granularity == "hour":
            key = f"{int(key):02d}"
        elif granularity == "day":
            key = stamp(key)[:10]
        else:
            key = str(key)
        totals[key] = (int(row["bytes_in"]), int(row["bytes_out"]))
    return [
        {
            "key": key,
            "label": label,
            "bytesIn": totals.get(key, (0, 0))[0],
            "bytesOut": totals.get(key, (0, 0))[1],
        }
        for key, label in usage_slots(start, finish, granularity)
    ]


def usage_view(mode, start, finish, label):
    return {
        "mode": mode,
        "label": label,
        "start": start.isoformat(),
        "end": (finish - timedelta(days=1)).isoformat(),
    }


def general_usage(cursor, client_id, service, query):
    mode, start, finish, granularity, label = usage_window(query or {})
    router = str((query.get("router") or [""])[0]).strip()
    router_clause = " AND s.router_id = %s" if router else ""
    router_args = [router] if router else []
    cursor.execute(
        f"""
        SELECT s.id, s.first_name, s.last_name, s.pppoe_username, d.name AS router_name,
               COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
               COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
        FROM pppoe_subscribers s
        LEFT JOIN isp_mikrotik_devices d ON d.id = s.router_id
        LEFT JOIN radacct a ON a.username = s.pppoe_username
            AND a.acctstarttime >= %s AND a.acctstarttime < %s
        WHERE s.client_id = %s AND s.service = %s{router_clause}
        GROUP BY s.id, s.first_name, s.last_name, s.pppoe_username, d.name
        ORDER BY (bytes_in + bytes_out) DESC, s.first_name, s.last_name
        """,
        (start.isoformat(), finish.isoformat(), client_id, service, *router_args),
    )
    clients = []
    range_in = 0
    range_out = 0
    for row in cursor.fetchall():
        bytes_in = int(row["bytes_in"] or 0)
        bytes_out = int(row["bytes_out"] or 0)
        range_in += bytes_in
        range_out += bytes_out
        clients.append(
            {
                "id": row["id"],
                "firstName": row["first_name"],
                "lastName": row["last_name"],
                "username": row["pppoe_username"],
                "routerName": row["router_name"],
                "bytesIn": bytes_in,
                "bytesOut": bytes_out,
            }
        )
    cursor.execute(
        f"""
        SELECT {USAGE_BUCKETS[granularity]} AS bucket, COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
               COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
        FROM radacct a
        JOIN pppoe_subscribers s ON s.pppoe_username = a.username
        WHERE s.client_id = %s AND s.service = %s AND a.acctstarttime >= %s AND a.acctstarttime < %s{router_clause}
        GROUP BY {USAGE_BUCKETS[granularity]}
        ORDER BY bucket
        """,
        (client_id, service, start.isoformat(), finish.isoformat(), *router_args),
    )
    return {
        "service": service,
        "view": usage_view(mode, start, finish, label),
        "clients": clients,
        "total": len(clients),
        "rangeBytesIn": range_in,
        "rangeBytesOut": range_out,
        "series": usage_series(cursor.fetchall(), start, finish, granularity),
        "routers": list_routers(cursor, client_id),
    }


def usage_block(cursor, username):
    cursor.execute(
        """
        SELECT DATE(acctstarttime) AS day, COALESCE(SUM(acctinputoctets), 0) AS bytes_in,
               COALESCE(SUM(acctoutputoctets), 0) AS bytes_out
        FROM radacct
        WHERE username = %s AND acctstarttime >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
        GROUP BY DATE(acctstarttime)
        ORDER BY day
        """,
        (username,),
    )
    days = [
        {"day": stamp(row["day"]), "bytesIn": int(row["bytes_in"]), "bytesOut": int(row["bytes_out"])}
        for row in cursor.fetchall()
    ]
    cursor.execute(
        """
        SELECT COALESCE(SUM(acctinputoctets), 0) AS bytes_in, COALESCE(SUM(acctoutputoctets), 0) AS bytes_out
        FROM radacct
        WHERE username = %s AND acctstarttime >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
        """,
        (username,),
    )
    month = cursor.fetchone()
    return {"days": days, "monthBytesIn": int(month["bytes_in"]), "monthBytesOut": int(month["bytes_out"])}


def usage_trend(cursor, username, scale="hours"):
    since = routeros_api.trend_since(scale, datetime.now())
    cursor.execute(
        """
        SELECT acctstarttime AS started, acctstoptime AS ended
        FROM radacct
        WHERE username = %s AND (acctstoptime IS NULL OR acctstoptime >= %s)
        """,
        (username, since),
    )
    spans = [(row["started"], row["ended"]) for row in cursor.fetchall()]
    return routeros_api.trend_series(spans, scale=scale)


def billing_block(cursor, subscriber_id, row):
    cursor.execute(
        """
        SELECT id, amount, purpose, status, mpesa_reference, created_at
        FROM pppoe_invoices WHERE subscriber_id = %s ORDER BY created_at DESC
        """,
        (subscriber_id,),
    )
    invoices = [
        {
            "id": item["id"],
            "amount": format(Decimal(item["amount"]), ".2f"),
            "purpose": item["purpose"],
            "status": item["status"],
            "reference": item["mpesa_reference"] or "",
            "createdAt": stamp(item["created_at"]),
        }
        for item in cursor.fetchall()
    ]
    cursor.execute(
        """
        SELECT id, amount, method, mpesa_reference, created_at
        FROM pppoe_payments WHERE subscriber_id = %s ORDER BY created_at DESC
        """,
        (subscriber_id,),
    )
    payments = [
        {
            "id": item["id"],
            "amount": format(Decimal(item["amount"]), ".2f"),
            "method": item["method"],
            "reference": item["mpesa_reference"] or "",
            "createdAt": stamp(item["created_at"]),
        }
        for item in cursor.fetchall()
    ]
    outstanding = sum(Decimal(item["amount"]) for item in invoices if item["status"] == "pending")
    return {
        "invoices": invoices,
        "payments": payments,
        "outstanding": format(outstanding, ".2f"),
        "nextDueDate": stamp(row.get("next_due_date")),
        "expiry": stamp(row.get("expiry_date")),
        "billingStatus": row.get("billing_status"),
        "price": format(Decimal(row.get("price") or 0), ".2f"),
        "billingCycle": row.get("billing_cycle") or "monthly",
        "cycleDays": int(row.get("cycle_days") or 30),
        "graceDays": int(row.get("grace_days") or 0),
    }


def event_rows(cursor, subscriber_id):
    cursor.execute(
        """
        SELECT action, reason, created_at FROM pppoe_events
        WHERE subscriber_id = %s ORDER BY created_at DESC LIMIT 50
        """,
        (subscriber_id,),
    )
    return [{"action": row["action"], "reason": row["reason"], "at": stamp(row["created_at"])} for row in cursor.fetchall()]


UNLIMITED_SESSIONS = 255


def effective_session_limit(session_limit, package_devices):
    """How many sessions may stay open. A package device count above zero can
    only widen the per-subscriber limit, never take back sessions an admin
    already granted; zero on the package means unlimited."""
    devices = int(package_devices or 0)
    if devices <= 0:
        return UNLIMITED_SESSIONS
    return max(int(session_limit or 1), devices)


def plan_from_saved(row, active):
    password = routeros_api.open_password(row["password_sealed"])
    download = int(row["download_mbps"] or 0)
    upload = int(row["upload_mbps"] or 0)
    # A missing or rate-less package can never grant full access — the
    # account stays on the restricted/expired address list until a real
    # package is assigned.
    active = bool(active) and bool(row.get("package_id")) and download > 0 and upload > 0
    return {
        "password": password,
        "status": row["status"],
        "sessionLimit": effective_session_limit(row["session_limit"], row.get("package_devices")),
        "radiusActive": active,
        "expiryDate": stamp(row.get("expiry_date")),
        "staticIp": row["static_ip"] or None,
        "routedPrefix": row.get("routed_prefix") or None,
        "poolName": None if row["static_ip"] else "pppoe-pool",
        "rateLimit": pppoe_service.burst_limit(
            upload, download, row.get("burst_enabled"), row.get("burst_time_seconds")
        ),
        "groupName": f"pppoe-{row['package_id']}" if active else pppoe_service.RESTRICTED_GROUP,
    }


def subscription_can_surf(row, today):
    """A dialed session can use the internet only while the subscription is still active."""
    expiry = as_day(row.get("expiry_date"))
    if row.get("status") != "active":
        return False
    if row.get("billing_status") is None:
        # No subscription row at all — nothing was ever credited to surf on.
        return False
    if row.get("billing_status") in ("suspended", "cancelled"):
        return False
    if expiry and today > expiry:
        return False
    return True


def sync_router_access(cursor, client_id, router_id):
    """Refresh RADIUS so only current subscriptions are allowed to dial and surf."""
    today = date.today()
    cursor.execute(
        """
        SELECT s.id, s.status, s.password_sealed, s.pppoe_username, s.package_id, s.session_limit,
               s.static_ip, s.routed_prefix, sub.expiry_date, sub.billing_status, p.download_mbps, p.upload_mbps,
               p.burst_enabled, p.burst_time_seconds,
               p.simultaneous_devices AS package_devices
        FROM pppoe_subscribers s
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        LEFT JOIN isp_packages p ON p.id = s.package_id
        WHERE s.client_id = %s AND s.router_id = %s
        """,
        (client_id, router_id),
    )
    for row in cursor.fetchall():
        try:
            apply_plan(cursor, row, subscription_can_surf(row, today))
        except routeros_api.RouterError:
            # One unreadable password must not stop the rest of the router's clients from syncing.
            print(f"event=pppoe-sync result=unreadable-password subscriber={row['id']}", flush=True)


def provision_pending_onboardings(cursor):
    """Create the missing subscriber for submitted onboarding tickets.

    Tickets filed before submit-time provisioning (or where it failed) sit at
    pending_activation/completed with no pppoe_subscribers row, so the client
    never shows on the clients list and never gets the pay link. Provisioning
    here matches the technician-submit path — restricted until paid."""
    cursor.execute(
        """
        SELECT o.id, o.client_id, o.staff_id, o.first_name, o.last_name, o.phone, o.email,
               o.building_name, o.house_number, o.router_id, o.package_id, o.serial,
               o.pppoe_username, o.pppoe_password, o.wifi_ssid, o.wifi_password
        FROM isp_onboardings o
        LEFT JOIN pppoe_subscribers s
          ON s.client_id = o.client_id AND s.pppoe_username = o.pppoe_username AND s.deleted = 0
        WHERE o.kind = 'onboarding' AND o.status IN ('pending_activation', 'completed')
          AND o.router_id IS NOT NULL AND o.package_id IS NOT NULL AND o.pppoe_username <> ''
          AND s.id IS NULL
        """
    )
    created = []
    for row in cursor.fetchall():
        try:
            body = register_subscriber(
                cursor,
                row["client_id"],
                {
                    "firstName": row["first_name"],
                    "lastName": row["last_name"],
                    "phone": row["phone"],
                    "email": row["email"] or "",
                    "buildingName": row["building_name"] or "",
                    "houseNumber": row["house_number"] or "",
                    "username": row["pppoe_username"],
                    "password": row["pppoe_password"],
                    "routerId": row["router_id"],
                    "packageId": row["package_id"],
                    "serial": row["serial"] or "",
                    "wifiName": row["wifi_ssid"] or "",
                    "wifiPassword": row["wifi_password"] or "",
                    "ticketRef": row["id"],
                },
            )
            if body.get("id") and row.get("staff_id"):
                cursor.execute(
                    "UPDATE pppoe_subscribers SET staff_id = COALESCE(staff_id, %s) WHERE id = %s",
                    (row["staff_id"], body["id"]),
                )
            if row["status"] == "completed" and body.get("id"):
                # The dispatcher already confirmed the install — register the
                # account fully so it lists and works like every other client.
                # announce=False: the startup repair must not SMS staff.
                activate(cursor, row["client_id"], body["id"], announce=False)
            created.append(row["id"])
        except Exception as error:
            print(f"event=onboarding-provision ticket={row['id']} error={error}", flush=True)
    return created


def repair_plain_passwords(cursor):
    """Re-seal passwords that ticket activation once stored as plain text.

    Those rows hold the ticket's typed password verbatim in password_sealed,
    so it can never be opened and RADIUS never got a login for them."""
    cursor.execute(
        """
        SELECT s.id, s.password_sealed
        FROM pppoe_subscribers s
        JOIN isp_onboardings o ON o.pppoe_username = s.pppoe_username AND o.pppoe_password = s.password_sealed
        WHERE s.deleted = 0 AND o.pppoe_password <> ''
        """
    )
    repaired = []
    for row in cursor.fetchall():
        try:
            routeros_api.open_password(row["password_sealed"])
            continue
        except routeros_api.RouterError:
            pass
        try:
            sealed = routeros_api.seal_password(row["password_sealed"])
        except routeros_api.RouterError:
            continue
        cursor.execute("UPDATE pppoe_subscribers SET password_sealed = %s WHERE id = %s", (sealed, row["id"]))
        repaired.append(row["id"])
    return repaired


def apply_plan(cursor, row, active):
    plan = plan_from_saved(row, active)
    write_radius(cursor, row["pppoe_username"], plan)
    return plan


def coa_for(cursor, row, username):
    """Disconnect-Request to the NAS that actually holds the session.

    radacct.nasipaddress is where the PPPoE session really lives; a subscriber's
    router_id can be stale (deleted/ migrated router) and sending the DM there
    silently drops nothing. Falls back to the assigned router when no session is
    open, so the next dial still starts clean.
    """
    cursor.execute(
        """
        SELECT nasipaddress, acctsessionid, framedipaddress
        FROM radacct WHERE username = %s AND acctstoptime IS NULL
        """,
        (username,),
    )
    sessions = cursor.fetchall()
    if sessions:
        result = "queued"
        for session in sessions:
            host = (session.get("nasipaddress") or "").strip()
            if not host:
                continue
            cursor.execute("SELECT secret FROM nas WHERE nasname = %s LIMIT 1", (host,))
            nas = cursor.fetchone()
            if not nas or not nas.get("secret"):
                continue
            outcome = send_disconnect(
                host,
                nas["secret"],
                username,
                session.get("acctsessionid") or "",
                session.get("framedipaddress") or "",
            )
            if outcome != "queued":
                result = outcome
        return result
    cursor.execute("SELECT secret_sealed, nasname FROM isp_radius_nas WHERE router_id = %s", (row["router_id"],))
    nas = cursor.fetchone()
    if not nas:
        return "queued"
    try:
        secret = routeros_api.open_password(nas["secret_sealed"])
    except routeros_api.RouterError:
        return "queued"
    return send_disconnect(nas["nasname"], secret, username)


def rerate_sessions(cursor, row, username, rate_limit):
    """Apply a new speed to live sessions without hanging them up.

    Each open session gets a CoA-Request carrying the new Mikrotik-Rate-Limit;
    only a session whose NAS refuses or ignores it is disconnected so it redials
    on the new plan. With nothing open, the next dial already reads the plan.
    """
    cursor.execute(
        """
        SELECT nasipaddress, acctsessionid, framedipaddress
        FROM radacct WHERE username = %s AND acctstoptime IS NULL
        """,
        (username,),
    )
    sessions = cursor.fetchall()
    if not sessions:
        return "unchanged"
    result = "updated"
    for session in sessions:
        host = (session.get("nasipaddress") or "").strip()
        cursor.execute("SELECT secret FROM nas WHERE nasname = %s LIMIT 1", (host,))
        nas = cursor.fetchone()
        if not host or not nas or not nas.get("secret"):
            return coa_for(cursor, row, username)
        sid = session.get("acctsessionid") or ""
        framed = session.get("framedipaddress") or ""
        if send_rate_change(host, nas["secret"], username, rate_limit, sid, framed) != "sent":
            outcome = send_disconnect(host, nas["secret"], username, sid, framed)
            result = "reconnected" if outcome == "sent" else outcome
    return result


def disconnect_router_clients(cursor, client_id, router_id, actor_id, reason):
    """Disconnect every client still assigned to a router that is being deleted."""
    cursor.execute(
        """
        SELECT s.id, s.status, s.password_sealed, s.pppoe_username, s.package_id, s.session_limit,
               s.static_ip, s.routed_prefix, s.router_id, sub.expiry_date, p.download_mbps, p.upload_mbps,
               p.burst_enabled, p.burst_time_seconds,
               p.simultaneous_devices AS package_devices
        FROM pppoe_subscribers s
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        LEFT JOIN isp_packages p ON p.id = s.package_id
        WHERE s.client_id = %s AND s.router_id = %s AND s.service = 'pppoe'
        """,
        (client_id, router_id),
    )
    count = 0
    for row in cursor.fetchall():
        try:
            apply_plan(cursor, row, False)
        except routeros_api.RouterError:
            pass
        cursor.execute("UPDATE pppoe_subscribers SET status = 'disconnected' WHERE id = %s", (row["id"],))
        cursor.execute(
            "UPDATE pppoe_subscriptions SET billing_status = 'cancelled' WHERE subscriber_id = %s",
            (row["id"],),
        )
        log_event(cursor, client_id, row["id"], actor_id, "disconnected", reason)
        try:
            import pppoe_notify

            pppoe_notify.notify_subscriber_transition(cursor, client_id, row["id"], "disconnected", row["status"])
        except Exception as error:
            print(f"event=staff-sms sub={row['id']} error={error}", flush=True)
        coa_for(cursor, row, row["pppoe_username"])
        count += 1
    return count


def sync_subscription_states(cursor, client_id):
    """Advance pending/expired/overdue flags for display. Never touches RADIUS
    or sends CoA — safe to call from list/status polls every few seconds.

    Returns the subscriber ids whose status just changed (for the enforce path).
    """
    today = date.today()
    changed = []
    cursor.execute(
        """
        SELECT s.id, s.status, s.start_date, sub.expiry_date, sub.billing_status, sub.next_due_date
        FROM pppoe_subscribers s
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        WHERE s.client_id = %s AND s.deleted = 0 AND s.service = 'pppoe'
        """,
        (client_id,),
    )
    for row in cursor.fetchall():
        due = as_day(row["next_due_date"])
        if row["billing_status"] == "pending" and due and today > due:
            cursor.execute(
                "UPDATE pppoe_subscriptions SET billing_status = 'overdue' WHERE subscriber_id = %s",
                (row["id"],),
            )
            row["billing_status"] = "overdue"
        nxt = pppoe_service.job_transition(row["status"], as_day(row["start_date"]), as_day(row["expiry_date"]), today)
        if not nxt:
            continue
        cursor.execute("UPDATE pppoe_subscribers SET status = %s WHERE id = %s", (nxt, row["id"]))
        if nxt == "expired":
            cursor.execute(
                "UPDATE pppoe_subscriptions SET billing_status = 'suspended' WHERE subscriber_id = %s AND billing_status <> 'cancelled'",
                (row["id"],),
            )
        log_event(cursor, client_id, row["id"], client_id, nxt, "Scheduled from the start or expiry date.")
        try:
            import pppoe_notify

            pppoe_notify.notify_subscriber_transition(cursor, client_id, row["id"], nxt, row["status"])
        except Exception as error:
            print(f"event=staff-sms sub={row['id']} error={error}", flush=True)
        changed.append(row["id"])
    return changed


def reconcile(cursor, client_id):
    """Background enforcement: sync flags, push RADIUS plans, CoA when needed."""
    today = date.today()
    changed = set(sync_subscription_states(cursor, client_id))
    try:
        import pppoe_notify

        pppoe_notify.dispatch_expiry_notices(cursor, client_id)
    except Exception as error:
        print(f"event=pppoe-expiry-sms client={client_id} error={error}", flush=True)
    cursor.execute(
        """
        SELECT s.id, s.status, s.start_date, s.password_sealed, s.pppoe_username, s.package_id, s.session_limit,
               s.static_ip, s.routed_prefix, s.router_id, sub.expiry_date, sub.billing_status, sub.next_due_date,
               p.download_mbps, p.upload_mbps, p.burst_enabled, p.burst_time_seconds,
               p.simultaneous_devices AS package_devices
        FROM pppoe_subscribers s
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        LEFT JOIN isp_packages p ON p.id = s.package_id
        WHERE s.client_id = %s AND s.deleted = 0 AND s.service = 'pppoe'
        """,
        (client_id,),
    )
    for row in cursor.fetchall():
        can_surf = subscription_can_surf(row, today)
        try:
            apply_plan(cursor, row, can_surf)
        except routeros_api.RouterError as error:
            print(f"event=pppoe-reconcile sub={row['id']} user={row['pppoe_username']} plan-error={error}", flush=True)
            continue
        kick = row["id"] in changed
        if not kick and not can_surf:
            # A blocked subscriber's legitimate session is capped by
            # Session-Timeout at RESTRICTED_SESSION_SECONDS — anything still
            # open past that was authorized under the old plan and must be
            # dropped so it redials into the suspended/expired address list.
            # Younger sessions are already restricted; kicking them every
            # sweep would knock devices off the portal page mid-payment.
            cursor.execute(
                """
                SELECT COUNT(*) AS stale_sessions
                FROM radacct
                WHERE username = %s AND acctstoptime IS NULL
                  AND acctstarttime < DATE_SUB(NOW(), INTERVAL %s SECOND)
                """,
                (row["pppoe_username"], pppoe_service.RESTRICTED_SESSION_SECONDS + 300),
            )
            kick = int(cursor.fetchone()["stale_sessions"] or 0) > 0
        if kick:
            outcome = coa_for(cursor, row, row["pppoe_username"])
            if outcome != "sent":
                print(f"event=pppoe-coa user={row['pppoe_username']} result={outcome}", flush=True)


def reconcile_all(connect):
    """Run the activation/expiry sweep for every client that has subscribers."""
    db = connect()
    try:
        with db.cursor() as cursor:
            cursor.execute("SELECT DISTINCT client_id FROM pppoe_subscribers")
            client_ids = [row["client_id"] for row in cursor.fetchall()]
        for client_id in client_ids:
            try:
                with db.cursor() as cursor:
                    reconcile(cursor, client_id)
            except Exception as error:
                print(f"event=pppoe-reconcile client={client_id} error={error}", flush=True)
    finally:
        db.close()


def set_status(cursor, client_id, subscriber_id, status, billing, reason, active, announce=True, ref=""):
    row = require_owned(cursor, client_id, subscriber_id)
    was_surfing = subscription_can_surf(row, date.today())
    begin(cursor)
    try:
        apply_plan(cursor, row, active)
        cursor.execute("UPDATE pppoe_subscribers SET status = %s WHERE id = %s", (status, subscriber_id))
        if billing:
            cursor.execute(
                "UPDATE pppoe_subscriptions SET billing_status = %s WHERE subscriber_id = %s",
                (billing, subscriber_id),
            )
        log_event(cursor, client_id, subscriber_id, client_id, status, reason)
        finish(cursor)
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "The RADIUS update failed, so the client was left unchanged.") from error
    if announce:
        try:
            import pppoe_notify

            pppoe_notify.notify_subscriber_transition(cursor, client_id, subscriber_id, status, row["status"], ref=ref)
        except Exception as error:
            print(f"event=staff-sms sub={subscriber_id} error={error}", flush=True)
    # A session that was already surfing keeps surfing — only disconnect when
    # access was just granted (re-auth into subscribed) or just revoked.
    coa = "unchanged" if was_surfing and active else coa_for(cursor, row, row["pppoe_username"])
    body = subscriber_detail(cursor, client_id, subscriber_id)
    body["coa"] = coa
    return body


def package_cycle_days(cursor, client_id, package_id, fallback=30):
    """Billing-cycle length for a package, from its validity window."""
    cursor.execute(
        """
        SELECT COALESCE(p.validity_amount, c.validity_amount, 1) AS validity_amount,
               COALESCE(p.validity_unit, c.validity_unit, 'months') AS validity_unit
        FROM isp_packages p
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE p.id = %s AND p.client_id = %s
        """,
        (str(package_id or "")[:36], client_id),
    )
    row = cursor.fetchone()
    if not row:
        return max(1, int(fallback or 30))
    return pppoe_service.validity_cycle_days(row["validity_amount"], row["validity_unit"], fallback)


def sync_paid_package(cursor, client_id, subscriber_id, package_id, package_price):
    """Point the subscription at the package/price quoted on the pay page.

    Always syncs price (and cycle length) to the quote the customer saw, so
    any-amount day math after payment matches the live calculator.
    """
    package_id = str(package_id or "").strip()
    if not package_id:
        return None
    cycle = package_cycle_days(cursor, client_id, package_id)
    price = format(Decimal(str(package_price or 0)), ".2f")
    cursor.execute(
        """
        UPDATE pppoe_subscribers s
        LEFT JOIN isp_packages p ON p.id = %s
        SET s.package_id = %s,
            s.link_kind = COALESCE(p.link_kind, s.link_kind),
            s.routed_prefix = IF(COALESCE(p.link_kind, 'retail') = 'wholesale', s.routed_prefix, NULL)
        WHERE s.id = %s
        """,
        (package_id, package_id, subscriber_id),
    )
    cursor.execute(
        """
        UPDATE pppoe_subscriptions
        SET package_id = %s, price = %s, cycle_days = %s
        WHERE subscriber_id = %s
        """,
        (package_id, price, cycle, subscriber_id),
    )
    return cycle


def renew(cursor, client_id, subscriber_id, payload):
    row = require_owned(cursor, client_id, subscriber_id)
    # Renewing a session that was already authorized to surf must not drop it —
    # the kick is only needed to lift a restricted session back into subscribed.
    was_surfing = subscription_can_surf(row, date.today())
    amount = pppoe_service.money(payload.get("amount") or "0", "amount")
    if amount is None or amount <= 0:
        raise PppoeError(400, "Enter the verified payment amount before renewal.")
    reference = str(payload.get("mpesaReference") or "").strip()[:40]
    method = str(payload.get("method") or "").strip().lower()
    unpaid = method == "unpaid"
    if method and method not in {"cash", "bank", "manual", "mpesa", "unpaid"}:
        raise PppoeError(400, "Choose cash, M-Pesa, or not paid for this recharge.")
    pay_method = method if method in {"cash", "bank", "manual", "mpesa"} else ("mpesa" if reference else "manual")
    sub_missing = row.get("subscription_id") is None
    if sub_missing:
        # The billing row was never written (or was lost) — a paid recharge
        # must still credit, so rebuild the pricing fields the math below
        # needs. The paid package wins over the stored one; with no usable
        # price anywhere the payment itself prices one 30-day cycle.
        package_id = str(payload.get("packageId") or row.get("package_id") or "")
        if not package_id:
            raise PppoeError(400, "Assign a package to this account before renewal.")
        package = load_package(cursor, client_id, package_id)
        price = (
            Decimal(package["price"])
            if package
            else pppoe_service.money(payload.get("packagePrice"), "package price") or Decimal("0")
        )
        if price <= 0:
            price = amount
        cycle = package_cycle_days(cursor, client_id, package_id, fallback=30)
        row["package_id"] = package_id
        row["price"] = price
        row["cycle_days"] = cycle
        row["billing_cycle"] = "monthly"
        row["grace_days"] = 0
        row["next_due_date"] = None
        row["expiry_date"] = None
        row["sub_start"] = None
        row["billing_status"] = "pending"
        if package:
            row["package_name"] = package["name"]
            row["link_kind"] = package["linkKind"]
            if package["linkKind"] != "wholesale":
                row["routed_prefix"] = None
            row["download_mbps"] = package["downloadMbps"]
            row["upload_mbps"] = package["uploadMbps"]
            row["burst_enabled"] = package["burstEnabled"]
            row["burst_time_seconds"] = package["burstTimeSeconds"]
            row["package_devices"] = package["devices"]
    # Prefer the package price quoted on the pay page so partial payments buy
    # the same number of days the customer was shown while typing.
    quoted = pppoe_service.money(payload.get("packagePrice"), "package price")
    price = quoted if quoted and quoted > 0 else Decimal(row["price"] or 0)
    if price <= 0:
        raise PppoeError(400, "This subscription has no package price to bill against.")
    anchor = None
    if payload.get("startDate"):
        anchor = as_day(payload.get("startDate"))
        if anchor is None:
            raise PppoeError(400, "Enter a valid start date.")
    if anchor is None:
        # Stack on the paid-through date, not expiry_date — expiry already
        # carries the grace days, so anchoring there would bill them twice.
        anchor = as_day(row["next_due_date"]) or as_day(row["expiry_date"])
        if row["billing_status"] == "pending" or row["status"] == "pending_activation":
            # The first cycle was never paid — run it from the scheduled
            # start day; next_due_date would skip that cycle entirely.
            anchor = as_day(row["sub_start"]) or as_day(row["start_date"]) or anchor
        today = date.today()
        if row["status"] in {"disconnected", "cancelled"}:
            # Service was ended — the old due date is stale, restart access
            # from the day the payment lands.
            anchor = today
        elif anchor is None or anchor < today:
            anchor = today
    # The period is the real length of the cycle the payment lands in —
    # months measured from the anchor — so every payment channel credits the
    # same surfing days for the same amount.
    period = pppoe_service.cycle_days(row.get("billing_cycle") or "monthly", int(row["cycle_days"] or 30), anchor)
    days = pppoe_service.days_purchased(amount, price, period)
    if days <= 0:
        raise PppoeError(400, "Enter the verified payment amount before renewal.")
    due = anchor + timedelta(days=days)
    expiry = due + timedelta(days=int(row["grace_days"] or 0))
    begin(cursor)
    try:
        invoice_id = create_invoice(
            cursor,
            client_id,
            subscriber_id,
            format(amount, ".2f"),
            "recharge" if unpaid else "renewal",
            "pending" if unpaid else "paid",
            reference,
            covers_from=anchor,
            covers_to=due,
        )
        if not unpaid:
            create_payment(
                cursor,
                client_id,
                subscriber_id,
                invoice_id,
                format(amount, ".2f"),
                pay_method,
                reference,
                covers_from=anchor,
                covers_to=due,
            )
        if sub_missing:
            cursor.execute(
                """
                INSERT INTO pppoe_subscriptions (
                  id, subscriber_id, package_id, price, billing_cycle, cycle_days,
                  start_date, next_due_date, expiry_date, grace_days, auto_renew,
                  billing_status, discount, discount_reason
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, NULL, %s, 1, 'pending', 0, '')
                """,
                (
                    str(uuid.uuid4()),
                    subscriber_id,
                    row["package_id"],
                    format(Decimal(row["price"]), ".2f"),
                    row["billing_cycle"],
                    int(row["cycle_days"]),
                    as_day(row.get("start_date")),
                    int(row["grace_days"]),
                ),
            )
            cursor.execute(
                "UPDATE pppoe_subscribers SET package_id = %s, link_kind = %s, routed_prefix = IF(%s, routed_prefix, NULL) WHERE id = %s",
                (
                    row["package_id"],
                    (package or {}).get("linkKind") or row.get("link_kind") or "retail",
                    1 if (package or {}).get("linkKind") == "wholesale" else 0,
                    subscriber_id,
                ),
            )
        cursor.execute(
            """
            UPDATE pppoe_subscriptions
            SET next_due_date = %s, expiry_date = %s, billing_status = %s
            WHERE subscriber_id = %s
            """,
            (due.isoformat(), expiry.isoformat(), "overdue" if unpaid else "paid", subscriber_id),
        )
        cursor.execute("UPDATE pppoe_subscribers SET status = 'active' WHERE id = %s", (subscriber_id,))
        row["status"] = "active"
        apply_plan(cursor, row, True)
        log_event(
            cursor,
            client_id,
            subscriber_id,
            client_id,
            "renew",
            f"Unpaid recharge — KSh {format(amount, '.2f')} invoiced, access until {expiry.isoformat()}."
            if unpaid
            else reference or "Payment recorded.",
        )
        finish(cursor)
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "Renewal was not saved.") from error
    ticket_ref = str(payload.get("ticketRef") or "")
    try:
        import pppoe_notify

        if unpaid:
            pppoe_notify.notify_access_adjusted(cursor, subscriber_id, days, ref=ticket_ref)
        else:
            pppoe_notify.notify_payment_credited(cursor, subscriber_id, amount, was_surfing, ref=ticket_ref)
    except Exception as error:
        print(f"event=pppoe-payment-sms sub={subscriber_id} error={error}", flush=True)
    if not was_surfing:
        # The account just came online — tell the staff member who owns it.
        try:
            import pppoe_notify

            pppoe_notify.notify_subscriber_transition(cursor, client_id, subscriber_id, "active", None, ref=ticket_ref)
        except Exception as error:
            print(f"event=staff-sms sub={subscriber_id} error={error}", flush=True)
    body = subscriber_detail(cursor, client_id, subscriber_id)
    body["coa"] = "unchanged" if was_surfing else coa_for(cursor, row, row["pppoe_username"])
    body["daysPurchased"] = days
    return body


def adjust_days(cursor, client_id, subscriber_id, payload):
    """Shift the paid-through window by whole days — goodwill or a correction,
    not money: no invoice, no ledger entry, just new dates plus a client SMS."""
    row = require_owned(cursor, client_id, subscriber_id)
    if row.get("subscription_id") is None:
        raise PppoeError(400, "This account has no subscription to adjust — record a payment first.")
    try:
        days = int(str(payload.get("days") or "").strip())
    except (TypeError, ValueError):
        days = 0
    if days == 0:
        raise PppoeError(400, "Enter the days to add (e.g. 5) or remove (e.g. -3).")
    if abs(days) > 3650:
        raise PppoeError(400, "Adjust by at most 3650 days at a time.")
    today = date.today()
    was_surfing = subscription_can_surf(row, today)
    due = as_day(row["next_due_date"])
    expiry = as_day(row["expiry_date"])
    if due is None and expiry is None:
        raise PppoeError(400, "This account has no dates to adjust — record a payment first.")
    new_due = due + timedelta(days=days) if due else None
    new_expiry = expiry + timedelta(days=days) if expiry else None
    # Mirror the sweep's transitions so the change applies immediately: a
    # window pulled back past now expires the account, days pushed forward
    # revive an expired one, and an unpaid first cycle past its due day is
    # overdue — the same outcomes reconcile() would write.
    old_status = row["status"]
    status = old_status
    billing = row["billing_status"]
    if billing == "pending" and new_due and today > new_due:
        billing = "overdue"
    if status == "active" and new_expiry and today > new_expiry:
        status = "expired"
        if billing != "cancelled":
            billing = "suspended"
    elif status == "expired" and not (new_expiry and new_expiry < today):
        status = "active"
        if billing == "suspended":
            billing = "paid"
    begin(cursor)
    try:
        row["status"] = status
        row["billing_status"] = billing
        row["next_due_date"] = new_due
        row["expiry_date"] = new_expiry
        can_surf = subscription_can_surf(row, today)
        apply_plan(cursor, row, can_surf)
        cursor.execute(
            "UPDATE pppoe_subscriptions SET next_due_date = %s, expiry_date = %s, billing_status = %s WHERE subscriber_id = %s",
            (
                new_due.isoformat() if new_due else None,
                new_expiry.isoformat() if new_expiry else None,
                billing,
                subscriber_id,
            ),
        )
        if status != old_status:
            cursor.execute("UPDATE pppoe_subscribers SET status = %s WHERE id = %s", (status, subscriber_id))
        direction = "added" if days > 0 else "removed"
        log_event(
            cursor,
            client_id,
            subscriber_id,
            client_id,
            "adjust",
            f"{abs(days)} day{'s' if abs(days) != 1 else ''} {direction} — access until {new_expiry or 'open'}.",
        )
        finish(cursor)
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "The date adjustment was not saved.") from error
    try:
        import pppoe_notify

        pppoe_notify.notify_access_adjusted(cursor, subscriber_id, days)
        if status != old_status:
            pppoe_notify.notify_subscriber_transition(cursor, client_id, subscriber_id, status, old_status)
    except Exception as error:
        print(f"event=pppoe-adjust-sms sub={subscriber_id} error={error}", flush=True)
    body = subscriber_detail(cursor, client_id, subscriber_id)
    body["coa"] = "unchanged" if was_surfing == can_surf else coa_for(cursor, row, row["pppoe_username"])
    body["daysAdjusted"] = days
    return body


def activate(cursor, client_id, subscriber_id, announce=True, ref=""):
    row = require_owned(cursor, client_id, subscriber_id)
    if as_day(row["next_due_date"]) is None:
        start = as_day(row["sub_start"]) or date.today()
        due = pppoe_service.add_cycle(start, row["billing_cycle"], int(row["cycle_days"] or 30))
        expiry = due + timedelta(days=int(row["grace_days"] or 0))
        cursor.execute(
            "UPDATE pppoe_subscriptions SET start_date = %s, next_due_date = %s, expiry_date = %s WHERE subscriber_id = %s",
            (start, due, expiry, subscriber_id),
        )
        cursor.execute("UPDATE pppoe_subscribers SET start_date = %s WHERE id = %s", (start, subscriber_id))
    return set_status(cursor, client_id, subscriber_id, "active", None, "Activated.", True, announce, ref=ref)


def reactivate(cursor, client_id, subscriber_id, payload):
    row = require_owned(cursor, client_id, subscriber_id)
    if not pppoe_service.can_reactivate(row["billing_status"], payload.get("override")):
        raise PppoeError(400, "Reactivation needs a paid balance, or an explicit override.")
    reason = str(payload.get("reason") or "").strip()
    if payload.get("override") and not reason:
        raise PppoeError(400, "Enter a reason for the override.")
    return set_status(cursor, client_id, subscriber_id, "active", "paid", reason or "Reactivated.", True)


def upgrade(cursor, client_id, subscriber_id, payload):
    row = require_owned(cursor, client_id, subscriber_id)
    was_surfing = subscription_can_surf(row, date.today())
    package = load_package(cursor, client_id, str(payload.get("packageId") or ""))
    if not package or row["router_id"] not in {str(item) for item in package["routers"]}:
        raise PppoeError(400, "Choose a package linked to this router.")
    credit = Decimal("0.00")
    if payload.get("prorate"):
        credit = pppoe_service.prorate_credit(
            row["price"] or 0,
            as_day(row["next_due_date"]),
            date.today(),
            int(row["cycle_days"] or 30),
        )
    # A wholesale -> retail move drops the routed block the link carried.
    keep_prefix = package["linkKind"] == "wholesale"
    begin(cursor)
    try:
        cursor.execute(
            "UPDATE pppoe_subscribers SET package_id = %s, link_kind = %s, routed_prefix = IF(%s, routed_prefix, NULL) WHERE id = %s",
            (package["id"], package["linkKind"], 1 if keep_prefix else 0, subscriber_id),
        )
        cursor.execute(
            "UPDATE pppoe_subscriptions SET package_id = %s, price = %s WHERE subscriber_id = %s",
            (package["id"], package["price"], subscriber_id),
        )
        if credit > 0:
            create_invoice(cursor, client_id, subscriber_id, format(-credit, ".2f"), "prorate", "paid")
        row["package_id"] = package["id"]
        row["link_kind"] = package["linkKind"]
        if not keep_prefix:
            row["routed_prefix"] = None
        row["upload_mbps"] = package["uploadMbps"]
        row["download_mbps"] = package["downloadMbps"]
        row["burst_enabled"] = package["burstEnabled"]
        row["burst_time_seconds"] = package["burstTimeSeconds"]
        plan = apply_plan(cursor, row, subscription_can_surf(row, date.today()))
        log_event(cursor, client_id, subscriber_id, client_id, "upgrade", package["name"])
        finish(cursor)
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "The package change was not saved.") from error
    body = subscriber_detail(cursor, client_id, subscriber_id)
    if was_surfing and plan["radiusActive"]:
        # Same address list, new speed: re-rate the live session in place.
        body["coa"] = rerate_sessions(cursor, row, row["pppoe_username"], plan["rateLimit"])
    else:
        body["coa"] = coa_for(cursor, row, row["pppoe_username"])
    return body


def ensure_package_on_router(cursor, client_id, package_id, router_id):
    """Link a package to a router when needed so a move never forces a plan change."""
    package = load_package(cursor, client_id, package_id)
    if not package:
        raise PppoeError(400, "That package was not found.")
    if router_id in {str(item) for item in package["routers"]}:
        return package
    cursor.execute(
        "UPDATE isp_packages SET availability_routers = %s WHERE id = %s AND client_id = %s",
        (json.dumps([str(item) for item in package["routers"]] + [router_id]), package_id, client_id),
    )
    package = load_package(cursor, client_id, package_id)
    if not package or router_id not in {str(item) for item in package["routers"]}:
        raise PppoeError(400, "That package could not be linked to the target MikroTik.")
    return package


def record_move_notice(cursor, client_id, transfer_id, from_router, to_router, moved_delta, failed_delta, sample_names):
    """Upsert one feed notice per transfer session so chunked moves stay as one alert."""
    notice_id = str(transfer_id or "").strip() or str(uuid.uuid4())
    from_name = str(from_router or "").strip()[:120]
    to_name = str(to_router or "").strip()[:120]
    sample = ", ".join(str(name).strip() for name in (sample_names or []) if str(name).strip())[:180]
    cursor.execute(
        """
        INSERT INTO pppoe_move_notices
          (id, client_id, transfer_id, from_router, to_router, moved_count, failed_count, detail)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
          from_router = IF(VALUES(from_router) <> '', VALUES(from_router), from_router),
          to_router = IF(VALUES(to_router) <> '', VALUES(to_router), to_router),
          moved_count = moved_count + VALUES(moved_count),
          failed_count = failed_count + VALUES(failed_count),
          detail = IF(VALUES(detail) <> '', VALUES(detail), detail)
        """,
        (notice_id, client_id, notice_id, from_name, to_name, int(moved_delta or 0), int(failed_delta or 0), sample),
    )
    finish(cursor)
    try:
        import api as api_mod

        api_mod.notify_push_now()
    except Exception:
        pass
    return notice_id


def migrate(cursor, client_id, subscriber_id, payload):
    """Move one client to another MikroTik.

    Keeps the current package unless a different packageId is sent. When the
    package is not yet sold on the target router it is linked there first, so
    a transfer does not force a package change.
    """
    row = require_owned(cursor, client_id, subscriber_id)
    router = load_router(cursor, client_id, str(payload.get("routerId") or ""))
    if not router or router["status"] != "active":
        raise PppoeError(400, "Choose an active MikroTik.")
    if str(row["router_id"] or "") == router["id"]:
        raise PppoeError(400, f"Already on {router['name']}.")
    package_id = str(payload.get("packageId") or row["package_id"] or "").strip()
    if not package_id:
        raise PppoeError(400, "Assign a package before moving this client.")
    package = ensure_package_on_router(cursor, client_id, package_id, router["id"])
    old_nas = row["router_id"]
    old_name = str(row.get("router_name") or "").strip() or "previous MikroTik"
    begin(cursor)
    try:
        cursor.execute(
            "UPDATE pppoe_subscribers SET router_id = %s, package_id = %s, link_kind = %s, static_ip = NULL, routed_prefix = NULL WHERE id = %s AND client_id = %s",
            (router["id"], package["id"], package["linkKind"], subscriber_id, client_id),
        )
        if cursor.rowcount != 1:
            raise PppoeError(400, "The MikroTik move was not saved.")
        cursor.execute(
            "UPDATE pppoe_subscriptions SET package_id = %s, price = %s WHERE subscriber_id = %s",
            (package["id"], package["price"], subscriber_id),
        )
        row["router_id"] = router["id"]
        row["package_id"] = package["id"]
        row["link_kind"] = package["linkKind"]
        row["static_ip"] = None
        row["routed_prefix"] = None
        row["upload_mbps"] = package["uploadMbps"]
        row["download_mbps"] = package["downloadMbps"]
        row["burst_enabled"] = package["burstEnabled"]
        row["burst_time_seconds"] = package["burstTimeSeconds"]
        try:
            apply_plan(cursor, row, subscription_can_surf(row, date.today()))
        except routeros_api.RouterError:
            # Keep the assignment even when the sealed password cannot be opened —
            # reconcile can rewrite RADIUS later; the router move itself must stick.
            print(f"event=pppoe-migrate result=radius-skipped subscriber={subscriber_id}", flush=True)
        log_event(cursor, client_id, subscriber_id, client_id, "migrate", router["name"])
        finish(cursor)
    except PppoeError:
        abort(cursor)
        raise
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "The MikroTik move was not saved.") from error
    cursor.execute(
        "SELECT router_id FROM pppoe_subscribers WHERE id = %s AND client_id = %s AND deleted = 0",
        (subscriber_id, client_id),
    )
    saved = cursor.fetchone()
    if not saved or str(saved["router_id"]) != router["id"]:
        raise PppoeError(400, "The MikroTik move was not saved.")
    # Disconnect any live session on the previous NAS so the CPE redials onto the new router.
    kick = dict(row)
    kick["router_id"] = old_nas
    coa_for(cursor, kick, row["pppoe_username"])
    if not payload.get("_bulk"):
        name = f"{row['first_name']} {row['last_name']}".strip() or row["pppoe_username"]
        record_move_notice(
            cursor,
            client_id,
            str(uuid.uuid4()),
            old_name,
            router["name"],
            1,
            0,
            [name],
        )
    return subscriber_detail(cursor, client_id, subscriber_id)


def transfer_subscribers(cursor, client_id, payload):
    """Move several clients to one router, keeping each client's current package.

    When a client's package is not yet sold on the target router it is linked
    there automatically, so the move never changes what the client pays for.
    Each client is migrated on its own transaction — one failure does not stop
    the rest. Chunked UI calls share a transferId so the notice stays one item.
    """
    router = load_router(cursor, client_id, str(payload.get("routerId") or ""))
    if not router or router["status"] != "active":
        raise PppoeError(400, "Choose an active router.")
    raw_ids = payload.get("subscriberIds")
    ids = (
        list(dict.fromkeys(str(item).strip() for item in raw_ids if str(item).strip()))[:500]
        if isinstance(raw_ids, list)
        else []
    )
    if not ids:
        raise PppoeError(400, "Choose at least one client.")
    transfer_id = str(payload.get("transferId") or "").strip() or str(uuid.uuid4())
    from_names = set()
    moved = []
    failed = []
    for subscriber_id in ids:
        try:
            row = require_owned(cursor, client_id, subscriber_id)
        except PppoeError:
            failed.append({"id": subscriber_id, "name": "", "error": "That PPPoE client was not found."})
            continue
        name = f"{row['first_name']} {row['last_name']}".strip() or row["pppoe_username"]
        if str(row["router_id"] or "") == router["id"]:
            # Already on the target — treat as success so a retry finishes cleanly.
            moved.append({"id": subscriber_id, "name": name})
            continue
        if row.get("router_name"):
            from_names.add(str(row["router_name"]).strip())
        try:
            migrate(cursor, client_id, subscriber_id, {"routerId": router["id"], "_bulk": True})
            cursor.execute(
                "SELECT router_id FROM pppoe_subscribers WHERE id = %s AND client_id = %s AND deleted = 0",
                (subscriber_id, client_id),
            )
            check = cursor.fetchone()
            if not check or str(check["router_id"]) != router["id"]:
                failed.append({"id": subscriber_id, "name": name, "error": "The MikroTik move was not saved."})
                continue
            moved.append({"id": subscriber_id, "name": name})
        except PppoeError as error:
            failed.append({"id": subscriber_id, "name": name, "error": str(error)})
        except Exception:
            failed.append({"id": subscriber_id, "name": name, "error": "The move could not be saved."})
    from_label = ", ".join(sorted(from_names)) if from_names else "previous MikroTik"
    if moved or failed:
        record_move_notice(
            cursor,
            client_id,
            transfer_id,
            from_label,
            router["name"],
            len(moved),
            len(failed),
            [item["name"] for item in moved[:8]],
        )
    return {
        "router": router["name"],
        "from": from_label,
        "transferId": transfer_id,
        "moved": moved,
        "failed": failed,
    }


IMPORT_FIELDS = {
    "firstName", "lastName", "phone", "email", "buildingName", "houseNumber",
    "username", "password", "serial", "startDate", "billingCycle", "cycleDays",
    "price", "initialPayment", "discount", "discountReason", "graceDays",
    "sessionLimit", "staticIp", "accessInterface", "mtu", "autoRenew",
    "authMethod", "mpesaReference", "routerId", "packageId",
    "wifiName", "wifiPassword",
}


def resolve_named_router(cursor, client_id, text):
    router = load_router(cursor, client_id, text)
    if router:
        return router
    cursor.execute(
        "SELECT id FROM isp_mikrotik_devices WHERE client_id = %s AND status = 'active' AND LOWER(name) = LOWER(%s) LIMIT 1",
        (client_id, text),
    )
    row = cursor.fetchone()
    return load_router(cursor, client_id, row["id"]) if row else None


def resolve_named_package(cursor, client_id, text, router_id=None):
    package = load_package(cursor, client_id, text)
    if package:
        return package
    cursor.execute(
        "SELECT id FROM isp_packages WHERE client_id = %s AND status = 'active' AND LOWER(name) = LOWER(%s) ORDER BY name",
        (client_id, text),
    )
    fallback = None
    for row in cursor.fetchall():
        package = load_package(cursor, client_id, row["id"])
        if not package:
            continue
        fallback = fallback or package
        if router_id and router_id in {str(item) for item in package["routers"]}:
            return package
    return fallback


def import_subscribers(cursor, client_id, payload):
    """Register many PPPoE clients from a filled-in form — one dict per row.

    Router and package are matched by name (case-insensitive) when no id is
    given, and an empty password gets a generated one. Each row registers in
    its own transaction so a bad row never blocks the rest.
    """
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise PppoeError(400, "Upload a form with at least one client row.")
    created = []
    failed = []
    for index, entry in enumerate(rows[:500], start=1):
        if not isinstance(entry, dict):
            failed.append({"row": index, "name": "", "error": "That row could not be read."})
            continue
        record = {key: value for key, value in entry.items() if key in IMPORT_FIELDS and str(value).strip() != ""}
        record.update({key: entry[key] for key in ("router", "package") if str(entry.get(key) or "").strip()})
        name = f"{record.get('firstName', '')} {record.get('lastName', '')}".strip() or str(record.get("username") or "")
        try:
            router_text = str(record.pop("router", "") or "").strip()
            router = resolve_named_router(cursor, client_id, router_text) if router_text else None
            if router_text and not router:
                raise PppoeError(400, f"Router '{router_text}' was not found.")
            package_text = str(record.pop("package", "") or "").strip()
            package = resolve_named_package(cursor, client_id, package_text, router["id"] if router else None) if package_text else None
            if package_text and not package:
                raise PppoeError(400, f"Package '{package_text}' was not found.")
            if router:
                record["routerId"] = router["id"]
            if package:
                record["packageId"] = package["id"]
            if not str(record.get("password") or "").strip():
                record["password"] = pppoe_service.generate_password()
            if "autoRenew" in record:
                record["autoRenew"] = str(record["autoRenew"]).strip().lower() in {"1", "true", "yes", "y", "on"}
            body = register_subscriber(cursor, client_id, record)
            created.append(
                {
                    "row": index,
                    "name": name,
                    "username": body.get("username"),
                    "password": body.get("password"),
                    "warnings": [item["message"] for item in body.get("warnings") or []],
                }
            )
        except PppoeError as error:
            detail = "; ".join(item["message"] for item in (error.details.get("errors") or [])[:3])
            failed.append({"row": index, "name": name, "error": detail or str(error)})
        except Exception:
            failed.append({"row": index, "name": name, "error": "The row could not be saved."})
    return {"created": created, "failed": failed, "truncated": max(0, len(rows) - 500)}


def disconnect(cursor, client_id, subscriber_id, payload):
    row = require_owned(cursor, client_id, subscriber_id)
    if str(payload.get("mode") or "session") == "terminate":
        reason = str(payload.get("reason") or "").strip()
        if not reason:
            raise PppoeError(400, "Enter a reason for termination.")
        body = set_status(cursor, client_id, subscriber_id, "disconnected", "cancelled", reason, False)
        return body
    open_count = int(row.get("open_sessions") or 0)
    action = pppoe_service.duplicate_session_action(
        open_count, effective_session_limit(row["session_limit"], row.get("package_devices"))
    )
    coa = coa_for(cursor, row, row["pppoe_username"])
    log_event(cursor, client_id, subscriber_id, client_id, "disconnect", action)
    body = subscriber_detail(cursor, client_id, subscriber_id)
    body["coa"] = coa
    body["sessionPolicy"] = action
    return body


def delete_subscriber(cursor, client_id, subscriber_id):
    """Remove a client: revoke every grant, kick live sessions, hide the record.

    The row is soft-deleted so payment and usage history survives, but the
    RADIUS rows are wiped — a redial is simply rejected. The unique fields are
    rewritten so the same phone, username, or serial can be registered again.
    """
    row = require_owned(cursor, client_id, subscriber_id)
    begin(cursor)
    try:
        for table in ("radcheck", "radreply", "radusergroup"):
            cursor.execute(f"DELETE FROM {table} WHERE username = %s", (row["pppoe_username"],))
        cursor.execute(
            """
            UPDATE pppoe_subscribers
            SET deleted = 1, status = 'cancelled',
                pppoe_username = LEFT(CONCAT(pppoe_username, '-del-', LEFT(id, 8)), 64),
                phone = LEFT(CONCAT('del-', LEFT(id, 8), '-', phone), 20),
                router_serial = IF(router_serial IS NULL, NULL, LEFT(CONCAT(router_serial, '-del-', LEFT(id, 8)), 64)),
                routed_prefix = IF(routed_prefix IS NULL, NULL, LEFT(CONCAT('del-', LEFT(id, 8)), 24))
            WHERE id = %s
            """,
            (subscriber_id,),
        )
        cursor.execute(
            "UPDATE pppoe_subscriptions SET billing_status = 'cancelled' WHERE subscriber_id = %s",
            (subscriber_id,),
        )
        log_event(cursor, client_id, subscriber_id, client_id, "deleted", "Client record removed by the account operator.")
        finish(cursor)
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "The client could not be removed.") from error
    coa = coa_for(cursor, row, row["pppoe_username"])
    return {"deleted": True, "coa": coa}


def reset_password(cursor, client_id, subscriber_id, payload):
    row = require_owned(cursor, client_id, subscriber_id)
    password = str(payload.get("password") or "") or pppoe_service.generate_password()
    if not pppoe_service.password_ok(password):
        raise PppoeError(400, pppoe_service.PASSWORD_HINT)
    begin(cursor)
    try:
        sealed = routeros_api.seal_password(password)
        cursor.execute(
            "UPDATE pppoe_subscribers SET password_sealed = %s WHERE id = %s",
            (sealed, subscriber_id),
        )
        row["password_sealed"] = sealed
        apply_plan(cursor, row, subscription_can_surf(row, date.today()))
        log_event(cursor, client_id, subscriber_id, client_id, "password", "Password replaced.")
        finish(cursor)
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "The password was not changed.") from error
    body = subscriber_detail(cursor, client_id, subscriber_id)
    body["password"] = password
    return body


def reveal_password(cursor, client_id, subscriber_id):
    row = require_owned(cursor, client_id, subscriber_id)
    try:
        password = routeros_api.open_password(row["password_sealed"])
    except routeros_api.RouterError as error:
        raise PppoeError(400, "The saved password could not be read.") from error
    log_event(cursor, client_id, subscriber_id, client_id, "reveal", "Password shown.")
    return {"password": password}


def start_subscriber_stk(cursor, client_id, subscriber_id, amount, phone=None, package_id=None):
    """Push an M-Pesa STK prompt and SMS a payment-link backup."""
    import portal_server
    import pppoe_notify
    import gateway_store

    row = require_owned(cursor, client_id, subscriber_id)
    amount = pppoe_service.money(amount, "amount")
    if amount is None or amount <= 0:
        raise PppoeError(400, "Enter the payment amount.")
    phone = portal_server.normalize_phone(phone or row.get("phone"))
    if not phone:
        raise PppoeError(400, "Enter a valid Safaricom number, like 0712345678.")
    package_id = str(package_id or row.get("package_id") or "").strip()
    if not package_id:
        raise PppoeError(400, "Assign a package before sending an M-Pesa prompt.")
    cursor.execute(
        "SELECT id, name, price FROM isp_packages WHERE id = %s AND client_id = %s",
        (package_id, client_id),
    )
    package = cursor.fetchone()
    if not package:
        raise PppoeError(400, "That package was not found.")
    settings = portal_server.daraja_settings(cursor, client_id)
    if not settings or not settings.get("passkey"):
        raise PppoeError(503, "M-Pesa prompts are not configured yet.")
    charged = portal_server.whole_shillings(amount)
    try:
        result = portal_server.stk_push(settings, phone, charged, row["pppoe_username"])
    except Exception as error:
        raise PppoeError(502, f"M-Pesa could not start the payment: {error}") from error
    checkout = result.get("CheckoutRequestID")
    if str(result.get("ResponseCode")) != "0" or not checkout:
        raise PppoeError(
            502,
            result.get("errorMessage") or result.get("CustomerMessage") or "M-Pesa rejected the request.",
        )
    price = Decimal(package.get("price") or amount)
    cursor.execute(
        """
        INSERT INTO pppoe_stk_requests
          (id, client_id, subscriber_id, package_id, package_price, amount, phone, checkout_id, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending')
        """,
        (
            str(uuid.uuid4()),
            client_id,
            subscriber_id,
            package_id,
            format(price, ".2f"),
            format(Decimal(charged), ".2f"),
            phone,
            checkout,
        ),
    )
    if settings.get("gateway_pool"):
        gateway_store.record_stk_initiated(
            cursor,
            checkout,
            client_id,
            "pppoe",
            format(Decimal(charged), ".2f"),
            phone,
            subscriber_id=subscriber_id,
        )
    try:
        pppoe_notify.notify_stk_pushed(
            cursor,
            {
                "id": subscriber_id,
                "client_id": client_id,
                "first_name": row.get("first_name"),
                "last_name": row.get("last_name"),
                "phone": phone,
                "pppoe_username": row.get("pppoe_username"),
                "package_name": package.get("name"),
                "price": price,
            },
            charged,
        )
    except Exception as error:
        print(f"event=pppoe-stk-sms checkout={checkout} error={error}", flush=True)
    log_event(cursor, client_id, subscriber_id, client_id, "stk", f"STK {checkout}")
    return {
        "checkoutId": checkout,
        "amount": format(Decimal(charged), ".2f"),
        "phone": phone,
        "paymentLink": pppoe_notify.payment_link(cursor, subscriber_id),
    }


def record_payment(cursor, client_id, subscriber_id, payload):
    require_owned(cursor, client_id, subscriber_id)
    amount = pppoe_service.money(payload.get("amount"), "amount")
    if amount is None or amount <= 0:
        raise PppoeError(400, "Enter the payment amount.")
    reference = str(payload.get("mpesaReference") or "").strip()[:40]
    method = "stk" if payload.get("method") == "stk" else "manual"
    if method == "stk":
        started = start_subscriber_stk(
            cursor,
            client_id,
            subscriber_id,
            amount,
            phone=payload.get("phone"),
            package_id=payload.get("packageId"),
        )
        detail = subscriber_detail(cursor, client_id, subscriber_id)
        detail["stk"] = started
        return detail
    begin(cursor)
    try:
        invoice_id = create_invoice(cursor, client_id, subscriber_id, format(amount, ".2f"), "payment", "paid", reference)
        create_payment(cursor, client_id, subscriber_id, invoice_id, format(amount, ".2f"), method, reference)
        cursor.execute(
            "UPDATE pppoe_subscriptions SET billing_status = 'paid' WHERE subscriber_id = %s",
            (subscriber_id,),
        )
        log_event(cursor, client_id, subscriber_id, client_id, "payment", reference or method)
        finish(cursor)
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "The payment was not saved.") from error
    return subscriber_detail(cursor, client_id, subscriber_id)


def stk_payment_status(cursor, client_id, subscriber_id, checkout_id):
    """Drive a staff-sent M-Pesa prompt toward its outcome — the same claim
    the portal poll, the callback and the sweep take, so whoever answers
    first credits and the rest see the row already settled."""
    import portal_server
    import gateway_callbacks
    import gateway_store

    require_owned(cursor, client_id, subscriber_id)
    checkout_id = str(checkout_id or "")[:64]
    if not checkout_id:
        raise PppoeError(400, "Missing payment id.")
    cursor.execute(
        """
        SELECT status, last_error, mpesa_code, created_at
        FROM pppoe_stk_requests
        WHERE checkout_id = %s AND subscriber_id = %s AND client_id = %s
        LIMIT 1
        """,
        (checkout_id, subscriber_id, client_id),
    )
    request = cursor.fetchone()
    if not request:
        raise PppoeError(404, "That payment was not found.")
    status = str(request.get("status") or "")
    if status == "paid":
        return {"state": "paid", "receipt": request.get("mpesa_code") or ""}
    if status == "processing":
        return {"state": "pending"}
    confirmed = bool(str(request.get("mpesa_code") or "").strip())
    # A callback-failed row with no receipt is not answered blind: the
    # stkpushquery below gets the deciding vote, and 'paid' revives it.
    failed = status == "failed" and not confirmed
    settings = portal_server.daraja_settings(cursor, client_id)
    result = None
    queried = False
    if settings:
        result, queried = portal_server.stk_query_shared(settings, checkout_id)
    stale = (datetime.now() - request["created_at"]).total_seconds() > 180
    if result is None:
        # Another poll owns the live query — keep waiting on it.
        if not queried:
            return {"state": "pending"}
        if failed:
            return {"state": "failed", "reason": request.get("last_error") or "Payment was declined."}
        if stale:
            reason = "The prompt expired. Try again."
            cursor.execute(
                "UPDATE pppoe_stk_requests SET status = 'failed', last_error = %s WHERE checkout_id = %s AND status = 'pending'",
                (reason, checkout_id),
            )
            return {"state": "failed", "reason": reason}
        return {"state": "pending"}
    state, reason = portal_server.stk_state(result)
    if state != "paid":
        # stkpushquery reports interim codes while the prompt is still open —
        # only the callback (or the expiry window) may fail the request.
        if failed and state == "failed":
            return {"state": "failed", "reason": reason or request.get("last_error") or "Payment was declined."}
        if stale:
            reason = reason or "The prompt expired. Try again."
            cursor.execute(
                "UPDATE pppoe_stk_requests SET status = 'failed', last_error = %s WHERE checkout_id = %s AND status = 'pending'",
                (reason[:255], checkout_id),
            )
            return {"state": "failed", "reason": reason}
        return {"state": "pending"}
    begin(cursor)
    try:
        outcome = gateway_store.confirm_collection(
            cursor, checkout_id, receipt=request.get("mpesa_code")
        )
        gateway_store.record_collection_receipt(cursor, checkout_id, request.get("mpesa_code"))
        if outcome == "unmatched":
            finish(cursor)
            return {
                "state": "failed",
                "reason": "The amount received did not match this request — the payment is held for review.",
            }
        gateway_callbacks.fulfil_stk_credit(cursor, checkout_id)
        finish(cursor)
    except PppoeError as error:
        abort(cursor)
        # A validation failure never succeeds on retry — end the request
        # instead of bouncing it back to pending forever.
        reason = str(error)
        if confirmed:
            reason += " The payment was received — contact the provider to apply it."
        try:
            cursor.execute(
                "UPDATE pppoe_stk_requests SET status = 'failed', last_error = %s WHERE checkout_id = %s",
                (reason[:255], checkout_id),
            )
            finish(cursor)
        except Exception:
            abort(cursor)
        return {"state": "failed", "reason": reason}
    except Exception as error:
        abort(cursor)
        try:
            cursor.execute(
                "UPDATE pppoe_stk_requests SET status = 'pending', last_error = %s WHERE checkout_id = %s",
                (str(error)[:255], checkout_id),
            )
            finish(cursor)
        except Exception:
            abort(cursor)
        return {"state": "pending"}
    cursor.execute(
        "SELECT mpesa_code FROM pppoe_stk_requests WHERE checkout_id = %s",
        (checkout_id,),
    )
    receipt = (cursor.fetchone() or {}).get("mpesa_code") or ""
    return {"state": "paid", "receipt": receipt}


def edit_subscriber(cursor, client_id, subscriber_id, payload):
    row = require_owned(cursor, client_id, subscriber_id)
    first = str(payload.get("firstName", "")).strip()
    last = str(payload.get("lastName", "")).strip()
    phone = pppoe_service.normalize_phone(payload.get("phone"))
    email = str(payload.get("email", "")).strip()
    building = str(payload.get("buildingName", "")).strip()
    house = str(payload.get("houseNumber", "")).strip()
    serial = str(payload.get("serial") or "").strip()
    if len(first) < 2:
        raise PppoeError(400, "Enter a first name of at least 2 characters.")
    if len(last) > 60:
        raise PppoeError(400, "Enter a shorter last name.")
    if not phone:
        raise PppoeError(400, "Enter a Kenyan phone number, such as 07…, 01…, or +254….")
    if email and (len(email) > 120 or "@" not in email):
        raise PppoeError(400, "Enter a valid email address, or leave it empty.")
    # Sharing a phone inside this ISP account makes the record a sub-account
    # of the primary owner; a phone nobody else on the account uses restores
    # it to a standalone account.
    cursor.execute(
        """
        SELECT id, parent_id, first_name, last_name
        FROM pppoe_subscribers
        WHERE phone = %s AND client_id = %s AND deleted = 0 AND id <> %s
        ORDER BY created_at
        """,
        (phone, client_id, subscriber_id),
    )
    matches = cursor.fetchall()
    parent_id = None
    owner_name = ""
    if matches:
        root = next((item for item in matches if not item.get("parent_id")), matches[0])
        parent_id = root["parent_id"] or root["id"]
        owner_name = f"{root['first_name'] or ''} {root['last_name'] or ''}".strip()
    if serial:
        cursor.execute(
            "SELECT id FROM pppoe_subscribers WHERE router_serial = %s AND id <> %s",
            (serial, subscriber_id),
        )
        if cursor.fetchone():
            raise PppoeError(400, "That serial number is already registered.")
    # The link kind follows the package — it is no longer a per-subscriber choice.
    link_kind = row.get("package_link_kind") or row.get("link_kind") or "retail"
    link_label = str(payload.get("linkLabel", row.get("link_label") or "")).strip()
    if len(link_label) > 80:
        raise PppoeError(400, "Enter a shorter link label.")
    routed = row.get("routed_prefix") or None
    if "routedPrefix" in payload or routed:
        ctx = context_for(cursor, client_id, {"routerId": row["router_id"], "packageId": row["package_id"]}, ignore_id=subscriber_id)
        routed_errors = []
        routed = pppoe_service.check_routed_prefix(payload.get("routedPrefix") if "routedPrefix" in payload else routed, ctx, row["static_ip"], routed_errors)
        if routed_errors:
            raise PppoeError(400, routed_errors[0]["message"])
        if routed and link_kind != "wholesale":
            raise PppoeError(400, "Routed prefixes are only available on business (wholesale) packages.")
    routed_changed = routed != (row.get("routed_prefix") or None)
    old_username = row["pppoe_username"]
    username = pppoe_service.clean_username(payload.get("username")) or old_username
    renamed = username != old_username
    if renamed:
        if not pppoe_service.USERNAME_PATTERN.fullmatch(username):
            raise PppoeError(400, "Use 3 to 64 letters, numbers, hyphens, or underscores for the PPPoE username.")
        if username_taken(cursor, username, subscriber_id):
            raise PppoeError(400, "That PPPoE username is already used.")
    password = str(payload.get("password") or "")
    if password and not pppoe_service.password_ok(password):
        raise PppoeError(400, pppoe_service.PASSWORD_HINT)
    begin(cursor)
    try:
        sealed = routeros_api.seal_password(password) if password else row["password_sealed"]
        cursor.execute(
            """
            UPDATE pppoe_subscribers
            SET first_name = %s, last_name = %s, phone = %s, email = %s, building_name = %s, house_number = %s,
                router_serial = %s, pppoe_username = %s, password_sealed = %s,
                link_kind = %s, link_label = %s, routed_prefix = %s, parent_id = %s
            WHERE id = %s AND client_id = %s
            """,
            (first, last, phone, email, building, house, serial or None, username, sealed,
             link_kind, link_label, routed, parent_id, subscriber_id, client_id),
        )
        if renamed:
            for table in ("radcheck", "radreply", "radusergroup"):
                cursor.execute(f"DELETE FROM {table} WHERE username = %s", (old_username,))
            # Accounting updates match on session id, so open sessions keep counting under the new name.
            cursor.execute("UPDATE radacct SET username = %s WHERE username = %s", (username, old_username))
        if renamed or password or routed_changed:
            row["pppoe_username"] = username
            row["password_sealed"] = sealed
            row["routed_prefix"] = routed
            apply_plan(cursor, row, subscription_can_surf(row, date.today()))
        changes = ["Customer details updated."]
        previous_parent = row.get("parent_id")
        if parent_id and parent_id != previous_parent:
            changes.append(f"Linked as a sub-account of {owner_name or 'the primary account'}.")
        elif previous_parent and not parent_id:
            changes.append("No longer a sub-account — now standalone.")
        if renamed:
            changes.append(f"Username {old_username} -> {username}.")
        if password:
            changes.append("Password replaced.")
        if routed_changed:
            changes.append(f"Routed prefix {'removed' if not routed else 'now ' + routed}.")
        log_event(cursor, client_id, subscriber_id, client_id, "edit", " ".join(changes))
        finish(cursor)
    except PppoeError:
        abort(cursor)
        raise
    except Exception as error:
        abort(cursor)
        raise PppoeError(400, "The customer details were not saved.") from error
    body = subscriber_detail(cursor, client_id, subscriber_id)
    if password:
        body["password"] = password
    if routed_changed:
        # A route only lands on the NAS at auth time — drop the session so the
        # CPE redials and picks up (or loses) the routed block right away.
        body["coa"] = coa_for(cursor, row, row["pppoe_username"])
    return body


def sessions_export(cursor, client_id, subscriber_id, query):
    row = require_owned(cursor, client_id, subscriber_id)
    try:
        limit = min(500, max(1, int((query.get("limit") or ["50"])[0])))
        offset = max(0, int((query.get("offset") or ["0"])[0]))
    except ValueError as error:
        raise PppoeError(400, "Enter a valid page size.") from error
    page = session_rows(cursor, row["pppoe_username"], limit, offset)
    if (query.get("export") or [""])[0] == "csv":
        lines = ["login,logout,duration,ip,bytes_in,bytes_out,cause"]
        for item in page["sessions"]:
            lines.append(
                ",".join(
                    [
                        item["login"] or "",
                        item["logout"] or "",
                        str(item["duration"]),
                        item["ip"],
                        str(item["bytesIn"]),
                        str(item["bytesOut"]),
                        item["cause"].replace(",", " "),
                    ]
                )
            )
        page["csv"] = "\n".join(lines)
        page["filename"] = f"{row['pppoe_username']}-sessions.csv"
    return page


def is_daraja_checkout_id(value):
    """Daraja CheckoutRequestID values are not customer-facing M-Pesa receipts."""
    text = str(value or "").strip()
    return text.startswith("ws_CO_") or text.startswith("ws_")


def mpesa_display_reference(*candidates):
    """First real M-Pesa receipt among candidates; never a checkout id."""
    for value in candidates:
        text = str(value or "").strip()
        if not text or is_daraja_checkout_id(text):
            continue
        return text
    return ""


def list_transactions(cursor, client_id, query):
    """Merged billing ledger for one client.

    Every row is a distinct record so the same money is never listed twice:
    a paid STK request or paid invoice already shows up as its payment row,
    so only open/failed requests and unlinked invoices are listed on their own.
    """
    service = str((query.get("service") or ["all"])[0] or "all").strip().lower()
    if service not in {"all", "pppoe", "hotspot"}:
        raise PppoeError(400, "Choose PPPoE, hotspot, or all services.")
    raw_from = str((query.get("from") or [""])[0]).strip()
    raw_to = str((query.get("to") or [""])[0]).strip()
    start = as_day(raw_from) if raw_from else None
    finish = as_day(raw_to) if raw_to else None
    if raw_from and start is None:
        raise PppoeError(400, "Enter a valid start date.")
    if raw_to and finish is None:
        raise PppoeError(400, "Enter a valid end date.")
    if start and finish and finish < start:
        raise PppoeError(400, "The end date cannot be before the start date.")

    def window(column):
        clause, args = "", []
        if start:
            clause += f" AND {column} >= %s"
            args.append(start.isoformat())
        if finish:
            clause += f" AND {column} < %s"
            args.append((finish + timedelta(days=1)).isoformat())
        return clause, args

    scope = "" if service == "all" else " AND s.service = %s"
    scope_args = [] if service == "all" else [service]
    rows = []
    collected = Decimal("0")
    outstanding = Decimal("0")

    def subscriber_fields(item):
        return {
            "customer": f"{item['first_name']} {item['last_name']}".strip(),
            "contact": item.get("phone") or item.get("pppoe_username") or "",
            "service": item["service"],
        }

    clause, args = window("p.created_at")
    # Payments often store the Daraja checkout id until the callback lands.
    # Resolve the real receipt from the STK row and/or gateway ledger first.
    cursor.execute(
        f"""
        SELECT p.id, p.amount, p.method, p.mpesa_reference, p.created_at,
               p.covers_from, p.covers_to,
               s.first_name, s.last_name, s.phone, s.pppoe_username, s.service,
               pkg.name AS package_name,
               (SELECT st.mpesa_code FROM pppoe_stk_requests st
                WHERE st.mpesa_code <> ''
                  AND (
                    st.mpesa_code = p.mpesa_reference
                    OR LEFT(st.checkout_id, 40) = p.mpesa_reference
                    OR st.checkout_id = p.mpesa_reference
                  )
                LIMIT 1) AS mpesa_code,
               (SELECT g.mpesa_receipt FROM gateway_payments g
                WHERE g.mpesa_receipt IS NOT NULL AND g.mpesa_receipt <> ''
                  AND (
                    g.mpesa_receipt = p.mpesa_reference
                    OR LEFT(g.checkout_id, 40) = p.mpesa_reference
                    OR g.checkout_id = p.mpesa_reference
                    OR g.checkout_id IN (
                      SELECT st.checkout_id FROM pppoe_stk_requests st
                      WHERE LEFT(st.checkout_id, 40) = p.mpesa_reference
                         OR st.checkout_id = p.mpesa_reference
                         OR st.mpesa_code = p.mpesa_reference
                    )
                  )
                LIMIT 1) AS gateway_receipt
        FROM pppoe_payments p
        JOIN pppoe_subscribers s ON s.id = p.subscriber_id
        LEFT JOIN isp_packages pkg ON pkg.id = s.package_id
        WHERE p.client_id = %s{scope}{clause}
        """,
        [client_id, *scope_args, *args],
    )
    for item in cursor.fetchall():
        collected += Decimal(item["amount"])
        reference = mpesa_display_reference(
            item.get("mpesa_code"),
            item.get("gateway_receipt"),
            item.get("mpesa_reference"),
        )
        method = item["method"] or ""
        if reference or is_daraja_checkout_id(item.get("mpesa_reference")) or item.get("mpesa_code") or item.get("gateway_receipt"):
            method = "mpesa"
        rows.append(
            {
                "id": f"pay-{item['id']}",
                "kind": "payment",
                "method": method,
                "detail": item.get("package_name") or method,
                "reference": reference,
                "amount": format(Decimal(item["amount"]), ".2f"),
                "status": "paid",
                "createdAt": stamp(item["created_at"]),
                "coversFrom": stamp(item.get("covers_from")),
                "coversTo": stamp(item.get("covers_to")),
                **subscriber_fields(item),
            }
        )

    clause, args = window("i.created_at")
    cursor.execute(
        f"""
        SELECT i.id, i.amount, i.purpose, i.status, i.mpesa_reference, i.created_at,
               i.covers_from, i.covers_to,
               s.first_name, s.last_name, s.phone, s.pppoe_username, s.service,
               pkg.name AS package_name
        FROM pppoe_invoices i
        JOIN pppoe_subscribers s ON s.id = i.subscriber_id
        LEFT JOIN isp_packages pkg ON pkg.id = s.package_id
        WHERE i.client_id = %s{scope}{clause}
          AND NOT EXISTS (SELECT 1 FROM pppoe_payments p WHERE p.invoice_id = i.id)
        """,
        [client_id, *scope_args, *args],
    )
    for item in cursor.fetchall():
        if item["status"] == "pending":
            outstanding += Decimal(item["amount"])
        detail = (item["purpose"] or "invoice").capitalize()
        if item.get("package_name"):
            detail += f" · {item['package_name']}"
        rows.append(
            {
                "id": f"inv-{item['id']}",
                "kind": "invoice",
                "detail": detail,
                "reference": mpesa_display_reference(item.get("mpesa_reference")),
                "amount": format(Decimal(item["amount"]), ".2f"),
                "status": item["status"],
                "createdAt": stamp(item["created_at"]),
                "coversFrom": stamp(item.get("covers_from")),
                "coversTo": stamp(item.get("covers_to")),
                **subscriber_fields(item),
            }
        )

    clause, args = window("r.created_at")
    cursor.execute(
        f"""
        SELECT r.id, r.amount, r.phone, r.checkout_id, r.mpesa_code, r.status, r.created_at,
               s.first_name, s.last_name, s.pppoe_username, s.service,
               pkg.name AS package_name,
               (SELECT g.mpesa_receipt FROM gateway_payments g
                WHERE g.checkout_id = r.checkout_id
                  AND g.mpesa_receipt IS NOT NULL AND g.mpesa_receipt <> ''
                LIMIT 1) AS gateway_receipt
        FROM pppoe_stk_requests r
        JOIN pppoe_subscribers s ON s.id = r.subscriber_id
        LEFT JOIN isp_packages pkg ON pkg.id = r.package_id
        WHERE r.client_id = %s{scope}{clause} AND r.status <> 'paid'
        """,
        [client_id, *scope_args, *args],
    )
    for item in cursor.fetchall():
        detail = "M-Pesa prompt"
        if item.get("package_name"):
            detail += f" · {item['package_name']}"
        rows.append(
            {
                "id": f"stk-{item['id']}",
                "kind": "stk",
                "customer": f"{item['first_name']} {item['last_name']}".strip(),
                "contact": item["phone"] or item["pppoe_username"],
                "service": item["service"],
                "detail": detail,
                "reference": mpesa_display_reference(item.get("mpesa_code"), item.get("gateway_receipt")),
                "amount": format(Decimal(item["amount"]), ".2f"),
                "status": item["status"],
                "createdAt": stamp(item["created_at"]),
            }
        )

    if service != "pppoe":
        clause, args = window("h.created_at")
        cursor.execute(
            f"""
            SELECT h.id, h.amount, h.phone, h.checkout_id, h.mpesa_code, h.mac, h.status, h.devices, h.periods, h.created_at, h.paid_at,
                   d.name AS router_name, pkg.name AS package_name,
                   pkg.validity_amount, pkg.validity_unit,
                   (SELECT g.mpesa_receipt FROM gateway_payments g
                    WHERE g.checkout_id = h.checkout_id
                      AND g.mpesa_receipt IS NOT NULL AND g.mpesa_receipt <> ''
                    LIMIT 1) AS gateway_receipt
            FROM hotspot_purchases h
            LEFT JOIN isp_mikrotik_devices d ON d.id = h.device_id
            LEFT JOIN isp_packages pkg ON pkg.id = h.package_id
            WHERE h.client_id = %s{clause}
            """,
            [client_id, *args],
        )
        for item in cursor.fetchall():
            if item["status"] == "paid":
                collected += Decimal(item["amount"])
            detail_parts = [item.get("package_name") or "Hotspot package"]
            if int(item["devices"] or 1) > 1:
                detail_parts.append(f"{item['devices']} devices")
            if int(item["periods"] or 1) > 1:
                detail_parts.append(f"{item['periods']} periods")
            if item.get("router_name"):
                detail_parts.append(item["router_name"])
            # A purchase buys `periods` validity windows starting when the
            # money landed — fall back to the request time for unpaid rows.
            covers_from = item.get("paid_at") or item.get("created_at")
            covers_to = None
            if covers_from:
                span = max(1, int(item.get("validity_amount") or 1)) * max(1, int(item.get("periods") or 1))
                unit = item.get("validity_unit") or "months"
                if unit == "hours":
                    covers_to = covers_from + timedelta(hours=span)
                elif unit == "days":
                    covers_to = covers_from + timedelta(days=span)
                elif unit == "weeks":
                    covers_to = covers_from + timedelta(weeks=span)
                else:
                    covers_to = pppoe_service.add_months(
                        covers_from.date() if isinstance(covers_from, datetime) else covers_from, span
                    )
            rows.append(
                {
                    "id": f"hot-{item['id']}",
                    "kind": "purchase",
                    "customer": "Hotspot guest",
                    "contact": item["phone"] or item["mac"],
                    "service": "hotspot",
                    "detail": " · ".join(detail_parts),
                    "reference": mpesa_display_reference(item.get("mpesa_code"), item.get("gateway_receipt")),
                    "amount": format(Decimal(item["amount"]), ".2f"),
                    "status": item["status"],
                    "createdAt": stamp(item["created_at"]),
                    "coversFrom": stamp(covers_from),
                    "coversTo": stamp(covers_to),
                }
            )

    # Pooled collections through the company gateway: a confirmed gateway
    # payment that fulfilled a paid STK request or hotspot purchase already
    # shows up as its payment/sale row, so only collections with no billing
    # record of their own (direct C2B, assigned suspense) are listed here.
    clause, args = window("g.created_at")
    gateway_scope = (
        "" if service == "all"
        else " AND COALESCE(s.service, IF(g.source = 'hotspot', 'hotspot', 'pppoe')) = %s"
    )
    cursor.execute(
        f"""
        SELECT g.id, g.amount, g.mpesa_receipt, g.checkout_id, g.channel,
               g.source, g.account_reference, g.created_at,
               s.first_name, s.last_name, s.phone, s.pppoe_username, s.service
        FROM gateway_payments g
        LEFT JOIN pppoe_subscribers s ON s.id = g.subscriber_id
        WHERE g.client_id = %s AND g.status = 'confirmed'{clause}{gateway_scope}
          AND NOT EXISTS (
            SELECT 1 FROM pppoe_stk_requests st
            WHERE st.checkout_id = g.checkout_id AND st.status = 'paid'
          )
          AND NOT EXISTS (
            SELECT 1 FROM hotspot_purchases h
            WHERE h.checkout_id = g.checkout_id AND h.status = 'paid'
          )
        """,
        [client_id, *args, *([] if service == "all" else [service])],
    )
    for item in cursor.fetchall():
        collected += Decimal(item["amount"])
        detail = "Company gateway collection"
        if item.get("account_reference"):
            detail += f" · ref {item['account_reference']}"
        rows.append(
            {
                "id": f"gw-{item['id']}",
                "kind": "gateway",
                "customer": f"{item.get('first_name') or ''} {item.get('last_name') or ''}".strip() or "M-Pesa payer",
                "contact": item.get("phone") or item.get("pppoe_username") or "",
                "service": item.get("service") or ("hotspot" if item["source"] == "hotspot" else "pppoe"),
                "detail": detail,
                "reference": mpesa_display_reference(item.get("mpesa_receipt")),
                "amount": format(Decimal(item["amount"]), ".2f"),
                "status": "paid",
                "createdAt": stamp(item["created_at"]),
            }
        )

    rows.sort(key=lambda item: item["createdAt"] or "", reverse=True)
    return {
        "transactions": rows[:2000],
        "total": len(rows),
        "collected": format(collected, ".2f"),
        "outstanding": format(outstanding, ".2f"),
    }


TRANSACTION_ID_KINDS = {"pay", "inv", "stk", "hot", "gw"}


def parse_transaction_ids(raw_ids, limit=2000):
    """Validate `kind-rowid` handles the billings ledger emits."""
    if not isinstance(raw_ids, list):
        raise PppoeError(400, "Choose at least one transaction to clear.")
    parsed = []
    seen = set()
    for raw in raw_ids:
        handle = str(raw or "").strip()
        prefix, sep, row_id = handle.partition("-")
        if not sep or prefix not in TRANSACTION_ID_KINDS or not row_id:
            raise PppoeError(400, "One of the selected transactions is not a valid ledger row.")
        if handle not in seen:
            seen.add(handle)
            parsed.append((prefix, row_id.strip()))
    if not parsed:
        raise PppoeError(400, "Choose at least one transaction to clear.")
    if len(parsed) > limit:
        raise PppoeError(400, f"Clear up to {limit} transactions at a time.")
    return parsed


def reset_transactions(cursor, client_id, mode, parsed_ids=None):
    """Erase billing ledger rows for one client.

    Only the records the Billings statement lists go: payments,
    invoices, STK requests, and hotspot sales. Deleting a payment
    also removes the invoice it settled so the invoice does not
    resurface as an unpaid row. In-flight prompts stay: a pending
    row deleted mid-payment would confirm into the pool with nothing
    left to credit. Pooled collections are company custody — the
    gateway_payments/gateway_ledger_entries rows belong to settlement,
    and the ledger is append-only, so a billing reset never touches
    them. Vouchers and access state are untouched — this clears
    billing history, never service.
    """
    counts = {"payments": 0, "invoices": 0, "stk": 0, "purchases": 0, "gateway": 0, "ledger": 0}
    if mode == "all":
        for table, key in (
            ("pppoe_payments", "payments"),
            ("pppoe_invoices", "invoices"),
        ):
            cursor.execute(f"DELETE FROM {table} WHERE client_id = %s", (client_id,))
            counts[key] = cursor.rowcount
        # In-flight prompts are failed, not deleted — fulfil can still claim a
        # 'failed' row, so a payment that lands late still credits the line.
        for table, key, has_error in (
            ("pppoe_stk_requests", "stk", True),
            ("hotspot_purchases", "purchases", False),
        ):
            cursor.execute(
                f"DELETE FROM {table} WHERE client_id = %s AND status NOT IN ('pending', 'processing')",
                (client_id,),
            )
            counts[key] = cursor.rowcount
            if has_error:
                cursor.execute(
                    f"UPDATE {table} SET status = 'failed', last_error = 'Cleared by billing reset.' "
                    "WHERE client_id = %s AND status IN ('pending', 'processing')",
                    (client_id,),
                )
            else:
                cursor.execute(
                    f"UPDATE {table} SET status = 'failed' "
                    "WHERE client_id = %s AND status = 'pending'",
                    (client_id,),
                )
        return counts

    grouped = {}
    for prefix, row_id in parsed_ids or []:
        grouped.setdefault(prefix, []).append(row_id)

    invoice_ids = set(grouped.get("inv", []))
    pay_ids = grouped.get("pay", [])
    if pay_ids:
        marks = ", ".join(["%s"] * len(pay_ids))
        cursor.execute(
            f"SELECT id, invoice_id FROM pppoe_payments WHERE client_id = %s AND id IN ({marks})",
            (client_id, *pay_ids),
        )
        found = cursor.fetchall()
        for row in found:
            if row.get("invoice_id"):
                invoice_ids.add(row["invoice_id"])
        owned = [row["id"] for row in found]
        if owned:
            marks = ", ".join(["%s"] * len(owned))
            cursor.execute(
                f"DELETE FROM pppoe_payments WHERE client_id = %s AND id IN ({marks})",
                (client_id, *owned),
            )
            counts["payments"] = cursor.rowcount

    if invoice_ids:
        owned = sorted(invoice_ids)
        marks = ", ".join(["%s"] * len(owned))
        cursor.execute(
            f"DELETE FROM pppoe_invoices WHERE client_id = %s AND id IN ({marks})",
            (client_id, *owned),
        )
        counts["invoices"] = cursor.rowcount

    # 'gw' handles (pooled collections) are deliberately ignored — those rows
    # are company custody, not ISP billing records.
    for prefix, table, key, has_error in (
        ("stk", "pppoe_stk_requests", "stk", True),
        ("hot", "hotspot_purchases", "purchases", False),
    ):
        ids = grouped.get(prefix) or []
        if not ids:
            continue
        marks = ", ".join(["%s"] * len(ids))
        cursor.execute(
            f"DELETE FROM {table} WHERE client_id = %s AND status NOT IN ('pending', 'processing') AND id IN ({marks})",
            (client_id, *ids),
        )
        counts[key] = cursor.rowcount
        if has_error:
            cursor.execute(
                f"UPDATE {table} SET status = 'failed', last_error = 'Cleared by billing reset.' "
                f"WHERE client_id = %s AND status IN ('pending', 'processing') AND id IN ({marks})",
                (client_id, *ids),
            )
        else:
            cursor.execute(
                f"UPDATE {table} SET status = 'failed' "
                f"WHERE client_id = %s AND status = 'pending' AND id IN ({marks})",
                (client_id, *ids),
            )

    return counts


def hotspot_guest_key(phone, mac, fallback=""):
    """Local owner key — the same shape hotspot_mac_owners emits."""
    phone = str(phone or "").strip()
    if phone:
        return f"phone:{phone}"
    mac = str(mac or "").strip().upper()
    return f"mac:{mac}" if mac else fallback


def hotspot_mac_owners(cursor, client_id):
    """The guest group that currently owns each hotspot device MAC.

    A paid purchase binds the paying MAC to its owner and a voucher
    redemption binds the redeeming MAC to the purchase's owner — the
    newest binding wins, so a device that changed hands stops counting
    under its old guest while staying there in history. View-only: this
    only decides which MACs a guest tracks or re-grants, it never touches
    the router, so a device mid-surf is never dropped.
    """
    cursor.execute(
        """
        SELECT mac, device_id, owner FROM (
            SELECT UPPER(h.mac) AS mac, h.device_id,
                   COALESCE(
                       NULLIF(CONCAT('phone:', h.phone), 'phone:'),
                       NULLIF(CONCAT('mac:', UPPER(h.mac)), 'mac:'),
                       CONCAT('purchase:', h.id)
                   ) AS owner,
                   COALESCE(h.paid_at, h.created_at) AS at_time
            FROM hotspot_purchases h
            WHERE h.client_id = %s AND h.status = 'paid' AND h.mac <> ''
            UNION ALL
            SELECT UPPER(v.redeemed_mac), h.device_id,
                   COALESCE(
                       NULLIF(CONCAT('phone:', h.phone), 'phone:'),
                       NULLIF(CONCAT('mac:', UPPER(h.mac)), 'mac:'),
                       CONCAT('purchase:', h.id)
                   ),
                   v.used_at
            FROM hotspot_vouchers v
            JOIN hotspot_purchases h ON h.id = v.purchase_id
            WHERE h.client_id = %s AND v.redeemed_mac <> '' AND v.used_at IS NOT NULL
        ) events
        ORDER BY at_time DESC
        """,
        (client_id, client_id),
    )
    owners = {}
    for row in cursor.fetchall():
        key = (str(row["device_id"] or ""), row["mac"])
        if key not in owners:
            owners[key] = row["owner"]
    return owners


def list_hotspot_clients(cursor, client_id, query):
    """Hotspot guests: one row per paying user, latest payment first.

    Hotspot buyers never become pppoe_subscribers rows — they exist only as
    purchases and single-use vouchers, so the clients page reads from them.
    Every M-Pesa prompt writes its own purchase row, so a user that pays
    every week would otherwise repeat in the list. Purchases group by the
    router and the paying phone — a second device paying with the same
    number joins the same guest and its MAC joins the gadget list, while a
    different number stays its own guest so one user's payment never merges
    with another's. The buyer's MAC keys the group only when no phone was
    captured, and the newest purchase carries the row — opening it shows
    every transaction for that guest.
    """
    where = ["h.client_id = %s", "h.deleted = 0"]
    args = [client_id]
    router = (query.get("router") or [""])[0]
    package = (query.get("package") or [""])[0]
    status = (query.get("status") or [""])[0]
    billing = (query.get("billing") or [""])[0]
    search = (query.get("q") or [""])[0].strip()
    if router:
        where.append("h.device_id = %s")
        args.append(router)
    if package:
        where.append("h.package_id = %s")
        args.append(package)
    if billing:
        where.append("h.status = %s")
        args.append(billing)
    if search:
        where.append(
            """(h.phone LIKE %s OR h.mac LIKE %s OR EXISTS (
                SELECT 1 FROM hotspot_vouchers v
                WHERE v.purchase_id = h.id AND (v.code LIKE %s OR v.username LIKE %s)
            ))"""
        )
        like = f"%{search}%"
        args.extend([like, like, like, like])
    try:
        limit = min(1000, max(1, int((query.get("limit") or ["1000"])[0])))
        offset = max(0, int((query.get("offset") or ["0"])[0]))
    except ValueError as error:
        raise PppoeError(400, "Enter a valid page size.") from error
    cursor.execute(
        f"""
        SELECT h.id, h.phone, h.mac, h.status, h.amount, h.paid_at, h.created_at, h.device_id,
               d.name AS router_name, d.tunnel_ip, d.tunnel_status, d.api_secret, pkg.name AS package_name,
               (SELECT GROUP_CONCAT(v.code ORDER BY v.issued_at SEPARATOR ', ') FROM hotspot_vouchers v WHERE v.purchase_id = h.id) AS codes,
               (SELECT GROUP_CONCAT(DISTINCT v.redeemed_mac) FROM hotspot_vouchers v WHERE v.purchase_id = h.id AND v.redeemed_mac IS NOT NULL AND v.redeemed_mac <> '') AS device_macs,
               (SELECT MAX(LEAST(100, ROUND((TIMESTAMPDIFF(SECOND, v.used_at, NOW()) - v.paused_seconds + IF(v.paused_at IS NULL, 0, TIMESTAMPDIFF(SECOND, v.paused_at, NOW()))) * 100 / v.seconds))) FROM hotspot_vouchers v WHERE v.purchase_id = h.id AND v.status = 'used' AND v.used_at IS NOT NULL AND v.seconds > 0) AS used_pct,
               (SELECT COUNT(*) FROM hotspot_vouchers v WHERE v.purchase_id = h.id AND v.status = 'used') AS used_vouchers,
               (SELECT MAX(TIMESTAMPADD(SECOND, v.seconds + v.paused_seconds + IF(v.paused_at IS NULL, 0, TIMESTAMPDIFF(SECOND, v.paused_at, NOW())), v.used_at)) FROM hotspot_vouchers v WHERE v.purchase_id = h.id AND v.status = 'used' AND v.used_at IS NOT NULL) AS surf_until
        FROM hotspot_purchases h
        LEFT JOIN isp_mikrotik_devices d ON d.id = h.device_id
        LEFT JOIN isp_packages pkg ON pkg.id = h.package_id
        WHERE {' AND '.join(where)}
        ORDER BY h.created_at DESC
        """,
        args,
    )
    items = cursor.fetchall()
    # A MAC belongs to whichever guest bound it last — a device that paid or
    # redeemed under another number stops counting toward this guest.
    owners = hotspot_mac_owners(cursor, client_id)
    # Group the purchases into devices — items arrive newest first, so each
    # group's lead purchase is that device's latest payment and the group
    # order is already latest-payment-first.
    groups = []
    by_key = {}
    router_macs = {}
    for item in items:
        mac = str(item["mac"] or "").strip().upper()
        phone = str(item["phone"] or "").strip()
        key = (
            f"{item['device_id']}|phone:{phone}"
            if phone
            else f"{item['device_id']}|mac:{mac}"
            if mac
            else f"purchase:{item['id']}"
        )
        group = by_key.get(key)
        if group is None:
            group = {"lead": item, "items": [], "macs": set()}
            by_key[key] = group
            groups.append(group)
        group["items"].append(item)
        item_macs = {mac} | {m.strip().upper() for m in (item.get("device_macs") or "").split(",") if m.strip()}
        item_macs.discard("")
        guest_key = hotspot_guest_key(phone, mac, f"purchase:{item['id']}")
        item_macs = {
            m for m in item_macs if owners.get((str(item["device_id"] or ""), m)) in (None, guest_key)
        }
        group["macs"] |= item_macs
        # One live scan per reachable router — /ip/hotspot/active is who is
        # surfing right now; /ip/hotspot/host adds devices on Wi‑Fi that have
        # not logged in yet (connected, not surfing).
        if item_macs and item.get("tunnel_ip") and item.get("api_secret"):
            router_macs.setdefault(str(item["device_id"]), set()).update(item_macs)
    live_active = {}
    live_hosts = {}
    for device_id, macs in router_macs.items():
        source = next((item for item in items if str(item["device_id"]) == device_id), None)
        if not source:
            continue
        try:
            secret = routeros_api.open_password(source["api_secret"])
            for active_row in routeros_api.hotspot_active_sessions(
                source["tunnel_ip"], secret, macs=list(macs), timeout=3
            ):
                if active_row.get("mac"):
                    live_active[active_row["mac"]] = active_row
            for host_row in routeros_api.hotspot_hosts(
                source["tunnel_ip"], secret, macs=list(macs), timeout=3
            ):
                live_hosts[host_row["mac"]] = host_row
        except (routeros_api.RouterError, OSError):
            continue
    rows = []
    now = datetime.now()
    for group in groups:
        item = group["lead"]
        active = [live_active[mac] for mac in group["macs"] if mac in live_active]
        hosts = [live_hosts[mac] for mac in group["macs"] if mac in live_hosts]
        used = sum(int(entry["used_vouchers"] or 0) for entry in group["items"])
        surf_until = max(
            (entry["surf_until"] for entry in group["items"] if isinstance(entry["surf_until"], datetime)),
            default=None,
        )
        used_pct = max(
            (int(entry["used_pct"]) for entry in group["items"] if entry["used_pct"] is not None),
            default=None,
        )
        has_time = bool(surf_until and surf_until > now)
        # Live router state only — voucher time left is billing, not surfing.
        if active:
            router_status = "surfing"
            connection = "online"
        elif hosts:
            router_status = "connected"
            connection = "connected"
        elif item["status"] == "paid" or has_time:
            router_status = "expired" if used and surf_until and not has_time else "not_surfing"
            connection = "offline"
        elif item["status"] == "pending":
            router_status = "pending_activation"
            connection = "offline"
        else:
            router_status = "disconnected"
            connection = "offline"
        codes = ", ".join(entry["codes"] for entry in group["items"] if entry.get("codes")) or item["mac"]
        rows.append(
            {
                "id": item["id"],
                "firstName": "Hotspot",
                "lastName": "guest",
                "phone": item["phone"],
                "username": codes,
                "routerName": item.get("router_name") or "",
                "routerTunnelStatus": item.get("tunnel_status") or "unknown",
                "packageName": item.get("package_name") or "",
                "status": "active" if item["status"] == "paid" else item["status"],
                "connection": connection,
                "routerStatus": router_status,
                "billingStatus": item["status"],
                "expiry": stamp(surf_until) if surf_until else stamp(item["paid_at"] or item["created_at"]),
                "price": format(Decimal(item["amount"]), ".2f"),
                "payments": len(group["items"]),
                "totalPaid": format(
                    sum(Decimal(entry["amount"]) for entry in group["items"] if entry["status"] == "paid"), ".2f"
                ),
                "usedPercent": used_pct,
                "usedDetail": "of voucher time" if used_pct is not None else "",
            }
        )
    router_states = {"surfing", "connected", "not_surfing", "expired", "suspended", "disconnecting", "disconnected", "pending_activation"}
    if status in router_states:
        # Match dashboard cards: not surfing = active with no open session
        # (includes on-Wi‑Fi hosts and pending guests).
        if status == "not_surfing":
            wanted = {"not_surfing", "connected", "pending_activation"}
        else:
            wanted = {status}
        rows = [row for row in rows if row["routerStatus"] in wanted]
    elif status in {"online", "offline"}:
        rows = [row for row in rows if row["connection"] == status]
    total = len(rows)
    return {
        "subscribers": rows[offset:offset + limit],
        "total": total,
        "limit": limit,
        "offset": offset,
        "routers": list_routers(cursor, client_id),
        "packages": [{"id": item["id"], "name": item["name"]} for item in cursor_packages(cursor, client_id)],
    }


def hotspot_usage(cursor, client_id, query):
    """Usage for hotspot guests — radacct is keyed by the hs- usernames.

    Each purchase's paying device surfs under h.username, and every redeemed
    voucher surfs under v.username; both join back to the purchase for the
    phone, router, and voucher code shown on the report.
    """
    mode, start, finish, granularity, label = usage_window(query or {})
    router = str((query.get("router") or [""])[0]).strip()
    router_clause = " AND ids.device_id = %s" if router else ""
    router_args = [router] if router else []
    identities = """
        SELECT h.client_id, h.device_id, h.phone, v.username, v.code
        FROM hotspot_vouchers v
        JOIN hotspot_purchases h ON h.id = v.purchase_id
        WHERE h.deleted = 0
        UNION ALL
        SELECT h.client_id, h.device_id, h.phone, h.username, NULL AS code
        FROM hotspot_purchases h
        WHERE h.deleted = 0 AND h.username IS NOT NULL AND h.username <> ''
    """
    cursor.execute(
        f"""
        SELECT ids.username, ids.code, ids.phone, d.name AS router_name,
               COUNT(a.radacctid) AS sessions,
               COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
               COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
        FROM ({identities}) ids
        LEFT JOIN radacct a ON a.username = ids.username
            AND a.acctstarttime >= %s AND a.acctstarttime < %s
        LEFT JOIN isp_mikrotik_devices d ON d.id = ids.device_id
        WHERE ids.client_id = %s{router_clause}
        GROUP BY ids.username, ids.code, ids.phone, d.name
        ORDER BY (bytes_in + bytes_out) DESC, ids.username
        """,
        (start.isoformat(), finish.isoformat(), client_id, *router_args),
    )
    clients = []
    range_in = 0
    range_out = 0
    for row in cursor.fetchall():
        bytes_in = int(row["bytes_in"] or 0)
        bytes_out = int(row["bytes_out"] or 0)
        range_in += bytes_in
        range_out += bytes_out
        clients.append(
            {
                "id": row["username"],
                "firstName": row["phone"] or "Hotspot guest",
                "lastName": "",
                "username": row["code"] or row["username"],
                "routerName": row["router_name"],
                "sessions": int(row["sessions"] or 0),
                "bytesIn": bytes_in,
                "bytesOut": bytes_out,
            }
        )
    cursor.execute(
        f"""
        SELECT {USAGE_BUCKETS[granularity]} AS bucket, COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
               COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
        FROM radacct a
        JOIN ({identities}) ids ON ids.username = a.username
        WHERE ids.client_id = %s AND a.acctstarttime >= %s AND a.acctstarttime < %s{router_clause}
        GROUP BY {USAGE_BUCKETS[granularity]}
        ORDER BY bucket
        """,
        (client_id, start.isoformat(), finish.isoformat(), *router_args),
    )
    return {
        "service": "hotspot",
        "view": usage_view(mode, start, finish, label),
        "clients": clients,
        "total": len(clients),
        "rangeBytesIn": range_in,
        "rangeBytesOut": range_out,
        "series": usage_series(cursor.fetchall(), start, finish, granularity),
        "routers": list_routers(cursor, client_id),
    }


HOTSPOT_VALIDITY_SECONDS = {"hours": 3600, "days": 86400, "weeks": 604800, "months": 2592000}

# Byte-rule columns shared by every hotspot package lookup — the client's own
# package wins, the linked company package fills what it leaves unset.
HOTSPOT_LIMIT_COLUMNS = """
               COALESCE(p.data_allowance_amount, c.data_allowance_amount) AS data_allowance_amount,
               COALESCE(p.data_allowance_unit, c.data_allowance_unit) AS data_allowance_unit,
               COALESCE(p.data_allowance_action, c.data_allowance_action) AS data_allowance_action,
               COALESCE(p.data_throttle_download, c.data_throttle_download) AS data_throttle_download,
               COALESCE(p.data_throttle_upload, c.data_throttle_upload) AS data_throttle_upload,
               COALESCE(p.data_reset_amount, c.data_reset_amount) AS data_reset_amount,
               COALESCE(p.data_reset_unit, c.data_reset_unit) AS data_reset_unit,
               COALESCE(p.fair_use_amount, c.fair_use_amount) AS fair_use_amount,
               COALESCE(p.fair_use_unit, c.fair_use_unit) AS fair_use_unit,
               COALESCE(p.fair_use_action, c.fair_use_action) AS fair_use_action,
               COALESCE(p.fair_throttle_download, c.fair_throttle_download) AS fair_throttle_download,
               COALESCE(p.fair_throttle_upload, c.fair_throttle_upload) AS fair_throttle_upload,
               COALESCE(p.fair_reset_amount, c.fair_reset_amount) AS fair_reset_amount,
               COALESCE(p.fair_reset_unit, c.fair_reset_unit) AS fair_reset_unit,
               COALESCE(p.burst_enabled, c.burst_enabled, 0) AS burst_enabled,
               COALESCE(p.burst_time_seconds, c.burst_time_seconds, 8) AS burst_time_seconds
"""


def hotspot_limit_bytes(amount, unit):
    """A package byte threshold in bytes, or None when unset."""
    unit_text = str(unit or "").upper()
    if amount is None or unit_text not in {"MB", "GB"}:
        return None
    try:
        value = Decimal(str(amount)) * (1024 ** 2 if unit_text == "MB" else 1024 ** 3)
    except (InvalidOperation, ValueError):
        return None
    return int(value) if value > 0 else None


def hotspot_byte_limits(row):
    """The byte rules a package puts on a hotspot grant, keyed by limit name.

    'data' is the data allowance, 'fair' the fair-use threshold. Each entry
    holds the byte threshold, the action at the threshold, the throttle rate
    for 'throttle' actions, and the reset window in seconds when the package
    resets the counter periodically.
    """
    limits = {}
    for key, amount_f, unit_f, action_f, down_f, up_f, reset_a, reset_u in (
        (
            "data", "data_allowance_amount", "data_allowance_unit", "data_allowance_action",
            "data_throttle_download", "data_throttle_upload", "data_reset_amount", "data_reset_unit",
        ),
        (
            "fair", "fair_use_amount", "fair_use_unit", "fair_use_action",
            "fair_throttle_download", "fair_throttle_upload", "fair_reset_amount", "fair_reset_unit",
        ),
    ):
        total = hotspot_limit_bytes(row.get(amount_f), row.get(unit_f))
        action = str(row.get(action_f) or "")
        if not total or action not in ("throttle", "disconnect"):
            continue
        entry = {"bytes": total, "action": action}
        if action == "throttle":
            down_speed = int(row.get(down_f) or 0)
            up_speed = int(row.get(up_f) or 0)
            if not down_speed and not up_speed:
                continue
            entry["rate"] = f"{up_speed}M/{down_speed}M"
        reset_amount = row.get(reset_a)
        entry["reset"] = (
            int(reset_amount) * HOTSPOT_VALIDITY_SECONDS.get(str(row.get(reset_u) or "days"), 86400)
            if reset_amount
            else None
        )
        limits[key] = entry
    return limits


def hotspot_native_cap(limits):
    """Byte ceilings the router can enforce itself through limit-bytes-total.

    A limit with a reset window frees the client each period, which the
    native counter cannot express — those stay with the limit sweep. Only
    non-resetting disconnect thresholds land on the grant.
    """
    caps = [
        limit["bytes"]
        for limit in limits.values()
        if limit["action"] == "disconnect" and not limit["reset"]
    ]
    return min(caps) if caps else None


def hotspot_client_row(cursor, client_id, purchase_id):
    cursor.execute(
        f"""
        SELECT h.id, h.client_id, h.device_id, h.package_id, h.phone, h.amount, h.checkout_id,
               h.mac, h.ip, h.devices, h.periods, h.username, h.password, h.status, h.authorized,
               h.mpesa_code, h.paid_at, h.created_at, h.deleted, h.ended_at,
               d.name AS router_name, d.tunnel_ip, d.api_secret,
               COALESCE(p.name, c.name, 'Wi-Fi bundle') AS package_name,
               COALESCE(p.validity_amount, c.validity_amount, 1) AS validity_amount,
               COALESCE(p.validity_unit, c.validity_unit, 'days') AS validity_unit,
               COALESCE(p.download_mbps, c.download_mbps, 0) AS download_mbps,
               COALESCE(p.upload_mbps, c.upload_mbps, 0) AS upload_mbps,
               {HOTSPOT_LIMIT_COLUMNS}
        FROM hotspot_purchases h
        LEFT JOIN isp_mikrotik_devices d ON d.id = h.device_id
        LEFT JOIN isp_packages p ON p.id = h.package_id
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        WHERE h.id = %s AND h.client_id = %s
        """,
        (str(purchase_id or "")[:36], client_id),
    )
    row = cursor.fetchone()
    if not row:
        raise PppoeError(404, "That hotspot client was not found.")
    return row


def hotspot_voucher_rows(cursor, purchase_id):
    cursor.execute(
        """
        SELECT id, code, username, password, seconds, status, redeemed_ip, redeemed_mac, issued_at, used_at,
               paused_at, paused_seconds
        FROM hotspot_vouchers WHERE purchase_id = %s ORDER BY issued_at, id
        """,
        (purchase_id,),
    )
    return cursor.fetchall()


def issue_hotspot_voucher_rows(cursor, row, count, seconds):
    """Mint single-use vouchers on a purchase. Same shape as the portal's issuer."""
    issued = []
    for _slot in range(max(1, int(count))):
        code = voucher_code()
        for _attempt in range(10):
            cursor.execute("SELECT id FROM hotspot_vouchers WHERE code = %s", (code,))
            if not cursor.fetchone():
                break
            code = voucher_code()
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
                voucher_id, row["client_id"], row["id"], str(row.get("device_id") or "")[:36],
                str(row.get("package_id") or "")[:36], code, username, secret, int(seconds or 0),
            ),
        )
        issued.append({"id": voucher_id, "code": code, "username": username, "password": secret, "status": "issued"})
    return issued


def hotspot_usernames(row, vouchers):
    names = [voucher["username"] for voucher in vouchers if voucher.get("username")]
    if row.get("username"):
        names.append(row["username"])
    return names


def radacct_for_usernames(cursor, usernames, sql, extra_args=()):
    """Run a radacct query against a dynamic username IN (...) list."""
    if not usernames:
        return []
    marks = ", ".join(["%s"] * len(usernames))
    cursor.execute(sql.format(marks=marks), [*usernames, *extra_args])
    return cursor.fetchall()


def hotspot_device_purchases(cursor, client_id, row):
    """Every purchase the same guest made — the transactions list.

    Guests key the same way list_hotspot_clients groups them: the paying
    phone on the same router, so a payment from another of the guest's
    devices lands here instead of a second row — but never a stranger's
    payment, since a different number is a different guest. The buyer's MAC
    keys the group only when no phone was captured, the row itself
    otherwise.
    """
    mac = str(row.get("mac") or "").strip().upper()
    phone = str(row.get("phone") or "").strip()
    router = str(row.get("device_id") or "")
    if phone:
        clause, args = "h.device_id = %s AND h.phone = %s", [router, phone]
    elif mac:
        clause, args = "h.device_id = %s AND UPPER(h.mac) = %s AND h.phone = ''", [router, mac]
    else:
        clause, args = "h.id = %s", [str(row["id"])]
    cursor.execute(
        f"""
        SELECT h.id, h.phone, h.amount, h.checkout_id, h.mpesa_code, h.mac, h.ip,
               h.devices, h.periods, h.status, h.authorized, h.paid_at, h.created_at,
               h.ended_at, h.deleted,
               COALESCE(p.name, c.name, 'Wi-Fi bundle') AS package_name,
               d.name AS router_name,
               (SELECT COUNT(*) FROM hotspot_vouchers v WHERE v.purchase_id = h.id) AS vouchers,
               (SELECT COUNT(*) FROM hotspot_vouchers v WHERE v.purchase_id = h.id AND v.status = 'used') AS vouchers_used
        FROM hotspot_purchases h
        LEFT JOIN isp_packages p ON p.id = h.package_id
        LEFT JOIN company_packages c ON c.id = p.company_package_id
        LEFT JOIN isp_mikrotik_devices d ON d.id = h.device_id
        WHERE h.client_id = %s AND {clause} AND (h.deleted = 0 OR h.id = %s)
        ORDER BY h.created_at DESC
        """,
        [client_id, *args, str(row["id"])],
    )
    return cursor.fetchall()


HOTSPOT_EVENT_LABELS = {
    "paid": "Paid",
    "connected": "Connected",
    "disconnected": "Disconnected",
    "router_offline": "Router went offline",
    "router_online": "Router back online",
    "reconnected": "Reconnected",
    "expired": "Package expired",
}


def hotspot_connection_log(cursor, row, labels):
    """Paid, connected, left, outage, back, reconnected, expired — oldest first."""
    log = []
    if row.get("paid_at"):
        log.append({"at": stamp(row["paid_at"]), "kind": "paid", "event": "Paid", "device": "",
                    "detail": f"KSh {format(Decimal(row['amount']), '.2f')} for {row['package_name']}."})
    cursor.execute(
        "SELECT username, event, detail, created_at FROM hotspot_events WHERE purchase_id = %s ORDER BY created_at, seq",
        (row["id"],),
    )
    for event in cursor.fetchall():
        log.append(
            {
                "at": stamp(event["created_at"]),
                "kind": event["event"],
                "event": HOTSPOT_EVENT_LABELS.get(event["event"], event["event"]),
                "device": labels.get(event["username"]) or event["username"],
                "detail": event["detail"],
            }
        )
    return log


def hotspot_client_detail(cursor, client_id, purchase_id):
    """Everything about one hotspot guest: purchase, vouchers, usage, timeline."""
    row = hotspot_client_row(cursor, client_id, purchase_id)
    vouchers = hotspot_voucher_rows(cursor, row["id"])
    usernames = hotspot_usernames(row, vouchers)
    labels = {voucher["username"]: voucher["code"] for voucher in vouchers}
    if row.get("username"):
        labels[row["username"]] = "This device"

    usage = {"bytesIn": 0, "bytesOut": 0, "sessions": 0, "firstSeen": None, "lastSeen": None}
    totals = radacct_for_usernames(
        cursor,
        usernames,
        f"""
        SELECT COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in, COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out,
               COUNT(*) AS sessions, MIN(a.acctstarttime) AS first_seen, MAX(COALESCE(a.acctstoptime, a.acctstarttime)) AS last_seen
        FROM radacct a WHERE a.username IN ({{marks}})
        """,
    )
    if totals:
        usage = {
            "bytesIn": int(totals[0]["bytes_in"] or 0),
            "bytesOut": int(totals[0]["bytes_out"] or 0),
            "sessions": int(totals[0]["sessions"] or 0),
            "firstSeen": stamp(totals[0]["first_seen"]),
            "lastSeen": stamp(totals[0]["last_seen"]),
        }

    day_rows = radacct_for_usernames(
        cursor,
        usernames,
        f"""
        SELECT DATE(a.acctstarttime) AS day, COALESCE(SUM(a.acctinputoctets), 0) AS bytes_in,
               COALESCE(SUM(a.acctoutputoctets), 0) AS bytes_out
        FROM radacct a WHERE a.username IN ({{marks}}) AND a.acctstarttime >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
        GROUP BY DATE(a.acctstarttime) ORDER BY day
        """,
    )
    usage["days"] = [
        {"day": stamp(day["day"]), "bytesIn": int(day["bytes_in"]), "bytesOut": int(day["bytes_out"])}
        for day in day_rows
    ]

    open_sessions = radacct_for_usernames(
        cursor,
        usernames,
        "SELECT username FROM radacct a WHERE a.username IN ({marks}) AND a.acctstoptime IS NULL",
    )
    # Live view straight from the router — radacct only fills in when RADIUS
    # accounting is on, so /ip/hotspot/active is the source of truth for who
    # is actually surfing right now. /ip/hotspot/host adds the devices that
    # are on the network but have not logged in yet (connected, not surfing).
    live = []
    hosts = []
    router_reachable = False
    # Track only MACs this guest still owns — a device a newer payment or
    # redemption under another number claimed keeps its history here but
    # stops matching this guest's live view, so its current owner is never
    # shown surfing under someone else's account.
    router = str(row.get("device_id") or "")
    guest_key = hotspot_guest_key(row.get("phone"), row.get("mac"), f"purchase:{row['id']}")
    owners = hotspot_mac_owners(cursor, client_id)

    def mac_kept(mac):
        return owners.get((router, mac)) in (None, guest_key)

    payer_mac = str(row.get("mac") or "").strip().upper()
    macs = []
    for candidate in [payer_mac] + [voucher["redeemed_mac"] for voucher in vouchers]:
        candidate = str(candidate or "").strip().upper()
        if candidate and candidate not in macs and mac_kept(candidate):
            macs.append(candidate)
    mac_labels = {}
    if payer_mac and payer_mac in macs:
        mac_labels[payer_mac] = "This device"
    for voucher in vouchers:
        redeemed = str(voucher.get("redeemed_mac") or "").upper()
        if redeemed and redeemed in macs:
            mac_labels[redeemed] = voucher["code"]
    if row.get("tunnel_ip") and row.get("api_secret"):
        try:
            secret = routeros_api.open_password(row["api_secret"])
            live = routeros_api.hotspot_active_sessions(
                row["tunnel_ip"], secret, usernames=usernames, macs=macs
            )
            hosts = routeros_api.hotspot_hosts(row["tunnel_ip"], secret, macs=list(mac_labels))
            router_reachable = True
        except (routeros_api.RouterError, OSError):
            live = []
            hosts = []
    live_macs = {entry["mac"] for entry in live}
    all_hosts = list(hosts)
    hosts = [host for host in all_hosts if host["mac"] not in live_macs and not host["authorized"]]
    for host in hosts:
        host["label"] = mac_labels.get(host["mac"]) or host["mac"]
    for entry in live:
        entry["label"] = labels.get(entry["username"]) or entry["username"] or entry["mac"]
    sessions = radacct_for_usernames(
        cursor,
        usernames,
        f"""
        SELECT a.username, a.acctstarttime, a.acctstoptime, a.acctsessiontime,
               a.acctinputoctets, a.acctoutputoctets, a.framedipaddress, a.callingstationid, a.acctterminatecause
        FROM radacct a WHERE a.username IN ({{marks}})
        ORDER BY a.acctstarttime DESC LIMIT 20
        """,
    )

    timeline = []
    if row["created_at"]:
        timeline.append(
            {"at": stamp(row["created_at"]), "event": "Payment requested",
             "detail": f"M-Pesa prompt to {row['phone']} for {row['package_name']}."}
        )
    if row["paid_at"]:
        timeline.append(
            {"at": stamp(row["paid_at"]), "event": "Paid",
             "detail": f"KSh {format(Decimal(row['amount']), '.2f')} confirmed" + (f" — receipt {row['mpesa_code']}." if row.get("mpesa_code") else ".")}
        )
    elif row["status"] == "failed":
        timeline.append({"at": stamp(row["created_at"]), "event": "Payment failed", "detail": "M-Pesa did not confirm this request."})
    for voucher in vouchers:
        if voucher["issued_at"]:
            timeline.append({"at": stamp(voucher["issued_at"]), "event": "Voucher issued", "detail": voucher["code"]})
        if voucher["used_at"]:
            timeline.append(
                {"at": stamp(voucher["used_at"]), "event": "Voucher redeemed",
                 "detail": f"{voucher['code']} on {voucher['redeemed_mac'] or voucher['redeemed_ip'] or 'a device'}."}
            )
        if voucher["status"] == "void":
            timeline.append({"at": stamp(voucher["used_at"] or voucher["issued_at"]), "event": "Voucher voided", "detail": voucher["code"]})
    session_rows_out = []
    for session in sessions:
        is_live = session["acctstoptime"] is None
        session_rows_out.append(
            {
                "username": session["username"],
                "label": labels.get(session["username"]) or session["username"],
                "start": stamp(session["acctstarttime"]),
                "stop": stamp(session["acctstoptime"]),
                "seconds": int(session["acctsessiontime"] or 0),
                "bytesIn": int(session["acctinputoctets"] or 0),
                "bytesOut": int(session["acctoutputoctets"] or 0),
                "ip": session.get("framedipaddress") or "",
                "mac": session.get("callingstationid") or "",
                "cause": session.get("acctterminatecause") or "",
                "live": is_live,
            }
        )
        timeline.append(
            {"at": stamp(session["acctstarttime"]), "event": "Started surfing",
             "detail": f"{labels.get(session['username']) or session['username']} on {session.get('callingstationid') or 'a device'}."}
        )
        if session["acctstoptime"]:
            cause = session.get("acctterminatecause") or "session ended"
            timeline.append(
                {"at": stamp(session["acctstoptime"]), "event": "Dropped",
                 "detail": f"{labels.get(session['username']) or session['username']} — {str(cause).replace('-', ' ').lower()}."}
            )
    connection_log = hotspot_connection_log(cursor, row, labels)
    timeline.extend(entry for entry in connection_log if entry["kind"] != "paid")
    if row.get("ended_at") and not any(entry["kind"] == "expired" for entry in connection_log):
        timeline.append({"at": stamp(row["ended_at"]), "event": "Access ended", "detail": "Removed by the account operator."})
    timeline = [event for event in timeline if event["at"]]
    timeline.sort(key=lambda event: event["at"], reverse=True)

    # One slot per voucher: the paying device redeems the first code
    # automatically, the rest wait issued until another device types them in.
    # Each entry links the code to the device using it — MAC, IP, whether it
    # is on the router right now, and how much paid time is left. 'claimed'
    # marks a device that has since changed hands to another guest.
    live_by_username = {entry["username"]: entry for entry in live}
    live_by_mac = {entry["mac"]: entry for entry in live if entry.get("mac")}
    host_by_mac = {host["mac"]: host for host in all_hosts}
    now = datetime.now()
    devices = []
    for voucher in vouchers:
        mac = str(voucher.get("redeemed_mac") or "").strip().upper()
        live_entry = live_by_username.get(voucher["username"]) or (live_by_mac.get(mac) if mac else None)
        seconds_left = None
        if voucher["status"] == "used" and voucher.get("used_at"):
            paused = int(voucher.get("paused_seconds") or 0)
            if isinstance(voucher.get("paused_at"), datetime):
                paused += int((now - voucher["paused_at"]).total_seconds())
            remaining = voucher["used_at"] + timedelta(seconds=int(voucher["seconds"] or 0) + paused) - now
            seconds_left = max(0, int(remaining.total_seconds()))
        devices.append(
            {
                "id": voucher["id"],
                "code": voucher["code"],
                "status": voucher["status"],
                "seconds": int(voucher["seconds"] or 0),
                "secondsLeft": seconds_left,
                "mac": mac,
                "ip": str(voucher.get("redeemed_ip") or ""),
                "payer": bool(mac and mac == payer_mac),
                "claimed": bool(mac and not mac_kept(mac)),
                "online": live_entry is not None,
                "connected": live_entry is not None or bool(mac and mac in host_by_mac),
                "sessionTimeLeft": str((live_entry or {}).get("sessionTimeLeft") or ""),
                "issuedAt": stamp(voucher["issued_at"]),
                "usedAt": stamp(voucher["used_at"]),
            }
        )
    if payer_mac and not any(device["payer"] for device in devices):
        # The paying device's voucher was never stamped — still show the slot.
        live_entry = live_by_username.get(row.get("username")) or live_by_mac.get(payer_mac)
        devices.insert(
            0,
            {
                "id": "",
                "code": "",
                "status": "used" if row["status"] == "paid" else row["status"],
                "seconds": int(row["periods"] or 1)
                * HOTSPOT_VALIDITY_SECONDS.get(str(row["validity_unit"] or "days"), 86400)
                * int(row["validity_amount"] or 1),
                "secondsLeft": None,
                "mac": payer_mac,
                "ip": str(row.get("ip") or ""),
                "payer": True,
                "claimed": not mac_kept(payer_mac),
                "online": live_entry is not None,
                "connected": live_entry is not None or payer_mac in host_by_mac,
                "sessionTimeLeft": str((live_entry or {}).get("sessionTimeLeft") or ""),
                "issuedAt": stamp(row.get("paid_at")),
                "usedAt": stamp(row.get("paid_at")),
            }
        )

    if live:
        connection = "online"
    elif all_hosts:
        connection = "connected"
    elif not router_reachable and open_sessions:
        # Router did not answer — fall back to open RADIUS accounting only.
        connection = "online"
    else:
        connection = "offline"

    return {
        "client": {
            "id": row["id"],
            "phone": row["phone"],
            "mac": row["mac"],
            "ip": row["ip"],
            "amount": format(Decimal(row["amount"]), ".2f"),
            "status": row["status"],
            "mpesaCode": row.get("mpesa_code") or "",
            "checkoutId": row["checkout_id"],
            "paidAt": stamp(row["paid_at"]),
            "createdAt": stamp(row["created_at"]),
            "packageName": row["package_name"],
            "routerName": row.get("router_name") or "",
            "devices": int(row["devices"] or 1),
            "periods": int(row["periods"] or 1),
            "username": row.get("username") or "",
            "authorized": bool(row["authorized"]),
            "endedAt": stamp(row.get("ended_at")),
            "deleted": bool(row.get("deleted")),
            "connection": connection,
        },
        "live": live,
        "hosts": hosts,
        "routerReachable": router_reachable,
        "devices": devices,
        "vouchers": [
            {
                "id": voucher["id"],
                "code": voucher["code"],
                "username": voucher["username"],
                "password": voucher["password"],
                "seconds": int(voucher["seconds"] or 0),
                "status": voucher["status"],
                "redeemedIp": voucher["redeemed_ip"] or "",
                "redeemedMac": voucher["redeemed_mac"] or "",
                "issuedAt": stamp(voucher["issued_at"]),
                "usedAt": stamp(voucher["used_at"]),
            }
            for voucher in vouchers
        ],
        "usage": usage,
        "sessions": session_rows_out,
        "timeline": timeline,
        "connectionLog": list(reversed(connection_log)),
        "transactions": [
            {
                "id": purchase["id"],
                "phone": purchase["phone"],
                "amount": format(Decimal(purchase["amount"]), ".2f"),
                "status": purchase["status"],
                "mpesaCode": purchase.get("mpesa_code") or "",
                "checkoutId": purchase["checkout_id"],
                "mac": purchase.get("mac") or "",
                "ip": purchase.get("ip") or "",
                "packageName": purchase["package_name"],
                "routerName": purchase.get("router_name") or "",
                "devices": int(purchase["devices"] or 1),
                "periods": int(purchase["periods"] or 1),
                "vouchers": int(purchase["vouchers"] or 0),
                "vouchersUsed": int(purchase["vouchers_used"] or 0),
                "authorized": bool(purchase["authorized"]),
                "paidAt": stamp(purchase["paid_at"]),
                "createdAt": stamp(purchase["created_at"]),
                "endedAt": stamp(purchase.get("ended_at")),
                "deleted": bool(purchase.get("deleted")),
                "current": purchase["id"] == row["id"],
            }
            for purchase in hotspot_device_purchases(cursor, client_id, row)
        ],
    }


def hotspot_revoke_access(cursor, row, vouchers):
    """Kick live sessions, delete router hotspot users, and drop any RADIUS grants."""
    usernames = hotspot_usernames(row, vouchers)
    report = {"removed": 0, "dropped": 0}
    if usernames and row.get("tunnel_ip") and row.get("api_secret"):
        try:
            report = routeros_api.revoke_hotspot_client(
                row["tunnel_ip"], routeros_api.open_password(row["api_secret"]), usernames
            )
        except (routeros_api.RouterError, OSError):
            pass
    for name in usernames:
        try:
            coa_for(cursor, {"router_id": row["device_id"]}, name)
        except Exception:
            pass
        for table in ("radcheck", "radreply", "radusergroup"):
            cursor.execute(f"DELETE FROM {table} WHERE username = %s", (name,))
    return report


def hotspot_end_access(cursor, client_id, purchase_id):
    row = hotspot_client_row(cursor, client_id, purchase_id)
    vouchers = hotspot_voucher_rows(cursor, row["id"])
    report = hotspot_revoke_access(cursor, row, vouchers)
    cursor.execute(
        "UPDATE hotspot_vouchers SET status = 'void' WHERE purchase_id = %s AND status <> 'void'",
        (row["id"],),
    )
    cursor.execute(
        "UPDATE hotspot_purchases SET authorized = 0, ended_at = NOW() WHERE id = %s",
        (row["id"],),
    )
    return {"ended": True, "dropped": report.get("dropped", 0), "removed": report.get("removed", 0)}


def hotspot_recharge(cursor, client_id, purchase_id, payload):
    """Operator top-up: mint vouchers and put every connected registered device online.

    Every MAC this guest has paid or redeemed a voucher on — across all of
    their purchases on this router — is checked against /ip/hotspot/host,
    except devices a newer payment under another number has since claimed.
    Each device found there gets one of the fresh vouchers authorized
    against its live IP, so a manual recharge reconnects the whole account
    without ever touching a session that is already surfing.
    """
    row = hotspot_client_row(cursor, client_id, purchase_id)
    try:
        periods = min(60, max(1, int(payload.get("periods") or 1)))
        count = min(50, max(1, int(payload.get("vouchers") or 1)))
    except (TypeError, ValueError) as error:
        raise PppoeError(400, "Enter a valid number of vouchers and periods.") from error
    seconds = periods * HOTSPOT_VALIDITY_SECONDS.get(str(row["validity_unit"] or "days"), 86400) * int(row["validity_amount"] or 1)

    device_macs = []
    for purchase in hotspot_device_purchases(cursor, client_id, row):
        mac = str(purchase.get("mac") or "").upper()
        if mac and mac not in device_macs:
            device_macs.append(mac)
        for voucher in hotspot_voucher_rows(cursor, purchase["id"]):
            mac = str(voucher.get("redeemed_mac") or "").upper()
            if mac and mac not in device_macs:
                device_macs.append(mac)
    # A device a newer payment under another number claimed belongs to that
    # guest now — the recharge only ever grants, it never kicks a session.
    owners = hotspot_mac_owners(cursor, client_id)
    guest_key = hotspot_guest_key(row.get("phone"), row.get("mac"), f"purchase:{row['id']}")
    router = str(row.get("device_id") or "")
    device_macs = [m for m in device_macs if owners.get((router, m)) in (None, guest_key)]
    live_hosts = {}
    secret = ""
    if row.get("tunnel_ip") and row.get("api_secret") and device_macs:
        try:
            secret = routeros_api.open_password(row["api_secret"])
            for host_row in routeros_api.hotspot_hosts(row["tunnel_ip"], secret, macs=device_macs, timeout=5):
                if not host_row["authorized"]:
                    live_hosts[host_row["mac"]] = host_row
        except (routeros_api.RouterError, OSError):
            live_hosts = {}

    count = max(count, min(50, len(live_hosts)))
    vouchers = issue_hotspot_voucher_rows(cursor, row, count, seconds)
    online = []
    if live_hosts and secret:
        profile = f"hs-{str(row['package_id'])[:8]}"
        rate = pppoe_service.burst_limit(
            row["upload_mbps"], row["download_mbps"], row.get("burst_enabled"), row.get("burst_time_seconds")
        )
        cap = hotspot_native_cap(hotspot_byte_limits(row)) or 0
        slot = 0
        for mac in device_macs:
            host_row = live_hosts.get(mac)
            if not host_row or slot >= len(vouchers):
                continue
            voucher = vouchers[slot]
            try:
                grant = routeros_api.authorize_hotspot_client(
                    row["tunnel_ip"], secret,
                    host_row["ip"], mac, voucher["username"], voucher["password"],
                    profile, rate, 1, f"{max(1, seconds)}s", limit_bytes=cap,
                )
            except (routeros_api.RouterError, OSError):
                continue
            if not grant.get("online"):
                continue
            slot += 1
            online.append(mac)
            cursor.execute(
                """
                UPDATE hotspot_vouchers
                SET status = 'used', used_at = NOW(), redeemed_ip = %s, redeemed_mac = %s
                WHERE id = %s AND status = 'issued'
                """,
                (host_row["ip"], mac, voucher["id"]),
            )
            voucher["status"] = "used"
            if mac == str(row.get("mac") or "").upper() and host_row["ip"] and host_row["ip"] != (row.get("ip") or ""):
                cursor.execute("UPDATE hotspot_purchases SET ip = %s WHERE id = %s", (host_row["ip"], row["id"]))
    cursor.execute(
        "UPDATE hotspot_purchases SET authorized = 1, ended_at = NULL, status = 'paid', paid_at = COALESCE(paid_at, NOW()) WHERE id = %s",
        (row["id"],),
    )
    return {
        "vouchers": [{"code": voucher["code"], "status": voucher["status"]} for voucher in vouchers],
        "connected": len(online),
        "devices": online,
    }


def hotspot_delete(cursor, client_id, purchase_id):
    row = hotspot_client_row(cursor, client_id, purchase_id)
    vouchers = hotspot_voucher_rows(cursor, row["id"])
    hotspot_revoke_access(cursor, row, vouchers)
    cursor.execute("UPDATE hotspot_vouchers SET status = 'void' WHERE purchase_id = %s", (row["id"],))
    cursor.execute(
        "UPDATE hotspot_purchases SET authorized = 0, deleted = 1, ended_at = NOW() WHERE id = %s",
        (row["id"],),
    )
    return {"deleted": True}


def parse_daraja_callback(payload):
    """(checkout_id, result_code, description, receipt, phone) from a Daraja STK callback."""
    callback = ((payload or {}).get("Body") or {}).get("stkCallback") or {}
    checkout_id = str(callback.get("CheckoutRequestID") or "").strip()[:64]
    result_code = callback.get("ResultCode")
    description = str(callback.get("ResultDesc") or "").strip()
    receipt = ""
    phone = ""
    for item in ((callback.get("CallbackMetadata") or {}).get("Item") or []):
        name = str(item.get("Name") or "")
        if name == "MpesaReceiptNumber":
            receipt = str(item.get("Value") or "").strip()[:20]
        elif name == "PhoneNumber":
            phone = str(item.get("Value") or "").strip()[:20]
    return checkout_id, result_code, description, receipt, phone


def record_daraja_callback(cursor, payload):
    """Persist the real M-Pesa receipt code from a Daraja STK callback.

    The code lands on the STK request and the hotspot purchase, and any
    payment/invoice already written against the checkout id gets its
    reference rewritten so the billings page shows the M-Pesa code.
    """
    checkout_id, result_code, description, receipt, _phone = parse_daraja_callback(payload)
    if not checkout_id:
        raise PppoeError(400, "The callback did not include a checkout id.")
    if str(result_code) == "0" and receipt:
        cursor.execute("UPDATE pppoe_stk_requests SET mpesa_code = %s WHERE checkout_id = %s", (receipt, checkout_id))
        cursor.execute("UPDATE hotspot_purchases SET mpesa_code = %s WHERE checkout_id = %s", (receipt, checkout_id))
        # A request an earlier poll already marked failed can still be a real
        # payment when the PIN was entered late — revive it so the next status
        # poll credits it instead of reporting the stale failure.
        cursor.execute(
            "UPDATE pppoe_stk_requests SET status = 'pending', last_error = '' WHERE checkout_id = %s AND status = 'failed'",
            (checkout_id,),
        )
        cursor.execute(
            "UPDATE hotspot_purchases SET status = 'pending' WHERE checkout_id = %s AND status = 'failed'",
            (checkout_id,),
        )
        cursor.execute("UPDATE pppoe_payments SET mpesa_reference = %s WHERE mpesa_reference = %s", (receipt, checkout_id[:40]))
        cursor.execute("UPDATE pppoe_invoices SET mpesa_reference = %s WHERE mpesa_reference = %s", (receipt, checkout_id[:40]))
    elif str(result_code) != "0":
        reason = (description or "Payment was declined.")[:255]
        cursor.execute(
            "UPDATE pppoe_stk_requests SET status = 'failed', last_error = %s WHERE checkout_id = %s AND status = 'pending'",
            (reason, checkout_id),
        )
        cursor.execute(
            "UPDATE hotspot_purchases SET status = 'failed' WHERE checkout_id = %s AND status = 'pending'",
            (checkout_id,),
        )
    return {"checkoutId": checkout_id, "receipt": receipt, "resultCode": result_code}


def public_expense(row):
    return {
        "id": row["id"],
        "kind": row["kind"],
        "detail": row["detail"],
        "quantity": row.get("quantity") or "",
        "supplier": row.get("supplier") or "",
        "supplierPhone": row.get("supplier_phone") or "",
        "amount": str(row["amount"]),
        "status": row.get("status") or "paid",
        "reference": row.get("reference") or "",
        "createdAt": stamp(row["created_at"]),
    }


def list_expenses(cursor, client_id):
    cursor.execute(
        """
        SELECT * FROM isp_expenses
        WHERE client_id = %s
        ORDER BY created_at DESC, id DESC
        LIMIT 500
        """,
        (client_id,),
    )
    rows = cursor.fetchall()
    spent = sum((Decimal(str(row["amount"])) for row in rows if row["kind"] == "expense"), Decimal("0"))
    stock = sum((Decimal(str(row["amount"])) for row in rows if row["kind"] == "stock"), Decimal("0"))
    owed = sum(
        (Decimal(str(row["amount"])) for row in rows if (row.get("status") or "paid") == "unpaid"),
        Decimal("0"),
    )
    return {
        "expenses": [public_expense(row) for row in rows],
        "spent": str(spent),
        "stock": str(stock),
        "owed": str(owed),
    }


def list_suppliers(cursor, client_id, query):
    term = str((query.get("q") or [""])[0] or "").strip()
    sql = """
        SELECT supplier, supplier_phone, MAX(created_at) AS last_used
        FROM isp_expenses
        WHERE client_id = %s AND supplier <> ''
    """
    args = [client_id]
    if term:
        like = f"%{term}%"
        sql += " AND (supplier LIKE %s OR supplier_phone LIKE %s)"
        args += [like, like]
    sql += " GROUP BY supplier, supplier_phone ORDER BY last_used DESC LIMIT 8"
    cursor.execute(sql, args)
    return {
        "suppliers": [
            {"name": row["supplier"], "phone": row.get("supplier_phone") or ""}
            for row in cursor.fetchall()
        ]
    }


def stock_units(value):
    """Leading numeric portion of a free-text quantity ('5 pcs' → 5)."""
    text = str(value or "").strip()
    number = ""
    for index, character in enumerate(text):
        if character.isdigit() or (character == "." and "." not in number and number):
            number += character
        else:
            break
    try:
        return Decimal(number) if number and number != "." else Decimal("0")
    except InvalidOperation:
        return Decimal("0")


def public_stock_item(row):
    return {
        "id": row["id"],
        "category": row.get("category") or "",
        "name": row["name"],
        "description": row.get("description") or "",
        "imageDataUrl": row.get("image_data_url") or "",
        "createdAt": stamp(row["created_at"]),
    }


def registered_stock_items(cursor, client_id):
    cursor.execute(
        "SELECT * FROM isp_stock_items WHERE client_id = %s ORDER BY name",
        (client_id,),
    )
    return {str(row["name"]).upper(): row for row in cursor.fetchall()}


def list_stock(cursor, client_id):
    registered = registered_stock_items(cursor, client_id)
    cursor.execute(
        """
        SELECT * FROM isp_expenses
        WHERE client_id = %s AND kind = 'stock'
        ORDER BY created_at DESC, id DESC
        LIMIT 500
        """,
        (client_id,),
    )
    items = {}
    for row in cursor.fetchall():
        key = str(row["detail"] or "").strip().upper()
        if not key:
            continue
        bucket = items.get(key)
        if bucket is None:
            bucket = {
                "item": str(row["detail"]).strip(),
                "entries": 0,
                "units": Decimal("0"),
                "spent": Decimal("0"),
                "owed": Decimal("0"),
                "supplier": "",
                "supplierPhone": "",
                "lastBought": None,
                "lastQuantity": "",
            }
            items[key] = bucket
        bucket["entries"] += 1
        bucket["units"] += stock_units(row.get("quantity"))
        amount = Decimal(str(row["amount"]))
        if (row.get("status") or "paid") == "unpaid":
            bucket["owed"] += amount
        else:
            bucket["spent"] += amount
        if bucket["lastBought"] is None:
            bucket["lastBought"] = stamp(row["created_at"])
            bucket["lastQuantity"] = str(row.get("quantity") or "")
            bucket["supplier"] = row.get("supplier") or ""
            bucket["supplierPhone"] = row.get("supplier_phone") or ""
    for key, item in registered.items():
        bucket = items.get(key)
        if bucket is None:
            bucket = {
                "item": item["name"],
                "entries": 0,
                "units": Decimal("0"),
                "spent": Decimal("0"),
                "owed": Decimal("0"),
                "supplier": "",
                "supplierPhone": "",
                "lastBought": None,
                "lastQuantity": "",
            }
            items[key] = bucket
        else:
            bucket["item"] = item["name"]
    ordered = sorted(items.values(), key=lambda bucket: bucket["item"])
    spent = sum((bucket["spent"] for bucket in ordered), Decimal("0"))
    owed = sum((bucket["owed"] for bucket in ordered), Decimal("0"))
    units = sum((bucket["units"] for bucket in ordered), Decimal("0"))
    result = []
    for bucket in ordered:
        entry = {
            "item": bucket["item"],
            "entries": bucket["entries"],
            "units": str(bucket["units"]),
            "spent": str(bucket["spent"]),
            "owed": str(bucket["owed"]),
            "supplier": bucket["supplier"],
            "supplierPhone": bucket["supplierPhone"],
            "lastBought": bucket["lastBought"],
            "lastQuantity": bucket["lastQuantity"],
            "id": None,
            "category": "",
            "description": "",
            "imageDataUrl": "",
            "registered": False,
        }
        item = registered.get(str(bucket["item"]).upper())
        if item is not None:
            mapped = public_stock_item(item)
            entry["id"] = mapped["id"]
            entry["category"] = mapped["category"]
            entry["description"] = mapped["description"]
            entry["imageDataUrl"] = mapped["imageDataUrl"]
            entry["registered"] = True
        result.append(entry)
    return {
        "items": result,
        "spent": str(spent),
        "owed": str(owed),
        "units": str(units),
    }


def create_stock_item(cursor, client_id, payload):
    payload = payload or {}
    category = str(payload.get("category") or "").strip().upper()[:120]
    if not category:
        raise PppoeError(400, "Choose a category.")
    name = str(payload.get("name") or "").strip().upper()[:160]
    if not name:
        raise PppoeError(400, "Name the stock item.")
    description = str(payload.get("description") or "").strip().upper()[:255]
    if not description:
        raise PppoeError(400, "Describe the stock item.")
    image = str(payload.get("imageDataUrl") or "").strip()
    if image and not image.startswith("data:image/"):
        raise PppoeError(400, "That image could not be used.")
    if len(image) > 250_000:
        raise PppoeError(400, "Choose a smaller image.")
    cursor.execute(
        "SELECT id FROM isp_stock_items WHERE client_id = %s AND UPPER(name) = %s",
        (client_id, name),
    )
    if cursor.fetchone() is not None:
        raise PppoeError(409, "That stock item is already registered.")
    item_id = str(uuid.uuid4())
    cursor.execute(
        """
        INSERT INTO isp_stock_items (id, client_id, category, name, description, image_data_url)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (item_id, client_id, category, name, description, image or None),
    )
    cursor.execute("SELECT * FROM isp_stock_items WHERE id = %s", (item_id,))
    return {"item": public_stock_item(cursor.fetchone())}


def stock_movement(cursor, client_id, query):
    name = str((query.get("item") or [""])[0] or "").strip().upper()[:160]
    if not name:
        raise PppoeError(400, "Choose a stock item.")
    cursor.execute(
        "SELECT * FROM isp_stock_items WHERE client_id = %s AND UPPER(name) = %s",
        (client_id, name),
    )
    item = cursor.fetchone()
    cursor.execute(
        """
        SELECT * FROM isp_expenses
        WHERE client_id = %s AND kind = 'stock' AND UPPER(detail) = %s
        ORDER BY created_at DESC, id DESC
        LIMIT 500
        """,
        (client_id, name),
    )
    rows = cursor.fetchall()
    if item is None and not rows:
        raise PppoeError(404, "That stock item was not found.")
    label = item["name"] if item is not None else (rows[0]["detail"] or name)
    units = sum((stock_units(row.get("quantity")) for row in rows), Decimal("0"))
    spent = Decimal("0")
    owed = Decimal("0")
    for row in rows:
        amount = Decimal(str(row["amount"]))
        if (row.get("status") or "paid") == "unpaid":
            owed += amount
        else:
            spent += amount
    return {
        "item": {
            "id": item["id"] if item is not None else None,
            "category": (item.get("category") or "") if item is not None else "",
            "name": label,
            "description": (item.get("description") or "") if item is not None else "",
            "imageDataUrl": (item.get("image_data_url") or "") if item is not None else "",
            "registered": item is not None,
        },
        "movements": [
            {**public_expense(row), "direction": "in", "units": str(stock_units(row.get("quantity")))}
            for row in rows
        ],
        "units": str(units),
        "spent": str(spent),
        "owed": str(owed),
    }


def create_expense(cursor, client_id, payload):
    payload = payload or {}
    kind = str(payload.get("kind") or "").strip().lower()
    if kind not in {"expense", "stock"}:
        raise PppoeError(400, "Choose an expense or a stock purchase.")
    detail = str(payload.get("detail") or "").strip()[:160]
    if not detail:
        raise PppoeError(400, "Name the stock item." if kind == "stock" else "Describe the expense.")
    raw_amount = str(payload.get("amount") or "").strip()
    try:
        amount = Decimal(raw_amount)
    except InvalidOperation:
        raise PppoeError(400, "Enter a valid amount.")
    if amount <= 0:
        raise PppoeError(400, "The amount must be more than zero.")
    if amount > Decimal("999999999"):
        raise PppoeError(400, "That amount is too large.")
    status = str(payload.get("status") or "paid").strip().lower()
    if status not in {"paid", "unpaid"}:
        raise PppoeError(400, "Choose paid or not paid.")
    raw_phone = str(payload.get("supplierPhone") or "").strip()
    phone = ""
    if raw_phone:
        phone = pppoe_service.normalize_phone(raw_phone) or ""
        if not phone:
            digits = "".join(character for character in raw_phone if character.isdigit())
            if 7 <= len(digits) <= 15:
                phone = digits
            else:
                raise PppoeError(400, "Enter the supplier phone with the country code, e.g. +254712345678.")
    expense_id = str(uuid.uuid4())
    cursor.execute(
        """
        INSERT INTO isp_expenses (id, client_id, kind, detail, quantity, supplier, supplier_phone, amount, status, reference)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            expense_id,
            client_id,
            kind,
            detail,
            str(payload.get("quantity") or "").strip()[:60],
            str(payload.get("supplier") or "").strip()[:120],
            phone,
            str(amount),
            status,
            str(payload.get("reference") or "").strip()[:80],
        ),
    )
    cursor.execute("SELECT * FROM isp_expenses WHERE id = %s", (expense_id,))
    return {"expense": public_expense(cursor.fetchone())}


def dispatch(cursor, method, path, payload, token, query):
    if path == "/api/routers" and method == "GET":
        return {"routers": list_routers(cursor, client_id_from(cursor, token))}, None
    if path.startswith("/api/routers/") and path.endswith("/packages") and method == "GET":
        router_id = path.removeprefix("/api/routers/").removesuffix("/packages").strip("/")
        client_id = client_id_from(cursor, token)
        return {"packages": packages_for_router(cursor, client_id, router_id)}, None
    if path == "/api/hotspot/subscribers" and method == "GET":
        return list_hotspot_clients(cursor, client_id_from(cursor, token), query), None
    if path == "/api/hotspot/usage" and method == "GET":
        return hotspot_usage(cursor, client_id_from(cursor, token), query), None
    hotspot_prefix = "/api/hotspot/clients/"
    if path.startswith(hotspot_prefix):
        client_id = client_id_from(cursor, token)
        purchase_id, _, action = path.removeprefix(hotspot_prefix).strip("/").partition("/")
        if method == "GET" and not action:
            return hotspot_client_detail(cursor, client_id, purchase_id), None
        if method == "POST" and action == "end-access":
            return {"result": hotspot_end_access(cursor, client_id, purchase_id)}, None
        if method == "POST" and action == "recharge":
            return {"result": hotspot_recharge(cursor, client_id, purchase_id, payload or {})}, None
        if method == "POST" and action == "delete":
            return {"result": hotspot_delete(cursor, client_id, purchase_id)}, None
        raise PppoeError(404, "That hotspot client was not found.")
    if path == "/api/billings/transactions" and method == "GET":
        return list_transactions(cursor, client_id_from(cursor, token), query), None
    if path == "/api/accounts/suppliers" and method == "GET":
        return list_suppliers(cursor, client_id_from(cursor, token), query), None
    if path == "/api/accounts/stock" and method == "GET":
        return list_stock(cursor, client_id_from(cursor, token)), None
    if path == "/api/accounts/stock/items" and method == "POST":
        return create_stock_item(cursor, client_id_from(cursor, token), payload), None
    if path == "/api/accounts/stock/movement" and method == "GET":
        return stock_movement(cursor, client_id_from(cursor, token), query), None
    if path == "/api/accounts/expenses" and method == "GET":
        return list_expenses(cursor, client_id_from(cursor, token)), None
    if path == "/api/accounts/expenses" and method == "POST":
        return create_expense(cursor, client_id_from(cursor, token), payload), None
    if path == "/api/billings/client-settings" and method == "GET":
        return {"settings": client_payment_settings(cursor, client_id_from(cursor, token))}, None
    if path == "/api/billings/client-settings" and method == "POST":
        return save_client_payment_settings(cursor, client_id_from(cursor, token), payload or {}), None
    if not path.startswith("/api/pppoe"):
        return None
    client_id = client_id_from(cursor, token)
    if path == "/api/pppoe/check-username" and method == "GET":
        return check_username(cursor, client_id, (query.get("u") or [""])[0]), None
    if path == "/api/pppoe/validate" and method == "POST":
        checked = pppoe_service.validate_pppoe_provisioning(payload, context_for(cursor, client_id, payload))
        checked["normalized"] = None if checked["errors"] else {key: value for key, value in checked["normalized"].items() if key != "password"}
        return checked, None
    if path == "/api/pppoe/usage" and method == "GET":
        return general_usage(cursor, client_id, "pppoe", query), None
    if path == "/api/pppoe/subscribers" and method == "GET":
        return list_subscribers(cursor, client_id, query, "pppoe"), None
    if path == "/api/pppoe/subscribers" and method == "POST":
        return {"subscriber": register_subscriber(cursor, client_id, payload)}, None
    if path == "/api/pppoe/jobs" and method == "POST":
        reconcile(cursor, client_id)
        return {"ok": True}, None
    if path == "/api/pppoe/transfer" and method == "POST":
        return {"result": transfer_subscribers(cursor, client_id, payload)}, None
    if path == "/api/pppoe/import" and method == "POST":
        return {"result": import_subscribers(cursor, client_id, payload)}, None
    if path == "/api/pppoe/remote-access-settings" and method == "GET":
        return {"credentials": remote_access_credentials(cursor, client_id)}, None
    if path == "/api/pppoe/remote-access-settings" and method == "POST":
        return save_remote_access_credentials(cursor, client_id, payload or {}), None
    if path == "/api/pppoe/remote-access/clients" and method == "GET":
        return remote_access_clients(cursor, client_id), None
    prefix = "/api/pppoe/subscribers/"
    if not path.startswith(prefix):
        return None
    rest = path.removeprefix(prefix).strip("/")
    subscriber_id, _, action = rest.partition("/")
    if method == "GET" and not action:
        return {"subscriber": subscriber_detail(cursor, client_id, subscriber_id)}, None
    if method == "GET" and action == "sessions":
        return sessions_export(cursor, client_id, subscriber_id, query), None
    if method == "GET" and action == "usage":
        row = require_owned(cursor, client_id, subscriber_id)
        scale = str((query.get("range") or [""])[0])
        if scale in routeros_api.TREND_SCALES:
            return {"trend": usage_trend(cursor, row["pppoe_username"], scale)}, None
        return {"usage": usage_block(cursor, row["pppoe_username"])}, None
    if method == "GET" and action == "billing":
        row = require_owned(cursor, client_id, subscriber_id)
        return {"billing": billing_block(cursor, subscriber_id, row)}, None
    if method == "GET" and action == "status":
        # Read-only: never CoA here. Effective status updates the badge immediately
        # even before the background sweep writes the row / enforces access.
        row = require_owned(cursor, client_id, subscriber_id)
        live = current_session(cursor, row["pppoe_username"])
        label = pppoe_service.connection_label(int(row["open_sessions"] or 0), int(row["any_sessions"] or 0) > 0, row["tunnel_status"])
        view = live_view(cursor, row)
        rates = (view or {}).get("rates") if label == "online" else None
        devices = device_rows(cursor, row, view)
        status = effective_subscriber_status(row["status"], row.get("start_date"), row.get("expiry_date"))
        billing = effective_billing_status(row.get("billing_status"), row.get("next_due_date"))
        return {"connection": label, "live": live, "status": status, "billingStatus": billing, "rates": rates, "devices": devices}, None
    if method == "GET" and action == "remote-access":
        return {"remoteAccess": remote_access_status(cursor, client_id, subscriber_id)}, None
    if method == "GET" and action == "payment-status":
        checkout_id = str((query.get("id") or [""])[0] or "").strip()
        return stk_payment_status(cursor, client_id, subscriber_id, checkout_id), None
    if method != "POST":
        return None
    if action == "remote-access":
        return open_remote_access(cursor, client_id, subscriber_id, payload or {}), None
    if action == "wifi-details":
        return fetch_subscriber_wifi(cursor, client_id, subscriber_id, payload or {}), None
    if action == "remote-access-test":
        return remote_access_test(cursor, client_id, subscriber_id), None
    actions = {
        "renew": lambda: renew(cursor, client_id, subscriber_id, payload),
        "adjust": lambda: adjust_days(cursor, client_id, subscriber_id, payload),
        "suspend": lambda: set_status(cursor, client_id, subscriber_id, "suspended", "suspended", str(payload.get("reason") or "Suspended."), False),
        "reactivate": lambda: reactivate(cursor, client_id, subscriber_id, payload),
        "upgrade": lambda: upgrade(cursor, client_id, subscriber_id, payload),
        "migrate": lambda: migrate(cursor, client_id, subscriber_id, payload),
        "disconnect": lambda: disconnect(cursor, client_id, subscriber_id, payload),
        "activate": lambda: activate(cursor, client_id, subscriber_id),
        "edit": lambda: edit_subscriber(cursor, client_id, subscriber_id, payload),
        "password": lambda: reset_password(cursor, client_id, subscriber_id, payload),
        "reveal": lambda: reveal_password(cursor, client_id, subscriber_id),
        "payment": lambda: record_payment(cursor, client_id, subscriber_id, payload),
        "delete": lambda: delete_subscriber(cursor, client_id, subscriber_id),
    }
    if action not in actions:
        return None
    if action == "suspend" and not str(payload.get("reason") or "").strip():
        raise PppoeError(400, "Enter a reason for the suspension.")
    result = actions[action]()
    if action == "reveal":
        return result, None
    return {"subscriber": result}, None
