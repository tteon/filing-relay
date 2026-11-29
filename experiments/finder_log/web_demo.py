"""Run Filing Relay's local, source-backed correction workbench."""

import argparse
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
from time import time_ns
from urllib.parse import urlsplit
from uuid import uuid4

from pyshacl import validate
from rdflib import Graph, Literal, Namespace, RDF, XSD
from rdflib.namespace import SH
import relate

from context import dumps, sha
from financial_extraction import package
from filing_telemetry import configure_tracing, recent_spans, span
from ontology_routing import execute, handoff, invoke, prepare_execution
from ontology_scenarios import EVENT, cases, scenario_packet
from ontology_tools import FactTools, install
from pilot import finished, llm_call
from registry import Registry


HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
SHAPES = (WEB / "candidate.ttl").read_text()
W = Namespace("urn:filing-relay:workbench:")
CURRENT = "FY2024Comparative"
PREVIOUS = "FY2023AsReported"
JCI = "Johnson Controls"
SEC24 = "https://www.sec.gov/Archives/edgar/data/833444/000083344424000064/jci-20240930.htm"
SEC23 = "https://www.sec.gov/Archives/edgar/data/833444/000083344423000048/jci-20230930.htm"
LIVE_QUESTION = "What was Johnson Controls' FY2024 inventory turnover on the FY2024 10-K reporting basis?"
CASES = {
    "scope": {
        "title": "Reporting scope mismatch",
        "description": "The filings report inventory on different comparative bases.",
        "question": "Compare Johnson Controls inventory turnover for FY2023 and FY2024 on the same reporting basis.",
        "origin": "Recorded response · SEC evidence",
    },
    "route": {
        "title": "Unauthorized handoff",
        "description": "The routing policy restricts which agents can share a fact.",
        "question": "What are the status, risk, and recorded accrual for the environmental remediation proceeding?",
        "origin": "Controlled error · synthetic evidence",
    },
}


def fact(concept, period, scope, value, section, row, url):
    evidence = {"section": section, "quote": row, "url": url, "source_sha": sha(row.encode()),
                "verification": "source row transcribed from the cited SEC filing"}
    return {"issuer": JCI, "scope": scope, "concept": concept, "period": period, "value": value,
            "kind": "note" if concept == "ReportingBasis" else "quantity",
            "unit": "" if concept == "ReportingBasis" else "USDMillion", "subject": "", "binding": "",
            "evidence": evidence}


def sec_packet():
    finance = package()
    finance["ontology"] += """
f:TurnoverCost a f:Metric ; f:definition "Total cost of sales in the comparative statement." .
f:ClosingInventory a f:Metric ; f:definition "Period-end inventory on the selected reporting basis." .
f:ReportingBasis a f:EvidenceConcept ; f:evidenceKind f:note ;
    f:definition "Context explaining the presentation of the comparative balance sheet." .
"""
    expense = "FY2024 / FY2023 · Cost of sales (USD million) · 14,875 / 14,527"
    inventory = "September 30, 2024 / 2023 · Inventories (USD million) · 1,774 / 1,872"
    return finance, [
        fact("TurnoverCost", 2023, CURRENT, "14527", "Consolidated Statements of Income", expense, SEC24),
        fact("TurnoverCost", 2024, CURRENT, "14875", "Consolidated Statements of Income", expense, SEC24),
        fact("ClosingInventory", 2023, CURRENT, "1872", "Consolidated Statements of Financial Position", inventory, SEC24),
        fact("ClosingInventory", 2024, CURRENT, "1774", "Consolidated Statements of Financial Position", inventory, SEC24),
        fact("ClosingInventory", 2022, PREVIOUS, "2665", "Consolidated Statements of Financial Position",
             "September 30, 2023 / 2022 · Inventories (USD million) · 2,776 / 2,665", SEC23),
        fact("ReportingBasis", 2024, CURRENT, "Assets held for sale are presented separately.",
             "Consolidated Statements of Financial Position",
             "Inventories and current assets held for sale appear on separate rows in the 2024 comparative filing.", SEC24),
    ]


