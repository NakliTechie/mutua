"""Single-request client for the standalone Apple Silicon bundle."""
import json
import shutil
import ssl
import sys
from pathlib import Path

from . import Model, Offer, choose
from .checkpoint import resume
from .ring import Peer, Ring


def options(parser):
    parser.add_argument("--data", required=True, type=Path, help="Borrower identity directory")
    parser.add_argument("--model", required=True, type=Path, help="Indexed read-only GGUF")
    parser.add_argument("--address", required=True, help="Lender IP:port")
    parser.add_argument("--config", required=True, type=Path, help="Placement JSON")
    parser.add_argument("--port", type=int, default=18425)
    parser.add_argument("--limit", type=int, default=256)
    parser.add_argument("--interval", type=int, default=64)
    parser.add_argument("--wait", type=float, default=90)


def ask(args):
    native = shutil.which("mutua-ring")
    if not native:
        raise ValueError("Add the Mutua native bin directory to PATH")
    root = args.data.resolve()
    index = json.loads((root / "ring-model.json").read_text())
    if args.model.resolve(strict=True) != Path(index["path"]):
        raise ValueError("Index the selected model first")
    config = json.loads(args.config.read_text())
    model = Model(**config.pop("model"))
    if model.weights_mib * 1024**2 < args.model.stat().st_size:
        raise ValueError("Increase weights_mib to cover the model")
    offer, = [Offer(**row) for row in config.pop("offers")]
    if args.limit > config["tokens"]:
        raise ValueError("Limit exceeds the configured transfer estimate")
    peer = Peer(args.address, (root / "peer.pin").read_text().strip())
    tls = ssl.create_default_context(cafile=str(root / "ca.pem"))
    tls.load_cert_chain(root / "node.pem", root / "node.key")
    cmd = [native, "--data-dir", root, "run", "--model", args.model.resolve(),
           "--local-mib", str(config["local_mib"]), "--overhead-mib", str(model.overhead_mib),
           "--port", str(args.port)]

    def report(event):
        print(event, file=sys.stderr, flush=True)

    def place():
        local = model.footprint(model.layers) <= config["local_mib"]
        plan = choose(model, offers=[offer] if not local and peer.reachable() else [],
                      cold=False, **config)
        report(f"selected {plan.shares} of {model.layers} lender shares")
        return plan

    text = sys.stdin.read().strip()
    if not text:
        raise ValueError("Pipe a plain text question into mutua ask")
    with Ring(cmd, index["sha256"], model.layers, {offer.name: peer}, args.port,
              tls, checkpoints=True, report=report, standalone=True) as ring:
        answer = resume(ring, place, [{"role": "user", "content": text}],
                        limit=args.limit, interval=args.interval, wait_seconds=args.wait)
    print(answer)
