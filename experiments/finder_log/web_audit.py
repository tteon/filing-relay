"""Inspect or export one completed Filing Relay review from its Relate graph."""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import relate

from context import sha
from web_demo import FACT_QUERY, read_run


LIVE_STORE = Path("web-demo-store")
SAMPLE_STORE = Path(__file__).with_name("remediation-audit.rl")
REVIEW = (
    "MATCH (q:OntologyRequest {id:$id})-[:HAS_DEMO_REVIEW]->(r:WebDemoReview) "
    "RETURN r.payload AS payload"
)
LATEST = (
    "MATCH (q:OntologyRequest)-[:HAS_DEMO_REVIEW]->(r:WebDemoReview) "
    "RETURN q.id AS id ORDER BY coalesce(r.completed_unix_ns, 0) DESC, id(r) DESC LIMIT 1"
)
PERMITTED = (
    "MATCH (a:OntologyWorker {request:$id})-[:MAY_SEND]->(b:OntologyWorker {request:$id}) "
    "RETURN DISTINCT a.role AS sender, b.role AS receiver ORDER BY sender, receiver"
)
OBSERVED = (
    "MATCH (a:OntologyWorker {request:$id})-[:SENT]->(h:OntologyHandoff)-[:TO]->"
    "(b:OntologyWorker {request:$id}) "
    "RETURN a.role AS sender, b.role AS receiver, h.fact_id AS fact_id, h.stage AS stage, h.bytes AS bytes "
    "ORDER BY sender, receiver, stage, fact_id, bytes"
)
DEPENDENCY = """
MATCH (:OntologyRequest {id:$id})-[:REQUIRES]->(n:OntologyTaskNeed {id:'charge'})
      -[:REQUIRES]->(p:OntologyTaskNeed)
MATCH (l:OntologyStep {request:$id})-[:FULFILLS]->(p),
      (f:OntologyStep {request:$id})-[:FULFILLS]->(n),
      (l)-[:RETURNED]->(event:QueryableFact)<-[:READ_INPUT]-(f),
      (f)-[:RETURNED]->(amount:QueryableFact)-[:EVIDENCED_BY]->(e:EvidenceSlice)
RETURN event.binding AS proceeding_id, amount.value AS amount, amount.unit AS unit, e.payload AS evidence
"""


def rows(conn, query, params=None):
    return [dict(row) for row in conn.execute(query, params or {}).fetchall()]


def report(conn, run_id=None):
    if run_id is None:
        latest = conn.execute(LATEST).fetchone()
        if latest is None:
            raise ValueError("No completed review. Recheck a case in ./run-demo.sh --web first.")
        run_id = latest["id"]
    params = {"id": run_id}
    receipt = conn.execute(REVIEW, params).fetchone()
    if receipt is None:
        raise ValueError(f"Completed review {run_id} not found.")
    review = json.loads(receipt["payload"])
    if sha(review["shapes"].encode()) != review["shapes_sha256"]:
        raise ValueError(f"Shape digest mismatch for {run_id}.")
    permitted = rows(conn, PERMITTED, params)
    observed = rows(conn, OBSERVED, params)
    permitted_pairs = {(row["sender"], row["receiver"]) for row in permitted}
    observed_counts = Counter((row["sender"], row["receiver"]) for row in observed)
    if observed_counts.keys() - permitted_pairs:
        raise ValueError(f"Run {run_id} contains an observed handoff without MAY_SEND authorization.")
    for row in permitted:
        row["observed"] = observed_counts[row["sender"], row["receiver"]]
    facts = rows(conn, FACT_QUERY, params)
    dependency = rows(conn, DEPENDENCY, params)
    for row in [*facts, *dependency]:
        row["evidence"] = json.loads(row["evidence"])
    if review["scenario"] == "route" and len(dependency) != 1:
        raise ValueError(f"Run {run_id} has no unique proceeding-to-accrual evidence path.")
    return {"run_id": run_id, "answer": review["answer"], "gate": review["gate"], "permitted": permitted,
            "observed": observed, "cited_facts": facts, "proceeding_accrual": dependency}


ROOTS = (
    "MATCH (n:OntologyRequest {id:$id}) RETURN id(n) AS id",
    "MATCH (n:WebReviewRequest {id:$id}) RETURN id(n) AS id",
    "MATCH (n:OntologyStep {request:$id}) RETURN id(n) AS id",
    "MATCH (:OntologyRequest {id:$id})-[:USES_POLICY]->(:Revision)<-[:HAS_REVISION]-(n:AgentBinding) "
    "RETURN id(n) AS id",
)
RUN_EDGES = (
    "HAS_DEMO_REVIEW", "PINNED_SNAPSHOT", "PINNED_RELEASE", "USES_POLICY", "HAS_PLAN", "PLANNED_BY",
    "HAS_WORKER", "MAY_SEND", "OBSERVED", "SENT", "TO", "REQUIRES", "REQUIRES_CONCEPT", "OWNED_BY",
    "FULFILLS", "CAN_USE", "OBSERVED_CALL", "INVOKES", "RETURNED", "NEXT", "READ_INPUT", "PRODUCED",
    "CITES", "USES_RELEASE", "DEFINES", "INCLUDES", "INSTANCE_OF", "EVIDENCED_BY", "REVIEWS",
    "HAS_INTERVENTION", "HAS_EXECUTION",
)


