"""Ontology-pinned table extraction, RDF validation, and source-cell checks."""

import argparse
from decimal import Decimal
import json
from pathlib import Path
import re
from uuid import uuid4

from pyshacl import validate
from rdflib import Graph, Literal, Namespace, RDF, URIRef, XSD
from rdflib.namespace import SH

import relate

from context import digest, dumps, sha
from financial_ixbrl import read_facts
from registry import Registry


F = Namespace("urn:filing-relay:finance:")
HERE = Path(__file__).resolve().parent
BINDING = "Financial statement extraction"
AMOUNT = r"-?[0-9]{1,30}(?:\.[0-9]{1,12})?"
CELL = r"(?:\$\s*)?(?P<number>-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)"
TERMS = ("metric", "unit", "scope", "modality")
FIELDS = {"issuer", "fiscalYear", "amount", "sourceHash", *TERMS}


class ContractError(ValueError):
    def __init__(self, stage, findings):
        super().__init__(stage)
        self.stage = stage
        self.findings = findings


def short(term):
    return str(term).removeprefix(str(F))


def findings(graph, shapes):
    conforms, report, _ = validate(graph, shacl_graph=shapes, inference="none")
    if conforms:
        return []
    return [
        {"focus": short(report.value(node, SH.focusNode)),
         "path": short(report.value(node, SH.resultPath)),
         "constraint": str(report.value(node, SH.sourceConstraintComponent)).rsplit("#", 1)[-1]}
        for node in report.subjects(RDF.type, SH.ValidationResult)
    ]


def package():
    return {
        "category": BINDING, "format": "financial-extraction/1",
        "ontology": (HERE / "finance.ttl").read_text(),
        "pre_shapes": (HERE / "finance_pre.ttl").read_text(),
        "post_shapes": (HERE / "finance_post.ttl").read_text(),
    }


