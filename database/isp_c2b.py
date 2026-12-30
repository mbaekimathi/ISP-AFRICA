"""Optional ISP-owned Paybill (C2B) auto-credit + per-ISP STK callbacks.

Company gateway C2B is always on for pooled Paybills. Any ISP can also arm
its own shortcode — even while pooled — so manual Lipa na M-Pesa payments
renew subscribers when the account number exactly matches a PPPoE username.
Own-shortcode money never passes through the pool ledger: those collections
are recorded on isp_c2b_payments only. Off by default.

The same callback secret also gates a per-ISP STK result endpoint
(/api/daraja/isp/<secret>/stk), so ISPs on their own Daraja get working
result callbacks without the shared ISP_DARAJA_CALLBACK_TOKEN env — the
URL is synced onto isp_payment_settings.callback_url at registration and
stk_push uses it for every own-Daraja prompt.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import uuid
from decimal import Decimal, InvalidOperation

import pymysql

import gateway_crypto
import gateway_store
import pppoe_service

ACK = {"ResultCode": 0, "ResultDesc": "Accepted"}
REJECT = {"ResultCode": "C2B00011", "ResultDesc": "Rejected — unknown account reference"}

ENDPOINTS = {"c2b/validation", "c2b/confirmation", "stk"}


def strict_validation():
    """Opt-in strict mode (ISP_C2B_STRICT_VALIDATION=1): the validation
    endpoint rejects refs that resolve to no subscriber, and registration
    asks Daraja for ResponseType=Cancelled so the verdict is honoured.
    Default stays ack-only — unmatched money parks in suspense instead of
    the payer being declined for a typo."""
    return os.environ.get("ISP_C2B_STRICT_VALIDATION", "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _secret_key(token):
    """Lookup hash for the indexed secret column — not a credential itself."""
    return hashlib.sha256(str(token).encode()).hexdigest()


_SCHEMA_OK = False


def ensure_schema(cursor):
    global _SCHEMA_OK
    if _SCHEMA_OK:
        return  # DDL probes already ran this process — callbacks stay cheap
    for column, definition in (
        ("c2b_enabled", "c2b_enabled TINYINT NOT NULL DEFAULT 0"),
        ("c2b_secret_enc", "c2b_secret_enc VARCHAR(512) NULL"),
        ("c2b_secret_key", "c2b_secret_key CHAR(64) NULL"),
        ("c2b_registered_at", "c2b_registered_at DATETIME NULL"),
        ("c2b_register_ok", "c2b_register_ok TINYINT NOT NULL DEFAULT 0"),
        ("c2b_register_detail", "c2b_register_detail VARCHAR(255) NOT NULL DEFAULT ''"),
    ):
        cursor.execute("SHOW COLUMNS FROM isp_payout_settings LIKE %s", (column,))
        if cursor.fetchone() is None:
            cursor.execute(f"ALTER TABLE isp_payout_settings ADD COLUMN {definition}")
    cursor.execute("SHOW INDEX FROM isp_payout_settings WHERE Key_name = 'idx_payout_c2b_key'")
    if cursor.fetchone() is None:
        cursor.execute("ALTER TABLE isp_payout_settings ADD KEY idx_payout_c2b_key (c2b_secret_key)")
    # Backfill lookup hashes for secrets minted before the column existed.
    cursor.execute(
        "SELECT client_id, c2b_secret_enc FROM isp_payout_settings "
        "WHERE c2b_secret_enc IS NOT NULL AND c2b_secret_enc <> '' AND c2b_secret_key IS NULL"
    )
    for row in cursor.fetchall() or []:
        opened = gateway_crypto.open_secret(row.get("c2b_secret_enc"))
        if opened:
            cursor.execute(
                "UPDATE isp_payout_settings SET c2b_secret_key = %s WHERE client_id = %s",
                (_secret_key(opened), row["client_id"]),
            )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS isp_c2b_payments (
          id CHAR(36) NOT NULL PRIMARY KEY,
          client_id CHAR(36) NOT NULL,
          subscriber_id CHAR(36) NULL,
          msisdn VARCHAR(20) NOT NULL DEFAULT '',
          amount DECIMAL(12,2) NOT NULL,
          mpesa_receipt VARCHAR(40) NULL,
          account_reference VARCHAR(40) NOT NULL DEFAULT '',
          status ENUM('confirmed', 'unmatched', 'credit_failed') NOT NULL DEFAULT 'unmatched',
          reason VARCHAR(255) NOT NULL DEFAULT '',
          raw_callback MEDIUMTEXT NULL,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE KEY uq_isp_c2b_receipt (mpesa_receipt),
          KEY idx_isp_c2b_client (client_id, created_at)
        )
        """
    )
    cursor.execute("SHOW COLUMNS FROM isp_c2b_payments LIKE 'status'")
    column = cursor.fetchone() or {}
    if "credit_failed" not in str(column.get("Type") or ""):
        cursor.execute(
            "ALTER TABLE isp_c2b_payments MODIFY status "
            "ENUM('confirmed', 'unmatched', 'credit_failed') NOT NULL DEFAULT 'unmatched'"
        )
    _SCHEMA_OK = True


