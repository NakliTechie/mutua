"""Adapter for a dedicated, mutually authenticated coordinator."""
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess as sp
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from . import Withdrawn, recover
from .lender import stop_group


@dataclass(frozen=True)
class Peer:
    address: str
    pin: str

    def reachable(self):
        # Only a liveness hint. Ring checks the certificate pin and memory offer.
        host, port = self.address.rsplit(":", 1)
        try:
            with socket.create_connection((host.strip("[]"), int(port)), timeout=1):
                return True
        except OSError:
            return False


def buffered(lines, progress):
    """Commit one plain-text completion only after the server terminates the stream."""
    text = []
    finish = None
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            if finish not in ("stop", "length") or not "".join(text).strip():
                raise ValueError("No finished text answer")
            return "".join(text)
        try:
            event = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            if not line.endswith(b"\n"):
                raise EOFError("Truncated stream event") from exc
            raise
        if event.get("error"):
            raise RuntimeError("Inference error")
        for item in event.get("choices", []):
            delta = item.get("delta", {})
            if item.get("index", 0) or delta.get("tool_calls") or delta.get("function_call"):
                raise ValueError("Only single plain text answers can be retried")
            if delta.get("content"):
                text.append(delta["content"])
                progress(len(text))
            finish = item.get("finish_reason") or finish
    raise EOFError("Stream ended early")


class Ring:
    """One caller per coordinator. Reuse within a context, then release its workers."""

    def __init__(self, command, model, layers, peers, port, tls, *, device="MTL0",
                 startup=420, request_timeout=180, checkpoints=False, report=lambda event: None, standalone=False):
        if not tls.check_hostname or tls.verify_mode != ssl.CERT_REQUIRED:
            raise ValueError("Provide a verifying client TLS context")
        self.command = list(command)
        self.model, self.layers, self.peers = model, layers, peers
        self.port, self.tls, self.device = port, tls, device
        self.startup, self.request_timeout = startup, request_timeout
        self.checkpoints = checkpoints
        self.report = report
        self.standalone = standalone
        self.child = self.current = self.directory = None

    def __enter__(self):
        self.directory = TemporaryDirectory(prefix="mutua-")
        return self

    def __exit__(self, *_):
        self.close()
        self.directory.cleanup()
        self.directory = None

    def close(self):
        if self.child is not None:
            stop_group(self.child)
            self.child = self.current = None

    def start(self, plan):
        if not self.directory:
            raise RuntimeError("Use Ring as a context manager")
        key = plan.lender, plan.shares
        if self.current == key and self.child.poll() is None:
            return
        self.close()
        root = Path(self.directory.name)
        if self.port:
            with socket.socket() as check:
                check.settimeout(1)
                if check.connect_ex(("127.0.0.1", self.port)) == 0:
                    raise RuntimeError("Coordinator port already in use")
        try:
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", self.port))
        except OSError as exc:
            raise RuntimeError("Coordinator port unavailable") from exc
        cmd = self.command.copy()
        if plan.lender is not None:
            peer = self.peers[plan.lender]
            cfg = root / "ring.json"
            cfg.write_text(json.dumps(dict(model=self.model, chunk=512,
                peers=[dict(address=peer.address, pin=peer.pin, layers=plan.shares)],
                local=dict(device=self.device, layers=self.layers-plan.shares))))
            cmd.extend(["--ring", str(cfg)])
        log = root / "node.log"
        with log.open("wb") as out:
            env = os.environ.copy()
            if self.checkpoints:
                slots = root / "slots"
                slots.mkdir(mode=0o700, exist_ok=True)
                env["LLAMA_ARG_SLOT_SAVE_PATH"] = str(slots)
            self.child = sp.Popen(cmd, stdout=out, stderr=sp.STDOUT, env=env, start_new_session=True)
        try:
            deadline = monotonic() + self.startup
            while monotonic() < deadline:
                if self.child.poll() is not None:
                    raise RuntimeError(f"Coordinator exited {self.child.returncode} during startup")
                info = log.read_text(errors="replace")
                if "Ring unavailable" in info or "Ring required:" in info:
                    raise RuntimeError("Ring refused this placement")
                ready = ("Mutua engine ready" in info if self.standalone else
                         plan.lender is None or "office ring is serving" in info)
                if ready:
                    try:
                        with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                            self.current = key
                            self.report("ready")
                            return
                    except OSError:
                        pass
                sleep(0.25)
            raise TimeoutError("Coordinator startup exceeded budget")
        except (RuntimeError, TimeoutError) as exc:
            exited = self.child.poll()
            self.close()
            if plan.lender is not None and (exited == 75 or not peer.reachable()):
                raise Withdrawn("Worker left during startup") from exc
            raise

    def ask(self, place, messages, *, limit=128, progress=lambda count: None,
            retries=1, wait_seconds=30):
        """Buffer output locally. Progress supplies chunk counts, never partial text."""
        body = json.dumps(dict(model=self.model, messages=messages, stream=True,
                               temperature=0, seed=1, max_tokens=limit,
                               chat_template_kwargs={"enable_thinking": False}))

        def attempt(plan):
            self.start(plan)
            callback_failed = False

            def on_progress(count):
                nonlocal callback_failed
                try:
                    progress(count)
                except Exception:
                    callback_failed = True
                    raise

            conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=self.tls,
                                               timeout=self.request_timeout)
            try:
                conn.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
                response = conn.getresponse()
                if 400 <= response.status < 500:
                    raise ValueError(f"Request refused ({response.status})")
                if response.status != 200:
                    raise RuntimeError(f"Inference service returned {response.status}")
                return buffered(response, on_progress)
            except (ConnectionError, EOFError, http.client.IncompleteRead,
                    ssl.SSLEOFError, TimeoutError) as exc:
                if callback_failed or plan.lender is None:
                    raise
                exited = self.child.poll()
                self.close()
                # An explicit retry exit or a missing peer explains the loss.
                # With a live peer, replay only a torn stream from a live node.
                if exited != 75 and (exited is not None or isinstance(exc, TimeoutError)):
                    if self.peers[plan.lender].reachable():
                        raise
                self.report("withdrawn")
                raise Withdrawn("Lender reclaimed memory") from exc
            except (RuntimeError, http.client.HTTPException, OSError):
                # The client talks only to loopback. Fail closed on server
                # rejections, TLS validation failures and protocol errors.
                if not callback_failed:
                    self.close()
                raise
            finally:
                conn.close()

        return recover(place, attempt, retries=retries, wait_seconds=wait_seconds)
