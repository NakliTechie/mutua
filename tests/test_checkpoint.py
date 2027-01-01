from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from mutua import Withdrawn
from mutua.checkpoint import resume


class TestCheckpoint(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "slots"
        self.root.mkdir()
        self.ring = SimpleNamespace(directory=temp, checkpoints=True, start=Mock(), report=Mock())
        self.messages = [{"role": "user", "content": "hi"}]
        self.place = Mock(side_effect=["a", "b"])
        self.calls = []
        self.restore_count = 3

    def server(self, ring, plan, path, data):
        self.calls.append((plan, path, data))
        if path == "/apply-template":
            return dict(prompt="hi")
        if path == "/tokenize":
            return dict(tokens=[1, 2])
        if path == "/slots/0?action=save":
            (self.root / data["filename"]).write_bytes(b"abc")
            return dict(n_written=3, n_saved=3)
        if path == "/slots/0?action=restore":
            self.assertEqual((self.root / data["filename"]).read_bytes(), b"abc")
            return dict(n_restored=self.restore_count)
        if path == "/detokenize":
            self.assertEqual(data["tokens"], [3, 4, 5, 6])
            return dict(content="answer")
        self.assertEqual(path, "/completion")
        if len(data["prompt"]) == 2:
            self.assertEqual(plan, "a")
            return dict(tokens=[3, 4], stop_type="limit", timings=dict(cache_n=0, prompt_n=2))
        self.assertEqual(data["prompt"], [1, 2, 3, 4])
        if plan == "a":
            raise Withdrawn()
        return dict(tokens=[5, 6], stop_type="limit", timings=dict(cache_n=3, prompt_n=1))

    def run_answer(self):
        with patch("mutua.checkpoint._post", side_effect=self.server):
            return resume(self.ring, self.place, self.messages, limit=4, interval=2)

    def test_resume_exact_ids_on_replacement(self):
        self.assertEqual(self.run_answer(), "answer")
        self.assertIn(("b", "/slots/0?action=restore"), [(a,b) for a,b,_ in self.calls])
        self.assertFalse(list(self.root.iterdir()))

    def test_wrong_restore_count_stops_and_cleans(self):
        self.restore_count = 2
        with self.assertRaisesRegex(RuntimeError, "Incomplete KV"):
            self.run_answer()
        self.assertFalse(list(self.root.iterdir()))

    def test_disabled(self):
        self.ring.checkpoints = False
        with self.assertRaises(ValueError):
            self.run_answer()
        self.place.assert_not_called()

    def test_reject_tool_calls(self):
        self.messages[0]["tool_calls"] = [{}]
        with self.assertRaises(ValueError):
            self.run_answer()
        self.place.assert_not_called()