def route(path):
    """/api/daraja/isp/<secret>/<endpoint> -> (secret, endpoint) or None."""
    parts = [part for part in str(path or "").split("/") if part]
    if len(parts) < 5 or parts[:3] != ["api", "daraja", "isp"]:
        return None
    endpoint = "/".join(parts[4:])
    if endpoint not in ENDPOINTS:
        return None
    return parts[3], endpoint


def client_for_secret(cursor, supplied):
    """Resolve an armed ISP by callback secret — None when unknown or
    disabled. Indexed by the secret's lookup hash so an invalid hit costs
    one probe, then verified constant-time against the decrypted secret."""
    token = str(supplied or "")
    if not token:
        return None
    ensure_schema(cursor)
    cursor.execute(
        """
        SELECT client_id, c2b_secret_enc
        FROM isp_payout_settings
        WHERE c2b_enabled = 1 AND c2b_secret_key = %s
        """,
        (_secret_key(token),),
    )
    row = cursor.fetchone()
    if not row:
        return None
    opened = gateway_crypto.open_secret(row.get("c2b_secret_enc"))
    if opened and hmac.compare_digest(token, str(opened)):
        return row["client_id"]
    return None


def ensure_secret(cursor, client_id):
    cursor.execute(
        "SELECT c2b_secret_enc FROM isp_payout_settings WHERE client_id = %s",
        (client_id,),
    )
    row = cursor.fetchone() or {}
    existing = row.get("c2b_secret_enc")
    if existing:
        opened = gateway_crypto.open_secret(existing)
        if opened:
            cursor.execute(
                "UPDATE isp_payout_settings SET c2b_secret_key = %s "
                "WHERE client_id = %s AND (c2b_secret_key IS NULL OR c2b_secret_key <> %s)",
                (_secret_key(opened), client_id, _secret_key(opened)),
            )
            return opened
    token = secrets.token_urlsafe(24)
    cursor.execute(
        """
        INSERT INTO isp_payout_settings (client_id, c2b_secret_enc, c2b_secret_key)
        VALUES (%s, %s, %s)
        ON DUPLICATE KEY UPDATE c2b_secret_enc = VALUES(c2b_secret_enc),
                                c2b_secret_key = VALUES(c2b_secret_key)
        """,
        (client_id, gateway_crypto.seal(token), _secret_key(token)),
    )
    return token


def set_enabled(cursor, client_id, enabled):
    """Toggle optional own-shortcode auto-credit. Any gateway mode may arm
    it — a pooled ISP's own-shortcode collections bypass the pool ledger and
    are accounted on isp_c2b_payments only."""
    ensure_schema(cursor)
    cursor.execute(
        "INSERT INTO isp_payout_settings (client_id) VALUES (%s) "
        "ON DUPLICATE KEY UPDATE client_id = client_id",
        (client_id,),
    )
    if enabled:
        ensure_secret(cursor, client_id)
    cursor.execute(
        "UPDATE isp_payout_settings SET c2b_enabled = %s WHERE client_id = %s",
        (1 if enabled else 0, client_id),
    )
    if enabled:
        sync_stk_url(cursor, client_id)
    return bool(enabled)


def stk_endpoint_url(cursor, client_id):
    """{base}/api/daraja/isp/<secret>/stk — the per-ISP STK result address,
    empty until the feature is armed and a public base exists."""
    cursor.execute(
        "SELECT c2b_enabled, c2b_secret_enc FROM isp_payout_settings WHERE client_id = %s",
        (client_id,),
    )
    row = cursor.fetchone() or {}
    if not int(row.get("c2b_enabled") or 0):
        return ""
    secret = gateway_crypto.open_secret(row.get("c2b_secret_enc")) or ""
    base = gateway_store.public_base(cursor)
    return f"{base}/api/daraja/isp/{secret}/stk" if base and secret else ""


def sync_stk_url(cursor, client_id):
    """Point the own-Daraja callback_url at the per-ISP STK endpoint —
    stk_push reads it for every prompt, so once armed, results come home
    without waiting for C2B registration. A deliberately different saved
    URL is left alone; empty or previously-synced values are refreshed."""
    url = stk_endpoint_url(cursor, client_id)
    if url:
        cursor.execute(
            "UPDATE isp_payment_settings SET callback_url = %s "
            "WHERE client_id = %s AND scope = 'own' "
            "AND (callback_url = '' OR callback_url LIKE '%%/api/daraja/isp/%%')",
            (url, client_id),
        )


