# vLLM Rust request-body FD ingress

The Linux patch adds a Unix socket to the vLLM v0.29.0 Rust frontend. It
receives one fully sealed JSON body descriptor, maps the file read-only,
and passes the mapping to the existing Axum chat handler in the same
process. The handler renders the prompt and calls the existing engine.
The response starts with a two-byte network-order HTTP status followed
by the handler body until EOF. A streaming request returns SSE bytes.
[Upstream Rust frontend](https://github.com/vllm-project/vllm/blob/v0.29.0/rust/README.md)

## Build and start

Use Linux, Rust 1.96, the existing vLLM v0.29 runtime, and a clean source
checkout at tag `v0.29.0`. Set `RELATE_FD_PATCH` to this directory and
`VLLM_SRC` to the upstream checkout. Set `MODEL_DIR` to a local checkpoint.

```sh
python "$RELATE_FD_PATCH/apply.py" "$VLLM_SRC"
cargo build --locked --manifest-path "$VLLM_SRC/rust/Cargo.toml" -p vllm-cmd
private_dir=$(mktemp -d /tmp/vllm-body.XXXXXX)
export VLLM_REQUEST_FD_SOCKET="$private_dir/body.sock"
export VLLM_USE_RUST_FRONTEND=1
export VLLM_RUST_FRONTEND_PATH="$VLLM_SRC/rust/target/debug/vllm-rs"
vllm serve "$MODEL_DIR" --served-model-name fd-qwen --host 127.0.0.1 --port 18476
```

From a second terminal on the same host and UID, set
`VLLM_REQUEST_FD_SOCKET` to the socket path from the launch terminal.

```sh
PYTHONPATH="$RELATE_FD_PATCH" python - "$VLLM_REQUEST_FD_SOCKET" <<'PY'
import json
import sys
from client import post

request = {"model": "fd-qwen", "messages": [{"role": "user", "content": "Say hello."}],
           "max_tokens": 20, "chat_template_kwargs": {"enable_thinking": False}}
status, body = post(sys.argv[1], json.dumps(request).encode())
print(status, body.decode())
PY
```

## Inspect the measured path

`qualify.py` loads one question per FinDER category from the existing
scale packet, persists each exact request in a directory-mode Relate
store, reopens the store, and sends each body by HTTP and FD. It compares
prompt token IDs, generated token IDs, content, finish reason and usage
on both JSON and SSE. Each sender writes one version byte, `0x01`, and
passes the FD with `SCM_RIGHTS`. The socket must sit in a caller-owned
mode-0700 directory. The receiver checks peer UID, descriptor count,
seals, file type and an 8 MiB bound. Ordinary route middleware still
applies. This protocol carries no API-key header, so a frontend that
requires such a header rejects these requests. On shutdown the listener
closes and active FD connections are cancelled.

The producer still serializes JSON and writes it into the memfd. The
Rust frontend still parses JSON, allocates the parsed request and passes
tokens to the engine. The measured difference is request body bytes on
the socket. The experiment used prefix caching disabled.
[B200 report](../evidence/finder-fd-apc-factorial-b200-20261126.json)
