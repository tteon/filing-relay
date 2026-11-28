import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import relate

from web_audit import export, report
from web_demo import CASES, discard_event, read_run, resolve_review, start_review


def completed(store, scenario, years):
    _, first = start_review(store, scenario, "ontology", CASES[scenario]["question"], years, discard_event)
    ident = first["session"]["request_id"]
    _, result = resolve_review(store, ident, "repair", "Recheck", discard_event)
    return first, result


class WebAuditTest(unittest.TestCase):
    def test_latest_and_single_file_roundtrip(self):
        with TemporaryDirectory() as folder:
            store = Path(folder) / "web-store"
            _, earlier = completed(store, "scope", [2023, 2024])
            self.assertIn("FY2023 is held", earlier["answer"])
            self.assertIn("8.16 times", earlier["answer"])
            first, final = completed(store, "route", [])
            ident = final["session"]["request_id"]
            self.assertEqual(first["gate"]["status"], "blocked")
            self.assertTrue(first["checks"]["before"]["conforms"])
            self.assertIn("$4 million", final["answer"])
            target = Path(folder) / "audit.rl"
            with closing(relate.connect(str(store), read_only=True)) as conn:
                audit = report(conn)
                self.assertEqual(audit["run_id"], ident)
                self.assertEqual(len(audit["observed"]), 5)
                event, = audit["proceeding_accrual"]
                self.assertEqual((event["proceeding_id"], event["amount"], event["evidence"]["section"]),
                                 ("demo-remediation-2023", "4", "Note 9 Contingencies"))
                export(conn, target, audit)
                with self.assertRaisesRegex(ValueError, "new .rl"):
                    export(conn, target, audit)
            self.assertEqual(read_run(target, ident), final)
            self.assertIsNone(read_run(target, earlier["session"]["request_id"]))
            with closing(relate.connect(str(target), read_only=True)) as conn:
                self.assertEqual(report(conn), audit)

    def test_unapproved_record_is_rejected(self):
        with TemporaryDirectory() as folder:
            store = Path(folder) / "web-store"
            _, final = completed(store, "route", [])
            ident = final["session"]["request_id"]
            with closing(relate.connect(str(store))) as conn:
                conn.execute(
                    "MATCH (a:OntologyWorker {request:$id,role:'Risk'}), "
                    "(b:OntologyWorker {request:$id,role:'Financials'}) "
                    "CREATE (a)-[:SENT]->(:OntologyHandoff {fact_id:'test',stage:'test',bytes:0})-[:TO]->(b)",
                    {"id": ident},
                )
                with self.assertRaisesRegex(ValueError, "without MAY_SEND"):
                    report(conn, ident)
