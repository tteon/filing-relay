# Filing Relay

Verify which SEC filing facts belong together before an AI answer reaches a financial analyst.

## Use case

A filing question can require several tables or disclosures. Similar terms can describe different companies, matters, fiscal periods, or reporting scopes. Filing Relay routes tasks to specialist roles, keeps each amount linked to its evidence, and holds an answer when the required facts cannot be joined safely.

In the synthetic remediation case, the graph contains charges of $4 million and $90 million for different matters. Legal resolves a proceeding ID. Risk and Financials use it to retrieve the matching disclosures. The resulting $4 million amount resolves to the supporting row.

## How it uses Relate

- **Mode** — Directory for the application demos and audit records. In memory for the worker binding pilot. Single file for the packaged native traversal example.
- **Why this mode** — Directory mode keeps each run inspectable after the coordinator exits. The single-file sample is convenient to copy and inspect.
- **What the graph models** — Requests, evidence requirements, specialist steps, policy and financial ontology revisions, versioned fact snapshots, source slices, actual tool calls, handoffs, answers, and citations.

The Python coordinator calls the embedded Rust engine through `relate-db` and executes Cypher in process. The [native Rust experiment](experiments/finder_log/relate-traversal/README.md) embeds the Relate crate and reuses intermediate node IDs under a pinned snapshot and access grant. A separate [vLLM Rust frontend patch](experiments/finder_log/vllm_fd/README.md) can receive a sealed request-body descriptor on Linux.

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

Open [the local review workbench](http://127.0.0.1:8777). Select the Relate routing option and ask:

> What are the status, risk, and recorded accrual for the environmental remediation proceeding?

An injected Risk → Financials handoff pauses at the authorization gate. Send `recheck`. The live coordinator runs the approved path, finds $4 million for the identified matter, and stores tool calls and citations. Click a collected fact to see its evidence. The screen uses labeled synthetic evidence for this question and uses a recorded draft for the Johnson Controls example.

For the separate React workbench and all 17 pattern comparisons, use Node.js 22.12 or newer.

```sh
cd experiments/finder_log/workbench-mock
npm ci
npm run dev -- --host 127.0.0.1 --port 8780
```

Open [answer review](http://127.0.0.1:8780), [saved cross-filing responses](http://127.0.0.1:8780/?view=replay), or [pattern comparison](http://127.0.0.1:8780/?view=patterns). This frontend uses bundled examples and measured summaries.

## Where the data lives

- [Application sample](experiments/finder_log/demo-store/relate-store) is a persistent Relate directory. The demo prints the path of each fresh store.
- [Traversal sample](experiments/finder_log/relate-traversal/demo.rl) is a synthetic, single-file Relate store. With the Relate CLI installed, open it with `relate -d experiments/finder_log/relate-traversal/demo.rl`. A compatible embedded Python client can open it with `relate.connect(path, read_only=True)`.
- The web runner writes interactive checkpoints, final execution, and evidence into `experiments/finder_log/web-demo-store/`.
- [Measurement summaries](experiments/finder_log/evidence) include the fixed FinDER runs. The underlying dataset is distributed by the [FinDER authors](https://huggingface.co/datasets/Linq-AI-Research/FinDER/tree/08542df332e2c92ade852db88d9ab2cc581b2e87).

## Inspect the graph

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

- In the native Relate benchmark over 5,703 FinDER questions, clustering same-question requests reduced reference-edge visits from 18,363 to 6,121 per pass. All 615,924 paired reads matched. [Traversal results](experiments/finder_log/evidence/finder-relate-traversal-20261125.json)
- Across 17 communication patterns, task-based routing reserved 10,653 role-round slots versus 58,680 for fixed star with the same final evidence inputs in that comparison. Their actual evidence-ID message counts matched. [Pattern results](experiments/finder_log/evidence/finder-full-independent-20261126.json)
- In the Rust frontend transport experiment, FD ingress reduced median caller CPU from 166.6 to 87.1 µs with isolated prefix caching. Cache sharing and request transport had separate controls. [Transport results](experiments/finder_log/evidence/finder-fd-apc-factorial-b200-20261126.json)

The demos and the measurements use separate workloads. Engine timing and answer quality each have their own comparison.

## Project origins

Filing Relay applies earlier work on shared ontology memory and source-bound facts to SEC question answering. This entry implements the Relate schema, source and scope validation, dependency-based routing, two workbenches, and the native Relate and vLLM patches and experiments. It uses the public Relate and vLLM engines, SHACL, and FinDER evaluation data.
