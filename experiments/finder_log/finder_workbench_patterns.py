"""Project audited FinDER results and replay evidence routing for the browser."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

import pyarrow.parquet as parquet

from communication_matrix import Workers
from finder_link_prepare import excerpt, role_for
from finder_pattern_replay import distances
from pilot import DATASET_SHA256
from topologies import PATTERNS, ROLES, compile_edges


ROOT = Path(__file__).resolve().parent
EVIDENCE = ROOT / "evidence"
DESTINATION = ROOT / "workbench-mock/src/pattern-evidence.json"
ARCHIVES = {
    "sweep": "finder-full-results-20261126.json",
    "audit": "finder-full-independent-20261126.json",
    "numeric": "finder-full-original-numeric-20261126.json",
}


def project(dataset):
    if sha256(dataset.read_bytes()).hexdigest() != DATASET_SHA256:
        raise ValueError("Unexpected FinDER dataset snapshot")
    raw = {key: (EVIDENCE / path).read_bytes() for key, path in ARCHIVES.items()}
    sweep, audit, numeric = (json.loads(raw[name]) for name in ARCHIVES)
    if sweep["pin"]["dataset"] != DATASET_SHA256 or set(audit["routes"]) != set(PATTERNS):
        raise ValueError("The archived sweep does not match the dataset or topology registry")
    summaries = {}
    for pattern in PATTERNS:
        overall, multiple = sweep["arms"][pattern], sweep["strata"][f"multi/{pattern}"]
        route, source = audit["routes"][pattern], numeric["arms"][pattern]
        if route["executions"] != overall["questions"] or route["actual_messages"] != overall["actual_messages"]:
            raise ValueError(f"Archived counts disagree for {pattern}")
        summaries[pattern] = {
            "pass": overall["strict"], "total": overall["questions"],
            "multiPass": multiple["strict"], "multiTotal": multiple["questions"],
            "sourcePass": source["value_and_refs"], "sourceTotal": source["questions"],
            "messages": route["actual_messages"], "bytes": route["actual_wire_bytes"],
            "scheduled": route["scheduled_role_wave_slots"],
        }

    cases = []
    wanted = {case["id"] for case in numeric["cases"]}
    with closing(parquet.ParquetFile(dataset)) as file:
        rows = file.read(columns=["_id", "text", "category", "references"]).to_pylist()
    by_id = {row["_id"]: row for row in rows if row["_id"] in wanted}
    with Workers() as workers:
        for record in numeric["cases"]:
            ident = record["id"]
            row = by_id[ident]
            question, root = row["text"], row["category"]
            passages = {sha256(text.encode()).hexdigest(): text for text in row["references"]}
            if set(passages) != set(record["source_sha"].values()):
                raise ValueError(f"FinDER reference hashes disagree for {ident}")
            cards = {ref: excerpt(passages[digest], question) for ref, digest in record["source_sha"].items()}
            owners = {ref: role_for(card["text"], root) for ref, card in cards.items()}
            task = {"case_id": ident, "category": root, "question": question, "required_workers": sorted(set(owners.values()))}
            routes = {}
            for name, profile in PATTERNS.items():
                allowed = compile_edges(profile, task)
                waves, events = workers.execute(task, allowed, owners, "reference", cards)
                reachable = distances(root, allowed)
                visible = sorted(ref for ref, owner in owners.items() if owner in reachable)
                if waves[-1]["known"] != visible or any((event["source"], event["target"]) not in allowed for event in events):
                    raise ValueError(f"Routing receipt disagrees with the plan for {ident}/{name}")
                score = numeric["case_results"][ident][name]
                routes[name] = {
                    "allowed": allowed, "events": events, "seen": waves[-1]["known"],
                    "hasValue": bool(score["matching_ratio_literals"]), "hasCitations": score["all_cited"],
                }
            cases.append({"id": ident, "issuer": record["issuer"], "year": record["fiscal_year"],
                          "sourceUrl": record["source_url"], "expected": record["expected"], "root": root,
                          "owners": [{"ref": ref, "role": role} for ref, role in owners.items()], "routes": routes})

    return {"roles": list(ROLES), "patterns": list(PATTERNS), "summaries": summaries, "cases": cases,
            "pins": {"dataset": DATASET_SHA256, **{ARCHIVES[key]: sha256(value).hexdigest() for key, value in raw.items()}}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--check", action="store_true", help="verify the saved projection including all replayed edges")
    args = parser.parse_args()
    evidence = project(args.dataset)
    payload = json.dumps(evidence, ensure_ascii=False, separators=(",", ":")) + "\n"
    if args.check:
        if DESTINATION.read_text() != payload:
            raise SystemExit("Saved pattern evidence differs from the archive or replay")
    else:
        DESTINATION.write_text(payload)
    print(f"{len(evidence['patterns'])} patterns × {len(evidence['cases'])} original-source cases; {len(evidence['roles'])} worker roles")


if __name__ == "__main__":
    main()
