"""Offline tests for optional ISP-owned C2B auto-credit."""

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pymysql

import gateway_crypto
import isp_c2b


class UniqueViolation(pymysql.MySQLError):
    pass


class MiniDb:
    def __init__(self):
        self.tables = {}

    def table(self, name):
        return self.tables.setdefault(name, [])

    def insert(self, name, **row):
        self.table(name).append(row)
        return row

    def cursor(self):
        return MiniCursor(self)


class MiniCursor:
    def __init__(self, db):
        self.db = db
        self._result = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, args=None):
        flat = " ".join(str(sql).split())
        args = tuple(args or ())
        self._result = []
        self.rowcount = 0
        d = self.db

        if flat.startswith("SHOW COLUMNS"):
            self._result = [{"Field": "present"}]
        elif flat.startswith("CREATE TABLE"):
            self.rowcount = 0
        elif flat.startswith("ALTER TABLE"):
            self.rowcount = 0
        elif flat.startswith("INSERT INTO isp_payout_settings"):
            client_id = args[0]
            rows = [r for r in d.table("isp_payout_settings") if r["client_id"] == client_id]
            if not rows:
                row = {"client_id": client_id, "gateway_mode": "own_daraja", "c2b_enabled": 0}
                if len(args) > 1:
                    row["c2b_secret_enc"] = args[1]
                if len(args) > 2:
                    row["c2b_secret_key"] = args[2]
                d.table("isp_payout_settings").append(row)
            elif len(args) > 1:
                rows[0]["c2b_secret_enc"] = args[1]
                if len(args) > 2:
                    rows[0]["c2b_secret_key"] = args[2]
            self.rowcount = 1
        elif flat.startswith("UPDATE isp_payout_settings SET c2b_enabled"):
            for row in d.table("isp_payout_settings"):
                if row["client_id"] == args[1]:
                    row["c2b_enabled"] = args[0]
                    self.rowcount = 1
        elif flat.startswith("UPDATE isp_payout_settings SET c2b_secret_key"):
            for row in d.table("isp_payout_settings"):
                if row["client_id"] == args[1]:
                    row["c2b_secret_key"] = args[0]
                    self.rowcount = 1
        elif flat.startswith("UPDATE isp_payout_settings") and "c2b_registered_at" in flat:
            for row in d.table("isp_payout_settings"):
                if row["client_id"] == args[2]:
                    row["c2b_registered_at"] = "now"
                    row["c2b_register_ok"] = args[0]
                    row["c2b_register_detail"] = args[1]
                    self.rowcount = 1
        elif flat.startswith("SELECT") and "c2b_secret_key = %s" in flat:
            key = args[0]
            self._result = [
                {"client_id": r["client_id"], "c2b_secret_enc": r.get("c2b_secret_enc")}
                for r in d.table("isp_payout_settings")
                if int(r.get("c2b_enabled") or 0) == 1 and r.get("c2b_secret_key") == key
            ]
        elif "c2b_secret_key IS NULL" in flat:
            self._result = [
                {"client_id": r["client_id"], "c2b_secret_enc": r.get("c2b_secret_enc")}
                for r in d.table("isp_payout_settings")
                if r.get("c2b_secret_enc") and not r.get("c2b_secret_key")
            ]
        elif "SELECT c2b_secret_enc FROM isp_payout_settings" in flat:
            rows = [r for r in d.table("isp_payout_settings") if r["client_id"] == args[0]]
            self._result = [{"c2b_secret_enc": rows[0].get("c2b_secret_enc")}] if rows else []
        elif "FROM isp_payout_settings WHERE client_id" in flat:
            rows = [r for r in d.table("isp_payout_settings") if r["client_id"] == args[0]]
            self._result = [dict(rows[0])] if rows else []
        elif "FROM pppoe_subscribers WHERE id" in flat:
            subs = [s for s in d.table("pppoe_subscribers") if s["id"] == args[0]]
            self._result = [{"package_id": subs[0].get("package_id")}] if subs else []
        elif "FROM pppoe_subscribers" in flat and "LIKE CONCAT" in flat:
            ref = str(args[-1] if len(args) > 1 else args[0]).lower()
            client = args[0] if len(args) > 1 else None
            matches = []
            for sub in d.table("pppoe_subscribers"):
                if client and sub.get("client_id") != client:
                    continue
                if int(sub.get("deleted") or 0):
                    continue
                if str(sub.get("pppoe_username") or "").lower().startswith(ref):
                    matches.append(
                        {
                            "subscriber_id": sub["id"],
                            "id": sub["id"],
                            "client_id": sub["client_id"],
                            "pppoe_username": sub["pppoe_username"],
                            "package_id": sub.get("package_id"),
                            "sub_price": sub.get("sub_price"),
                            "sub_cycle_days": sub.get("sub_cycle_days"),
                            "package_price": sub.get("package_price"),
                        }
                    )
            self._result = matches[:5]
        elif "FROM pppoe_subscribers" in flat:
            ref = str(args[-1] if len(args) > 1 else args[0]).lower()
            client = args[0] if len(args) > 1 else None
            matches = []
            for sub in d.table("pppoe_subscribers"):
                if client and sub.get("client_id") != client:
                    continue
                if int(sub.get("deleted") or 0):
                    continue
                if str(sub.get("pppoe_username") or "").lower() == ref:
                    matches.append(
                        {
                            "subscriber_id": sub["id"],
                            "id": sub["id"],
                            "client_id": sub["client_id"],
                            "pppoe_username": sub["pppoe_username"],
                            "package_id": sub.get("package_id"),
                            "sub_price": sub.get("sub_price"),
                            "sub_cycle_days": sub.get("sub_cycle_days"),
                            "package_price": sub.get("package_price"),
                        }
                    )
            self._result = matches[:2]
        elif flat.startswith("INSERT INTO isp_c2b_payments"):
            if any(p.get("mpesa_receipt") == args[5] for p in d.table("isp_c2b_payments")):
                raise UniqueViolation("receipt")
            d.table("isp_c2b_payments").append(
                {
                    "id": args[0],
                    "client_id": args[1],
                    "subscriber_id": args[2],
                    "msisdn": args[3],
                    "amount": args[4],
                    "mpesa_receipt": args[5],
                    "account_reference": args[6],
                    "status": args[7],
                    "reason": args[8],
                    "raw_callback": args[9],
                    "created_at": "now",
                }
            )
            self.rowcount = 1
        elif flat.startswith("UPDATE isp_payout_settings SET c2b_secret_enc"):
            # rotate_secret — new sealed secret + key, registration cleared
            for row in d.table("isp_payout_settings"):
                if row["client_id"] == args[2]:
                    row["c2b_secret_enc"] = args[0]
                    row["c2b_secret_key"] = args[1]
                    row["c2b_register_ok"] = 0
                    self.rowcount = 1
        elif "FROM isp_c2b_payments" in flat and "FOR UPDATE" in flat:
            pid = args[0]
            self._result = [dict(p) for p in d.table("isp_c2b_payments") if p["id"] == pid]
        elif "FROM isp_c2b_payments" in flat and "subscriber_id IS NULL" in flat:
            self._result = [
                dict(p)
                for p in d.table("isp_c2b_payments")
                if p.get("status") == "unmatched" and not p.get("subscriber_id")
            ]
        elif flat.startswith("UPDATE isp_payment_settings"):
            if "confirmation_url" in flat:
                for row in d.table("isp_payment_settings"):
                    if row.get("client_id") == args[3] and row.get("scope") == "own":
                        row["confirmation_url"] = args[0]
                        row["validation_url"] = args[1]
                        row["callback_url"] = args[2]
                        self.rowcount = 1
            else:
                for row in d.table("isp_payment_settings"):
                    if row.get("client_id") == args[1] and row.get("scope") == "own":
                        existing = str(row.get("callback_url") or "")
                        if not existing or "/api/daraja/isp/" in existing:
                            row["callback_url"] = args[0]
                            self.rowcount = 1
        elif flat.startswith("UPDATE isp_c2b_payments"):
            if "subscriber_id = %s" in flat:
                sub_id, reason, pid = args
            else:
                sub_id, reason, pid = None, args[0], args[1]
            for row in d.table("isp_c2b_payments"):
                if row["id"] == pid:
                    row["reason"] = reason
                    if sub_id:
                        row["subscriber_id"] = sub_id
                    if "credit_failed" in flat:
                        row["status"] = "credit_failed"
                    elif "'confirmed'" in flat:
                        row["status"] = "confirmed"
                    self.rowcount = 1
        elif "FROM isp_c2b_payments WHERE mpesa_receipt" in flat:
            rows = [p for p in d.table("isp_c2b_payments") if p.get("mpesa_receipt") == args[0]]
            self._result = [
                {"amount": p["amount"], "account_reference": p.get("account_reference", "")}
                for p in rows
            ]
        elif "FROM isp_payment_settings" in flat and "short_code" in flat:
            rows = [r for r in d.table("isp_payment_settings")
                    if r.get("client_id") == args[0] and r.get("scope") == "own"]
            self._result = [{"short_code": rows[0].get("short_code", "")}] if rows else []
        elif "FROM pppoe_stk_requests" in flat and "UNION" in flat:
            self._result = [
                {"client_id": r["client_id"]}
                for r in d.table("pppoe_stk_requests") if r.get("checkout_id") == args[0]
            ] + [
                {"client_id": r["client_id"]}
                for r in d.table("hotspot_purchases") if r.get("checkout_id") == args[1]
            ]
        elif flat.startswith("UPDATE pppoe_stk_requests SET mpesa_code"):
            for row in d.table("pppoe_stk_requests"):
                if row.get("checkout_id") == args[1]:
                    row["mpesa_code"] = args[0]
                    self.rowcount = 1
        elif flat.startswith("UPDATE hotspot_purchases SET mpesa_code"):
            for row in d.table("hotspot_purchases"):
                if row.get("checkout_id") == args[1]:
                    row["mpesa_code"] = args[0]
                    self.rowcount = 1
        elif "UPDATE pppoe_stk_requests SET status = 'pending'" in flat:
            for row in d.table("pppoe_stk_requests"):
                if row.get("checkout_id") == args[0] and row.get("status") == "failed":
                    row["status"] = "pending"
                    row["last_error"] = ""
                    self.rowcount = 1
        elif "UPDATE pppoe_stk_requests SET status = 'failed'" in flat:
            for row in d.table("pppoe_stk_requests"):
                if row.get("checkout_id") == args[1] and row.get("status") == "pending":
                    row["status"] = "failed"
                    row["last_error"] = args[0]
                    self.rowcount = 1
        elif "FROM isp_c2b_payments WHERE client_id" in flat and "SUM" in flat:
            matched = sum(
                1
                for p in d.table("isp_c2b_payments")
                if p["client_id"] == args[0] and p["status"] == "confirmed"
            )
            unmatched = sum(
                1
                for p in d.table("isp_c2b_payments")
                if p["client_id"] == args[0] and p["status"] == "unmatched"
            )
            self._result = [{"matched": matched, "unmatched": unmatched}]
        elif "FROM isp_c2b_payments WHERE client_id" in flat:
            self._result = [dict(p) for p in d.table("isp_c2b_payments") if p["client_id"] == args[0]]
        elif "SELECT public_base FROM company_daraja_settings" in flat:
            rows = d.table("company_daraja_settings")
            self._result = [{"public_base": (rows[0].get("public_base") if rows else "") or ""}]
        return 1

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class FakeConnect:
    def __init__(self, db):
        self.db = db

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return MiniCursor(self.db)

    def commit(self):
        pass