def check_facts(candidates, shapes=SHAPES):
    data = Graph()
    for fact_id, context, required, amount in candidates:
        focus = W[f"fact/{fact_id}"]
        data.add((focus, RDF.type, W.Candidate))
        for field, value in {"factId": fact_id, "context": context, "requiredContext": required}.items():
            data.add((focus, W[field], Literal(value, datatype=XSD.string)))
        data.add((focus, W.amount, Literal(Decimal(amount), datatype=XSD.decimal)))
    with span("validation.shacl", {"filing.validation.candidates": len(candidates)}) as trace:
        conforms, report, _ = validate(data, shacl_graph=Graph().parse(data=shapes, format="turtle"))
        trace.set_attribute("filing.validation.conforms", bool(conforms))
        trace.set_attribute("filing.shape.sha256", sha(shapes.encode()))
    receipts = []
    for fact_id, context, required, amount in candidates:
        findings = [{
            "path": str(report.value(node, SH.resultPath)).split(":")[-1],
            "message": str(report.value(node, SH.resultMessage)),
            "constraint": str(report.value(node, SH.sourceConstraintComponent)).rsplit("#", 1)[-1],
        } for node in report.subjects(SH.focusNode, W[f"fact/{fact_id}"])]
        receipts.append({"conforms": not findings, "findings": findings, "fact_id": fact_id,
                         "amount": amount, "actual": context, "expected": required})
    return receipts


def question_route(question):
    text = " ".join(question.casefold().split())
    years = set(map(int, re.findall(r"(?<![0-9])20[0-9]{2}(?![0-9])", text)))
    if (
        re.search(r"johnson controls|\bjci\b|존슨\s*컨트롤", text)
        and re.search(r"재고\s*회전율|inventory turnover", text)
        and years <= {2023, 2024}
        and not re.search(r"별도|세그먼트|segment|standalone", text)
    ):
        return "scope", sorted(years or {2023, 2024})
    if re.search(r"환경\s*복구|remediation", text) and re.search(
        r"소송|proceeding|충당금|accrual", text
    ) and years <= {2023}:
        return "route", []
    return None, []


def chat_action(message):
    text = " ".join(message.casefold().split()).strip(" .!?")
    if text in {
        "근거로 다시 검증", "다시 검증", "재검증", "정정",
        "repair", "recheck", "recheck with relate",
        "apply shacl rule & recheck", "apply shacl rule and recheck", "apply shacl",
    }:
        return "repair"
    if text in {"여기서 보류", "보류", "중단", "hold", "stop", "hold answer"}:
        return "hold"
    if text in {"왜 어긋났나요", "왜", "왜 위반", "근거 설명", "why", "explain", "why did this fail"}:
        return "explain"
    return None


def scope_request(question, years):
    targets = ([(f"cost{year % 100}", "TurnoverCost", year) for year in years]
               + [(f"inv{year % 100}", "ClosingInventory", year)
                  for year in sorted(set(years) | {year - 1 for year in years})]
               + [("basis", "ReportingBasis", 2024)])
    return {"question": question, "needs": [
        {"id": ident, "concept": concept, "issuer": JCI, "scope": CURRENT, "period": year}
        for ident, concept, year in targets
    ]}


