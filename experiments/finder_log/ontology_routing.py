"""Compile a request into an ontology-guided tool plan and execute its dependency graph."""

import argparse
from decimal import Decimal, localcontext
import json
from pathlib import Path
import re
from time import perf_counter
from uuid import uuid4

from context import digest, dumps
from filing_telemetry import configure_from_environment, span
from ontology_tools import FactTools, install, verified_packet
from registry import Registry


POLICY = {
    "category": "ontology-tool-routing", "format": "ontology-tool-routing/1",
    "providers": {"quantity": "Financials", "policy": "Accounting", "company": "Company overview",
                  "note": "Footnotes", "governance": "Governance", "legal": "Legal",
                  "risk": "Risk", "distribution": "Shareholder return"},
    "tools": {"find_facts": "1", "resolve_evidence": "1"},
}
ASSEMBLER = "Assembler"
NEED_FIELDS = {"id", "concept", "issuer", "period", "scope"}


def policy(registry):
    found = registry.read(POLICY["category"])
    if found is None:
        envelope = registry.change(POLICY["category"], 0, POLICY)
    else:
        envelope, active = found
        if not active:
            raise ValueError("orchestration policy retired")
    if envelope["package"] != POLICY or digest(envelope["package"]) != envelope["package_hash"]:
        raise ValueError("orchestration policy revision is unsupported")
    conn = registry.conn
    pin = {"binding": envelope["binding"], "seq": envelope["revision"], "hash": envelope["package_hash"]}
    rows = conn.execute(
        "MATCH (:AgentBinding {name:$binding})-[:HAS_REVISION]->(r:Revision {seq:$seq,package_hash:$hash})"
        "-[:DECLARES_CAPABILITY]->(c:EvidenceCapability)-[:PROVIDES]->(t:EvidenceTool) "
        "RETURN c.kind AS kind,c.role AS role,t.name AS tool,t.version AS version", pin,
    ).fetchall()
    expected = {(kind, role, tool, version) for kind, role in POLICY["providers"].items()
                for tool, version in POLICY["tools"].items()}
    if not rows:
        for kind, role, tool, version in sorted(expected):
            conn.execute(
                "MATCH (:AgentBinding {name:$binding})-[:HAS_REVISION]->(r:Revision {seq:$seq,package_hash:$hash}) "
                "MERGE (c:EvidenceCapability {policy:$hash,kind:$kind,role:$role}) "
                "MERGE (t:EvidenceTool {name:$tool,version:$version}) "
                "MERGE (r)-[:DECLARES_CAPABILITY]->(c) MERGE (c)-[:PROVIDES]->(t)",
                pin | {"kind": kind, "role": role, "tool": tool, "version": version},
            )
        conn.commit()
        return policy(registry)
    if len(rows) != len(expected) or {tuple(row[k] for k in ("kind", "role", "tool", "version"))
                                       for row in rows} != expected:
        raise ValueError("orchestration capabilities differ from pinned release")
    return envelope, {row["kind"]: row["role"] for row in rows}, {row["tool"]: row["version"] for row in rows}


def compile_request(request, tools, providers):
    """Resolve identifiers and topologically order the data dependencies."""
    if not isinstance(request, dict) or set(request) - {"question", "needs", "difference"}:
        raise ValueError("invalid request envelope")
    question, needs = request.get("question"), request.get("needs")
    if not isinstance(question, str) or not 0 < len(question) <= 2000:
        raise ValueError("a bounded question is required")
    if not isinstance(needs, list) or len(needs) > 8:
        raise ValueError("up to eight evidence requirements are supported")
    plan = {}
    for need in needs:
        if (not isinstance(need, dict) or not NEED_FIELDS <= set(need)
                or set(need) - NEED_FIELDS - {"subject_from"}):
            raise ValueError("invalid evidence requirement")
        if any(not isinstance(value, str) or not 0 < len(value) <= 180
               for field, value in need.items() if field != "period"):
            raise ValueError("invalid requirement selector")
        if type(need["period"]) is not int or not 1900 <= need["period"] <= 2100:
            raise ValueError("period must be a fiscal year")
        ident = need["id"]
        if ident in plan:
            raise ValueError("duplicate evidence requirement")
        concept, reason = tools.concept(need["concept"], need["scope"])
        role = providers.get(concept["kind"]) if concept else None
        plan[ident] = {"need": need, "concept": concept, "role": role,
                       "status": reason or ("planned" if role else "no_capability")}
    operands = request.get("difference")
    if "difference" in request and (not isinstance(operands, list) or len(operands) != 2
                                        or any(not isinstance(op, str) or op not in plan for op in operands)
                                        or operands[0] == operands[1]):
        raise ValueError("difference must name two distinct requirements")
    remaining, ordered = dict(plan), {}
    while remaining:
        ready = [key for key, entry in remaining.items()
                 if "subject_from" not in entry["need"] or entry["need"]["subject_from"] in ordered]
        if not ready:
            raise ValueError("cyclic or unresolved evidence dependency")
        for key in ready:
            entry = remaining.pop(key)
            parent = entry["need"].get("subject_from")
            if parent and any(entry["need"][axis] != ordered[parent]["need"][axis]
                              for axis in ("issuer", "period", "scope")):
                raise ValueError("subject handoff must preserve issuer, period and scope")
            ordered[key] = entry
    return ordered