def resolve_subscriber(cursor, client_id, bill_reference):
    """Match BillRefNumber to a PPPoE username owned by this ISP only.

    Auto-credit requires an exact case-insensitive match — a typo'd or
    truncated ref that uniquely prefixes somebody else's username must not
    renew the wrong line; those land in suspense for review instead."""
    ref = str(bill_reference or "").strip()
    if not ref:
        return None
    cursor.execute(
        """
        SELECT s.id AS subscriber_id, s.client_id, s.pppoe_username, s.package_id,
               sub.price AS sub_price, sub.cycle_days AS sub_cycle_days,
               pkg.price AS package_price
        FROM pppoe_subscribers s
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        LEFT JOIN isp_packages pkg ON pkg.id = s.package_id
        WHERE s.client_id = %s AND s.deleted = 0 AND s.service = 'pppoe'
          AND LOWER(s.pppoe_username) = LOWER(%s)
        LIMIT 2
        """,
        (client_id, ref[:64]),
    )
    rows = list(cursor.fetchall() or [])
    return rows[0] if len(rows) == 1 else None


def _subscription_pricing(cursor, matched):
    """(price, cycle_days) the payment bills against — subscription first,
    package fallback for never-billed accounts."""
    price = matched.get("sub_price")
    cycle = matched.get("sub_cycle_days")
    if price is not None and Decimal(str(price)) > 0:
        return Decimal(str(price)), int(cycle or 30)
    price = matched.get("package_price")
    if price is not None and Decimal(str(price)) > 0:
        import pppoe_store

        return (
            Decimal(str(price)),
            pppoe_store.package_cycle_days(cursor, matched["client_id"], matched["package_id"]),
        )
    return Decimal("0"), 30


def diagnose_ref(cursor, client_id, bill_reference):
    ref = str(bill_reference or "").strip()
    if not ref:
        return {
            "code": "missing_ref",
            "message": "No account number was entered on the Paybill payment",
        }
    matched = resolve_subscriber(cursor, client_id, ref)
    if matched:
        return {
            "code": "matched",
            "message": f"Matches PPPoE username {matched['pppoe_username']}",
            "subscriberId": matched["subscriber_id"],
            "username": matched["pppoe_username"],
        }
    if len(ref) >= 3:
        cursor.execute(
            """
            SELECT pppoe_username FROM pppoe_subscribers
            WHERE client_id = %s AND deleted = 0 AND service = 'pppoe'
              AND LOWER(pppoe_username) LIKE CONCAT(LOWER(%s), '%%')
            LIMIT 5
            """,
            (client_id, ref[:64]),
        )
        prefix = list(cursor.fetchall() or [])
        if len(prefix) == 1:
            return {
                "code": "partial",
                "message": f"No exact match — did they mean {prefix[0]['pppoe_username']}? "
                f"Only the exact PPPoE username auto-credits",
            }
        if len(prefix) > 1:
            names = ", ".join(row["pppoe_username"] for row in prefix[:3])
            return {
                "code": "ambiguous",
                "message": f"Account number matches more than one subscriber ({names})",
            }
    return {
        "code": "unknown_ref",
        "message": f"No PPPoE username matches account “{ref}”",
    }


def _amount_ok(amount):
    try:
        return Decimal(str(amount)) > 0
    except (InvalidOperation, TypeError, ValueError):
        return False


