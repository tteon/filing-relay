# Filing Relay · Relate traversal reuse

Share one native reference traversal across FinDER agent tasks that need the same question's evidence.

## Use case

Numeric, table, and narrative specialists all start from the same question and its reference passages. Each specialist follows its own ontology class to the relevant evidence spans. Relate can traverse the common first hop once and pass its intermediate node IDs to each specialist.

## How it uses Relate

- **Mode** — In memory for timed runs. Directory mode for the reproducible corpus snapshot. Single file for the included synthetic demo.
- **Why this mode** — The Relate 1.0.1 executor and agent admission run in one Rust process. The in-memory condition measures native read work. The persistent snapshots can be reopened and queried after exit.
- **What the graph models** — One store holds `Agent`, `Task`, and `Session`; released `Ontology`, `Class`, `Property`, and `Axiom`; `Question`, `Passage`, and `Evidence`; and `Memory` grants. `DELEGATES`, `DEPENDS_ON`, `REQUIRES`, `SPECIALIZES_IN`, and `ACCESSES` bind execution to a released route. `HAS_REFERENCE` and `CONTAINS` locate the source span.

The feature-gated research patch adds `Database::agent_traversal_batch`. Each cohort pins one MVCC snapshot. After admission, matching requests reuse the actual passage node IDs from Relate's indexed seek and native edge walk. The cache key binds the anchor ID, memory grant, tenant, and ontology release. A zero-byte budget executes the same operators for each request. [Implementation](agent_traversal.rs)

## Setup and run

Use Rust 1.90+, Python 3 with PyArrow for the corpus, and a fresh Relate source tree from `v1.0.1` (`ef436ce10a54a43c8f84905bc45a8d053d99a0d8`). The measured Git archive has SHA-256 `55aab7fe8991b0e723d5efa0f3bc2cb319c601cf5cc0a5abd5adffa734f9acc0`. The workspace lockfile pins the compiled runner dependencies. [Relate v1.0.1](https://github.com/relatedb/relate/releases/tag/v1.0.1)

From this directory, point `RELATE_SRC` to a fresh copy of the release.

```sh
export RELATE_SRC=/path/to/new/relate-v1.0.1
git clone --depth 1 --branch v1.0.1 https://github.com/relatedb/relate.git "$RELATE_SRC"
python3 apply.py "$RELATE_SRC"
mkdir -p "$RELATE_SRC/runner/src"
cp Cargo.toml Cargo.lock "$RELATE_SRC/runner/"
cp bench.rs "$RELATE_SRC/runner/src/main.rs"
cp finder.rs "$RELATE_SRC/runner/src/finder.rs"
cargo build --release --locked --manifest-path "$RELATE_SRC/runner/Cargo.toml"
BIN="$RELATE_SRC/runner/target/release/agent-traversal-bench"
"$BIN" inspect-demo "$PWD/demo.rl"
```

The demo returns identical metric IDs for the three roles, with three prefix runs independently and one when shared. For the full corpus, use the pinned FinDER Parquet. The runner receives a question and reference packet. The answer key goes to the separate auditor. [FinDER snapshot](https://huggingface.co/datasets/Linq-AI-Research/FinDER/tree/08542df332e2c92ade852db88d9ab2cc581b2e87)

```sh
python3 finder_fixture.py /path/to/finder.parquet finder-input.json finder-gold.json
"$BIN" finder finder-input.json finder-evidence.jsonl finder-store > finder-run.jsonl
python3 finder_audit.py finder-input.json finder-gold.json finder-evidence.jsonl finder-run.jsonl > finder-summary.json
```

## Where the data lives

[`demo.rl`](demo.rl) is an inspectable single-file Relate store with synthetic financial metrics. `finder-store/` is the full corpus snapshot created by the command above. It holds question text, passage text with content hashes, source-span offsets, agent topology, release bindings, and the run record. The answer key stays in `finder-gold.json`. [Measured results](../evidence/finder-relate-traversal-20261125.json)
