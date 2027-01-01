"""Example for an already enrolled Ring pair. Never expose raw RPC on a LAN."""
import argparse
import json
import ssl
from pathlib import Path
from mutua import Model, Offer, choose
from mutua.ring import Ring, Peer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Placement JSON, as in example.json")
    parser.add_argument("--address", required=True, help="Worker host:port")
    parser.add_argument("--pin", required=True, help="Enrolled worker fingerprint")
    parser.add_argument("--data", required=True, type=Path, help="Enrolled coordinator directory")
    parser.add_argument("--client-cert", required=True)
    parser.add_argument("--client-key", required=True)
    parser.add_argument("--model", required=True, type=Path, help="Local GGUF file")
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--port", type=int, default=18425)
    args = parser.parse_args()
    data = json.loads(args.config.read_text())
    profile = Model(**data.pop("model"))
    if profile.weights_mib * 1024**2 < args.model.stat().st_size:
        parser.error("Increase weights_mib to cover the model file")
    offer, = [Offer(**row) for row in data.pop("offers")]
    peer = Peer(args.address, args.pin)
    tls = ssl.create_default_context(cafile=str(args.data / "ca.pem"))
    tls.load_cert_chain(args.client_cert, args.client_key)
    cmd = ["emergic-node", "--data-dir", args.data, "run", "--model-path", args.model,
           "--model-id", args.model_id, "--engine-port", str(args.port), "--slots", "1",
           "--ctx-size", "8192", "--advertise-host", "127.0.0.1", "--always-on"]

    def place():
        if profile.footprint(profile.layers) <= data["local_mib"]:
            return choose(profile, offers=[], **data)
        return choose(profile, offers=[offer] if peer.reachable() else [], **data)

    question = input("Question: ")
    with Ring(cmd, args.model_id, profile.layers, {offer.name: peer}, args.port, tls) as ring:
        print(ring.ask(place, [{"role": "user", "content": question}]))


if __name__ == "__main__":
    main()
