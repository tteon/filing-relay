"""Replay all registered communication topologies on the complete FinDER reference graph."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import gzip
import json
from pathlib import Path

import relate

from communication_matrix import Workers
from context import digest, dumps
from registry import Registry
from topologies import PATTERNS, ROLES, compile_edges
from trace_extraction import save


def distances(root, edges):
    out = {root: 0}
    for wave in range(1, len(ROLES)):
        known = set(out)
        out.update({sender: wave for sender, receiver in edges if receiver in known and sender not in known})
    return out


def store_rows(registry, rows):
    registry.conn.execute(
        "UNWIND $rows AS row MATCH (p:ReplayPattern {id:row.pattern}) "
        "CREATE (t:ReplayTrace {id:row.id,case_id:row.case,mode:row.mode,complete:row.complete,first:row.first,"
        "edges:row.edges,bytes:row.bytes,messages:row.messages,receipt_sha:row.sha})-[:USED_PATTERN]->(p)",
        {"rows": rows},
    )
    registry.conn.commit()


def run(root, packet, paired):
    data = json.loads(packet.read_text())
    selected = {row["finder_id"] for row in json.loads(paired.read_text())}
    passages = {p["id"]: p for p in data["passages"]}
    for p in passages.values():
        if sha256(p["text"].encode()).hexdigest() != p["sha256"]:
            raise ValueError("reference hash mismatch")
    stats = defaultdict(Counter)
    registry = Registry(root / "relate")
    db = registry.conn
    for name, profile in PATTERNS.items():
        db.execute("CREATE (:ReplayPattern {id:$id,config:$profile,hash:$sha})",
                   {"id":name,"profile":dumps(profile),"sha":digest(profile)})
    db.commit()
    rows = []
    try:
        with Workers() as workers, gzip.open(root / "trace.jsonl.gz", "xt", compresslevel=1) as archive:
            pids = workers.pids
            for step, q in enumerate(data["questions"], 1):
                root_role = q["category"]
                peers = sorted(set(ROLES) - {root_role})
                shift = int(digest(q["finder_id"]),16) % len(peers)
                refs = list(dict.fromkeys(q["refs"]))
                cards, owners = {}, {}
                for i, ref in enumerate(refs):
                    text = passages[ref]["text"]
                    available = {"source_sha":passages[ref]["sha256"],"reference_text":text,"ref":ref}
                    card = digest(available)
                    cards[card] = available
                    owners[card] = peers[(shift + 3*i) % len(peers)]
                task = {"case_id":q["finder_id"],"category":root_role,"question":q["question"],
                        "required_workers":sorted(set(owners.values()))}
                for name, profile in PATTERNS.items():
                    edges = compile_edges(profile, task)
                    minimum = distances(root_role, edges)
                    required = max((minimum.get(owner,100) for owner in owners.values()),default=0)
                    pairs = ("reference","inline") if task["case_id"] in selected else ("reference",)
                    outcomes = []
                    for mode in pairs:
                        windows, events = workers.execute(task, edges, owners, mode, cards)
                        first = next((w["wave"] for w in windows if set(w["known"]) == set(cards)),None)
                        assert first == (required if required <= 7 else None)
                        assert all((m["source"],m["target"]) in edges and set(m["ids"]) <= set(cards) for m in events)
                        outcomes.append(first)
                        entry = {"id":f"{task['case_id']}--{name}--{mode}","case":task["case_id"],"pattern":name,
                                 "mode":mode,"complete":first is not None,"first":first,"edges":len(edges),
                                 "bytes":sum(e["bytes"] for e in events),"messages":len(events)}
                        receipt = entry | {"route":edges,"owners":owners,"waves":windows,"events":events}
                        archive.write(dumps(receipt)+"\n")
                        rows.append(entry | {"sha":digest(receipt)})
                        group = stats[(name,mode)]
                        group.update(trials=1, complete=int(first is not None), messages=len(events), bytes=entry["bytes"],
                                     planned_edges=len(edges), within_one=int(first == 1))
                    assert len(set(outcomes)) == 1
                if step % 16 == 0:
                    store_rows(registry,rows)
                    rows.clear()
                if step % 256 == 0:
                    print(f"replayed {step}/{len(data['questions'])} questions",flush=True)
            if rows:
                store_rows(registry,rows)
        db.flush()
    finally:
        registry.close()
    reopened = relate.connect(str(root / "relate"),read_only=True)
    total = reopened.execute("MATCH (:ReplayTrace)-[:USED_PATTERN]->(:ReplayPattern) RETURN count(*) AS n").fetchone()["n"]
    reopened.close()
    assert total == sum(s["trials"] for s in stats.values()) == (5703 + len(selected))*len(PATTERNS)
    save(root / "aggregate.json", {"scope":"controlled assignment of real reference passages; no model generation",
         "dataset":data["dataset_sha256"],"pids":pids,"patterns":len(PATTERNS),"questions":len(data["questions"]),
         "inline_questions":len(selected),"trials":total,
         "profiles":{f"{name}/{mode}":dict(s) for (name,mode),s in stats.items()}})


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("full_packet",type=Path)
    cli.add_argument("paired_selection",type=Path)
    args = cli.parse_args()
    args.root.mkdir()
    run(args.root,args.full_packet,args.paired_selection)
