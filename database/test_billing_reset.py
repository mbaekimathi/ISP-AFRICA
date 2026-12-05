import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pppoe_store


TABLES = (
    "pppoe_payments",
    "pppoe_invoices",
    "pppoe_stk_requests",
    "hotspot_purchases",
    "gateway_payments",
    "gateway_ledger_entries",
)

IN_FLIGHT = ("pending", "processing")


class LedgerCursor:
    """Row-level fake for the DELETE/UPDATE/SELECT statements reset_transactions runs."""

    def __init__(self):
        self.tables = {name: {} for name in TABLES}
        self.rowcount = 0
        self._result = []

    def seed(self, table, *rows):
        for row in rows:
            self.tables[table][row["id"]] = dict(row)

    def execute(self, sql, args=None):
        args = list(args or [])
        flat = " ".join(sql.split())
        self.rowcount = 0
        self._result = []
        if flat.startswith("SELECT id, invoice_id FROM pppoe_payments"):
            client, ids = args[0], set(args[1:])
            self._result = [
                {"id": row["id"], "invoice_id": row.get("invoice_id")}
                for row in self.tables["pppoe_payments"].values()
                if row["client_id"] == client and row["id"] in ids
            ]
            return
        if flat.startswith("DELETE FROM"):
            table = flat.split()[2]
            client = args[0]
            ids = set(args[1:]) if "id IN (" in flat else None
            skips_in_flight = "status NOT IN" in flat
            for key, row in list(self.tables[table].items()):
                if row.get("client_id") != client:
                    continue
                if skips_in_flight and row.get("status") in IN_FLIGHT:
                    continue
                if ids is not None and row.get("id") not in ids:
                    continue
                del self.tables[table][key]
                self.rowcount += 1
            return
        if flat.startswith("UPDATE"):
            table = flat.split()[1]
            client = args[0]
            ids = set(args[1:]) if "id IN (" in flat else None
            for row in self.tables[table].values():
                if row.get("client_id") != client:
                    continue
                if row.get("status") not in IN_FLIGHT:
                    continue
                if ids is not None and row.get("id") not in ids:
                    continue
                row["status"] = "failed"
                self.rowcount += 1
            return
        raise AssertionError(f"unexpected SQL: {flat}")

    def fetchall(self):
        return self._result


def row(table_id, client="client-1", **extra):
    record = {"id": table_id, "client_id": client}
    record.update(extra)
    return record


class ParseTransactionIdsTests(unittest.TestCase):
    def test_parses_and_dedupes(self):
        parsed = pppoe_store.parse_transaction_ids(["pay-a-1", "stk-b-2", "pay-a-1"])
        self.assertEqual(parsed, [("pay", "a-1"), ("stk", "b-2")])

    def test_rejects_unknown_prefix(self):
        with self.assertRaises(pppoe_store.PppoeError):
            pppoe_store.parse_transaction_ids(["vip-9"])

    def test_rejects_empty(self):
        with self.assertRaises(pppoe_store.PppoeError):
            pppoe_store.parse_transaction_ids([])
        with self.assertRaises(pppoe_store.PppoeError):
            pppoe_store.parse_transaction_ids(None)

    def test_rejects_over_limit(self):
        with self.assertRaises(pppoe_store.PppoeError):
            pppoe_store.parse_transaction_ids([f"pay-{i}" for i in range(3)], limit=2)


