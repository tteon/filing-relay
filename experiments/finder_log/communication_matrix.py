"""Execute a controlled FinDER evidence-routing matrix on eight processes."""

import argparse
from collections import defaultdict
import json
from multiprocessing import get_context
import os
from pathlib import Path
from statistics import mean
from time import perf_counter

import relate

from context import digest, dumps, packages
from pilot import selected_rows, write_json
from registry import Registry
from topologies import COMPANION, PATTERNS, ROLES, compile_edges


BUDGETS = (1, 2, 4, 7)
PLACEMENTS = ("local", "companion", "distributed")
PAYLOADS = ("inline", "reference")


def task_cards(row):
    sources = row["references"]
    excerpts = [(0, 0, min(480, len(sources[0])))]
    if len(sources) > 1:
        excerpts.append((1, 0, min(480, len(sources[1]))))
    else:
        split = min(480, len(sources[0]) // 2)
        excerpts = [(0, 0, split), (0, split, min(split + 480, len(sources[0])))]
    cards = {}
    for index, begin, end in excerpts:
        card = {"source_hash": digest(sources[index]), "start": begin, "end": end,
                "quote": sources[index][begin:end], "offset_encoding": "unicode_codepoint"}
        if not card["quote"].strip():
            raise ValueError("empty routed evidence span")
        cards[digest(card)] = card
    if len(cards) != 2:
        raise ValueError("distinct source spans required")
    return cards


def owners(task, placement):
    root = task["category"]
    peers = sorted(set(ROLES) - {root})
    companion = COMPANION[root]
    if placement == "local":
        return root, root
    if placement == "companion":
        return root, companion
    offset = int(digest(task["case_id"]), 16) % len(peers)
    return peers[offset], peers[(offset + 3) % len(peers)]


def worker(pipe):
    known = {}
    delta = {}
    mode = None
    pipe.send(os.getpid())
    try:
        while True:
            command, data = pipe.recv()
            if command == "stop":
                return
            if command == "seed":
                mode, known = data
                delta = known.copy()
                pipe.send(True)
            elif command == "step":
                wire = dumps(delta).encode() if delta else b""
                pipe.send_bytes(wire)
                delta = {}
            elif command == "receive":
                for message in data:
                    for key, value in json.loads(message).items():
                        if mode == "inline" and digest(value) != key:
                            raise ValueError("corrupt inline evidence")
                        if mode == "reference" and value is not None:
                            raise ValueError("invalid evidence reference")
                        if key not in known:
                            delta[key] = known[key] = value
                pipe.send(sorted(known))
            else:
                raise ValueError("invalid worker command")
    finally:
        pipe.close()


class Workers:
    def __enter__(self):
        ctx = get_context("spawn")
        self.workers = {}
        for name in ROLES:
            coordinator, agent = ctx.Pipe()
            process = ctx.Process(target=worker, args=(agent,))
            process.start()
            agent.close()
            self.workers[name] = (coordinator, process)
        self.pids = {name: pipe.recv() for name, (pipe, _) in self.workers.items()}
        if len(set(self.pids.values())) != len(ROLES):
            raise ValueError("each role requires its own worker process")
        return self

    def __exit__(self, *_):
        for pipe, process in self.workers.values():
            if process.is_alive():
                pipe.send(("stop", None))
            pipe.close()
        for _, process in self.workers.values():
            process.join(3)
            if process.is_alive():
                process.terminate()
                process.join()

    def execute(self, task, edges, assignments, mode, cards):
        root = task["category"]
        active_workers = {root, *assignments.values(), *(name for edge in edges for name in edge)}
        pipes = {name: pair[0] for name, pair in self.workers.items() if name in active_workers}
        seeds = defaultdict(dict)
        for key, owner in assignments.items():
            card = cards[key]
            seeds[owner][key] = card if mode == "inline" else None
        started = perf_counter()
        for name, pipe in pipes.items():
            pipe.send(("seed", (mode, seeds[name])))
        for pipe in pipes.values():
            pipe.recv()
        snapshots, messages = [], []
        known = sorted(seeds[root])
        for wave in range(1, max(BUDGETS) + 1):
            t0 = perf_counter()
            for pipe in pipes.values():
                pipe.send(("step", None))
            outgoing = {key: pipe.recv_bytes() for key, pipe in pipes.items()}
            inboxes = defaultdict(list)
            for source, target in edges:
                if wire := outgoing[source]:
                    inboxes[target].append(wire)
                    messages.append({"wave": wave, "source": source, "target": target,
                                     "bytes": len(wire), "ids": sorted(json.loads(wire))})
            if inboxes:
                for name, pipe in pipes.items():
                    pipe.send(("receive", inboxes[name]))
                known = {name: pipe.recv() for name, pipe in pipes.items()}[root]
            snapshots.append({
                "wave": wave, "known": known, "wave_ms": (perf_counter() - t0) * 1000,
                "elapsed_ms": (perf_counter() - started) * 1000,
                "scheduled_workers": len(pipes), "planned_edges": len(edges),
            })
            if not inboxes:
                break
        return snapshots, messages


def register(registry, tasks):
    conn = registry.conn
    agent_pins = {}
    profiles = {}
    for pack in packages():
        envelope = registry.change(pack["category"], 0, pack)
        agent_pins[pack["category"]] = envelope["package_hash"]
    for name, profile in PATTERNS.items():
        label = f"topology/{name}"
        registry.change(label, 0, {"category": label, "format": "topology/1", "profile": profile})
        envelope, active = registry.read(label)
        if not active or digest(envelope["package"]) != envelope["package_hash"]:
            raise ValueError("invalid topology pin")
        profiles[name] = envelope
    for task in tasks:
        conn.execute(
            "MATCH (a:AgentBinding {name:$category})-[:HEAD]->(r:Revision) "
            "CREATE (t:CommTask {id:$id})-[:ANSWERS_AT]->(r)",
            {"category": task["category"], "id": task["case_id"]},
        )
        conn.execute(
            "MATCH (t:CommTask {id:$id}) UNWIND $cards AS c "
            "CREATE (t)-[:SUPPORT_CARD]->(:CommCard {digest:c.key, payload:c.payload})",
            {"id": task["case_id"], "cards": [{"key": key, "payload": dumps(card)}
                                             for key, card in task["cards"].items()]},
        )
        for placement in PLACEMENTS:
            layout = f"{task['case_id']}/{placement}"
            conn.execute(
                "MATCH (t:CommTask {id:$id}) CREATE (t)-[:HAS_LAYOUT]->"
                "(l:TaskLayout {id:$layout, placement:$placement})-[:TARGETS]->"
                "(a:TaskNeed {kind:'assemble_evidence'})",
                {"id": task["case_id"], "layout": layout, "placement": placement},
            )
            conn.execute(
                "MATCH (:TaskLayout {id:$layout})-[:TARGETS]->(a:TaskNeed), (t:CommTask {id:$id}) "
                "UNWIND $items AS item "
                "MATCH (:AgentBinding {name:item.owner})-[:HEAD]->(r:Revision), "
                "(t)-[:SUPPORT_CARD]->(c:CommCard {digest:item.card}) "
                "CREATE (a)-[:REQUIRES]->(b:TaskNeed {kind:'recover_source_span'}), "
                "(b)-[:OWNED_BY]->(r), (b)-[:NEEDS_EVIDENCE]->(c)",
                {"id": task["case_id"], "layout": layout,
                 "items": [{"card": card, "owner": owner} for card, owner in
                           zip(task["cards"], owners(task, placement), strict=True)]},
            )
    conn.commit()
    return profiles, agent_pins


def publish_plan(registry, name, envelope, task, layout=None):
    conn = registry.conn
    plan_id = digest([task["case_id"], name, envelope["package_hash"], layout])
    edges = compile_edges(envelope["package"]["profile"], task)
    params = {"plan": plan_id, "task": task["case_id"], "name": name,
              "binding": envelope["binding"], "version": envelope["revision"],
              "hash": envelope["package_hash"], "edges": [{"source": a, "target": b} for a, b in edges]}
    conn.execute(
        "MATCH (a:AgentBinding {name:$binding})-[:HAS_REVISION]->"
        "(r:Revision {seq:$version, package_hash:$hash}), (t:CommTask {id:$task}) "
        "CREATE (p:CommPlan {id:$plan, pattern:$name})-[:USES_PATTERN]->(r), (p)-[:FOR_TASK]->(t)",
        params,
    )
    if layout is not None:
        conn.execute(
            "MATCH (p:CommPlan {id:$plan}), (l:TaskLayout {id:$layout}) "
            "CREATE (p)-[:COMPILED_FROM]->(l)", {"plan": plan_id, "layout": layout},
        )
    if edges:
        conn.execute(
            "UNWIND $edges AS edge "
            "MATCH (:AgentBinding {name:edge.source})-[:HEAD]->(a:Revision), "
            "(:AgentBinding {name:edge.target})-[:HEAD]->(b:Revision) "
            "CREATE (a)-[:MAY_SEND {plan:$plan}]->(b)",
            params,
        )
    stored = conn.execute(
        "MATCH (a:Revision)<-[:HAS_REVISION]-(x:AgentBinding), "
        "(b:Revision)<-[:HAS_REVISION]-(y:AgentBinding), (a)-[:MAY_SEND {plan:$plan}]->(b) "
        "RETURN x.name AS source, y.name AS target ORDER BY source, target", params,
    ).fetchall()
    links = [(row["source"], row["target"]) for row in stored]
    if links != sorted(edges):
        raise ValueError("stored communication plan differs")
    conn.commit()
    return plan_id, links


def record(registry, plan, run_id, layout, profile, snapshots, messages):
    conn = registry.conn
    conn.execute(
        "MATCH (p:CommPlan {id:$plan}), (l:TaskLayout {id:$layout}) CREATE (r:CommRun {id:$id, "
        "placement:$placement, payload:$payload, checkpoints:$checkpoints})-[:USED_PLAN]->(p), "
        "(r)-[:EXECUTES_LAYOUT]->(l)",
        {"plan": plan, "id": run_id, "placement": profile[0], "payload": profile[1],
         "checkpoints": dumps(snapshots), "layout": layout},
    )
    status = "finish" if snapshots[-1]["complete"] else "hold_missing_evidence"
    conn.execute(
        "MATCH (r:CommRun {id:$id}) CREATE (r)-[:STARTS_AT]->(:ExecStep {name:'seed'})"
        "-[:NEXT]->(:ExecStep {name:'propagate'})-[:NEXT]->(:ExecStep {name:'check_evidence'})"
        "-[:NEXT]->(:ExecStep {name:$status})",
        {"id": run_id, "status": status},
    )
    if messages:
        conn.execute(
            "MATCH (r:CommRun {id:$id}) UNWIND $messages AS m "
            "MATCH (:AgentBinding {name:m.source})-[:HEAD]->(a:Revision), "
            "(:AgentBinding {name:m.target})-[:HEAD]->(b:Revision) "
            "CREATE (r)-[:OBSERVED]->(t:CommTransmission "
            "{wave:m.wave, bytes:m.bytes, cards:m.ids, plan:$plan}), (a)-[:SENT]->(t)-[:TO]->(b)",
            {"id": run_id, "messages": messages, "plan": plan},
        )


def requirements(registry, layout):
    rows = registry.conn.execute(
        "MATCH (:TaskLayout {id:$id})-[:TARGETS]->(:TaskNeed)-[:REQUIRES]->(n:TaskNeed), "
        "(n)-[:OWNED_BY]->(:Revision)<-[:HAS_REVISION]-(a:AgentBinding), "
        "(n)-[:NEEDS_EVIDENCE]->(c:CommCard) RETURN c.digest AS key, a.name AS owner",
        {"id": layout},
    ).fetchall()
    result = {row["key"]: row["owner"] for row in rows}
    if len(rows) != 2 or len(result) != 2:
        raise ValueError("expected two task prerequisites")
    return result


def checkpoints(registry, task, snapshots, messages, mode):
    audits = []
    for budget in BUDGETS:
        snapshot = snapshots[min(budget, len(snapshots)) - 1]
        active = [message for message in messages if message["wave"] <= budget]
        ids = snapshot["known"]
        fetch_ms = 0
        fetched_bytes = 0
        if mode == "reference" and ids:
            start = perf_counter()
            records = registry.conn.execute(
                "MATCH (:CommTask {id:$task})-[:SUPPORT_CARD]->(c:CommCard) "
                "WHERE c.digest IN $ids RETURN c.digest AS key, c.payload AS payload",
                {"task": task["case_id"], "ids": ids},
            ).fetchall()
            fetch_ms = (perf_counter() - start) * 1000
            if {row["key"] for row in records if digest(json.loads(row["payload"])) == row["key"]} != set(ids):
                raise ValueError("reference hydration failed")
            fetched_bytes = sum(len(row["payload"].encode()) for row in records)
        audits.append({
            "budget": budget, "complete": set(ids) == set(task["cards"]),
            "messages": len(active), "wire_bytes": sum(message["bytes"] for message in active),
            "received_cards": len(ids), "hydrated_bytes": fetched_bytes,
            "hydration_ms": fetch_ms, "elapsed_ms": snapshot["elapsed_ms"],
            "scheduled_workers": snapshot["scheduled_workers"], "planned_edges": snapshot["planned_edges"],
        })
    return audits


def counted(path):
    conn = relate.connect(str(path), read_only=True)
    try:
        totals = {}
        for label in ("CommTask", "TaskLayout", "TaskNeed", "CommPlan", "CommRun", "CommTransmission", "ExecStep"):
            totals[label] = conn.execute(f"MATCH (n:{label}) RETURN count(n) AS n").fetchone()["n"]
        routes = conn.execute(
            "MATCH (a:Revision)<-[:HAS_REVISION]-(x:AgentBinding), "
            "(b:Revision)<-[:HAS_REVISION]-(y:AgentBinding), (a)-[e:MAY_SEND]->(b) "
            "RETURN e.plan AS plan, x.name AS source, y.name AS target"
        ).fetchall()
        permits = {(r["plan"], r["source"], r["target"]) for r in routes}
        rows = conn.execute(
            "MATCH (a:Revision)-[:SENT]->(t:CommTransmission)-[:TO]->(b:Revision), "
            "(a)<-[:HAS_REVISION]-(x:AgentBinding), (b)<-[:HAS_REVISION]-(y:AgentBinding) "
            "RETURN t.plan AS plan, x.name AS source, y.name AS target, t.bytes AS bytes"
        ).fetchall()
        if len(rows) != totals["CommTransmission"] or any(
                (r["plan"], r["source"], r["target"]) not in permits for r in rows):
            raise ValueError("observed edge absent from pinned plan")
        runs = conn.execute(
            "MATCH (r:CommRun)-[:USED_PLAN]->(p:CommPlan), (r)-[:EXECUTES_LAYOUT]->(:TaskLayout), "
            "(r)-[:STARTS_AT]->(:ExecStep)-[:NEXT]->(:ExecStep)-[:NEXT]->(:ExecStep)-[:NEXT]->(end:ExecStep) "
            "RETURN r.id AS id, p.pattern AS pattern, r.placement AS placement, r.payload AS payload, "
            "r.checkpoints AS checkpoints, end.name AS outcome",
        ).fetchall()
        if len({r["id"] for r in runs}) != len(runs) or len(runs) != totals["CommRun"]:
            raise ValueError("invalid plan or execution linkage")
        aggregates = defaultdict(list)
        for row in runs:
            entries = json.loads(row["checkpoints"])
            if entries[-1]["complete"] != (row["outcome"] == "finish"):
                raise ValueError("execution state differs from evidence gate")
            for entry in entries:
                key = (row["pattern"], row["placement"], row["payload"], entry["budget"])
                aggregates[key].append(entry)
        comparisons = [
            {"pattern": pattern, "placement": placement, "payload": mode, "budget": budget,
             "cases": len(values), "complete": sum(v["complete"] for v in values),
             **{f"mean_{metric}": round(mean(v[metric] for v in values), 4)
                for metric in ("messages", "wire_bytes", "hydrated_bytes", "elapsed_ms", "hydration_ms",
                               "scheduled_workers", "planned_edges")}}
            for (pattern, placement, mode, budget), values in sorted(aggregates.items())
        ]
        return {"graph_counts": totals, "audited_transmissions": len(rows), "cells": comparisons}
    finally:
        conn.close()


def explain(path):
    """Show one saved fused run from requirements to scheduled links and final state."""
    conn = relate.connect(str(path), read_only=True)
    try:
        item = conn.execute(
            "MATCH (r:CommRun {placement:'distributed', payload:'reference'})-[:USED_PLAN]->"
            "(p:CommPlan {pattern:'task_fused'})-[:FOR_TASK]->(t:CommTask), "
            "(p)-[:COMPILED_FROM]->(l:TaskLayout)<-[:EXECUTES_LAYOUT]-(r), "
            "(r)-[:STARTS_AT]->(first:ExecStep)-[:NEXT]->(second:ExecStep)"
            "-[:NEXT]->(third:ExecStep)-[:NEXT]->(last:ExecStep) "
            "RETURN r.id AS run, t.id AS task, p.id AS plan, l.id AS layout, "
            "first.name AS first, second.name AS second, third.name AS third, last.name AS final "
            "ORDER BY task LIMIT 1",
        ).fetchone()
        if item is None:
            raise ValueError("no fused run with distributed evidence")
        params = {"id": item["layout"], "plan": item["plan"], "run": item["run"]}
        task_needs = conn.execute(
            "MATCH (:TaskLayout {id:$id})-[:TARGETS]->(a:TaskNeed)-[:REQUIRES]->(b:TaskNeed), "
            "(b)-[:OWNED_BY]->(r:Revision)<-[:HAS_REVISION]-(owner:AgentBinding), "
            "(b)-[:NEEDS_EVIDENCE]->(c:CommCard) "
            "RETURN a.kind AS goal, b.kind AS prerequisite, owner.name AS owner, "
            "r.seq AS ontology_revision, c.digest AS evidence",
            params,
        ).fetchall()
        edges = conn.execute(
            "MATCH (x:AgentBinding)-[:HAS_REVISION]->(:Revision)-[:MAY_SEND {plan:$plan}]->"
            "(:Revision)<-[:HAS_REVISION]-(y:AgentBinding) RETURN x.name AS sender, y.name AS receiver",
            params,
        ).fetchall()
        events = conn.execute(
            "MATCH (:CommRun {id:$run})-[:OBSERVED]->(m:CommTransmission), "
            "(x:AgentBinding)-[:HAS_REVISION]->(:Revision)-[:SENT]->(m)"
            "-[:TO]->(:Revision)<-[:HAS_REVISION]-(y:AgentBinding) "
            "RETURN x.name AS sender, y.name AS receiver, m.wave AS wave, m.bytes AS bytes",
            params,
        ).fetchall()
        return {
            "run": item["run"], "task": item["task"], "plan": item["plan"],
            "task_graph": [dict(row) for row in task_needs],
            "communication_graph": [dict(row) for row in edges],
            "execution_graph": {
                "steps": [item[k] for k in ("first", "second", "third", "final")],
                "transmissions": [dict(row) for row in events],
            },
        }
    finally:
        conn.close()


def run(out, dataset, limit=None):
    out.mkdir()
    chosen = selected_rows(dataset) if dataset else {
        category: [{
            "_id": f"demo-{index}", "text": f"Which evidence supports the {category} review?",
            "references": [
                f"Synthetic filing for {category}: the primary reviewer requested the first source span.",
                f"Synthetic filing for {category}: the second span is required to finish the evidence handoff.",
            ],
        }] for index, category in enumerate(ROLES)
    }
    tasks = [{"case_id": r["_id"], "category": name, "question": r["text"], "cards": task_cards(r)}
             for name, group in chosen.items() for r in group[:limit]]
    store = out / "relate-store"
    registry = Registry(store)
    try:
        profiles, _ = register(registry, tasks)
        with Workers() as workers:
            for index, task in enumerate(tasks):
                for name, envelope in profiles.items():
                    static = None if name == "task_fused" else publish_plan(registry, name, envelope, task)
                    for placement in PLACEMENTS:
                        layout = f"{task['case_id']}/{placement}"
                        assignments = requirements(registry, layout)
                        plan, edges = static or publish_plan(
                            registry, name, envelope, task | {"required_workers": assignments.values()}, layout
                        )
                        modes = PAYLOADS if index % 2 else PAYLOADS[::-1]
                        for mode in modes:
                            snapshots, messages = workers.execute(task, edges, assignments, mode, task["cards"])
                            stats = checkpoints(registry, task, snapshots, messages, mode)
                            record(registry, plan, digest([plan, placement, mode]), layout,
                                   (placement, mode), stats, messages)
                    registry.conn.commit()
            pids = workers.pids
        registry.conn.flush()
    finally:
        registry.close()
    summary = counted(store)
    expected = len(tasks) * len(PATTERNS) * len(PLACEMENTS) * len(PAYLOADS)
    if summary["graph_counts"]["CommRun"] != expected or sum(row["cases"] for row in summary["cells"]) != expected * len(BUDGETS):
        raise ValueError("matrix coverage mismatch")
    summary.update({"workers": len(pids), "cases": len(tasks), "patterns": len(PATTERNS),
                    "workload": "FinDER" if dataset else "synthetic_demo",
                    "run_definition": "deterministic source card transfer on eight dedicated processes"})
    write_json(out / "aggregate.json", summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--one-per-category", action="store_true")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--finder", type=Path)
    action.add_argument("--demo", action="store_true", help="run the matrix on synthetic source cards")
    action.add_argument("--audit", action="store_true")
    action.add_argument("--explain", action="store_true")
    args = parser.parse_args()
    if args.audit:
        print(json.dumps(counted(args.out / "relate-store"), indent=2))
    elif args.explain:
        print(json.dumps(explain(args.out / "relate-store"), indent=2))
    elif args.finder or args.demo:
        run(args.out, args.finder, 1 if args.one_per_category else None)
    else:
        parser.error("--finder, --demo, --audit, or --explain required")


if __name__ == "__main__":
    main()
