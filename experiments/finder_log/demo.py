"""Run an offline Financials → Footnotes handoff, with an inspectable Relate store."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from multiprocessing import get_context
import os
from pathlib import Path
import re

import relate

from context import packages, sha, validate_draft, verify
from registry import Registry


FIXTURE = """DEMO SUPPLY CO
Consolidated Statements of Operations
Year Ended December 31
Millions of dollars and shares except per share data\t2023\t2022\t2021
Revenue:
Services\t$\t120\t$\t100\t$\t90
Product sales\t80\t70\t60
"""
RESULT = (
    "MATCH (f:FinancialFact {metric:'Services', year:2023})-[:EVIDENCED_BY]->(p:Passage)"
    "<-[:EVIDENCED_BY]-(g:FinancialFact {metric:'Product sales', year:2023}) "
    "MATCH (:AgentBinding {name:'Financials'})-[:HAS_REVISION]->(r:Revision)"
    "<-[:USING_ONTOLOGY]-(f), (g)-[:USING_ONTOLOGY]->(r) "
    "WHERE f.unit = g.unit "
    "RETURN p.company AS company, p.source_hash AS source_hash, r.seq AS revision, "
    "f.amount AS services, g.amount AS products, f.amount-g.amount AS difference, "
    "f.quote AS services_quote, g.quote AS products_quote, f.unit AS unit"
)


def cell_2023(quote):
    metric, *cells = quote.split("\t")
    offset = 1 if cells[0].strip() == "$" else 0
    raw = cells[offset].strip()
    if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)", raw):
        raise ValueError("missing or invalid first-year amount")
    return metric, int(raw.replace(",", ""))


def extract(passage, envelope):
    pin = envelope["binding"], envelope["revision"], envelope["package_hash"]
    verify(envelope, *pin)
    lines = passage.splitlines()
    if ("Consolidated Statements of Operations" not in lines or not any(
            line.startswith("Millions of dollars and shares except per share data\t2023\t")
            for line in lines)):
        raise ValueError("need the USD millions statement with FY2023 in the first column")
    facts = []
    for name in ("Services", "Product sales"):
        matches = [line for line in lines if line.startswith(name + "\t")]
        if len(matches) != 1:
            raise ValueError(f"expected one revenue line for {name}")
        quote = matches[0]
        _, amount = cell_2023(quote)
        facts.append({"metric": name, "amount": amount, "quote": quote})
    draft = {"status": "supported", "claims": [
        {"kind": "FinancialMetric", "statement": f"{f['metric']} revenue {f['amount']} USD millions",
         "passage": "P1", "quote": f["quote"]} for f in facts
    ]}
    if validate_draft(envelope, {"P1": passage}, draft):
        raise ValueError("evidence failed the Financials ontology contract")
    return os.getpid(), facts


def review(proof, binding):
    verify(binding, binding["binding"], binding["revision"], binding["package_hash"])
    if binding["binding"] != "Footnotes":
        raise ValueError("reviewer binding mismatch")
    for metric, field, quoted in (("Services", "services", "services_quote"),
                                   ("Product sales", "products", "products_quote")):
        actual_metric, amount = cell_2023(proof[quoted])
        if actual_metric != metric or proof[field] != amount:
            raise ValueError("value differs from retained source evidence")
    if proof["difference"] != proof["services"] - proof["products"] or proof["unit"] != "USD million":
        raise ValueError("inconsistent result")
    return os.getpid()


def read_proof(connection):
    rows = connection.execute(RESULT).fetchall()
    if len(rows) != 1:
        raise ValueError("expected a unique graph proof")
    return dict(rows[0])


def seed(registry, packs):
    for name, pack in packs.items():
        registry.change(name, 0, pack)


def publish(registry, passage, facts):
    try:
        registry.conn.execute(
            "CREATE (:Passage {company:$company, source_hash:$hash, excerpt:$excerpt})",
            {"company": passage.splitlines()[0], "hash": sha(passage.encode()), "excerpt": passage},
        )
        for fact in facts:
            registry.conn.execute(
                "MATCH (p:Passage), (:AgentBinding {name:'Financials'})-[:HEAD]->(r:Revision) "
                "CREATE (f:FinancialFact {metric:$metric, amount:$amount, quote:$quote, "
                "year:2023, unit:'USD million'})-[:EVIDENCED_BY]->(p), "
                "(f)-[:USING_ONTOLOGY]->(r)", fact,
            )
        registry.conn.commit()
    except Exception:
        registry.conn.rollback()
        raise
    return read_proof(registry.conn)


def inspect(path):
    connection = relate.connect(str(path), read_only=True)
    try:
        return read_proof(connection)
    finally:
        connection.close()


def explore(path):
    connection = relate.connect(str(path), read_only=True)
    try:
        bindings = connection.execute(
            "MATCH (a:AgentBinding)-[:HEAD]->(r:Revision) "
            "RETURN a.name AS category, r.seq AS head_revision, r.envelope AS context "
            "ORDER BY a.name"
        ).fetchall()
        evidence = connection.execute(
            "MATCH (a:AgentBinding)-[:HAS_REVISION]->(r:Revision)<-[:USING_ONTOLOGY]-(f:FinancialFact)"
            "-[:EVIDENCED_BY]->(p:Passage) "
            "RETURN a.name AS category, r.seq AS revision, f.metric AS metric, "
            "f.amount AS amount, f.unit AS unit, f.quote AS quote, p.source_hash AS source_hash "
            "ORDER BY f.metric"
        ).fetchall()
        return {
            "current_bindings": [
                {"category": row["category"], "head_revision": row["head_revision"],
                 "terms": json.loads(row["context"])["package"]["terms"]}
                for row in bindings
            ],
            "facts_with_ontology_and_source": [dict(row) for row in evidence],
        }
    finally:
        connection.close()


def run(output, passage):
    packs = {p["category"]: p for p in packages()}
    ctx = get_context("spawn")
    memory = Registry(":memory:")
    try:
        seed(memory, packs)
        producer_binding, active = memory.read("Financials")
        assert active
        with ProcessPoolExecutor(max_workers=1, mp_context=ctx) as pool:
            producer_pid, facts = pool.submit(extract, passage, producer_binding).result()
        proof = publish(memory, passage, facts)
        reviewer_binding, active = memory.read("Footnotes")
        assert active
        with ProcessPoolExecutor(max_workers=1, mp_context=ctx) as pool:
            reviewer_pid = pool.submit(review, proof, reviewer_binding).result()
        assert producer_pid != reviewer_pid
    finally:
        memory.close()

    output.mkdir(parents=True)
    store = output / "relate-store"
    persistent = Registry(store)
    try:
        seed(persistent, packs)
        assert publish(persistent, passage, facts) == proof
        persistent.conn.flush()
    finally:
        persistent.close()
    assert inspect(store) == proof
    return {"workers": ["Financials", "Footnotes"], "distinct_worker_processes": True,
            "memory_mode": True, "reopened_store": str(store), **proof}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path)
    mode.add_argument("--inspect", type=Path)
    mode.add_argument("--graph", type=Path, help="show binding, ontology, fact, and evidence links")
    parser.add_argument("--finder", type=Path, help="optional official FinDER Parquet snapshot")
    args = parser.parse_args()
    if args.inspect:
        print(json.dumps(inspect(args.inspect), indent=2))
        return
    if args.graph:
        print(json.dumps(explore(args.graph), indent=2))
        return
    if args.out.exists():
        parser.error("--out must designate a new directory")
    passage = FIXTURE
    if args.finder:
        import pyarrow.parquet as parquet

        from pilot import DATASET_SHA256
        if sha(args.finder.read_bytes()) != DATASET_SHA256:
            parser.error("unexpected dataset snapshot")
        rows = parquet.read_table(args.finder).to_pylist()
        item = next(row for row in rows if row["_id"] == "7520e2d6")
        passage, = item["references"]
    result = run(args.out, passage)
    assert result["difference"] == (9948 if args.finder else 40)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