def prepare_review(registry, scenario, pattern, ident, question, years, emit, *, interactive=False):
    if scenario == "scope":
        finance, records = sec_packet()
        snapshot = install(registry, finance, records, "sec_demo_source_rows")
        request = scope_request(question, years)
        context = PREVIOUS if 2023 in years else CURRENT
        selectors = {"concept": "ClosingInventory", "issuer": JCI, "period": 2022 if 2023 in years else 2023,
                     "scope": context, "subject": ""}
    else:
        finance, records = scenario_packet()
        snapshot = install(registry, finance, records, "synthetic")
        request = cases()["dependent-three-categories"] | {"question": question}
        context = EVENT
        selectors = {"concept": "LossAccrual", "issuer": records[0]["issuer"], "period": 2023,
                     "scope": "Consolidated", "subject": EVENT}

    prepared = prepare_execution(registry, snapshot, request, pattern)
    tools, _, _, _, plan = prepared
    if interactive:
        emit("plan", plan)
    candidate_calls = []
    candidate = invoke("find_facts", tools.find_facts, selectors, candidate_calls)
    proof = invoke("resolve_evidence", tools.resolve_evidence,
                   {"fact_id": candidate["fact_id"], **selectors}, candidate_calls)["evidence"]
    if scenario == "route":
        text = "Risk attempted to send the accrual directly to Financials."
    elif 2023 in years:
        archived = json.loads((HERE / "evidence/finder-full-cross-filing-20261126.json").read_text())
        prior = archived["cases"]["d9c259ef--prior_filing--routed"]["criteria"]["2023"]["observed"]
        text = f"FY2023 inventory turnover was {prior['turns']} times."
    else:
        text = "The candidate uses FY2023 closing inventory from the comparative filing."
    draft = {"draft": text, "candidate": candidate | {"evidence": proof}, "candidate_calls": candidate_calls}
    emit("draft", draft)
    required = CURRENT if scenario == "scope" else EVENT
    before, = check_facts([(candidate["fact_id"], context, required, candidate["value"])])
    if scenario == "route":
        try:
            handoff("Risk", "Financials", candidate, "injected", [], plan["allowed_edges"])
        except ValueError:
            pass
        else:
            raise ValueError("unapproved handoff was accepted")
        decision = "The routing policy blocks Risk → Financials in this run."
        gate = {"name": "Handoff authorization", "status": "blocked", "detail": "Risk → Financials blocked",
                "sender": "Risk", "receiver": "Financials"}
    elif not before["conforms"]:
        decision = "The FY2022 opening inventory candidate comes from a different reporting scope."
        gate = {"name": "Reporting scope check", "status": "held", "detail": "Excluded the as-reported amount"}
    else:
        decision = "The FY2024 calculation candidate matches the requested reporting scope."
        gate = {"name": "Reporting scope check", "status": "passed", "detail": "Candidate passed"}
    emit("validation", {"decision": decision, "before": before, "gate": gate})
    review = CASES[scenario] | draft | {
        "question": question, "scenario": scenario, "decision": decision, "gate": gate,
        "checks": {"before": before, "after": []}, "shapes": SHAPES, "shapes_sha256": sha(SHAPES.encode()),
    }
    return {"id": ident, "years": years, "request": request, "plan": plan,
            "revision": prepared[2]["revision"], "review": review}, prepared


