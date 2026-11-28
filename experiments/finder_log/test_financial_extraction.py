import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import relate

from demo import FIXTURE
from financial_extraction import Contract, ContractError, package, run


ORIGINAL = """<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
 <ix:nonNumeric name="dei:EntityRegistrantName">DEMO SUPPLY CO</ix:nonNumeric>
 <xbrli:context id="annual"><xbrli:entity>
 <xbrli:identifier scheme="http://www.sec.gov/CIK">0000000123</xbrli:identifier>
 <xbrli:segment><xbrldi:explicitMember dimension="srt:ProductOrServiceAxis">us-gaap:ServiceMember</xbrldi:explicitMember></xbrli:segment>
 </xbrli:entity><xbrli:period><xbrli:startDate>2023-01-01</xbrli:startDate>
 <xbrli:endDate>2023-12-31</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
 <ix:nonFraction id="actual" contextRef="annual" unitRef="usd"
 name="us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax"
 scale="6" format="ixt:num-dot-decimal">120</ix:nonFraction></html>"""


class FinancialExtractionTest(unittest.TestCase):
    issuer = "DEMO SUPPLY CO"

    def setUp(self):
        self.contract = Contract(package())
        self.target, self.metrics, self.cells = self.contract.prepare(FIXTURE, self.issuer, 2023)
        self.claim = dict(self.target, metric="ServiceRevenue", amount="120")

    def test_precheck_rejects_wrong_issuer_or_forecast_before_extraction(self):
        with TemporaryDirectory() as tmp:
            def must_not_call(*args):
                self.fail("extraction invoked before source passed")
            wrong = FIXTURE.replace("DEMO SUPPLY CO", "OTHER CO")
            forecast = FIXTURE.replace("Year Ended December 31", "Projected Year Ended December 31")
            for snippet in (wrong, forecast):
                receipt = run(Path(tmp) / "graph", snippet, self.issuer, 2023, must_not_call)
                self.assertEqual(receipt["reports"][0]["stage"], "pre_source")

    def test_pre_shacl_blocks_invalid_ontology(self):
        pack = package()
        pack["ontology"] = pack["ontology"].replace('f:rowLabel "Services" ;', "")
        with self.assertRaises(ContractError) as caught:
            Contract(pack).prepare(FIXTURE, self.issuer, 2023)
        self.assertEqual(caught.exception.stage, "pre_shacl")

    def test_controls_and_source_graph_round_trip(self):
        proposals = [
            self.claim,
            dict(self.claim, metric="ProductRevenue", amount="120"),
            dict(self.claim, amount="100"),
            dict(self.claim, amount="120000"),
            dict(self.claim, issuer="OTHER CO"),
            dict(self.claim, fiscalYear=2022),
            dict(self.claim, sourceHash="0" * 64),
            dict(self.claim, modality="Forecast"),
            dict(self.claim, unit="USD"),
            dict(self.claim, amount=120),
        ]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "relate"
            result = run(path, FIXTURE, self.issuer, 2023, lambda *_: (proposals, None))
            stages = [r["stage"] for r in result["reports"]]
            self.assertEqual(stages, ["verified"] + ["source"] * 6 + ["post_shacl"] * 3)
            evidence = result["reports"][0]["evidence"]
            self.assertEqual(FIXTURE[evidence["start"]:evidence["end"]], "120")
            conn = relate.connect(str(path), read_only=True)
            try:
                facts = conn.execute(
                    "MATCH (:ExtractionRun)-[:PROPOSED]->(c:ExtractionClaim)"
                    "-[:ACCEPTED_AS]->(f:VerifiedFinancialFact) "
                    "RETURN c.idx AS idx, f.evidence AS evidence"
                ).fetchall()
                self.assertEqual(len(facts), 1)
                self.assertEqual(json.loads(facts[0]["evidence"]), evidence)
            finally:
                conn.close()

    def test_numeric_zero_period_selection_and_duplicate_rejection(self):
        fixture = FIXTURE.replace("120", "0")
        target, _, cells = self.contract.prepare(fixture, self.issuer, 2023)
        claim = dict(target, metric="ServiceRevenue", amount="0.0")
        self.assertEqual(self.contract.check([claim], target, cells)[0]["stage"], "verified")
        cases = self.contract.check([claim, claim], target, cells)
        self.assertTrue(all(x["issues"] == ["duplicate_verified_cell"] for x in cases))
        target, _, cells = self.contract.prepare(fixture, self.issuer, 2022)
        self.assertEqual(cells["ServiceRevenue"]["raw"], "100")
        self.assertEqual(self.contract.check([dict(target, metric="ServiceRevenue", amount="100")],
                                             target, cells)[0]["stage"], "verified")

    def test_independent_original_filing_gate(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "relate"
            extract = lambda *_: ([self.claim], None)
            good = run(path, FIXTURE, self.issuer, 2023, extract, {"text": ORIGINAL, "cik": "123"})
            self.assertEqual(good["reports"][0]["evidence"]["original"]["fact_id"], "actual")
            different = ORIGINAL.replace(">120</ix:", ">121</ix:")
            bad = run(path, FIXTURE, self.issuer, 2023, extract, {"text": different, "cik": "123"})
            self.assertEqual(bad["reports"], [{"stage": "source", "issues": ["original_amount"]}])
            for bad_original in ({"text": ORIGINAL, "cik": "124"},
                                 {"text": ORIGINAL.replace('scale="6"', 'scale="3"'), "cik": "123"}):
                with self.subTest(original=bad_original):
                    bad = run(path, FIXTURE, self.issuer, 2023, extract, bad_original)
                    self.assertEqual(bad["reports"][0]["stage"], "pre_source")


if __name__ == "__main__":
    unittest.main()