def graph_for_run(conn, run_id):
    visited = set()
    frontier = {row["id"] for query in ROOTS for row in rows(conn, query, {"id": run_id})}
    while frontier:
        visited.update(frontier)
        next_rows = rows(conn, "MATCH (a)-[r]->(b) WHERE id(a) IN $ids AND type(r) IN $kinds "
                         "RETURN DISTINCT id(b) AS id", {"ids": sorted(frontier), "kinds": list(RUN_EDGES)})
        frontier = {row["id"] for row in next_rows} - visited
    params = {"ids": sorted(visited)}
    nodes = rows(conn, "MATCH (n) WHERE id(n) IN $ids RETURN id(n) AS id, labels(n) AS labels, "
                 "properties(n) AS props ORDER BY id", params)
    edges = rows(conn, "MATCH (a)-[r]->(b) WHERE id(a) IN $ids AND id(b) IN $ids "
                 "RETURN id(a) AS source, id(b) AS target, type(r) AS kind, properties(r) AS props", params)
    return nodes, edges


def token(name):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
        raise ValueError(f"Unsupported graph identifier {name!r}.")
    return name


def export(source, destination, expected):
    if destination.suffix != ".rl" or destination.exists():
        raise ValueError("Choose a new .rl destination.")
    nodes, edges = graph_for_run(source, expected["run_id"])
    with TemporaryDirectory(prefix=".filing-relay-export-", dir=destination.parent) as folder:
        temporary = Path(folder) / "review.rl"
        with closing(relate.connect(str(temporary))) as conn:
            conn.autocommit = False
            identifiers = {}
            for row in nodes:
                labels = "".join(f":{token(label)}" for label in row["labels"])
                created = conn.execute(f"CREATE (n{labels}) SET n = $props RETURN id(n) AS id",
                                       {"props": row["props"]}).fetchone()
                identifiers[row["id"]] = created["id"]
            for row in edges:
                conn.execute("MATCH (a), (b) WHERE id(a) = $source AND id(b) = $target "
                             f"CREATE (a)-[r:{token(row['kind'])}]->(b) SET r = $props",
                             {"source": identifiers[row["source"]], "target": identifiers[row["target"]],
                              "props": row["props"]})
            conn.commit()
            conn.flush()
        with closing(relate.connect(str(temporary), read_only=True)) as conn:
            if report(conn, expected["run_id"]) != expected:
                raise ValueError("Reopened .rl audit differs from the original run.")
        if read_run(temporary, expected["run_id"]) is None:
            raise ValueError("Reopened .rl review is missing.")
        destination.hardlink_to(temporary)


def display(result):
    print(f"Run {result['run_id']}  ·  {result['gate']['detail']}")
    print(result["answer"])
    print("\nMAY_SEND authorization and observed transfers")
    for row in result["permitted"]:
        print(f"  {row['sender']} → {row['receiver']}  |  allowed  |  {row['observed']} observed")
    print(f"  {len(result['observed'])} observed transfers; all paths authorized.")
    print("\nSource evidence")
    for item in result["proceeding_accrual"]:
        proof = item["evidence"]
        print(f"  {item['proceeding_id']} → ${item['amount']} million → {proof['section']}")
        print(f"  {proof['quote']}")
    for fact in result["cited_facts"]:
        proof = fact["evidence"]
        print(f"  {fact['concept']} · {fact['value']} {fact['unit']} · {proof['section']}")
        print(f"  {proof.get('url', proof['source_sha'])}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", nargs="?")
    parser.add_argument("--store", type=Path)
    parser.add_argument("--export", type=Path, metavar="REVIEW.rl")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    store = args.store or (LIVE_STORE if args.run_id or LIVE_STORE.exists() else SAMPLE_STORE)
    try:
        with closing(relate.connect(str(store), read_only=True)) as conn:
            result = report(conn, args.run_id)
            if args.export:
                export(conn, args.export, result)
    except (ValueError, OSError, relate.Error) as error:
        parser.exit(1, f"Audit failed: {error}\n")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"Relate store: {store}")
        display(result)
        if args.export:
            print(f"\nReopened and verified {args.export}")


if __name__ == "__main__":
    main()