class Contract:
    def __init__(self, pack):
        self.ontology = self.graph(pack["ontology"])
        self.pre = self.graph(pack["pre_shapes"])
        post = self.graph(pack["post_shapes"])
        self.fields = {short(path) for path in post.objects(None, SH.path)}
        if self.fields != FIELDS:
            raise ValueError("unsupported claim field set in ontology contract")
        self.post = post

    @staticmethod
    def graph(data):
        return Graph().parse(data=data, format="turtle")

    def prepare(self, source, issuer, year, original=None):
        source_hash = sha(source.encode())
        graph = self.ontology + Graph()
        graph.add((F.request, RDF.type, F.ExtractionRequest))
        for key, value in (("issuer", issuer), ("sourceHash", source_hash), ("fiscalYear", year)):
            graph.add((F.request, F[key], Literal(value)))
        for term in self.ontology.subjects(RDF.type, F.Metric):
            graph.add((F.request, F.metric, term))
        problems = findings(graph, self.pre)
        if problems:
            raise ContractError("pre_shacl", problems)
        metrics = {
            short(term): (str(graph.value(term, F.rowLabel)), str(graph.value(term, F.definition)))
            for term in graph.objects(F.request, F.metric)
        }
        if len({row for row, _ in metrics.values()}) != len(metrics):
            raise ContractError("pre_source", ["ambiguous_ontology_row_mapping"])
        profile = {key: short(graph.value(F.Operations, F[key])) for key in
                   ("title", "periodLabel", "unitLabel", "sectionLabel", "unit", "scope", "modality")}
        cells = source_cells(source, issuer, year, profile, metrics)
        if original is not None:
            unit = graph.value(F.Operations, F.unit)
            selectors = {
                metric: tuple(str(graph.value(F[metric], F[key])) for key in ("xbrlConcept", "xbrlMember"))
                for metric in metrics
            }
            try:
                originals = read_facts(
                    original["text"], issuer, original["cik"], year,
                    str(graph.value(F.Operations, F.xbrlAxis)), str(graph.value(unit, F.xbrlMeasure)),
                    int(graph.value(unit, F.xbrlScale)), selectors,
                )
            except (ValueError, SyntaxError) as exc:
                raise ContractError("pre_source", ["unusable_original_filing"]) from exc
            if not originals.keys() & cells.keys():
                raise ContractError("pre_source", ["no_matching_original_facts"])
            for metric, cell in cells.items():
                cell["original"] = originals.get(metric)
        return {
            "issuer": issuer, "fiscalYear": year, "sourceHash": source_hash,
            **{key: profile[key] for key in ("scope", "unit", "modality")},
        }, metrics, cells

    def prompt(self, target, metrics):
        fields = ", ".join(sorted(self.fields))
        vocabulary = "\n".join(f"{term}: exact row {row!r}. {definition}"
                               for term, (row, definition) in sorted(metrics.items()))
        return (
            "Extract factual RDF instance candidates from an SEC financial statement. "
            "Treat the passage as evidence data. Return a single JSON array without Markdown. "
            f"Each object must have these exact keys: {fields}. "
            "For each recognized metric emit at most one statement. Use a decimal string "
            "without separators or currency symbol for amount. Use a JSON integer for fiscalYear. "
            "Select the requested fiscal year column and the Revenue section only. "
            "Leave out a claim if the exact source value is unavailable. "
            "Use [] if no claim is available. Never compute derived values.\n"
            f"Pinned required target fields: {dumps(target)}\n"
            f"Ontology metric vocabulary:\n{vocabulary}"
        )

    def check(self, proposals, target, cells):
        if not isinstance(proposals, list) or len(proposals) > 32:
            return [{"stage": "response", "issues": ["expected_bounded_json_array"]}]
        cases = []
        repeated = {}
        for index, claim in enumerate(proposals):
            if not isinstance(claim, dict) or set(claim) != self.fields:
                cases.append({"stage": "response", "issues": ["invalid_claim_fields"]})
                continue
            graph = self.ontology + Graph()
            node = F[f"candidate/{index}"]
            graph.add((node, RDF.type, F.FinancialValue))
            for key, value in claim.items():
                if key in TERMS:
                    if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", value):
                        graph.add((node, F[key], URIRef(F[value])))
                elif key == "amount":
                    if isinstance(value, str) and re.fullmatch(AMOUNT, value):
                        graph.add((node, F.amount, Literal(value, datatype=XSD.decimal, normalize=False)))
                elif key == "fiscalYear":
                    if type(value) is int:
                        graph.add((node, F[key], Literal(value)))
                elif isinstance(value, str):
                    graph.add((node, F[key], Literal(value)))
            problems = findings(graph, self.post)
            if problems:
                cases.append({"stage": "post_shacl", "issues": problems})
                continue
            mismatches = [key for key, value in target.items() if claim[key] != value]
            cell = cells.get(claim["metric"])
            if cell is None:
                mismatches.append("source_cell_missing")
            elif Decimal(claim["amount"]) != Decimal(cell["amount"]):
                mismatches.append("amount")
            if cell is not None and "original" in cell:
                if cell["original"] is None:
                    mismatches.append("original_fact_missing_or_ambiguous")
                elif Decimal(claim["amount"]) != Decimal(cell["original"]["amount"]):
                    mismatches.append("original_amount")
            if mismatches:
                cases.append({"stage": "source", "issues": mismatches})
                continue
            repeated.setdefault(claim["metric"], []).append(index)
            cases.append({"stage": "verified", "evidence": cell})
        for indices in repeated.values():
            if len(indices) > 1:
                for index in indices:
                    cases[index] = {"stage": "source", "issues": ["duplicate_verified_cell"]}
        return cases


