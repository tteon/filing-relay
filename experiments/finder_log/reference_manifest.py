"""Materialize the full FinDER corpus with reference-only model inputs."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path

import pyarrow.parquet as parquet

from pilot import DATASET_SHA256


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_records(path, records):
    with path.open("x", encoding="utf-8") as output:
        for record in records:
            output.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        output.flush()
        os.fsync(output.fileno())
    return sha256(path)


def materialize(dataset, root):
    source_hash = sha256(dataset)
    if source_hash != DATASET_SHA256:
        raise ValueError("unexpected FinDER snapshot")
    refs, origins = {}, []
    categories = Counter()
    rows = parquet.ParquetFile(dataset)
    for batch in rows.iter_batches(columns=["_id", "category", "references"]):
        for row in batch.to_pylist():
            categories[row["category"]] += 1
            for index, text in enumerate(row["references"]):
                digest = hashlib.sha256(text.encode()).hexdigest()
                refs.setdefault(digest, text)
                origins.append({"item_id": row["_id"], "ordinal": index, "reference_sha256": digest})

    root.mkdir(mode=0o700)
    references = root / "model-input"
    custodian = root / "custodian"
    for directory in (references, custodian):
        directory.mkdir(mode=0o700)
    model_path = references / "references.jsonl"
    model_sha = write_records(model_path, (
        {"reference_sha256": digest, "text": text} for digest, text in sorted(refs.items())
    ))
    origin_path = custodian / "origins.jsonl"
    origin_sha = write_records(origin_path, origins)
    origins_by_ref = Counter(item["reference_sha256"] for item in origins)
    if set(origins_by_ref) != set(refs):
        raise ValueError("incomplete reference origin index")
    report = {
        "dataset_sha256": source_hash, "scope": "full_corpus_exploration", "rows": rows.metadata.num_rows,
        "reference_slots": len(origins), "distinct_reference_texts": len(refs),
        "category_rows": dict(categories), "model_input_sha256": model_sha, "origin_index_sha256": origin_sha,
        "reference_to_filing_status": "unresolved",
    }
    write_records(root / "manifest.json", [report])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(materialize(args.data, args.out), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