def allowed_edges(plan, pattern, roles):
    if pattern == "star":
        return sorted([(worker, ASSEMBLER) for worker in roles] + [(ASSEMBLER, worker) for worker in roles])
    edges = set()
    for entry in plan.values():
        sender = entry["role"]
        if not sender:
            continue
        edges.add((sender, ASSEMBLER))
        parent = entry["need"].get("subject_from")
        if parent and plan[parent]["role"] and plan[parent]["role"] != sender:
            edges.add((plan[parent]["role"], sender))
    return sorted(edges)


def invoke(tool, function, args, calls):
    started = perf_counter()
    with span(f"relate.{tool}", {"db.system.name": "relate", "db.operation.name": tool}, kind="CLIENT") as trace:
        value = function(**args)
        trace.set_attribute("filing.lookup.status", value["status"])
    calls.append({"id": uuid4().hex, "tool": tool, "args": args, "result": value,
                  "elapsed_ms": (perf_counter() - started) * 1000})
    return value


def handoff(sender, receiver, payload, stage, transfers, allowed):
    if sender != receiver:
        if (sender, receiver) not in allowed:
            raise ValueError("evidence handoff was outside the request plan")
        transfers.append({"sender": sender, "receiver": receiver, "stage": stage,
                          "fact_id": payload["fact_id"], "bytes": len(dumps(payload).encode())})


def retrieve(entry, tools, outcomes, plan, transfers, allowed, pattern):
    if entry["status"] != "planned":
        return {"status": entry["status"], "calls": []}
    need = entry["need"]
    parent = need.get("subject_from")
    subject = ""
    if parent:
        upstream = outcomes[parent]
        if upstream["status"] != "verified" or not upstream["fact"]["binding"]:
            return {"status": "dependency_not_verified", "calls": []}
        outgoing = {"fact_id": upstream["fact"]["fact_id"], "binding": upstream["fact"]["binding"]}
        sender, receiver = plan[parent]["role"], entry["role"]
        if pattern == "star" and sender != receiver:
            handoff(sender, ASSEMBLER, outgoing, need["id"], transfers, allowed)
            sender = ASSEMBLER
        handoff(sender, receiver, outgoing, need["id"], transfers, allowed)
        subject = outgoing["binding"]
    args = {key: need[key] for key in ("issuer", "period", "scope")}
    args.update(concept=entry["concept"]["id"], subject=subject)
    calls = []
    fact = invoke("find_facts", tools.find_facts, args, calls)
    if fact["status"] != "found":
        return {"status": fact["status"], "calls": calls}
    evidence = invoke("resolve_evidence", tools.resolve_evidence,
                      {"fact_id": fact["fact_id"], **args}, calls)
    if evidence["status"] != "found":
        return {"status": "evidence_unavailable", "calls": calls}
    return {"status": "verified", "fact": fact, "evidence": evidence["evidence"], "calls": calls}


def difference(operands, outcomes):
    if operands is None:
        return None
    if any(outcomes[operand]["status"] != "verified" for operand in operands):
        return {"status": "operand_not_verified"}
    first, second = (outcomes[operand]["fact"] for operand in operands)
    if (first["kind"] != second["kind"] or first["kind"] != "quantity"
            or any(first[axis] != second[axis] for axis in ("issuer", "scope", "subject", "unit"))
            or (first["period"] != second["period"] and first["concept"] != second["concept"])):
        return {"status": "incomparable_operands"}
    with localcontext() as ctx:
        ctx.prec = 100
        value = str(Decimal(first["value"]) - Decimal(second["value"]))
    return {"status": "calculated", "op": "subtract", "unit": first["unit"], "value": value,
            "operands": [first["fact_id"], second["fact_id"]]}


