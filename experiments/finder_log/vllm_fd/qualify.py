"""Reopen Relate request bodies and compare real Rust vLLM HTTP and FD responses."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import relate

from client import MAX_BODY, SEALS, exchange, post, sealed_body


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def http(address, body):
    req = Request(address, data=body, headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=120) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, error.read()


def fingerprint(body, streaming):
    if not streaming:
        result = json.loads(body)
        choice, = result["choices"]
        return {"prompt_ids": result["prompt_token_ids"], "output_ids": choice["token_ids"],
                "message": choice["message"], "finish": choice["finish_reason"], "usage": result["usage"]}
    events = [line[6:] for line in body.splitlines() if line.startswith(b"data: ")]
    if not events or events.pop() != b"[DONE]":
        raise ValueError("incomplete model stream")
    result = {"prompt_ids": None, "output_ids": [], "message": "", "finish": None, "usage": None}
    for raw in events:
        event = json.loads(raw)
        if event.get("prompt_token_ids") is not None:
            result["prompt_ids"] = event["prompt_token_ids"]
        if event.get("usage") is not None:
            result["usage"] = event["usage"]
        for choice in event["choices"]:
            result["message"] += choice["delta"].get("content") or ""
            result["output_ids"].extend(choice.get("token_ids") or [])
            result["finish"] = choice.get("finish_reason") or result["finish"]
    return result


def invalid_requests(socket_path, address):
    valid = sealed_body(b"{}")
    unsealed = os.memfd_create("unsealed", os.MFD_ALLOW_SEALING | os.MFD_CLOEXEC)
    oversize = os.memfd_create("oversize", os.MFD_ALLOW_SEALING | os.MFD_CLOEXEC)
    try:
        os.write(unsealed, b"{}")
        os.ftruncate(oversize, MAX_BODY + 1)
        fcntl.fcntl(oversize, fcntl.F_ADD_SEALS, SEALS)
        checks = {"missing_fd": exchange(socket_path, [])[0],
                  "extra_fds": exchange(socket_path, [valid, valid])[0],
                  "truncated_control": exchange(socket_path, [valid] * 64)[0],
                  "unknown_version": exchange(socket_path, [valid], version=b"\xff")[0],
                  "unsealed": exchange(socket_path, [unsealed])[0],
                  "oversize": exchange(socket_path, [oversize])[0]}
    finally:
        os.close(valid)
        os.close(unsealed)
        os.close(oversize)
    assert set(checks.values()) == {400}, checks
    malformed = b"{"
    direct, copied = post(socket_path, malformed), http(address, malformed)
    assert direct == copied and direct[0] >= 400, (direct, copied)
    return checks | {"malformed_json_same_router": direct[0]}


def qualify(root, packet, socket_path, address):
    selected = {}
    for key, row in sorted(json.loads(packet.read_text()).items()):
        selected.setdefault(row["category"], (key, row))
    if len(selected) != 8:
        raise ValueError("expected all eight FinDER categories")
    store = root / "request-store"
    connection = relate.connect(str(store))
    request_bytes = {}
    try:
        for index, (category, (key, row)) in enumerate(sorted(selected.items())):
            first = row["sources"][0]
            body = {"model": "fd-qwen", "messages": [{"role": "system", "content":
                            "Answer in one sentence from the provided excerpt."}, {"role": "user", "content":
                            row["text"] + "\n" + json.dumps(first["lines"], ensure_ascii=False)}],
                    "stream": bool(index % 2), "temperature": 0, "seed": 123, "max_tokens": 24,
                    "return_token_ids": True, "chat_template_kwargs": {"enable_thinking": False}}
            if body["stream"]:
                body["stream_options"] = {"include_usage": True}
            payload = encode(body)
            request_bytes[key] = payload
            connection.execute("CREATE (:RequestBody {id:$key,body:$body,sha:$sha,category:$category})",
                               {"key": key, "body": payload.decode(), "sha": digest(payload), "category": category})
        connection.commit()
        connection.flush()
    finally:
        connection.close()
    outcomes = []
    connection = relate.connect(str(store), read_only=True)
    try:
        for index, key in enumerate(sorted(request_bytes)):
            row = connection.execute("MATCH (b:RequestBody {id:$key}) RETURN b.body AS body,b.sha AS sha",
                                     {"key": key}).fetchone()
            payload = row["body"].encode()
            assert payload == request_bytes[key] and digest(payload) == row["sha"]
            stream = json.loads(payload)["stream"]
            record = {"id": key, "body_bytes": len(payload), "body_sha": row["sha"], "stream": stream}
            methods = {"fd": lambda: post(socket_path, payload), "http": lambda: http(address, payload)}
            receipt = {}
            for name in ("fd", "http") if index % 2 else ("http", "fd"):
                begin = perf_counter()
                status, result = methods[name]()
                (root / f"{key}-{name}.response").write_bytes(result)
                if status != 200:
                    raise RuntimeError(f"{name} returned {status}: {result[:500]!r}")
                receipt[name] = fingerprint(result, stream)
                record[name + "_elapsed_s"] = perf_counter() - begin
            assert receipt["fd"] == receipt["http"], (key, receipt)
            fp = receipt["fd"]
            assert len(fp["prompt_ids"]) == fp["usage"]["prompt_tokens"]
            assert 0 < len(fp["output_ids"]) == fp["usage"]["completion_tokens"]
            outcomes.append(record | {"prompt_tokens": len(fp["prompt_ids"]), "output_tokens": len(fp["output_ids"]),
                                      "prompt_ids_sha": digest(encode(fp["prompt_ids"])),
                                      "output_ids_sha": digest(encode(fp["output_ids"]))})
    finally:
        connection.close()
    failed = invalid_requests(socket_path, address)
    total = sum(row["body_bytes"] for row in outcomes)
    result = {"pairs": len(outcomes), "streaming_pairs": sum(row["stream"] for row in outcomes),
              "http_body_bytes": total, "fd_socket_payload_bytes": 0, "fd_protocol_bytes": len(outcomes),
              "expected_rejections": failed, "receipts": outcomes}
    (root / "qualification.json").write_bytes(encode(result) + b"\n")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--packet", type=Path, required=True)
    cli.add_argument("--socket", type=Path, required=True)
    cli.add_argument("--address", required=True)
    a = cli.parse_args()
    qualify(a.root, a.packet, a.socket, a.address)
