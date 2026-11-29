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


class LedgerCursor:
    """Row-level fake for the DELETE/SELECT statements reset_transactions runs."""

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
            ids = set(args[1:]) if " IN (" in flat else None
            column = "payment_id" if table == "gateway_ledger_entries" else "id"
            for key, row in list(self.tables[table].items()):
                if row.get("client_id") != client:
                    continue
                if "payment_id IS NOT NULL" in flat:
                    if not row.get("payment_id"):
                        continue
                elif ids is not None and row.get(column) not in ids:
                    continue
                del self.tables[table][key]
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
        self.cursor.seed("pppoe_stk_requests", row("s1"))
        self.cursor.seed("hotspot_purchases", row("h1"))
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
        self.assertEqual(counts["gateway"], 1)
        self.assertEqual(counts["ledger"], 1)
        self.assertEqual(set(self.cursor.tables["pppoe_payments"]), {"px"})
        self.assertEqual(set(self.cursor.tables["pppoe_invoices"]), {"ix"})
        self.assertEqual(set(self.cursor.tables["pppoe_stk_requests"]), set())
        self.assertEqual(set(self.cursor.tables["hotspot_purchases"]), set())
        self.assertEqual(set(self.cursor.tables["gateway_payments"]), {"gx"})
        self.assertEqual(set(self.cursor.tables["gateway_ledger_entries"]), {"e2", "ex"})

    def test_selected_mode_deletes_payment_and_linked_invoice(self):
        self.cursor.seed("pppoe_payments", row("p1", invoice_id="i1"), row("p2"))
        self.cursor.seed("pppoe_invoices", row("i1"), row("i2"))
        self.cursor.seed("pppoe_stk_requests", row("s1"), row("s2"))
        counts = pppoe_store.reset_transactions(
            self.cursor, "client-1", "selected", [("pay", "p1"), ("stk", "s1")]
        )
        self.assertEqual(counts["payments"], 1)
        self.assertEqual(counts["invoices"], 1)
        self.assertEqual(counts["stk"], 1)
        self.assertEqual(set(self.cursor.tables["pppoe_payments"]), {"p2"})
        self.assertEqual(set(self.cursor.tables["pppoe_invoices"]), {"i2"})
        self.assertEqual(set(self.cursor.tables["pppoe_stk_requests"]), {"s2"})

    def test_selected_mode_scopes_to_client_and_clears_gateway_ledger(self):
        self.cursor.seed("gateway_payments", row("g1"), row("g2"), row("gx", client="client-2"))
        self.cursor.seed(
            "gateway_ledger_entries",
            row("e1", payment_id="g1"),
            row("e2", payment_id="g2"),
            row("ex", client="client-2", payment_id="gx"),
        )
        self.cursor.seed("hotspot_purchases", row("h1"), row("hx", client="client-2"))
        counts = pppoe_store.reset_transactions(
            self.cursor,
            "client-1",
            "selected",
            [("gw", "g1"), ("gw", "gx"), ("hot", "h1"), ("hot", "hx")],
        )
        self.assertEqual(counts["gateway"], 1)
        self.assertEqual(counts["purchases"], 1)
        self.assertEqual(counts["ledger"], 1)
        self.assertEqual(set(self.cursor.tables["gateway_payments"]), {"g2", "gx"})
        self.assertEqual(set(self.cursor.tables["gateway_ledger_entries"]), {"e2", "ex"})
        self.assertEqual(set(self.cursor.tables["hotspot_purchases"]), {"hx"})

    def test_selected_mode_ignores_unowned_ids(self):
        self.cursor.seed("pppoe_invoices", row("ix", client="client-2"))
        counts = pppoe_store.reset_transactions(
            self.cursor, "client-1", "selected", [("inv", "ix")]
        )
        self.assertEqual(counts["invoices"], 0)
        self.assertIn("ix", self.cursor.tables["pppoe_invoices"])


if __name__ == "__main__":
    unittest.main()