def generate_turnover(record, outcomes, after, endpoint, model, use_calculator):
    verified = [outcomes[key] for key in ("cost24", "inv23", "inv24")
                if outcomes[key]["status"] == "verified"]
    operands = [outcome["fact"] for outcome in verified]
    with span("validation.turnover_inputs", {"filing.run_id": record["id"]}) as trace:
        if (len(operands) != 3 or not after or not all(item["conforms"] for item in after)
                or [(item["issuer"], item["scope"], item["unit"], item["period"]) for item in operands]
                != [(JCI, CURRENT, "USDMillion", year) for year in (2024, 2023, 2024)]
                or len({item["fact_id"] for item in operands}) != 3):
            trace.set_attribute("filing.validation.conforms", False)
            return {"status": "held", "reason": "required_inputs_unverified"}
        try:
            cost, opening, closing = [Decimal(item["value"]) for item in operands]
            if not all(value.is_finite() for value in (cost, opening, closing)) or opening + closing <= 0:
                raise InvalidOperation
            expected = (2 * cost / (opening + closing)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        except InvalidOperation:
            trace.set_attribute("filing.validation.conforms", False)
            return {"status": "held", "reason": "invalid_operands"}
        trace.set_attribute("filing.validation.conforms", True)
    evidence = [{key: item[key] for key in ("fact_id", "concept", "period", "scope", "value", "unit")}
                | {"source": outcome["evidence"]} for item, outcome in zip(operands, verified)]
    ids = [item["fact_id"] for item in operands]
    payload = {"question": record["request"]["question"], "evidence": evidence}
    if use_calculator:
        with span("tool.decimal_turnover", {"filing.run_id": record["id"], "filing.tool.operands": len(ids)}):
            payload["calculator_result"] = {"turns": str(expected), "operands": ids}
    receipt = llm_call(
        endpoint, model,
        "Use the verified figures as data. Calculate inventory turnover as cost of sales divided by "
        "the average of opening and closing inventory. Round half up to two decimals. Return a JSON "
        "object with exactly turns (a decimal string) and operands (the three fact IDs in cost, "
        "opening, closing order)." + (" Use the calculator result for the verified operands." if use_calculator else ""),
        dumps(payload),
        request_id=record["id"], json_object=True,
    )
    with span("validation.generated_answer", {"filing.run_id": record["id"]}) as trace:
        try:
            proposal = json.loads(receipt["content"]) if finished(receipt) else {}
            agrees = (isinstance(proposal, dict) and set(proposal) == {"turns", "operands"}
                      and isinstance(proposal["turns"], str) and proposal["operands"] == ids
                      and Decimal(proposal["turns"]) == expected)
        except (InvalidOperation, ValueError, TypeError):
            agrees = False
        trace.set_attribute("filing.validation.conforms", agrees)
    return {"status": "verified" if agrees else "held", "expected": str(expected),
            "operand_ids": ids, "calculator": use_calculator, "receipt": receipt}


def finish_review(registry, record, prepared, emit, *, live=None):
    review = record["review"]
    plan = record["plan"]
    result = execute(registry, plan["snapshot"], record["request"], plan["pattern"],
                     request_id=record["id"], observe=emit, prepared=prepared, commit=False)
    outcomes = result["requirements"]
    if review["scenario"] == "route":
        verified = outcomes["charge"]["fact"]
        batch = [(verified["fact_id"], verified["subject"], EVENT, verified["value"])]
        answer = ("The remediation proceeding is pending, and the filing discloses a risk of additional costs. "
                  f"It records a ${verified['value']} million accrual for this proceeding.")
        calculation = ""
    else:
        batch, answers, calculation = [], [], ""
        for year in record["years"]:
            cost_id, opening_id, closing_id = (f"cost{year % 100}", f"inv{(year - 1) % 100}", f"inv{year % 100}")
            if any(outcomes[step]["status"] != "verified" for step in (cost_id, opening_id, closing_id)):
                answers.append(f"FY{year} is held because the opening inventory is unavailable on the same reporting basis.")
                continue
            operands = [outcomes[step]["fact"] for step in (cost_id, opening_id, closing_id)]
            batch.extend((item["fact_id"], item["scope"], CURRENT, item["value"]) for item in operands)
            cost, opening, closing = [Decimal(item["value"]) for item in operands]
            turns = (cost * 2 / (opening + closing)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
            answers.append(f"FY{year} inventory turnover was {turns} times.")
            calculation = f"{cost:,} ÷ (({opening:,} + {closing:,}) / 2) = {turns}"
        answer = " ".join(answers)
    after = check_facts(list(dict.fromkeys(batch)), review["shapes"])
    if not all(row["conforms"] for row in after):
        raise ValueError("corrected fact did not pass SHACL")
    emit("batch", {"receipts": after})
    review = review | {"answer": answer, "calculation": calculation, "checks": review["checks"] | {"after": after}}
    if live:
        generation = generate_turnover(record, outcomes, after, *live)
        review.update(origin="Live vLLM generation · SEC evidence", generation=generation)
        if generation["status"] != "verified":
            review.update(answer="The model's calculation or citations could not be verified.", calculation="")
        else:
            review["answer"] = f"FY2024 inventory turnover was {generation['expected']} times."
    return review


FACT_QUERY = (
    "MATCH (:OntologyRequest {id:$id})-[:PRODUCED]->(:OntologyAnswer)-[:CITES]->(f:QueryableFact), "
    "(f)-[:INSTANCE_OF]->(c:ReleaseConcept), (f)-[:EVIDENCED_BY]->(e:EvidenceSlice) "
    "RETURN DISTINCT f.id AS id,c.id AS concept,f.value AS value,f.period AS year,"
    "f.scope AS scope,f.unit AS unit,e.payload AS evidence ORDER BY c.id,f.period"
)
CALL_QUERY = (
    "MATCH (s:OntologyStep {request:$id})-[:OBSERVED_CALL]->(c:EvidenceToolCall)-[:INVOKES]->(t:EvidenceTool) "
    "RETURN s.id AS step,t.name AS tool,c.args AS args,c.result AS result,c.elapsed_ms AS elapsed "
    "ORDER BY s.id,c.sequence"
)


def read_checkpoint(conn, ident):
    data = conn.execute(
        "MATCH (r:WebReviewRequest {id:$id}) RETURN r.payload AS payload,r.state AS state,r.answer AS answer",
        {"id": ident},
    ).fetchone()
    if data is None:
        return None
    record = json.loads(data["payload"])
    if sha(record["review"]["shapes"].encode()) != record["review"]["shapes_sha256"]:
        raise ValueError("the checkpoint SHACL shapes do not match their digest")
    turns = [dict(item) for item in conn.execute(
        "MATCH (:WebReviewRequest {id:$id})-[:HAS_INTERVENTION]->(t:WebUserTurn) "
        "RETURN t.action AS action,t.message AS message,t.reply AS reply ORDER BY t.sequence",
        {"id": ident},
    ).fetchall()]
    return record, data["state"], data["answer"], turns


def read_run(store, ident):
    conn = relate.connect(str(store), read_only=True)
    try:
        bind = {"id": ident}
        checkpoint = read_checkpoint(conn, ident)
        row = conn.execute(
            "MATCH (q:OntologyRequest {id:$id})-[:HAS_DEMO_REVIEW]->(r:WebDemoReview) "
            "RETURN q.summary AS session,r.payload AS review", bind,
        ).fetchone()
        if row is None:
            if checkpoint is None:
                return None
            record, status, answer, turns = checkpoint
            plan = record["plan"]
            return record["review"] | {
                "answer": answer, "review_status": status, "turns": turns, "facts": [], "calls": [],
                "dependencies": plan["dependencies"],
                "session": plan | {"request_id": ident, "observed_edges": [], "handoffs": [], "requirements": {}},
            }
        facts = [dict(item) for item in conn.execute(FACT_QUERY, bind).fetchall()]
        calls = [dict(item) for item in conn.execute(CALL_QUERY, bind).fetchall()]
        dependencies = [dict(item) for item in conn.execute(
            "MATCH (first:OntologyStep {request:$id})-[:NEXT]->(next:OntologyStep {request:$id}) "
            "RETURN first.id AS from_step,next.id AS to_step ORDER BY first.id,next.id", bind,
        ).fetchall()]
        for item in facts:
            item["evidence"] = json.loads(item["evidence"])
        for item in calls:
            item["args"] = json.loads(item["args"])
            item["result"] = json.loads(item["result"])
        review = json.loads(row["review"])
        if sha(review["shapes"].encode()) != review["shapes_sha256"]:
            raise ValueError("the saved SHACL shapes do not match their digest")
        session = json.loads(row["session"])
        if checkpoint:
            session["assignments"] = checkpoint[0]["plan"]["assignments"]
        return review | {
            "session": session, "facts": facts, "calls": calls, "query": FACT_QUERY,
            "dependencies": dependencies, "turns": checkpoint[3] if checkpoint else [],
            "review_status": checkpoint[1] if checkpoint else "complete",
        }
    finally:
        conn.close()


def save_review(registry, ident, review):
    saved = registry.conn.execute(
        "MATCH (q:OntologyRequest {id:$id}) CREATE (q)-[:HAS_DEMO_REVIEW]->"
        "(:WebDemoReview {payload:$payload, completed_unix_ns:$completed}) RETURN q.id AS id",
        {"id": ident, "payload": dumps(review), "completed": time_ns()},
    ).fetchone()
    if saved is None:
        raise ValueError("missing execution for review")


def discard_event(_event, _data):
    pass


def run(store, scenario, pattern, *, emit=discard_event, live=None, question=None):
    ident = uuid4().hex
    live = live if scenario == "scope" else None
    question = question or (LIVE_QUESTION if live else CASES[scenario]["question"])
    years = [2024] if live else [2023, 2024]
    with span("filing.request", {"filing.run_id": ident, "filing.pattern": pattern, "filing.live": bool(live)}):
        emit("start", {"case": scenario, "request_id": ident, "pattern": pattern, "question": question})
        registry = Registry(store)
        try:
            record, prepared = prepare_review(registry, scenario, pattern, ident, question, years, emit)
            save_review(registry, ident, finish_review(registry, record, prepared, emit, live=live))
            registry.conn.commit()
            registry.conn.flush()
        finally:
            registry.close()
        return read_run(store, ident)


def start_review(store, scenario, pattern, question, years, emit):
    ident = uuid4().hex
    emit("start", {"case": scenario, "request_id": ident, "pattern": pattern, "question": question})
    registry = Registry(store)
    try:
        record, prepared = prepare_review(registry, scenario, pattern, ident, question, years, emit, interactive=True)
        plan = record["plan"]
        envelope = prepared[2]
        saved = registry.conn.execute(
            "MATCH (s:FactSnapshot {id:$snapshot})-[:USES_RELEASE]->(f:FinancialRelease {id:$release}), "
            "(s)-[:INCLUDES]->(c:QueryableFact {id:$candidate}), "
            "(:AgentBinding {name:$binding})-[:HAS_REVISION]->(p:Revision {seq:$seq,package_hash:$policy}) "
            "CREATE (r:WebReviewRequest {id:$id,state:'pending',payload:$payload,answer:''})"
            "-[:PINNED_SNAPSHOT]->(s),(r)-[:PINNED_RELEASE]->(f),(r)-[:USES_POLICY]->(p),"
            "(r)-[:REVIEWS]->(c) RETURN r.id AS id",
            {"id": ident, "payload": dumps(record), "candidate": record["review"]["candidate"]["fact_id"],
             "binding": envelope["binding"], "seq": envelope["revision"],
             "snapshot": plan["snapshot"], "release": plan["release"], "policy": plan["policy"]},
        ).fetchone()
        if saved is None:
            raise ValueError("missing review checkpoint pins")
        registry.conn.commit()
        registry.conn.flush()
    finally:
        registry.close()
    return "review", read_run(store, ident)


def explain_review(review):
    report = review["checks"]["before"]
    if review["gate"]["status"] == "blocked":
        return ("SHACL confirmed the candidate's proceeding ID. "
                "The routing policy blocked the separate Risk → Financials handoff.")
    if report["conforms"]:
        return "The candidate's reporting scope matches the requested basis."
    return ("SHACL detected a mismatch between the FY2023 as-reported scope and the FY2024 comparative scope. "
            "The evidence graph links to the candidate's SEC row.")


def resolve_review(store, ident, action, message, emit, custom_shapes=None):
    registry = Registry(store)
    try:
        checkpoint = read_checkpoint(registry.conn, ident)
        if checkpoint is None:
            raise ValueError("unknown review checkpoint")
        record, state, _, turns = checkpoint
        if state == "pending":
            review, plan = record["review"], record["plan"]
            if custom_shapes is not None and custom_shapes.strip():
                if len(custom_shapes) > 12000:
                    raise ValueError("custom SHACL shapes exceed size limit")
                Graph().parse(data=custom_shapes, format="turtle")
                review["shapes"] = custom_shapes.strip() + "\n"
                review["shapes_sha256"] = sha(review["shapes"].encode())
                review["custom_shacl_applied"] = True
            reply = explain_review(review) if action == "explain" else ""
            answer = "The reviewer held the answer. The run retains the validation receipt and candidate evidence." if action == "hold" else ""
            if action == "repair":
                prepared = prepare_execution(registry, plan["snapshot"], record["request"], plan["pattern"])
                if dumps(prepared[4]) != dumps(plan) or prepared[2]["revision"] != record["revision"]:
                    raise ValueError("the routing plan no longer matches the checkpoint")
                save_review(registry, ident, finish_review(registry, record, prepared, emit))
                registry.conn.execute(
                    "MATCH (r:WebReviewRequest {id:$id}), (q:OntologyRequest {id:$id}) "
                    "CREATE (r)-[:HAS_EXECUTION]->(q)", {"id": ident},
                )
            registry.conn.execute(
                "MATCH (r:WebReviewRequest {id:$id,state:'pending'}) "
                "CREATE (r)-[:HAS_INTERVENTION]->(:WebUserTurn {sequence:$seq,action:$action,message:$message,reply:$reply}) "
                "SET r.state=$state,r.answer=$answer",
                {"id": ident, "seq": len(turns), "action": action, "message": message, "reply": reply,
                 "state": "pending" if action == "explain" else action, "answer": answer},
            )
            registry.conn.commit()
            registry.conn.flush()
    finally:
        registry.close()
    result = read_run(store, ident)
    return ("review" if result["review_status"] == "pending" else "complete"), result


def serve(store, port, trace_file=None, live=None):
    static = {"/": ("index.html", "text/html; charset=utf-8"),
              "/app.js": ("app.js", "text/javascript; charset=utf-8"),
              "/styles.css": ("styles.css", "text/css; charset=utf-8"),
              "/observability": ("observability.html", "text/html; charset=utf-8"),
              "/observability.css": ("observability.css", "text/css; charset=utf-8"),
              "/observability.js": ("observability.js", "text/javascript; charset=utf-8")}

    class Handler(BaseHTTPRequestHandler):
        def headers_for(self, status, media, length=None):
            self.send_response(status)
            self.send_header("Content-Type", media)
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
            self.end_headers()

        def reply(self, status, body, media="application/json; charset=utf-8"):
            self.headers_for(status, media, len(body))
            self.wfile.write(body)

        def json(self, status, payload):
            self.reply(status, dumps(payload).encode())

        def do_GET(self):
            path = urlsplit(self.path).path
            if path in static:
                name, media = static[path]
                self.reply(200, (WEB / name).read_bytes(), media)
            elif path == "/api/config":
                cases = CASES
                if live:
                    cases = CASES | {"scope": CASES["scope"] | {"question": LIVE_QUESTION,
                                                               "origin": "Live vLLM generation · SEC evidence"}}
                self.json(200, {"cases": cases, "trace_timeline": trace_file is not None})
            elif path == "/api/observability":
                self.json(200, {"spans": recent_spans(trace_file), "enabled": trace_file is not None})
            elif match := re.fullmatch(r"/api/run/([0-9a-f]{32})", path):
                result = read_run(store, match[1]) if store.exists() else None
                self.json(200, result) if result else self.json(404, {"detail": "Run not found."})
            elif path == "/favicon.ico":
                self.reply(204, b"")
            else:
                self.json(404, {"detail": "Page not found."})

        def do_POST(self):
            review = re.fullmatch(r"/api/review/([0-9a-f]{32})", self.path)
            if self.path not in {"/api/run", "/api/run/stream", "/api/chat"} and review is None:
                self.json(404, {"detail": "Page not found."})
                return
            if self.headers.get("Origin") != f"http://{self.headers.get('Host')}" or self.headers.get("Host") not in {
                f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"
            }:
                self.json(403, {"detail": "Open the local workbench to run a review."})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError
                if self.path == "/api/chat":
                    if (set(data) != {"question", "pattern"} or data["pattern"] not in ("ontology", "star")
                            or not isinstance(data["question"], str) or not 0 < len(data["question"].strip()) <= 480):
                        raise ValueError
                elif review:
                    if (not {"message"} <= set(data) <= {"message", "shapes"}
                            or not isinstance(data["message"], str)
                            or not 0 < len(data["message"].strip()) <= 160):
                        raise ValueError
                    if "shapes" in data and data["shapes"] is not None:
                        if not isinstance(data["shapes"], str) or len(data["shapes"]) > 12000:
                            raise ValueError
                elif (set(data) != {"case", "pattern"} or data["case"] not in CASES
                      or data["pattern"] not in ("ontology", "star")):
                    raise ValueError
            except (ValueError, UnicodeDecodeError, TypeError):
                self.json(400, {"detail": "Check the message and routing pattern."})
                return
            if self.path == "/api/chat":
                question = data["question"].strip()
                scenario, years = question_route(question)
                if scenario is None:
                    self.json(422, {"detail": "Ask about Johnson Controls FY2023 or FY2024 inventory turnover, or the environmental remediation proceeding."})
                    return
                if live and scenario == "scope" and years == [2024]:
                    self.stream_run("review.replay", lambda emit: (
                        "complete", run(store, scenario, data["pattern"], emit=emit, live=live, question=question)
                    ))
                    return
                self.stream_run("review.prepare",
                                lambda emit: start_review(store, scenario, data["pattern"], question, years, emit))
                return
            if review:
                message = data["message"].strip()
                action = chat_action(message)
                if action is None:
                    self.json(422, {"detail": "Choose Explain, Recheck, or Hold during review."})
                    return
                ident = review[1]
                prior = read_run(store, ident) if store.is_dir() else None
                if not prior or prior["review_status"] == "complete":
                    self.json(404, {"detail": "Review run not found."})
                    return
                custom_shapes = data.get("shapes")
                if custom_shapes is not None and custom_shapes.strip():
                    try:
                        Graph().parse(data=custom_shapes, format="turtle")
                    except Exception:
                        self.json(400, {"detail": "Invalid SHACL Turtle syntax."})
                        return
                self.stream_run(
                    "review.resolve",
                    lambda emit: resolve_review(store, ident, action, message, emit, custom_shapes=custom_shapes),
                    {"filing.run_id": ident, "filing.review.action": action},
                )
                return
            if self.path == "/api/run/stream":
                self.stream_run("review.replay",
                                lambda emit: ("complete", run(store, data["case"], data["pattern"], emit=emit, live=live)))
                return
            try:
                with span("review.replay", kind="SERVER") as trace:
                    result = run(store, data["case"], data["pattern"], live=live)
                    self.tag_review(trace, result)
                    self.json(200, result)
            except Exception as exc:
                self.log_error("correction failed: %s", exc)
                self.json(500, {"detail": "The review failed. Check the server log."})

        def stream_run(self, name, operation, attributes=None):
            self.headers_for(200, "application/x-ndjson; charset=utf-8")
            connected = True

            def emit(event, payload):
                nonlocal connected
                if event == "start":
                    trace.set_attribute("filing.run_id", payload["request_id"])
                if connected:
                    try:
                        self.wfile.write((dumps({"event": event, "data": payload}) + "\n").encode())
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        connected = False

            try:
                with span(name, attributes, kind="SERVER") as trace:
                    event, result = operation(emit)
                    self.tag_review(trace, result)
                emit(event, result)
            except Exception as exc:
                self.log_error("correction failed: %s", exc)
                emit("error", {"detail": "The review failed. Check the server log."})

        @staticmethod
        def tag_review(trace, result):
            session = result["session"]
            trace.set_attribute("filing.run_id", session["request_id"])
            trace.set_attribute("filing.pattern", session["pattern"])
            trace.set_attribute("filing.review.status", result["review_status"])
            trace.set_attribute("filing.ontology.release_id", session["release"])
            trace.set_attribute("filing.routing.policy_id", session["policy"])

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Filing Relay http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=Path("web-demo-store"))
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--trace-file", type=Path, default=os.environ.get("FILING_RELAY_TRACE_FILE"))
    parser.add_argument("--export-otlp", action="store_true", default=os.environ.get("FILING_RELAY_OTLP") == "1")
    parser.add_argument("--vllm-endpoint", help="Enable the FY2024 live measurement on /api/run")
    parser.add_argument("--vllm-model")
    parser.add_argument("--calculator", action="store_true", help="Give the live model the verified Decimal result")
    args = parser.parse_args()
    live = None
    if args.vllm_endpoint or args.vllm_model:
        if not args.vllm_endpoint or not re.fullmatch(r"http://127\.0\.0\.1:\d+/v1", args.vllm_endpoint) or not args.vllm_model:
            parser.error("Provide a loopback --vllm-endpoint and --vllm-model together.")
        live = (args.vllm_endpoint, args.vllm_model, args.calculator)
    elif args.calculator:
        parser.error("--calculator requires the live vLLM configuration.")
    args.store.parent.mkdir(parents=True, exist_ok=True)
    configure_tracing(args.trace_file, export_otlp=args.export_otlp)
    serve(args.store, args.port, args.trace_file, live)