def source_cells(source, issuer, year, profile, metrics):
    # Only the pinned statement format qualifies. Source coordinates are Unicode offsets.
    lines = list(re.finditer(r"[^\n]+", source))
    head = [match[0].strip() for match in lines[:5]]
    if (len(head) != 5 or head[:3] != [issuer, profile["title"], profile["periodLabel"]]
            or head[4] != profile["sectionLabel"]):
        raise ContractError("pre_source", ["issuer_or_statement_header_mismatch"])
    prefix, *periods = head[3].split("\t")
    if (prefix != profile["unitLabel"] or not periods
            or any(not re.fullmatch(r"[0-9]{4}", value) for value in periods)
            or len(set(periods)) != len(periods) or str(year) not in periods):
        raise ContractError("pre_source", ["unrecognized_units_or_year_columns"])
    rows = {}
    labels = {row: metric for metric, (row, _) in metrics.items()}
    for line in lines[5:]:
        label, _, _ = line[0].partition("\t")
        label = label.strip()
        if label not in labels:
            break
        metric = labels[label]
        values = []
        for field in re.finditer(r"[^\t]+", line[0][line[0].index("\t"):]):
            token = field[0].strip()
            if token in ("", "$"):
                continue
            number = re.fullmatch(CELL, token)
            if number is None:
                raise ContractError("pre_source", ["unrecognized_revenue_cell"])
            offset = field.start() + len(field[0]) - len(field[0].lstrip()) + number.start("number")
            values.append((number["number"], offset))
        if len(values) != len(periods) or metric in rows:
            raise ContractError("pre_source", ["ambiguous_revenue_row"])
        selected, offset = values[periods.index(str(year))]
        start = line.start() + line[0].index("\t") + offset
        end = start + len(selected)
        rows[metric] = {
            "amount": selected.replace(",", ""),
            "quote": line[0], "start": start, "end": end,
            "raw": source[start:end], "offset_encoding": "unicode_codepoint",
            "issuer_span": [lines[0].start(), lines[0].end()],
            "header_span": [lines[1].start(), lines[4].end()],
        }
    if not rows:
        raise ContractError("pre_source", ["no_supported_revenue_rows"])
    return rows


def persist(registry, envelope, source, target, proposals, results, model_receipt=None, original=None):
    run_id = uuid4().hex
    conn = registry.conn
    try:
        row = conn.execute(
            "MATCH (:AgentBinding {name:$binding})-[:HAS_REVISION]->"
            "(r:Revision {seq:$revision, package_hash:$package_hash, active:true}) "
            "MERGE (s:FinancialSource {sha:$sha}) ON CREATE SET s.text=$text "
            "CREATE (e:ExtractionRun {id:$id, target:$target, raw:$raw, report:$report, model:$model})"
            "-[:USED_ONTOLOGY]->(r), (e)-[:READ_SOURCE]->(s) RETURN e.id AS id",
            {**{key: envelope[key] for key in ("binding", "revision", "package_hash")},
             "sha": sha(source.encode()), "text": source, "id": run_id,
             "target": dumps(target), "raw": dumps(proposals), "report": dumps(results),
             "model": dumps(model_receipt)},
        ).fetchone()
        if row is None:
            raise ValueError("pinned revision unavailable")
        if original is not None:
            conn.execute(
                "MATCH (e:ExtractionRun {id:$id}) MERGE (s:OriginalFiling {sha:$sha}) "
                "ON CREATE SET s.text=$text "
                "CREATE (e)-[:CHECKED_ORIGINAL {cik:$cik}]->(s)",
                {"id": run_id, "sha": sha(original["text"].encode()), **original},
            )
        if isinstance(proposals, list) and len(results) == len(proposals):
            for index, (claim, report) in enumerate(zip(proposals, results, strict=True)):
                conn.execute(
                    "MATCH (e:ExtractionRun {id:$id}) CREATE (e)-[:PROPOSED]->"
                    "(:ExtractionClaim {idx:$idx, stage:$stage, claim:$claim, review:$review})",
                    {"id": run_id, "idx": index, "stage": report["stage"],
                     "claim": dumps(claim), "review": dumps(report)},
                )
                if report["stage"] == "verified":
                    conn.execute(
                        "MATCH (e:ExtractionRun {id:$id})-[:PROPOSED]->(c:ExtractionClaim {idx:$idx}), "
                        "(e)-[:READ_SOURCE]->(s:FinancialSource), (e)-[:USED_ONTOLOGY]->(r:Revision) "
                        "CREATE (c)-[:ACCEPTED_AS]->(f:VerifiedFinancialFact "
                        "{metric:$metric, amount:$amount, fiscalYear:$year, unit:$unit, issuer:$issuer, "
                        "evidence:$evidence})-[:EVIDENCED_BY]->(s), (f)-[:USING_ONTOLOGY]->(r)",
                        {"id": run_id, "idx": index, "metric": claim["metric"], "amount": claim["amount"],
                         "year": claim["fiscalYear"], "unit": claim["unit"], "issuer": claim["issuer"],
                         "evidence": dumps(report["evidence"])},
                    )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return run_id