def stk_payload(checkout="ws_own_1", receipt="QRC555", code="0"):
    items = [{"Name": "MpesaReceiptNumber", "Value": receipt},
             {"Name": "PhoneNumber", "Value": "254700111222"}]
    return {
        "Body": {
            "stkCallback": {
                "CheckoutRequestID": checkout,
                "ResultCode": code,
                "ResultDesc": "ok" if code == "0" else "declined",
                "CallbackMetadata": {"Item": items},
            }
        }
    }


class RouteTests(unittest.TestCase):
    def test_parses_isp_endpoints(self):
        secret, endpoint = isp_c2b.route("/api/daraja/isp/tok123/c2b/confirmation")
        self.assertEqual(secret, "tok123")
        self.assertEqual(endpoint, "c2b/confirmation")
        secret, endpoint = isp_c2b.route("/api/daraja/isp/tok123/stk")
        self.assertEqual((secret, endpoint), ("tok123", "stk"))

    def test_rejects_company_style_paths(self):
        self.assertIsNone(isp_c2b.route("/api/daraja/tok123/c2b/confirmation"))


class OptInTests(unittest.TestCase):
    def test_disabled_by_default_and_secret_gated(self):
        db = MiniDb()
        sealed = gateway_crypto.seal("secret-a")
        db.insert(
            "isp_payout_settings",
            client_id="c1",
            gateway_mode="own_daraja",
            c2b_enabled=0,
            c2b_secret_enc=sealed,
        )
        self.assertIsNone(isp_c2b.client_for_secret(db.cursor(), "secret-a"))
        isp_c2b.set_enabled(db.cursor(), "c1", True)
        self.assertEqual(isp_c2b.client_for_secret(db.cursor(), "secret-a"), "c1")

    def test_pooled_client_arms_own_shortcode(self):
        """A company_gateway ISP keeps pooled collections AND can arm its own
        shortcode — client_for_secret resolves either mode, and arming syncs
        the per-ISP STK endpoint onto the saved callback_url."""
        db = MiniDb()
        db.insert(
            "isp_payout_settings",
            client_id="c1",
            gateway_mode="company_gateway",
            c2b_enabled=0,
        )
        db.insert("company_daraja_settings", id=1, public_base="https://pay.example.com")
        db.insert("isp_payment_settings", client_id="c1", scope="own", callback_url="")
        isp_c2b.set_enabled(db.cursor(), "c1", True)
        row = db.table("isp_payout_settings")[0]
        self.assertEqual(row["gateway_mode"], "company_gateway")  # pooling untouched
        self.assertEqual(row["c2b_enabled"], 1)
        secret = gateway_crypto.open_secret(row["c2b_secret_enc"])
        self.assertEqual(isp_c2b.client_for_secret(db.cursor(), secret), "c1")
        self.assertIsNone(isp_c2b.client_for_secret(db.cursor(), "forged-secret"))
        pay = db.table("isp_payment_settings")[0]
        self.assertEqual(
            pay["callback_url"], f"https://pay.example.com/api/daraja/isp/{secret}/stk"
        )

    def test_stk_sync_preserves_custom_callback(self):
        """A deliberately pasted callback_url is not stomped by the arm-time
        sync — only empty or previously-synced values are refreshed."""
        db = MiniDb()
        db.insert(
            "isp_payout_settings",
            client_id="c1",
            c2b_enabled=1,
            c2b_secret_enc=gateway_crypto.seal("tok"),
            c2b_secret_key=isp_c2b._secret_key("tok"),
        )
        db.insert("company_daraja_settings", id=1, public_base="https://pay.example.com")
        db.insert(
            "isp_payment_settings",
            client_id="c1",
            scope="own",
            callback_url="https://other.example.com/hook",
        )
        isp_c2b.sync_stk_url(db.cursor(), "c1")
        self.assertEqual(
            db.table("isp_payment_settings")[0]["callback_url"],
            "https://other.example.com/hook",
        )

    def test_match_and_renew(self):
        db = MiniDb()
        db.insert(
            "isp_payout_settings",
            client_id="c1",
            gateway_mode="own_daraja",
            c2b_enabled=1,
        )
        db.insert(
            "pppoe_subscribers",
            id="sub-1",
            client_id="c1",
            pppoe_username="john",
            package_id="pkg-1",
            deleted=0,
            service="pppoe",
        )
        with patch("pppoe_store.renew") as renew:
            isp_c2b.process_confirmation(
                FakeConnect(db),
                "c1",
                {
                    "TransID": "ISP001",
                    "TransAmount": "500.00",
                    "MSISDN": "254700111222",
                    "BillRefNumber": "john",
                },
            )
            renew.assert_called_once()
        row = db.table("isp_c2b_payments")[0]
        self.assertEqual(row["status"], "confirmed")
        self.assertEqual(row["subscriber_id"], "sub-1")

    def test_unknown_ref_unmatched(self):
        db = MiniDb()
        db.insert("isp_payout_settings", client_id="c1", gateway_mode="own_daraja", c2b_enabled=1)
        with patch("pppoe_store.renew") as renew:
            isp_c2b.process_confirmation(
                FakeConnect(db),
                "c1",
                {"TransID": "ISP002", "TransAmount": "100.00", "BillRefNumber": "ghost"},
            )
            renew.assert_not_called()
        self.assertEqual(db.table("isp_c2b_payments")[0]["status"], "unmatched")
        self.assertIn("No PPPoE username matches", db.table("isp_c2b_payments")[0]["reason"])

    def test_health_reports_optional_off(self):
        db = MiniDb()
        db.insert(
            "isp_payout_settings",
            client_id="c1",
            gateway_mode="own_daraja",
            c2b_enabled=0,
            c2b_register_ok=0,
            c2b_register_detail="",
        )
        db.insert("company_daraja_settings", id=1, public_base="https://pay.example.com")
        health = isp_c2b.health(
            db.cursor(),
            "c1",
            {"account_type": "paybill", "short_code": "123456"},
        )
        self.assertTrue(health["optional"])
        self.assertFalse(health["enabled"])
        self.assertFalse(health["ready"])

    def test_stk_callback_records_receipt(self):
        """Own-Daraja STK results land on the per-ISP endpoint — the receipt
        is stored on the request the ISP actually pushed."""
        db = MiniDb()
        db.insert(
            "pppoe_stk_requests",
            checkout_id="ws_own_1",
            client_id="c1",
            status="pending",
            mpesa_code=None,
        )
        isp_c2b.process_stk(FakeConnect(db), "c1", stk_payload("ws_own_1", "QRC555"))
        self.assertEqual(db.table("pppoe_stk_requests")[0]["mpesa_code"], "QRC555")

    def test_stk_callback_ignores_foreign_checkout(self):
        """A payload naming another client's checkout must not touch it —
        the shared secret gates the endpoint, ownership scopes the write."""
        db = MiniDb()
        db.insert(
            "pppoe_stk_requests",
            checkout_id="ws_other",
            client_id="c2",
            status="pending",
            mpesa_code=None,
        )
        isp_c2b.process_stk(FakeConnect(db), "c1", stk_payload("ws_other", "QRC999"))
        self.assertIsNone(db.table("pppoe_stk_requests")[0]["mpesa_code"])

    def test_stk_callback_revives_premature_failure(self):
        db = MiniDb()
        db.insert(
            "pppoe_stk_requests",
            checkout_id="ws_own_2",
            client_id="c1",
            status="failed",
            last_error="prompt expired",
            mpesa_code=None,
        )
        isp_c2b.process_stk(FakeConnect(db), "c1", stk_payload("ws_own_2", "QRC777"))
        row = db.table("pppoe_stk_requests")[0]
        self.assertEqual(row["mpesa_code"], "QRC777")
        self.assertEqual(row["status"], "pending")

    def test_over_limit_payment_parks_instead_of_crediting_years(self):
        """A misplaced decimal must not hand out years — amounts buying more
        than MAX_AUTO_CREDIT_CYCLES cycles park for manual credit."""
        db = MiniDb()
        db.insert("isp_payout_settings", client_id="c1", c2b_enabled=1)
        db.insert(
            "pppoe_subscribers",
            id="sub-1",
            client_id="c1",
            pppoe_username="john",
            package_id="pkg-1",
            deleted=0,
            service="pppoe",
            sub_price="500.00",
            sub_cycle_days=30,
        )
        with patch("pppoe_store.renew") as renew:
            isp_c2b.process_confirmation(
                FakeConnect(db),
                "c1",
                {
                    "TransID": "ISP900",
                    "TransAmount": "25000.00",
                    "BillRefNumber": "john",
                },
            )
            renew.assert_not_called()
        row = db.table("isp_c2b_payments")[0]
        self.assertEqual(row["status"], "unmatched")
        self.assertIn("Above auto-credit limit", row["reason"])

    def test_unmatched_payment_texts_the_payer(self):
        """A customer whose payment parks hears it — the paying MSISDN gets
        a we-could-not-apply SMS on the ISP's own channel."""
        db = MiniDb()
        db.insert("isp_payout_settings", client_id="c1", c2b_enabled=1)
        with patch("pppoe_notify.send_client_sms") as sms:
            isp_c2b.process_confirmation(
                FakeConnect(db),
                "c1",
                {
                    "TransID": "ISP901",
                    "TransAmount": "100.00",
                    "MSISDN": "254700111222",
                    "BillRefNumber": "ghost",
                },
            )
            sms.assert_called_once()
            self.assertEqual(sms.call_args[0][2], "254700111222")

    def test_retry_sweep_credits_late_registered_subscriber(self):
        """A ref that matched nobody at delivery auto-credits once the
        subscriber exists — the sweep resolves it without staff action."""
        db = MiniDb()
        db.insert("isp_payout_settings", client_id="c1", c2b_enabled=1)
        db.insert(
            "isp_c2b_payments",
            id="pay-1",
            client_id="c1",
            subscriber_id=None,
            msisdn="254700111222",
            amount="500.00",
            mpesa_receipt="ISP910",
            account_reference="newuser",
            status="unmatched",
            reason="No PPPoE username matches",
            created_at="now",
        )
        with patch("pppoe_store.renew"):
            isp_c2b.retry_unmatched(FakeConnect(db))
        self.assertEqual(db.table("isp_c2b_payments")[0]["status"], "unmatched")
        db.insert(
            "pppoe_subscribers",
            id="sub-9",
            client_id="c1",
            pppoe_username="newuser",
            package_id="pkg-1",
            deleted=0,
            service="pppoe",
        )
        with patch("pppoe_store.renew") as renew:
            isp_c2b.retry_unmatched(FakeConnect(db))
            renew.assert_called_once()
        row = db.table("isp_c2b_payments")[0]
        self.assertEqual(row["status"], "confirmed")
        self.assertEqual(row["subscriber_id"], "sub-9")

    def test_retry_credit_replays_failed_renew(self):
        db = MiniDb()
        db.insert("isp_payout_settings", client_id="c1", c2b_enabled=1)
        db.insert(
            "pppoe_subscribers",
            id="sub-1",
            client_id="c1",
            pppoe_username="john",
            package_id="pkg-1",
            deleted=0,
            service="pppoe",
        )
        db.insert(
            "isp_c2b_payments",
            id="pay-2",
            client_id="c1",
            subscriber_id="sub-1",
            msisdn="254700111222",
            amount="500.00",
            mpesa_receipt="ISP920",
            account_reference="john",
            status="credit_failed",
            reason="Matched but renew failed",
        )
        with patch("pppoe_store.renew") as renew:
            result, error = isp_c2b.retry_credit(db.cursor(), "c1", "pay-2")
            self.assertEqual(error, "")
            renew.assert_called_once()
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(db.table("isp_c2b_payments")[0]["status"], "confirmed")
        _result, error = isp_c2b.retry_credit(db.cursor(), "c1", "pay-2")
        self.assertIn("failed to credit", error)

    def test_rotate_secret_kills_old_urls(self):
        db = MiniDb()
        sealed = gateway_crypto.seal("old-secret")
        db.insert(
            "isp_payout_settings",
            client_id="c1",
            c2b_enabled=1,
            c2b_secret_enc=sealed,
            c2b_secret_key=isp_c2b._secret_key("old-secret"),
            c2b_register_ok=1,
        )
        new_secret = isp_c2b.rotate_secret(db.cursor(), "c1")
        self.assertTrue(new_secret)
        self.assertIsNone(isp_c2b.client_for_secret(db.cursor(), "old-secret"))
        self.assertEqual(isp_c2b.client_for_secret(db.cursor(), new_secret), "c1")
        self.assertEqual(db.table("isp_payout_settings")[0]["c2b_register_ok"], 0)

    def test_strict_validation_verdict(self):
        db = MiniDb()
        db.insert(
            "pppoe_subscribers",
            id="sub-1",
            client_id="c1",
            pppoe_username="john",
            package_id="pkg-1",
            deleted=0,
            service="pppoe",
        )
        self.assertTrue(
            isp_c2b.validation_verdict(db.cursor(), "c1", {"BillRefNumber": "john"})
        )
        self.assertFalse(
            isp_c2b.validation_verdict(db.cursor(), "c1", {"BillRefNumber": "ghost"})
        )

    def test_invalid_access_token_explains_missing_c2b_product(self):
        detail = isp_c2b._explain_register_error("Error Occurred - Invalid Access Token -", "live")
        self.assertIn("Customer to Business", detail)
        self.assertIn("apisupport@safaricom.co.ke", detail)
        self.assertIn("live", detail)


if __name__ == "__main__":
    unittest.main()
