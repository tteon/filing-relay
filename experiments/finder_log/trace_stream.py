"""Read observable vLLM SSE events and reconstruct the completion receipt."""

import json
from time import perf_counter


def collect(response, start):
    chunks, tokens, text, reasoning = [], [], [], []
    prompt, usage, finish, first_text = None, None, None, None
    ended = False
    for line in response:
        if not line.startswith(b"data: "):
            continue
        payload = line[6:].strip()
        if payload == b"[DONE]":
            ended = True
            break
        obj = json.loads(payload)
        chunks.append(obj)
        prompt = obj.get("prompt_token_ids") or prompt
        usage = obj.get("usage") or usage
        for option in obj.get("choices", []):
            delta = option.get("delta", {})
            content = delta.get("content") or ""
            if content and first_text is None:
                first_text = round(1000 * (perf_counter() - start), 3)
            text.append(content)
            reasoning.append(delta.get("reasoning") or delta.get("reasoning_content") or "")
            tokens.extend(option.get("token_ids") or [])
            finish = option.get("finish_reason") or finish
    if not ended or not chunks or not usage or not finish:
        raise ValueError("incomplete SSE stream")
    return {
        "id":chunks[0]["id"], "usage":usage, "prompt_token_ids":prompt,
        "choices":[{"finish_reason":finish,"token_ids":tokens,
                    "message":{"content":"".join(text),"reasoning":"".join(reasoning)}}],
        "first_text_ms":first_text, "stream_events":chunks,
    }