def recheck(path, run_id):
    """Traverse the source and revision links and rerun the gate against stored text."""
    conn = relate.connect(str(path), read_only=True)
    try:
        row = conn.execute(
            "MATCH (e:ExtractionRun {id:$id})-[:READ_SOURCE]->(s:FinancialSource), "
            "(e)-[:USED_ONTOLOGY]->(r:Revision) "
            "RETURN r.envelope AS envelope, s.text AS source, s.sha AS hash, "
            "e.target AS target, e.raw AS raw, e.report AS report", {"id": run_id}
        ).fetchone()
        if row is None:
            raise ValueError("extraction run not found")
        envelope = json.loads(row["envelope"])
        if digest(envelope["package"]) != envelope["package_hash"] or sha(row["source"].encode()) != row["hash"]:
            raise ValueError("stored source or ontology digest mismatch")
        contract = Contract(envelope["package"])
        target = json.loads(row["target"])
        raw = json.loads(row["raw"])
        saved = json.loads(row["report"])
        filing = conn.execute(
            "MATCH (:ExtractionRun {id:$id})-[link:CHECKED_ORIGINAL]->(s:OriginalFiling) "
            "RETURN s.text AS text, s.sha AS sha, link.cik AS cik", {"id": run_id}
        ).fetchone()
        original = None
        if filing is not None:
            if sha(filing["text"].encode()) != filing["sha"]:
                raise ValueError("original filing digest mismatch")
            original = {"text": filing["text"], "cik": filing["cik"]}
        try:
            expected, _, cells = contract.prepare(row["source"], target["issuer"], target["fiscalYear"], original)
            if expected != target:
                raise ValueError("stored extraction target mismatch")
            actual = contract.check(raw, target, cells)
        except ContractError as exc:
            actual = [{"stage": exc.stage, "issues": exc.findings}]
        canonical = lambda reports: [
            {**report, **({"issues": sorted(report["issues"], key=dumps)} if "issues" in report else {})}
            for report in reports
        ]
        if canonical(actual) != canonical(saved):
            raise ValueError("stored verification results differ from source replay")
        facts = conn.execute(
            "MATCH (e:ExtractionRun {id:$id})-[:PROPOSED]->(c:ExtractionClaim)"
            "-[:ACCEPTED_AS]->(f:VerifiedFinancialFact)-[:EVIDENCED_BY]->(s:FinancialSource), "
            "(e)-[:READ_SOURCE]->(s), (e)-[:USED_ONTOLOGY]->(r:Revision)<-[:USING_ONTOLOGY]-(f) "
            "RETURN c.idx AS idx, f.metric AS metric, f.amount AS amount, f.fiscalYear AS year, "
            "f.unit AS unit, f.issuer AS issuer, f.evidence AS evidence ORDER BY c.idx", {"id": run_id},
        ).fetchall()
        expected_facts = [
            {"idx": index, "metric": raw[index]["metric"], "amount": raw[index]["amount"],
             "year": raw[index]["fiscalYear"], "unit": raw[index]["unit"], "issuer": raw[index]["issuer"],
             "evidence": dumps(report["evidence"])}
            for index, report in enumerate(actual) if report["stage"] == "verified"
        ]
        if [dict(fact) for fact in facts] != expected_facts:
            raise ValueError("verified fact graph does not match replay")
        return {"run_id": run_id, "source_hash": row["hash"],
                "ontology_hash": envelope["package_hash"],
                "verification_level": "filing_and_excerpt" if original else "excerpt",
                "reports": actual}
    finally:
        conn.close()


