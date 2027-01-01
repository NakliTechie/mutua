"""Request-scoped KV snapshots for a dedicated llama.cpp server with one slot."""
import http.client
import json
from pathlib import Path
import secrets
import ssl

from . import Withdrawn, recover


def _post(ring, plan, path, data):
    conn = http.client.HTTPSConnection("127.0.0.1", ring.port, context=ring.tls,
                                       timeout=ring.request_timeout)
    try:
        conn.request("POST", path, json.dumps(data), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if 500 <= response.status < 600 and plan.lender is not None:
            # A status code alone does not establish that the worker withdrew.
            exited = ring.child.poll()
            if exited == 75 or not ring.peers[plan.lender].reachable():
                ring.close()
                ring.report("withdrawn")
                raise Withdrawn("Worker disappeared before response headers")
        if response.status != 200:
            raise RuntimeError(f"{path} refused ({response.status})")
        result = json.loads(response.read())
        if not isinstance(result, dict) or result.get("error"):
            raise RuntimeError(f"{path} failed")
        return result
    except (ConnectionError, EOFError, http.client.IncompleteRead, ssl.SSLEOFError,
            TimeoutError) as error:
        exited = ring.child.poll()
        ring.close()
        if plan.lender is None:
            raise
        if exited != 75 and (exited is not None or isinstance(error, TimeoutError)):
            if ring.peers[plan.lender].reachable():
                raise
        ring.report("withdrawn")
        raise Withdrawn("Lost worker during checkpointed request") from error
    finally:
        conn.close()


def resume(ring, place, messages, *, limit=256, interval=64, first=None, progress=lambda count: None,
           retries=1, wait_seconds=30):
    """Return one greedy text answer, resuming at the last completed interval.

    The request owns its snapshot. It cannot be resumed by a different process.
    Use one dedicated, trusted server and the same model for the whole call.
    """
    if not ring.checkpoints or not ring.directory:
        raise ValueError("Enter a Ring with checkpoints=True")
    if any(type(x) is not int or x <= 0 for x in (interval, limit)):
        raise ValueError("Expected positive token counts")
    if first is not None and (type(first) is not int or not 0 < first <= interval):
        raise ValueError("First interval must fit inside one checkpoint period")
    if not messages or any(m.get("role") not in ("system", "user", "assistant")
                           or not isinstance(m.get("content"), str)
                           or set(m) - {"role", "content"} for m in messages):
        raise ValueError("Only plain text messages are resumable")
    prefix = None
    generated = []
    saved = 0
    root = Path(ring.directory.name) / "slots"
    snapshot = root / (secrets.token_hex(16) + ".bin")
    pending = snapshot.with_suffix(".pending")

    def attempt(plan):
        nonlocal prefix, saved
        ring.start(plan)

        def post(path, **data):
            return _post(ring, plan, path, data)

        if prefix is None:
            prompt = post("/apply-template", messages=messages,
                          chat_template_kwargs={"enable_thinking": False})["prompt"]
            prefix = post("/tokenize", content=prompt, add_special=True, parse_special=True)["tokens"]
        if saved:
            state = post("/slots/0?action=restore", filename=snapshot.name)
            if state["n_restored"] != saved:
                raise RuntimeError("Incomplete KV restore")
            ring.report(f"restored {saved} positions at output token {len(generated)}")
        while len(generated) < limit:
            size = min(first if first and not generated else interval, limit - len(generated))
            result = post("/completion", prompt=prefix + generated, id_slot=0,
                          temperature=0, seed=1, cache_prompt=True, return_tokens=True,
                          stream=False, n_predict=size)
            tokens = result["tokens"]
            stop = result["stop_type"]
            if (result.get("truncated") or stop not in ("limit", "eos")
                    or not isinstance(tokens, list) or len(tokens) > size
                    or any(type(t) is not int or t < 0 for t in tokens)
                    or (stop == "limit" and len(tokens) != size)):
                raise RuntimeError("Incomplete generation or context overflow")
            timing = result["timings"]
            ring.report(f"decoded {len(tokens)} cached {timing['cache_n']} prefill {timing['prompt_n']}")
            if stop == "eos" or len(generated) + len(tokens) == limit:
                text = post("/detokenize", tokens=generated + tokens)["content"]
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("Empty completion")
                return text
            state = post("/slots/0?action=save", filename=pending.name)
            # llama.cpp samples the last token before adding it to the KV cache.
            expected = len(prefix) + len(generated) + len(tokens) - 1
            if (state["n_saved"] != expected or expected <= 0
                    or not state["n_written"] or pending.stat().st_size != state["n_written"]):
                raise RuntimeError("Incomplete KV snapshot")
            pending.replace(snapshot)
            saved = expected
            generated.extend(tokens)
            ring.report(f"saved {saved} positions {state['n_written']} bytes")
            progress(len(generated))

    try:
        return recover(place, attempt, retries=retries, wait_seconds=wait_seconds)
    finally:
        pending.unlink(missing_ok=True)
        snapshot.unlink(missing_ok=True)
