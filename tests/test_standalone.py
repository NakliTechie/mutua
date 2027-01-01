import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from argparse import Namespace
from mutua import standalone


class Standalone(unittest.TestCase):
    def test_indexed_placement(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            model = root / "weights"
            model.write_bytes(b"x")
            (root / "ring-model.json").write_text(json.dumps(dict(path=str(model.resolve()), sha256="a"*64)))
            (root / "peer.pin").write_text("b"*64)
            args = Namespace(data=root, model=model, config=Path("example.json"),
                             address="127.0.0.1:4000", port=4001, limit=256, interval=64, wait=90)
            with patch("shutil.which", return_value="mutua-ring"), patch("ssl.create_default_context"), \
                    patch("mutua.standalone.Ring") as ring, patch("sys.stdin", io.StringIO("hello")), \
                    patch("mutua.standalone.Peer.reachable", return_value=True), \
                    patch("mutua.standalone.resume") as request, patch("sys.stdout"), patch("sys.stderr"):
                standalone.ask(args)
                self.assertTrue(ring.call_args.kwargs["standalone"])
                self.assertTrue(ring.call_args.kwargs["checkpoints"])
                self.assertEqual(request.call_args.args[1]().shares, 26)
                self.assertEqual(request.call_args.args[2][0]["content"], "hello")
                args.model = root / "peer.pin"
                with self.assertRaisesRegex(ValueError, "Index"):
                    standalone.ask(args)
