"""Test source-scoped routing, actual tool paths, and persistent pinned reads."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import relate

from context import dumps
from ontology_routing import execute, plan_question
from ontology_scenarios import cases, scenario_packet
from ontology_tools import FactTools, install
from registry import Registry


class OntologyRoutingTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "graph"
        self.registry = Registry(self.path)
        self.addCleanup(lambda: self.registry.close())
        self.package, self.records = scenario_packet()
        self.snapshot = install(self.registry, self.package, self.records, "synthetic")

    def test_alias_and_decimal_comparison(self):
        task = cases()["two-categories"]
        result = execute(self.registry, self.snapshot, task)
        star = execute(self.registry, self.snapshot, task, "star")
        self.assertEqual(result["workers"], ["Financials", "Footnotes"])
        self.assertEqual(len(star["workers"]), 8)
        self.assertEqual(result["requirements"], star["requirements"])
        self.assertEqual(result["calculation"]["value"], "20")
        self.assertEqual(result["tool_calls"], 6)
        self.assertEqual(result["status"], "complete")

    def test_event_binding_and_actual_trace_after_reopen(self):
        task = cases()["dependent-three-categories"]
        result = execute(self.registry, self.snapshot, task)
        star = execute(self.registry, self.snapshot, task, "star")
        self.assertEqual(result["requirements"]["charge"]["fact"]["value"], "4")
        self.assertEqual(result["requirements"]["event"]["fact"]["value"], "pending")
        self.assertEqual(result["tool_calls"], 6)
        self.assertIn(("Legal", "Risk"), result["observed_edges"])
        self.assertNotIn(("Legal", "Risk"), star["observed_edges"])
        self.assertIn(("Assembler", "Risk"), star["observed_edges"])
        self.assertEqual(result["requirements"], star["requirements"])
        self.assertEqual((len(star["handoffs"]), len(result["handoffs"])), (7, 5))
        self.registry.conn.flush()
        self.registry.close()
        self.registry = Registry(self.path)
        conn = relate.connect(str(self.path), read_only=True)
        try:
            rows = conn.execute(
                "MATCH (:OntologyRequest {id:$id})-[:REQUIRES]->(n:OntologyTaskNeed)"
                "<-[:FULFILLS]-(:OntologyStep)-[:OBSERVED_CALL]->(:EvidenceToolCall)-[:INVOKES]->(t:EvidenceTool) "
                "RETURN n.id AS need,t.name AS tool", {"id": result["request_id"]},
            ).fetchall()
            self.assertEqual(len(rows), 6)
            self.assertEqual({row["tool"] for row in rows}, {"find_facts", "resolve_evidence"})
            parents = conn.execute(
                "MATCH (:OntologyStep {request:$id,id:'event'})-[:NEXT]->(p:OntologyStep) "
                "RETURN p.id AS id ORDER BY p.id", {"id": result["request_id"]},
            ).fetchall()
            self.assertEqual([row["id"] for row in parents], ["charge", "risk"])
        finally:
            conn.close()

    def test_missing_and_wrong_scope_hold_without_unsupported_fact(self):
        for name in ("missing-bridge", "wrong-scope"):
            with self.subTest(name=name):
                result = execute(self.registry, self.snapshot, cases()[name])
                self.assertEqual(result["status"], "held")
                self.assertEqual(result["tool_calls"], 1)
                self.assertFalse(result["observed_edges"])
                self.assertTrue(all("fact" not in item for item in result["requirements"].values()))

    def test_ambiguous_fact_and_snapshot_scope(self):
        conflicting = self.records[0] | {"value": "121"}
        other = install(self.registry, self.package, [*self.records, conflicting], "synthetic")
        task = cases()["one-category"]
        ambiguous = execute(self.registry, other, task)
        self.assertEqual(ambiguous["requirements"]["current"]["status"], "ambiguous_fact")
        old = execute(self.registry, self.snapshot, task)["requirements"]["current"]["fact"]
        self.assertEqual(old["value"], "120")
        self.assertEqual(FactTools(self.registry.conn, self.snapshot).resolve_evidence(
            old["fact_id"], old["concept"], old["issuer"], old["period"], "NorthSegment", ""),
            {"status": "not_found"})
        empty = install(self.registry, self.package, self.records[1:], "synthetic")
        self.assertEqual(FactTools(self.registry.conn, empty).resolve_evidence(
            old["fact_id"], old["concept"], old["issuer"], old["period"], old["scope"], ""),
            {"status": "not_found"})

    def test_cycle_cannot_run_any_tools(self):
        task = cases()["dependent-three-categories"]
        task["needs"][-1]["subject_from"] = "risk"
        with self.assertRaisesRegex(ValueError, "cyclic"):
            execute(self.registry, self.snapshot, task)

    def test_model_plan_remains_inside_caller_bound_period(self):
        def receipt(period):
            return {"content": dumps({"needs": [{"id": "s", "concept": "ServiceRevenue", "period": period}]}),
                    "finish_reason": "stop"}

        with patch("pilot.llm_call", return_value=receipt(2022)):
            with self.assertRaisesRegex(ValueError, "outside"):
                plan_question(self.registry.conn, self.snapshot, "service revenue", "DEMO SUPPLY CO", [2023],
                              "Consolidated", endpoint="http://127.0.0.1:8000/v1", model="fixture")
        with patch("pilot.llm_call", return_value=receipt(2023)):
            plan, trace = plan_question(self.registry.conn, self.snapshot, "service revenue", "DEMO SUPPLY CO",
                                        [2023], "Consolidated", endpoint="http://127.0.0.1:8000/v1", model="fixture")
        result = execute(self.registry, self.snapshot, plan, model_receipt=trace)
        self.assertEqual(result["requirements"]["s"]["fact"]["value"], "120")
        found = self.registry.conn.execute(
            "MATCH (:OntologyRequest {id:$id})-[:PLANNED_BY]->(t:OntologyPlannerCall) "
            "RETURN t.hash AS hash", {"id": result["request_id"]},
        ).fetchone()
        self.assertIsNotNone(found)


if __name__ == "__main__":
    unittest.main()