def persist(registry, result, plan, outcomes, envelope, versions, model_receipt, *, commit=True):
    conn = registry.conn
    run_id = result["request_id"]
    try:
        conn.execute(
            "MATCH (s:FactSnapshot {id:$snapshot})-[:USES_RELEASE]->(t:FinancialRelease), "
            "(:AgentBinding {name:$policy})-[:HAS_REVISION]->(r:Revision {seq:$seq,package_hash:$hash}) "
            "CREATE (q:OntologyRequest {id:$id,question:$question,status:$status,summary:$summary})"
            "-[:PINNED_SNAPSHOT]->(s),(q)-[:PINNED_RELEASE]->(t),(q)-[:USES_POLICY]->(r),"
            "(q)-[:HAS_PLAN]->(:OntologyCommPlan {id:$id,pattern:$pattern})",
            {"seq": envelope["revision"], "hash": envelope["package_hash"], "policy": envelope["binding"],
             "snapshot": result["snapshot"], "id": run_id, "question": result["question"],
             "status": result["status"], "pattern": result["pattern"], "summary": dumps(result)},
        )
        if model_receipt is not None:
            conn.execute(
                "MATCH (q:OntologyRequest {id:$run}) "
                "CREATE (q)-[:PLANNED_BY]->(:OntologyPlannerCall {hash:$hash,receipt:$receipt})",
                {"run": run_id, "hash": digest(model_receipt), "receipt": dumps(model_receipt)},
            )
        for role in [*result["workers"], ASSEMBLER]:
            conn.execute(
                "MATCH (:OntologyRequest {id:$run})-[:HAS_PLAN]->(p:OntologyCommPlan) "
                "CREATE (p)-[:HAS_WORKER]->(:OntologyWorker {request:$run,role:$role})",
                {"run": run_id, "role": role},
            )
        for sender, receiver in result["allowed_edges"]:
            conn.execute(
                "MATCH (a:OntologyWorker {request:$run,role:$sender}), "
                "(b:OntologyWorker {request:$run,role:$receiver}) CREATE (a)-[:MAY_SEND]->(b)",
                {"run": run_id, "sender": sender, "receiver": receiver},
            )
        for movement in result["handoffs"]:
            conn.execute(
                "MATCH (:OntologyRequest {id:$run})-[:HAS_PLAN]->(p:OntologyCommPlan), "
                "(a:OntologyWorker {request:$run,role:$sender})-[:MAY_SEND]->"
                "(b:OntologyWorker {request:$run,role:$receiver}) "
                "CREATE (p)-[:OBSERVED]->(t:OntologyHandoff {stage:$stage,fact_id:$fact_id,bytes:$bytes}), "
                "(a)-[:SENT]->(t)-[:TO]->(b)",
                movement | {"run": run_id},
            )
        for key, entry in plan.items():
            outcome = outcomes[key]
            params = {"run": run_id, "key": key, "role": entry["role"] or "", "status": outcome["status"],
                      "need": dumps(entry["need"]), "release": result["release"], "snapshot": result["snapshot"]}
            conn.execute(
                "MATCH (q:OntologyRequest {id:$run}) "
                "CREATE (q)-[:REQUIRES]->(:OntologyTaskNeed {request:$run,id:$key,selector:$need,status:$status})",
                params,
            )
            if entry["concept"]:
                conn.execute(
                    "MATCH (n:OntologyTaskNeed {request:$run,id:$key}), (c:ReleaseConcept {release:$release,id:$concept}) "
                    "CREATE (n)-[:REQUIRES_CONCEPT]->(c)", params | {"concept": entry["concept"]["id"]},
                )
            if not entry["role"]:
                continue
            conn.execute(
                "MATCH (n:OntologyTaskNeed {request:$run,id:$key}), (w:OntologyWorker {request:$run,role:$role}) "
                "CREATE (n)-[:OWNED_BY]->(w), (:OntologyStep {request:$run,id:$key,status:$status})-[:FULFILLS]->(n)",
                params,
            )
            for tool, version in versions.items():
                conn.execute(
                    "MATCH (n:OntologyTaskNeed {request:$run,id:$key}) "
                    "MERGE (t:EvidenceTool {name:$tool,version:$version}) MERGE (n)-[:CAN_USE]->(t)",
                    params | {"tool": tool, "version": version},
                )
            for index, call in enumerate(outcome["calls"]):
                conn.execute(
                    "MATCH (s:OntologyStep {request:$run,id:$key}), (t:EvidenceTool {name:$tool,version:$version}) "
                    "CREATE (s)-[:OBSERVED_CALL]->(c:EvidenceToolCall {id:$call,sequence:$index,"
                    "args:$args,result:$result,elapsed_ms:$elapsed})-[:INVOKES]->(t)",
                    params | {"tool": call["tool"], "version": versions[call["tool"]],
                              "call": call["id"], "index": index, "args": dumps(call["args"]),
                              "result": dumps(call["result"]), "elapsed": call["elapsed_ms"]},
                )
            if outcome["status"] == "verified":
                conn.execute(
                    "MATCH (s:OntologyStep {request:$run,id:$key}), "
                    "(:FactSnapshot {id:$snapshot})-[:INCLUDES]->(f:QueryableFact {id:$fact}) "
                    "CREATE (s)-[:RETURNED]->(f)", params | {"fact": outcome["fact"]["fact_id"]},
                )
        for key, entry in plan.items():
            if parent := entry["need"].get("subject_from"):
                params = {"run": run_id, "parent": parent, "key": key}
                conn.execute(
                    "MATCH (a:OntologyTaskNeed {request:$run,id:$key}), (b:OntologyTaskNeed {request:$run,id:$parent}) "
                    "CREATE (a)-[:REQUIRES]->(b)", params,
                )
                if outcomes[key]["calls"]:
                    conn.execute(
                        "MATCH (a:OntologyStep {request:$run,id:$parent})-[:RETURNED]->(f:QueryableFact), "
                        "(b:OntologyStep {request:$run,id:$key}) "
                        "CREATE (a)-[:NEXT]->(b),(b)-[:READ_INPUT]->(f)", params,
                    )
        conn.execute(
            "MATCH (q:OntologyRequest {id:$run}) CREATE (q)-[:PRODUCED]->(a:OntologyAnswer {status:$status,"
            "calculation:$calculation})",
            {"run": run_id, "status": result["status"], "calculation": dumps(result["calculation"])},
        )
        for key, outcome in outcomes.items():
            if outcome["status"] == "verified":
                conn.execute(
                    "MATCH (:OntologyRequest {id:$run})-[:PRODUCED]->(a:OntologyAnswer), "
                    "(s:OntologyStep {request:$run,id:$key})-[:RETURNED]->(f:QueryableFact) "
                    "CREATE (s)-[:NEXT]->(a),(a)-[:CITES]->(f)", {"run": run_id, "key": key},
                )
        if commit:
            conn.commit()
    except Exception:
        conn.rollback()
        raise