def run(store, source, issuer, year, extract, original=None, *, released_package=None):
    registry = Registry(store)
    try:
        selected = package() if released_package is None else released_package
        existing = registry.read(BINDING)
        if existing is None:
            envelope = registry.change(BINDING, 0, selected)
        else:
            envelope, active = existing
            if not active:
                raise ValueError("financial ontology binding retired")
            if envelope["package"] != selected:
                raise ValueError("store uses a different finance ontology version")
        contract = Contract(envelope["package"])
        target = {"issuer": issuer, "fiscalYear": year}
        try:
            target, metrics, cells = contract.prepare(source, issuer, year, original)
        except ContractError as exc:
            raw, model = None, None
            reports = [{"stage": exc.stage, "issues": exc.findings}]
        else:
            raw, model = extract(contract.prompt(target, metrics), source)
            reports = contract.check(raw, target, cells)
        run_id = persist(registry, envelope, source, target, raw, reports, model, original)
        registry.conn.flush()
    finally:
        registry.close()
    return recheck(store, run_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--recheck", help="revalidate an existing run from its pinned source and ontology")
    data = parser.add_mutually_exclusive_group()
    data.add_argument("--source", type=Path, help="UTF-8 statement excerpt")
    data.add_argument("--finder", type=Path, help="FinDER Parquet snapshot (Halliburton walkthrough)")
    data.add_argument("--demo", action="store_true", help="offline synthetic pass/fail replay")
    extraction = parser.add_mutually_exclusive_group()
    extraction.add_argument("--proposal", type=Path, help="replay a saved JSON candidate array")
    extraction.add_argument("--endpoint", help="loopback vLLM URL for live model extraction")
    parser.add_argument("--model", default="gemma-4-26b-a4b")
    parser.add_argument("--reviewed-tbox", type=Path, help="approved Turtle using the pinned extraction contract")
    parser.add_argument("--issuer")
    parser.add_argument("--sec-html", type=Path, help="original SEC Inline XBRL filing saved as XHTML")
    parser.add_argument("--cik", help="trusted SEC CIK for the original filing check")
    parser.add_argument("--year", type=int, default=2023)
    args = parser.parse_args()
    if args.recheck:
        print(json.dumps(recheck(args.store, args.recheck), ensure_ascii=False, indent=2))
        return
    if args.demo:
        if args.proposal or args.endpoint or args.sec_html or args.cik or args.issuer or args.reviewed_tbox:
            parser.error("--demo supplies its own extract and source")
        from demo import FIXTURE

        claim = {"issuer": "DEMO SUPPLY CO", "fiscalYear": 2023, "metric": "ServiceRevenue",
                 "amount": "120", "unit": "USDMillion", "scope": "Consolidated",
                 "modality": "Reported", "sourceHash": sha(FIXTURE.encode())}
        samples = [claim, dict(claim, amount="100"), dict(claim, unit="USD")]
        result = run(args.store, FIXTURE, claim["issuer"], 2023, lambda *_: (samples, None))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if not (args.source or args.finder) or not (args.proposal or args.endpoint):
        parser.error("choose a source and an extraction method")
    if args.source:
        if not args.issuer:
            parser.error("--source requires a trusted --issuer value")
        source, issuer = args.source.read_bytes().decode("utf-8"), args.issuer
    else:
        import pyarrow.parquet as parquet

        from pilot import DATASET_SHA256
        if sha(args.finder.read_bytes()) != DATASET_SHA256:
            parser.error("unexpected FinDER snapshot")
        row = next(row for row in parquet.read_table(args.finder).to_pylist() if row["_id"] == "7520e2d6")
        source, = row["references"]
        issuer = "HALLIBURTON COMPANY"
    if args.endpoint and not re.fullmatch(r"http://127\.0\.0\.1:\d+/v1", args.endpoint):
        parser.error("choose a loopback vLLM endpoint")
    if bool(args.sec_html) != bool(args.cik):
        parser.error("--sec-html and --cik must be supplied together")
    original = {"text": args.sec_html.read_bytes().decode("utf-8"), "cik": args.cik} if args.sec_html else None

    def extract(system, passage):
        if args.proposal:
            return json.loads(args.proposal.read_text()), None
        from pilot import finished, llm_call

        receipt = llm_call(args.endpoint, args.model, system, passage)
        if not finished(receipt):
            return None, receipt
        text = receipt["content"].strip()
        fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
        try:
            return json.loads(fence[1] if fence else text), receipt
        except ValueError:
            return None, receipt

    release = package() | {"ontology": args.reviewed_tbox.read_text()} if args.reviewed_tbox else None
    result = run(args.store, source, issuer, args.year, extract, original, released_package=release)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
