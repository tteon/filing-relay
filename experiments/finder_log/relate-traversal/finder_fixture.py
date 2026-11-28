"""Build reference geometry and a separately held FinDER answer key."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from pyarrow import parquet


DATASET_SHA256 = "213395beb38a075dcc7b23f8e213ccbd2768df0f5c615479c33e10ce8cc267f1"
NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")


def write(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.write("\n")


def spans(text):
    position = 0
    rows = []
    for line in text.splitlines(keepends=True):
        end = position + len(line.rstrip("\r\n"))
        if line.strip():
            rows.append({"start": position, "end": end, "numeric": bool(NUMBER.search(line)),
                         "table": "|" in line or "\t" in line or bool(re.search(r"\S {2,}\$?-?\d", line))})
        position += len(line)
    return rows


def materialize(source, packet, gold):
    digest = sha256(source.read_bytes()).hexdigest()
    if digest != DATASET_SHA256:
        raise ValueError("unexpected FinDER snapshot")
    questions, passages, answers = [], {}, []
    rows = parquet.read_table(source, columns=["_id", "text", "category", "references", "answer"]).to_pylist()
    for index, row in enumerate(rows, 1):
        refs = []
        for text in row["references"]:
            digest = sha256(text.encode()).hexdigest()
            if digest not in passages:
                passages[digest] = {"id": len(passages) + 1, "sha256": digest, "text": text, "spans": spans(text)}
            refs.append(passages[digest]["id"])
        questions.append({"id": index, "finder_id": row["_id"], "question": row["text"],
                          "category": row["category"], "refs": refs})
        answers.append({"id": index, "answer": row["answer"]})
    if (len(questions), len(passages)) != (5703, 5832):
        raise ValueError("incomplete FinDER input")
    write(packet, {"dataset_sha256": DATASET_SHA256, "questions": questions, "passages": list(passages.values())})
    write(gold, answers)
    print(json.dumps({"questions": len(questions), "passages": len(passages),
                      "references": sum(len(q["refs"]) for q in questions),
                      "categories": dict(Counter(q["category"] for q in questions))}))


if __name__ == "__main__":
    materialize(*(Path(value) for value in sys.argv[1:]))