def prepare_execution(registry, snapshot, request, pattern):
    if pattern not in {"ontology", "star"}:
        raise ValueError("unknown communication pattern")
    with span("relate.compile_plan", {"db.system.name": "relate", "db.operation.name": "compile_plan",
                                     "filing.pattern": pattern}, kind="CLIENT"):
        envelope, providers, versions = policy(registry)
        tools = FactTools(registry.conn, snapshot)
        plan = compile_request(request, tools, providers)
    roles = providers.values() if pattern == "star" else (
        item["role"] for item in plan.values() if item["role"])
    workers = sorted(set(roles))
    allowed = allowed_edges(plan, pattern, workers)
    view = {"pattern": pattern, "workers": workers, "allowed_edges": allowed,
            "release": tools.release, "policy": envelope["package_hash"], "snapshot": snapshot,
            "assignments": {key: item["role"] for key, item in plan.items() if item["role"]},
            "dependencies": [{"from_step": item["need"]["subject_from"], "to_step": key}
                             for key, item in plan.items() if "subject_from" in item["need"]]}
    return tools, plan, envelope, versions, view


def execute(registry, snapshot, request, pattern="ontology", model_receipt=None, *, request_id=None,
            observe=None, prepared=None, commit=True):
    tools, plan, envelope, versions, view = prepared or prepare_execution(registry, snapshot, request, pattern)
    allowed, workers = view["allowed_edges"], view["workers"]
    if observe is not None:
        observe("plan", view)
    outcomes, transfers = {}, []
    for ident, entry in plan.items():
        previous_transfers = len(transfers)
        outcome = retrieve(entry, tools, outcomes, plan, transfers, allowed, pattern)
        outcomes[ident] = outcome
        if outcome["status"] == "verified":
            handoff(entry["role"], ASSEMBLER, {"fact_id": outcome["fact"]["fact_id"]}, "answer", transfers, allowed)
        if observe is not None:
            observe("step", {"id": ident, "outcome": outcome, "handoffs": transfers[previous_transfers:]})
    observed = sorted({(x["sender"], x["receiver"]) for x in transfers})
    computation = difference(request.get("difference"), outcomes)
    complete = bool(outcomes) and all(value["status"] == "verified" for value in outcomes.values())
    status = "complete" if complete and (not computation or computation["status"] == "calculated") else "held"
    result = {"request_id": request_id or uuid4().hex, "question": request["question"], "snapshot": snapshot,
              "release": tools.release, "origin": tools.origin, "policy": envelope["package_hash"],
              "pattern": pattern, "status": status,
              "workers": workers, "allowed_edges": allowed, "observed_edges": observed, "handoffs": transfers,
              "tool_calls": sum(len(value["calls"]) for value in outcomes.values()),
              "requirements": {key: {k: v for k, v in value.items() if k != "calls"} | {"worker": plan[key]["role"]}
                               for key, value in outcomes.items()}, "calculation": computation}
    if not plan:
        result["reason"] = "no_resolvable_concept"
    with span("relate.persist_execution", {"db.system.name": "relate", "db.operation.name": "persist_execution",
                                           "filing.run_id": result["request_id"]}, kind="CLIENT"):
        persist(registry, result, plan, outcomes, envelope, versions, model_receipt, commit=commit)
    return result


