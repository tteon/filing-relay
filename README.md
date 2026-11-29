# Filing Relay

Verify which SEC filing facts belong together before an AI answer reaches a financial analyst.

![Filing Relay links a plan, a verified event, and a retained source](assets/filing_relay_architecture.png)

## Use case

A filing question can require several tables or disclosures. Similar terms can describe different companies, matters, fiscal periods, or reporting scopes. Filing Relay routes tasks to specialist roles, keeps each amount linked to its evidence, and holds an answer when the required facts cannot be joined safely.

In the synthetic remediation case, the graph contains charges of $4 million and $90 million for different matters. Legal resolves a proceeding ID. Risk and Financials use it to retrieve the matching disclosures. The resulting $4 million amount resolves to the supporting row.

## How it uses Relate

- **Mode** — Directory for the application demos and audit records. In memory for the worker binding pilot. Single file for the packaged native traversal example.
- **Why this mode** — Directory mode keeps each run inspectable after the coordinator exits. The single-file samples are convenient to copy and inspect. The remediation export preserves one completed review, including its policy and actual evidence path.
- **What the graph models** — Requests, evidence requirements, specialist steps, policy and financial ontology revisions, versioned fact snapshots, source slices, actual tool calls, handoffs, answers, and citations.

The Python coordinator calls the embedded Rust engine through `relate-db` and executes Cypher in process. The [native Rust experiment](experiments/finder_log/relate-traversal/README.md) embeds the Relate crate and reuses intermediate node IDs under a pinned snapshot and access grant.

## Setup and run

Use Python 3.12 on macOS or Linux. The first command installs dependencies from PyPI. It needs no model, dataset download, GPU, or API key.

```sh
./run-demo.sh
```

Two separate worker processes run a synthetic Financials → Footnotes handoff. Relate returns a $40 million revenue difference, the two quoted source rows, and the ontology revision. The command also reopens its newly written directory to check the answer.

```sh
./run-demo.sh --inspect demo-store/relate-store
./run-demo.sh --graph demo-store/relate-store
./run-demo.sh --web
```