class ResetTransactionsTests(unittest.TestCase):
    def setUp(self):
        self.cursor = LedgerCursor()

    def test_all_mode_clears_only_client_rows(self):
        self.cursor.seed("pppoe_payments", row("p1"), row("p2"), row("px", client="client-2"))
        self.cursor.seed("pppoe_invoices", row("i1"), row("ix", client="client-2"))
        self.cursor.seed("pppoe_stk_requests", row("s1", status="paid"))
        self.cursor.seed("hotspot_purchases", row("h1", status="paid"))
        self.cursor.seed("gateway_payments", row("g1"), row("gx", client="client-2"))
        self.cursor.seed(
            "gateway_ledger_entries",
            row("e1", payment_id="g1", type="collection"),
            row("e2", payout_id="po1", type="payout", payment_id=None),
            row("ex", client="client-2", payment_id="gx"),
        )
        counts = pppoe_store.reset_transactions(self.cursor, "client-1", "all")
        self.assertEqual(counts["payments"], 2)
        self.assertEqual(counts["invoices"], 1)
        self.assertEqual(counts["stk"], 1)
        self.assertEqual(counts["purchases"], 1)
        self.assertEqual(set(self.cursor.tables["pppoe_payments"]), {"px"})
        self.assertEqual(set(self.cursor.tables["pppoe_invoices"]), {"ix"})
        self.assertEqual(set(self.cursor.tables["pppoe_stk_requests"]), set())
        self.assertEqual(set(self.cursor.tables["hotspot_purchases"]), set())

    def test_all_mode_never_touches_company_custody(self):
        """Pooled collections and the append-only ledger are settlement
        records — a billing reset must leave every row standing."""
        self.cursor.seed("gateway_payments", row("g1"), row("gx", client="client-2"))
        self.cursor.seed(
            "gateway_ledger_entries",
            row("e1", payment_id="g1", type="collection"),
            row("e2", payout_id="po1", type="payout", payment_id=None),
            row("ex", client="client-2", payment_id="gx"),
        )
        counts = pppoe_store.reset_transactions(self.cursor, "client-1", "all")
        self.assertEqual(counts["gateway"], 0)
        self.assertEqual(counts["ledger"], 0)
        self.assertEqual(set(self.cursor.tables["gateway_payments"]), {"g1", "gx"})
        self.assertEqual(set(self.cursor.tables["gateway_ledger_entries"]), {"e1", "e2", "ex"})

    def test_all_mode_fails_in_flight_prompts_instead_of_deleting(self):
        """A pending prompt deleted mid-payment would confirm into the pool
        with no request left to credit — fail it so fulfil can still claim."""
        self.cursor.seed(
            "pppoe_stk_requests",
            row("s-pend", status="pending"),
            row("s-proc", status="processing"),
            row("s-paid", status="paid"),
        )
        self.cursor.seed(
            "hotspot_purchases",
            row("h-pend", status="pending"),
            row("h-paid", status="paid"),
        )
        counts = pppoe_store.reset_transactions(self.cursor, "client-1", "all")
        self.assertEqual(counts["stk"], 1)
        self.assertEqual(counts["purchases"], 1)
        stk = self.cursor.tables["pppoe_stk_requests"]
        self.assertEqual(stk["s-pend"]["status"], "failed")
        self.assertEqual(stk["s-proc"]["status"], "failed")
        self.assertNotIn("s-paid", stk)
        purchases = self.cursor.tables["hotspot_purchases"]
        self.assertEqual(purchases["h-pend"]["status"], "failed")
        self.assertNotIn("h-paid", purchases)

    def test_selected_mode_deletes_payment_and_linked_invoice(self):
        self.cursor.seed("pppoe_payments", row("p1", invoice_id="i1"), row("p2"))
        self.cursor.seed("pppoe_invoices", row("i1"), row("i2"))
        self.cursor.seed("pppoe_stk_requests", row("s1", status="paid"), row("s2", status="failed"))
        counts = pppoe_store.reset_transactions(
            self.cursor, "client-1", "selected", [("pay", "p1"), ("stk", "s1")]
        )
        self.assertEqual(counts["payments"], 1)
        self.assertEqual(counts["invoices"], 1)
        self.assertEqual(counts["stk"], 1)
        self.assertEqual(set(self.cursor.tables["pppoe_payments"]), {"p2"})
        self.assertEqual(set(self.cursor.tables["pppoe_invoices"]), {"i2"})
        self.assertEqual(set(self.cursor.tables["pppoe_stk_requests"]), {"s2"})

    def test_selected_mode_never_touches_company_custody(self):
        self.cursor.seed("gateway_payments", row("g1"), row("g2"), row("gx", client="client-2"))
        self.cursor.seed(
            "gateway_ledger_entries",
            row("e1", payment_id="g1"),
            row("e2", payment_id="g2"),
            row("ex", client="client-2", payment_id="gx"),
        )
        self.cursor.seed("hotspot_purchases", row("h1", status="paid"), row("hx", client="client-2", status="paid"))
        counts = pppoe_store.reset_transactions(
            self.cursor,
            "client-1",
            "selected",
            [("gw", "g1"), ("gw", "gx"), ("hot", "h1"), ("hot", "hx")],
        )
        self.assertEqual(counts["gateway"], 0)
        self.assertEqual(counts["ledger"], 0)
        self.assertEqual(counts["purchases"], 1)
        self.assertEqual(set(self.cursor.tables["gateway_payments"]), {"g1", "g2", "gx"})
        self.assertEqual(set(self.cursor.tables["gateway_ledger_entries"]), {"e1", "e2", "ex"})
        self.assertEqual(set(self.cursor.tables["hotspot_purchases"]), {"hx"})

    def test_selected_mode_keeps_in_flight_prompts(self):
        self.cursor.seed(
            "pppoe_stk_requests",
            row("s-pend", status="pending"),
            row("s-paid", status="paid"),
        )
        counts = pppoe_store.reset_transactions(
            self.cursor, "client-1", "selected", [("stk", "s-pend"), ("stk", "s-paid")]
        )
        self.assertEqual(counts["stk"], 1)
        stk = self.cursor.tables["pppoe_stk_requests"]
        self.assertEqual(stk["s-pend"]["status"], "failed")
        self.assertNotIn("s-paid", stk)

    def test_selected_mode_ignores_unowned_ids(self):
        self.cursor.seed("pppoe_invoices", row("ix", client="client-2"))
        counts = pppoe_store.reset_transactions(
            self.cursor, "client-1", "selected", [("inv", "ix")]
        )
        self.assertEqual(counts["invoices"], 0)
        self.assertIn("ix", self.cursor.tables["pppoe_invoices"])


if __name__ == "__main__":
    unittest.main()