def plan_question(conn, snapshot, question, issuer, periods, scope, *, endpoint, model):
    """Use a local planner to select approved concepts under caller-bound selectors."""
    from pilot import finished, llm_call

    if not re.fullmatch(r"http://127\.0\.0\.1:\d+/v1", endpoint):
        raise ValueError("use a loopback vLLM endpoint")
    concepts = {key: value for key, value in FactTools(conn, snapshot).concepts.items()
                if value["scope"] in {"", scope}}
    system = (
        "Return a JSON object with a needs array using only the supplied concept IDs and allowed fiscal years. "
        "Use short distinct IDs. Each need has exactly id, concept and period. "
        "Add subject_from only when an earlier need supplies the event identity used by this lookup. "
        "For a requested subtraction, add difference as the ordered pair of need IDs. "
        "Use an empty needs array when this vocabulary cannot cover the question. "
        "Do not provide facts or claim that any evidence exists."
    )
    prompt = dumps({"question": question, "issuer": issuer, "periods": periods, "scope": scope,
                    "vocabulary": list(concepts.values())})
    receipt = llm_call(endpoint, model, system, prompt)
    if not finished(receipt):
        raise ValueError("planner did not produce a complete draft")
    plan = json.loads(receipt["content"])
    if not isinstance(plan, dict) or set(plan) - {"needs", "difference"} or not isinstance(plan.get("needs"), list):
        raise ValueError("planner returned an invalid envelope")
    for item in plan["needs"]:
        if (not isinstance(item, dict) or set(item) - {"id", "concept", "period", "subject_from"}
                or not isinstance(item.get("concept"), str) or item["concept"] not in concepts
                or type(item.get("period")) is not int or item["period"] not in periods):
            raise ValueError("planner selected a concept or period outside the request")
        item.update(issuer=issuer, scope=scope)
    return {"question": question, **plan}, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true")
    mode.add_argument("--finance-store", type=Path)
    mode.add_argument("--request", type=Path)
    mode.add_argument("--question")
    parser.add_argument("--run-id", action="append")
    parser.add_argument("--snapshot")
    parser.add_argument("--issuer")
    parser.add_argument("--period", type=int, action="append")
    parser.add_argument("--scope", default="Consolidated")
    parser.add_argument("--endpoint")
    parser.add_argument("--model")
    parser.add_argument("--pattern", choices=["ontology", "star"], default="ontology")
    args = parser.parse_args()
    if args.finance_store and not args.run_id:
        parser.error("--finance-store requires at least one approved --run-id")
    if (args.request or args.question) and not args.snapshot:
        parser.error("querying requires an explicit --snapshot")
    if args.question and not all((args.issuer, args.period, args.endpoint, args.model)):
        parser.error("--question requires --issuer, --period, --endpoint and --model")
    provider = configure_from_environment()
    registry = Registry(args.store)
    try:
        if args.demo:
            from ontology_scenarios import demo

            result = demo(registry)
        elif args.finance_store:
            package, facts = verified_packet(args.finance_store, args.run_id)
            result = {"snapshot": install(registry, package, facts, "filing_and_excerpt"),
                      "facts": len(facts), "release": digest(package)}
        else:
            ident = uuid4().hex
            with span("request.answer", {"filing.run_id": ident, "filing.pattern": args.pattern}):
                if args.request:
                    plan, model_receipt = json.loads(args.request.read_text()), None
                else:
                    plan, model_receipt = plan_question(
                        registry.conn, args.snapshot, args.question, args.issuer, args.period, args.scope,
                        endpoint=args.endpoint, model=args.model,
                    )
                result = execute(registry, args.snapshot, plan, args.pattern, model_receipt, request_id=ident)
        registry.conn.flush()
    finally:
        registry.close()
        if provider:
            provider.force_flush()
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