def record_payment(cursor, client_id, receipt, amount, msisdn, bill_ref, raw,
                   status, reason="", subscriber_id=None):
    payment_id = str(uuid.uuid4())
    try:
        cursor.execute(
            """
            INSERT INTO isp_c2b_payments
              (id, client_id, subscriber_id, msisdn, amount, mpesa_receipt,
               account_reference, status, reason, raw_callback)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                payment_id,
                client_id,
                subscriber_id,
                str(msisdn or "")[:20],
                amount,
                str(receipt or "")[:40],
                str(bill_ref or "")[:40],
                status,
                str(reason or "")[:255],
                raw,
            ),
        )
    except pymysql.MySQLError:
        return None
    return payment_id


def fulfil_credit(cursor, client_id, subscriber_id, amount, receipt, package_id):
    import pppoe_store

    try:
        money = format(Decimal(str(amount)), ".2f")
        pppoe_store.renew(
            cursor,
            client_id,
            subscriber_id,
            {
                "amount": money,
                "mpesaReference": str(receipt or "")[:40],
                "packageId": package_id,
            },
        )
        return True, ""
    except Exception as error:
        return False, str(error)[:200]


def _notify(cursor, client_id, kind, subject, detail):
    """Client-scoped feed notice — mirrors the pooled path's alerts so an
    own-shortcode ISP hears about money that needs attention."""
    try:
        import gateway_notify

        gateway_notify.send(
            cursor,
            gateway_notify.notice("client", kind, subject, detail, client_id=client_id),
        )
    except Exception:
        pass


def _notify_payer(cursor, client_id, msisdn, amount, receipt, bill_ref):
    """Text the paying phone when money parks — the customer deserves to
    know the payment could not be applied instead of discovering it when
    their line stays off. Sent through the ISP's own SMS channel."""
    phone = str(msisdn or "").strip()
    if not phone:
        return
    try:
        import pppoe_notify

        pppoe_notify.send_client_sms(
            cursor,
            client_id,
            phone,
            f"We received KES {amount} (receipt {receipt}) on our Paybill but the "
            f"account number “{bill_ref or '—'}” matches no subscriber, so it could "
            f"not be applied yet. Please contact us to have it credited.",
            subject="Unmatched payment",
        )
    except Exception as error:
        print(f"event=isp-c2b-payer-sms error={type(error).__name__}", flush=True)


def validation_verdict(cursor, client_id, payload):
    """Strict-mode validation answer: True only when the payment lands on
    this ISP's shortcode and the account reference resolves to exactly one
    of its PPPoE subscribers."""
    body = payload or {}
    business = str(body.get("BusinessShortCode") or "").strip()
    expected = _own_shortcode(cursor, client_id)
    if expected and business != expected:
        return False
    ref = body.get("BillRefNumber") or body.get("BillRef")
    return resolve_subscriber(cursor, client_id, ref) is not None


def rotate_secret(cursor, client_id):
    """Replace the callback secret — every URL minted with the old one dies
    immediately, so Daraja must be re-registered before new confirmations
    land. The registration flag is cleared so health shows the gap."""
    ensure_schema(cursor)
    token = secrets.token_urlsafe(24)
    cursor.execute(
        """
        UPDATE isp_payout_settings
        SET c2b_secret_enc = %s, c2b_secret_key = %s,
            c2b_register_ok = 0,
            c2b_register_detail = 'Callback secret rotated — re-register the C2B URLs.'
        WHERE client_id = %s
        """,
        (gateway_crypto.seal(token), _secret_key(token), client_id),
    )
    if not cursor.rowcount:
        return ""
    # The synced STK callback URL embeds the old secret — re-point it.
    sync_stk_url(cursor, client_id)
    return token


def retry_credit(cursor, client_id, payment_id):
    """Re-run the renew for a credit_failed row — the ISP fixes the blocker
    (missing package, suspension) then replays the credit from the payments
    table. Money was already collected; only the service credit retries."""
    ensure_schema(cursor)
    cursor.execute(
        """
        SELECT id, subscriber_id, amount, mpesa_receipt, status
        FROM isp_c2b_payments WHERE id = %s AND client_id = %s FOR UPDATE
        """,
        (str(payment_id or "")[:36], client_id),
    )
    row = cursor.fetchone()
    if not row:
        return None, "That payment could not be found."
    if row["status"] != "credit_failed":
        return None, "Only payments that failed to credit can be retried."
    if not row.get("subscriber_id"):
        return None, "No subscriber is attached to this payment."
    cursor.execute(
        "SELECT package_id FROM pppoe_subscribers WHERE id = %s",
        (row["subscriber_id"],),
    )
    package_id = (cursor.fetchone() or {}).get("package_id")
    ok, err = fulfil_credit(
        cursor, client_id, row["subscriber_id"], row["amount"], row["mpesa_receipt"], package_id
    )
    if not ok:
        return None, err or "The credit is still failing — check the subscriber's package."
    cursor.execute(
        "UPDATE isp_c2b_payments SET status = 'confirmed', reason = %s WHERE id = %s",
        ("Credited after retry", row["id"]),
    )
    return {"id": row["id"], "status": "confirmed"}, ""


def _retry_unmatched_row(connect, row):
    """One parked payment gets another look — the ref may resolve now that
    the subscriber exists (registered after paying)."""
    with connect() as db:
        with db.cursor() as cursor:
            cursor.execute(
                "SELECT id, status FROM isp_c2b_payments WHERE id = %s FOR UPDATE",
                (row["id"],),
            )
            current = cursor.fetchone()
            if not current or current["status"] != "unmatched":
                db.commit()
                return
            matched = resolve_subscriber(cursor, row["client_id"], row.get("account_reference"))
            if not matched:
                db.commit()
                return
            price, cycle = _subscription_pricing(cursor, matched)
            if price > 0:
                days = pppoe_service.whole_days_purchased(row.get("amount"), price, cycle)
                if days < 1 or days > cycle * pppoe_service.MAX_AUTO_CREDIT_CYCLES:
                    db.commit()
                    return  # still held — the parked reason stays accurate
            ok, err = fulfil_credit(
                cursor, row["client_id"], matched["subscriber_id"],
                row.get("amount"), row.get("mpesa_receipt"), matched.get("package_id"),
            )
            if ok:
                cursor.execute(
                    "UPDATE isp_c2b_payments SET status = 'confirmed', subscriber_id = %s, "
                    "reason = %s WHERE id = %s",
                    (matched["subscriber_id"], "Auto-matched after retry", row["id"]),
                )
                _notify(
                    cursor,
                    row["client_id"],
                    "paymentsReceived",
                    "Parked payment applied",
                    f"Receipt {row.get('mpesa_receipt')} KES {row.get('amount')} ref "
                    f"{row.get('account_reference') or '—'} matched "
                    f"{matched['pppoe_username']} and credited",
                )
            else:
                cursor.execute(
                    "UPDATE isp_c2b_payments SET status = 'credit_failed', "
                    "subscriber_id = %s, reason = %s WHERE id = %s",
                    (matched["subscriber_id"], f"Matched but renew failed: {err}"[:255], row["id"]),
                )
                _notify(
                    cursor,
                    row["client_id"],
                    "paymentsFailed",
                    "Manual payment needs service credit",
                    f"Receipt {row.get('mpesa_receipt')} KES {row.get('amount')} ref "
                    f"{row.get('account_reference') or '—'} matched "
                    f"{matched['pppoe_username']} but renew failed",
                )
            db.commit()
            print(
                f"event=isp-c2b-retry client={row['client_id'][:8]} "
                f"receipt={str(row.get('mpesa_receipt'))[-6:]} "
                f"credit={'ok' if ok else 'failed'}",
                flush=True,
            )


def retry_unmatched(connect, limit=100):
    """Re-examine parked unmatched rows — a ref that resolved to nobody at
    delivery may match a subscriber registered since. Attribution stays
    where it was; only never-matched refs (no subscriber attached) retry."""
    with connect() as db:
        with db.cursor() as cursor:
            ensure_schema(cursor)
            cursor.execute(
                """
                SELECT id, client_id, msisdn, amount, mpesa_receipt, account_reference
                FROM isp_c2b_payments
                WHERE status = 'unmatched' AND subscriber_id IS NULL
                  AND account_reference <> ''
                  AND created_at > DATE_SUB(NOW(), INTERVAL 30 DAY)
                ORDER BY created_at
                LIMIT %s
                """,
                (int(limit),),
            )
            rows = list(cursor.fetchall() or [])
    for row in rows:
        try:
            _retry_unmatched_row(connect, row)
        except Exception as error:
            print(
                f"event=isp-c2b-retry payment={str(row.get('id'))[:8]} "
                f"error={type(error).__name__}",
                flush=True,
            )


def _own_shortcode(cursor, client_id):
    cursor.execute(
        "SELECT short_code FROM isp_payment_settings WHERE client_id = %s AND scope = 'own'",
        (client_id,),
    )
    return str((cursor.fetchone() or {}).get("short_code") or "").strip()


def _receipt_conflict(cursor, receipt, amount, bill_ref):
    """True when this receipt was already stored with different facts — a
    forged or replayed confirmation must never silently swallow the real
    one (the unique key dedupes; this detects the mismatch)."""
    cursor.execute(
        "SELECT amount, account_reference FROM isp_c2b_payments WHERE mpesa_receipt = %s",
        (str(receipt or "")[:40],),
    )
    row = cursor.fetchone()
    if not row:
        return False
    same_amount = Decimal(str(row.get("amount") or "0")) == Decimal(str(amount or "0"))
    same_ref = str(row.get("account_reference") or "") == str(bill_ref or "")
    return not (same_amount and same_ref)


def process_confirmation(connect, client_id, payload):
    body = payload or {}
    receipt = body.get("TransID")
    amount = body.get("TransAmount")
    msisdn = body.get("MSISDN")
    bill_ref = body.get("BillRefNumber") or body.get("BillRef")
    business = str(body.get("BusinessShortCode") or "").strip()
    raw = json.dumps(payload)
    if not receipt:
        return
    with connect() as db:
        with db.cursor() as cursor:
            ensure_schema(cursor)
            expected_short = _own_shortcode(cursor, client_id)
            matched = resolve_subscriber(cursor, client_id, bill_ref) if _amount_ok(amount) else None
            attributed = matched["subscriber_id"] if matched else None
            reason = None
            if expected_short and business and business != expected_short:
                reason = f"Paid to shortcode {business} — this account credits {expected_short}"
                matched = None
            elif not _amount_ok(amount):
                reason = "Invalid or zero payment amount"
            elif matched:
                # Auto-credit never grants a part-day: an amount below one
                # day's cost parks in suspense instead of ceiling-rounding
                # KES 1 into a full day of service. It is capped too — a
                # misplaced decimal must not credit years unattended.
                price, cycle = _subscription_pricing(cursor, matched)
                if price > 0:
                    days = pppoe_service.whole_days_purchased(amount, price, cycle)
                    if days < 1:
                        daily = (price / Decimal(cycle)).quantize(Decimal("0.01"))
                        reason = (
                            f"Below minimum — KES {amount} does not buy a full day "
                            f"on {matched['pppoe_username']}'s package (about KES {daily}/day)"
                        )
                        matched = None
                    elif days > cycle * pppoe_service.MAX_AUTO_CREDIT_CYCLES:
                        reason = (
                            f"Above auto-credit limit — KES {amount} buys {days} days "
                            f"(over {pppoe_service.MAX_AUTO_CREDIT_CYCLES} cycles) on "
                            f"{matched['pppoe_username']}'s package; credit manually"
                        )
                        matched = None
            if matched is None and reason is None:
                reason = diagnose_ref(cursor, client_id, bill_ref)["message"]

            if matched:
                payment_id = record_payment(
                    cursor,
                    client_id,
                    receipt,
                    amount,
                    msisdn,
                    bill_ref,
                    raw,
                    "confirmed",
                    "Auto-matched to subscriber",
                    matched["subscriber_id"],
                )
                if not payment_id:
                    if _receipt_conflict(cursor, receipt, amount, bill_ref):
                        _notify(
                            cursor,
                            client_id,
                            "paymentsFailed",
                            "Conflicting M-Pesa receipt",
                            f"Receipt {receipt} KES {amount} ref {bill_ref or '—'} "
                            f"was already recorded with different details — review needed",
                        )
                    db.commit()
                    return  # duplicate receipt — already handled
                ok, err = fulfil_credit(
                    cursor,
                    client_id,
                    matched["subscriber_id"],
                    amount,
                    receipt,
                    matched.get("package_id"),
                )
                if not ok:
                    cursor.execute(
                        "UPDATE isp_c2b_payments SET status = 'credit_failed', reason = %s WHERE id = %s",
                        (f"Matched but renew failed: {err}"[:255], payment_id),
                    )
                    _notify(
                        cursor,
                        client_id,
                        "paymentsFailed",
                        "Manual payment needs service credit",
                        f"Receipt {receipt} KES {amount} ref {bill_ref or '—'} "
                        f"matched {matched['pppoe_username']} but renew failed",
                    )
                db.commit()
                print(
                    f"event=isp-c2b client={client_id[:8]} receipt={str(receipt)[-6:]} "
                    f"credit={'ok' if ok else 'failed'}",
                    flush=True,
                )
                return
            payment_id = record_payment(
                cursor,
                client_id,
                receipt,
                amount or 0,
                msisdn,
                bill_ref,
                raw,
                "unmatched",
                reason,
                attributed,
            )
            if payment_id:
                _notify(
                    cursor,
                    client_id,
                    "unmatched_payment",
                    "Unmatched M-Pesa payment received",
                    f"Receipt {receipt} KES {amount} ref {bill_ref or '—'} — {reason}",
                )
                _notify_payer(cursor, client_id, msisdn, amount, receipt, bill_ref)
            elif _receipt_conflict(cursor, receipt, amount, bill_ref):
                _notify(
                    cursor,
                    client_id,
                    "paymentsFailed",
                    "Conflicting M-Pesa receipt",
                    f"Receipt {receipt} KES {amount} ref {bill_ref or '—'} "
                    f"was already recorded with different details — review needed",
                )
            db.commit()
            if payment_id:
                print(
                    f"event=isp-c2b client={client_id[:8]} receipt={str(receipt)[-6:]} "
                    f"status=unmatched",
                    flush=True,
                )


def process_stk(connect, client_id, payload):
    """Own-Daraja STK result for this ISP's pushes.

    Scoped by checkout ownership — the shared secret gates the endpoint but
    a payload may still only touch this client's requests. The callback is
    never proof of payment: it stores the receipt and revives premature
    failures, and the stkpushquery poll still decides crediting."""
    import pppoe_store

    checkout_id, _code, _desc, _receipt, _phone = pppoe_store.parse_daraja_callback(payload)
    if not checkout_id:
        return
    with connect() as db:
        with db.cursor() as cursor:
            cursor.execute(
                """
                SELECT client_id FROM pppoe_stk_requests WHERE checkout_id = %s
                UNION SELECT client_id FROM hotspot_purchases WHERE checkout_id = %s
                """,
                (checkout_id, checkout_id),
            )
            owners = {row["client_id"] for row in cursor.fetchall() or []}
            if client_id not in owners:
                db.commit()
                return  # not this ISP's push — stray or forged payload
            result = pppoe_store.record_daraja_callback(cursor, payload)
            db.commit()
            print(
                f"event=isp-stk client={client_id[:8]} "
                f"checkout={str(checkout_id)[-6:]} code={result.get('resultCode')}",
                flush=True,
            )


def enqueue(connect, client_id, endpoint, payload, event_id=None):
    if endpoint not in ("c2b/confirmation", "stk"):
        return
    thread = threading.Thread(
        target=_guarded,
        args=(connect, client_id, endpoint, payload, event_id),
        daemon=True,
        name="isp-c2b-callback",
    )
    thread.start()


def _guarded(connect, client_id, endpoint, payload, event_id):
    try:
        if endpoint == "stk":
            process_stk(connect, client_id, payload)
        else:
            process_confirmation(connect, client_id, payload)
        _mark_event(connect, event_id, "processed")
    except Exception as error:
        print(f"event=isp-c2b error={type(error).__name__}", flush=True)
        _mark_event(connect, event_id, "failed")


def _mark_event(connect, event_id, status):
    """Close out the gateway_callback_events row logged at request time —
    same audit trail the company path keeps."""
    if not event_id:
        return
    try:
        with connect() as db:
            with db.cursor() as cursor:
                gateway_store.mark_event_processed(cursor, event_id, status)
                db.commit()
    except Exception:
        pass


def mark_registered(cursor, client_id, ok, detail=""):
    cursor.execute(
        """
        UPDATE isp_payout_settings
        SET c2b_registered_at = NOW(),
            c2b_register_ok = %s,
            c2b_register_detail = %s
        WHERE client_id = %s
        """,
        (1 if ok else 0, str(detail or "")[:255], client_id),
    )


def recent_activity(cursor, client_id, limit=25):
    cursor.execute(
        """
        SELECT id, subscriber_id, msisdn, amount, mpesa_receipt, account_reference,
               status, reason, created_at
        FROM isp_c2b_payments
        WHERE client_id = %s
        ORDER BY created_at DESC
        LIMIT %s
        """,
        (client_id, int(limit)),
    )
    rows = []
    for row in cursor.fetchall() or []:
        rows.append(
            {
                "id": row["id"],
                "receipt": row.get("mpesa_receipt"),
                "accountReference": row.get("account_reference") or "",
                "amount": str(row.get("amount") or "0"),
                "msisdn": gateway_store.mask_msisdn(row.get("msisdn")),
                "status": row.get("status"),
                "reason": row.get("reason") or "",
                "subscriberId": row.get("subscriber_id"),
                "createdAt": row.get("created_at"),
            }
        )
    return rows


def health(cursor, client_id, payment_row=None, reveal_secret=False):
    """C2B health view. The callback secret is embedded in the URLs — it is
    the only credential guarding the confirmation endpoint, so it is shown
    to the account owner's session only (reveal_secret); staff-opened
    sessions get masked URLs and can never forge a confirmation."""
    ensure_schema(cursor)
    base = gateway_store.public_base(cursor)
    cursor.execute(
        """
        SELECT gateway_mode, c2b_enabled, c2b_secret_enc, c2b_registered_at,
               c2b_register_ok, c2b_register_detail
        FROM isp_payout_settings WHERE client_id = %s
        """,
        (client_id,),
    )
    settings = cursor.fetchone() or {}
    enabled = bool(int(settings.get("c2b_enabled") or 0))
    secret = ""
    if settings.get("c2b_secret_enc"):
        secret = gateway_crypto.open_secret(settings["c2b_secret_enc"]) or ""
    if enabled and not secret:
        secret = ensure_secret(cursor, client_id)
    payment = payment_row or {}
    account_type = payment.get("account_type") or ""
    short_code = payment.get("short_code") or ""
    shown_secret = secret if reveal_secret else "••••••••"
    confirmation = (
        f"{base}/api/daraja/isp/{shown_secret}/c2b/confirmation" if base and secret else ""
    )
    validation = (
        f"{base}/api/daraja/isp/{shown_secret}/c2b/validation" if base and secret else ""
    )
    stk = (
        f"{base}/api/daraja/isp/{shown_secret}/stk" if base and secret else ""
    )
    mode = settings.get("gateway_mode") or "none"
    checks = [
        {
            "key": "credentials",
            "label": "Own Paybill credentials saved",
            "ok": bool(short_code),
            "detail": (
                f"Shortcode {short_code}"
                if short_code
                else "Save your Paybill credentials under My Daraja API"
            )
            + (
                " — pooled collections still credit through the company shortcode"
                if short_code and mode == "company_gateway"
                else ""
            ),
        },
        {
            "key": "enabled",
            "label": "Optional auto-credit is turned on",
            "ok": enabled,
            "detail": "Off by default — enable below when you want manual Paybill payments to renew lines",
        },
        {
            "key": "callbackBase",
            "label": "Public HTTPS callback address",
            "ok": bool(base),
            "detail": base
            or "Ask the platform operator to set ISP_GATEWAY_PUBLIC_URL, or open company payments on the public https domain",
        },
        {
            "key": "paybill",
            "label": "Account type is Paybill",
            "ok": account_type == "paybill",
            "detail": (
                f"Paybill {short_code}"
                if account_type == "paybill"
                else "Till numbers cannot carry an account reference for matching"
            ),
        },
        {
            "key": "registered",
            "label": "C2B URLs registered with Safaricom",
            "ok": bool(int(settings.get("c2b_register_ok") or 0)),
            "detail": (
                settings.get("c2b_register_detail")
                or (
                    f"Last registered {settings.get('c2b_registered_at')}"
                    if settings.get("c2b_registered_at")
                    else "Not registered yet"
                )
            ),
        },
    ]
    cursor.execute(
        """
        SELECT
          SUM(CASE WHEN status = 'confirmed' THEN 1 ELSE 0 END) AS matched,
          SUM(CASE WHEN status = 'unmatched' THEN 1 ELSE 0 END) AS unmatched
        FROM isp_c2b_payments WHERE client_id = %s
        """,
        (client_id,),
    )
    counts = cursor.fetchone() or {}
    return {
        "optional": True,
        "enabled": enabled,
        "ready": all(item["ok"] for item in checks),
        "checks": checks,
        "confirmationUrl": confirmation if enabled else "",
        "validationUrl": validation if enabled else "",
        "stkUrl": stk if enabled else "",
        "registration": {
            "registeredAt": settings.get("c2b_registered_at"),
            "ok": bool(int(settings.get("c2b_register_ok") or 0)),
            "detail": settings.get("c2b_register_detail") or "",
            "accountType": account_type,
            "shortCode": short_code,
        },
        "counts": {
            "matched": int(counts.get("matched") or 0),
            "unmatched": int(counts.get("unmatched") or 0),
        },
        "recent": recent_activity(cursor, client_id) if enabled else [],
    }


def _explain_register_error(message, environment=""):
    text = str(message or "").strip()
    lower = text.lower()
    if "invalid access token" in lower or "401" in lower or "403" in lower:
        env = environment or "live/sandbox"
        return (
            f"{text} — Token is valid but the {env} app lacks the C2B API product. "
            f"Enable “Customer to Business” on the Daraja app or email the generated "
            f"URLs to apisupport@safaricom.co.ke, then retry."
        )[:255]
    if "invalid" in lower and ("credential" in lower or "consumer" in lower):
        return (
            f"{text} — Check that the environment (sandbox/live) matches these consumer "
            f"key/secret values, then save and retry."
        )[:255]
    return text[:255] or "Daraja rejected the C2B registration."


def register(cursor, client_id, payment_row, open_secret_fn):
    """Register validation/confirmation URLs on the ISP's own shortcode."""
    import daraja_client

    health_body = health(cursor, client_id, payment_row, reveal_secret=True)
    if not health_body.get("enabled"):
        return None, "Turn on optional manual Paybill recognition before registering URLs."
    if not health_body.get("confirmationUrl") or not health_body.get("validationUrl"):
        return None, "A public HTTPS callback address is required before registering C2B URLs."
    if not str(health_body["confirmationUrl"]).startswith("https://"):
        return None, "Daraja only accepts https callback URLs for C2B registration."
    if (payment_row or {}).get("account_type") != "paybill":
        return None, "Switch your account type to Paybill — Till numbers cannot carry an account reference."
    consumer_key = str((payment_row or {}).get("consumer_key") or "").strip()
    consumer_secret = str(open_secret_fn((payment_row or {}).get("consumer_secret")) or "").strip()
    passkey = str(open_secret_fn((payment_row or {}).get("passkey")) or "").strip()
    environment = str((payment_row or {}).get("environment") or "").strip()
    if not consumer_key or not consumer_secret:
        return None, "Saved consumer key/secret could not be read — paste them again under My Daraja API and save."
    try:
        client = daraja_client.DarajaClient(
            daraja_client.DarajaConfig(
                environment=environment,
                consumer_key=consumer_key,
                consumer_secret=consumer_secret,
                short_code=payment_row["short_code"],
                passkey=passkey,
                account_type=payment_row["account_type"],
            )
        )
        # Always mint a fresh token for Register URL — a cached STK token can
        # mask bad secrets and Daraja still answers "Invalid Access Token".
        client._drop_token()
        client.token()
        result = client.c2b_register(
            health_body["confirmationUrl"],
            health_body["validationUrl"],
            response_type="Cancelled" if strict_validation() else "Completed",
        )
    except Exception as error:
        detail = _explain_register_error(error, environment)
        mark_registered(cursor, client_id, False, detail)
        return None, detail
    # Daraja sometimes returns HTTP 200 with an error payload.
    result_code = str((result or {}).get("ResponseCode") or (result or {}).get("errorCode") or "0")
    if result_code not in ("0", "00000000", ""):
        detail = _explain_register_error(
            (result or {}).get("ResponseDescription")
            or (result or {}).get("errorMessage")
            or result_code,
            environment,
        )
        mark_registered(cursor, client_id, False, detail)
        return None, detail
    detail = (
        (result or {}).get("ResponseDescription")
        or (result or {}).get("ConversationID")
        or "C2B URLs registered"
    )
    mark_registered(cursor, client_id, True, str(detail)[:255])
    # Keep the saved confirmation/validation/STK fields in sync with the
    # generated URLs — stk_push reads callback_url for every own-Daraja
    # prompt, so the per-ISP endpoint replaces any manually pasted one.
    stk_url = (
        health_body["confirmationUrl"].rsplit("/c2b/confirmation", 1)[0] + "/stk"
    )
    cursor.execute(
        """
        UPDATE isp_payment_settings
        SET confirmation_url = %s, validation_url = %s, callback_url = %s
        WHERE client_id = %s AND scope = 'own'
        """,
        (health_body["confirmationUrl"], health_body["validationUrl"], stk_url, client_id),
    )
    return {"c2b": health(cursor, client_id, payment_row, reveal_secret=True), "result": result}, None