Open [the local review workbench](http://127.0.0.1:8777). The workbench opens in English. Select **Ontology-guided routing** and ask:

> What are the status, risk, and recorded accrual for the environmental remediation proceeding?

An injected Risk → Financials handoff pauses at the authorization gate. Send `recheck`. The live coordinator runs the approved path, finds $4 million for the identified matter, and stores tool calls and citations. Click a collected fact to see its evidence. This deterministic case uses synthetic evidence and an injected handoff. The Johnson Controls case replays a recorded draft and recalculates against SEC evidence. The web demo runs Relate and pySHACL locally.

For the separate React workbench and all 17 pattern comparisons, use Node.js 22.12 or newer.

```sh
cd experiments/finder_log/workbench-mock
npm ci
npm run dev -- --host 127.0.0.1 --port 8780
```

Open [answer review](http://127.0.0.1:8780), [saved cross-filing responses](http://127.0.0.1:8780/?view=replay), or [pattern comparison](http://127.0.0.1:8780/?view=patterns). This frontend uses bundled examples and measured summaries.

## Where the data lives

- [Application sample](experiments/finder_log/demo-store/relate-store) is a persistent Relate directory. The demo prints the path of each fresh store.
- [Completed remediation audit](experiments/finder_log/remediation-audit.rl) is the portable web review, including the blocked route, five authorized transfers, and the $4 million source.
- [Traversal sample](experiments/finder_log/relate-traversal/demo.rl) is a synthetic, single-file Relate store. With the Relate CLI installed, open it with `relate -d experiments/finder_log/relate-traversal/demo.rl`. A compatible embedded Python client can open it with `relate.connect(path, read_only=True)`.
- The web runner writes interactive checkpoints, final execution, and evidence into `experiments/finder_log/web-demo-store/`.
- [Measurement summaries](experiments/finder_log/evidence) include the fixed FinDER runs. The underlying dataset is distributed by the [FinDER authors](https://huggingface.co/datasets/Linq-AI-Research/FinDER/tree/08542df332e2c92ade852db88d9ab2cc581b2e87).

## Inspect the graph

```sh
./run-demo.sh --audit
./run-demo.sh --audit --store remediation-audit.rl
./run-demo.sh --audit <run-id> --export verified-review.rl
```

The first command reads the latest completed local web review. On a fresh checkout it opens the bundled remediation example. The second command selects that file explicitly. The third exports a named run to a new file and checks it after reopening. Store and export paths are relative to `experiments/finder_log`. Audit output separates `MAY_SEND` authorization from observed `SENT` transfers and prints the source row for the selected proceeding.

In the remediation run, the financial step reads the same proceeding fact that the Legal step returned. The parameter `$id` is the run ID in the web URL. Run this Cypher on the web store after rechecking.

```cypher
MATCH (q:OntologyRequest {id:$id})-[:REQUIRES]->(n:OntologyTaskNeed {id:'charge'})
      -[:REQUIRES]->(p:OntologyTaskNeed)
MATCH (l:OntologyStep {request:$id})-[:FULFILLS]->(p),
      (f:OntologyStep {request:$id})-[:FULFILLS]->(n),
      (l)-[:RETURNED]->(event:QueryableFact)<-[:READ_INPUT]-(f),
      (f)-[:RETURNED]->(amount:QueryableFact)-[:EVIDENCED_BY]->(e:EvidenceSlice)
RETURN event.binding AS proceeding_id, amount.value AS amount,
       amount.unit AS unit, e.payload AS evidence
```

## Measurements

The [engineering retrospective](docs/engineering-retrospective.md) records the submitted workflow, measured effects, and findings that guide further evaluation.

![FinDER edge visits and scheduled role-round slots in separate experiments](assets/finder_benchmarks.png)

- In the native Relate benchmark over 5,703 FinDER questions, clustering same-question requests reduced reference-edge visits from 18,363 to 6,121 per pass. All 615,924 paired reads matched. [Traversal results](experiments/finder_log/evidence/finder-relate-traversal-20261125.json)
- Across 17 communication patterns, task-based routing reserved 10,653 role-round slots versus 58,680 for fixed star with the same final evidence inputs in that comparison. Their actual evidence-ID message counts matched. [Pattern results](experiments/finder_log/evidence/finder-full-independent-20261126.json)
- In an original-source cross-filing development pilot with four issuers and two evidence settings, scope validation plus Decimal calculation met the number, citation, and abstention criteria in **8/8** cases. Scope validation alone met them in **0/8**. [Case receipts](experiments/finder_log/evidence/finder-full-cross-filing-20261126.json)

The traversal and routing figures measure graph and scheduling work. The eight-case financial comparison uses its own source and quality criteria.

### Optional live vLLM workbench

Start an OpenAI-compatible vLLM server on loopback. In the demo environment, install the pinned tracing extras once to enable the trace file.

```sh
experiments/finder_log/.venv/bin/python -m pip install -r experiments/finder_log/requirements-observability.txt
./run-demo.sh --web --vllm-endpoint http://127.0.0.1:8000/v1 \
  --vllm-model YOUR_SERVED_MODEL --calculator --trace-file workbench-spans.jsonl
```

Select the Johnson Controls example. Relate resolves the cost and inventory rows from the FY2024 10-K. The workbench validates the operands, passes the Decimal result to the model, and checks the generated number and ordered fact IDs before rendering it. The model response and evidence remain linked to that request. The default offline demos still work without any model.

In a single-question B200 run, the model returned **8.05** with all three correct operand IDs when it performed the arithmetic. Both routing arms held all nine answers. With the calculator result, each arm verified **9/9** answers at **8.16**. Median end-to-end latency was **1,948 ms** for fixed star and **1,942 ms** for ontology routing. Each served about **0.51 verified answers/s** at concurrency one. The 36 timed requests matched the app, Relate receipt, and vLLM server span by request and trace ID. The timings include a Mac-to-B200 tunnel and cover one issuer and one question. [B200 measurements](experiments/finder_log/evidence/live-workbench-vllm-b200-20261128.json)

### FinDER source review

The formal source-essential evaluation remains open. The original and replacement queues currently have five single-source and six multi-source items with prior internal source review. The cohort gate requires 24 of each, original filing anchors and replayable calculations where applicable. The [blinded review helper](experiments/finder_log/primary_blind_review.py) prepares source-only packets, checks matched trial settings and removes arm labels for judging. The main endpoint requires a correct answer and approved original citations for every required claim.

### Systems appendix

The [vLLM Rust frontend patch](experiments/finder_log/vllm_fd/README.md) receives a sealed request-body descriptor on Linux. In a separate 768-request transport × prefix-cache experiment, FD ingress reduced median caller CPU from 166.6 to 87.1 µs with isolated prefix caching. The measured wall-time differences under matched cache conditions stayed within 0.08 ms. [Transport results](experiments/finder_log/evidence/finder-fd-apc-factorial-b200-20261126.json)

## Project origins

Filing Relay applies earlier work on shared ontology memory and source-bound facts to SEC question answering. This entry implements the Relate schema, source and scope validation, dependency-based routing, two workbenches, and the native Relate and vLLM patches and experiments. It uses the public Relate and vLLM engines, SHACL, and FinDER evaluation data.
