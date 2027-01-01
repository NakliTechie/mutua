import json
import os
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from mutua import choose, recover, Unavailable, Withdrawn, Offer, Model
from mutua.lender import serve, idle_seconds
from mutua.ring import buffered


class Tests(unittest.TestCase):
    model = Model(40, 28000, 2048, 40000, 1)
    studio = Offer("desktop", 24000, 100000000, 1)

    def test_local_first(self):
        self.assertIsNone(choose(self.model, 30048, [], 42, 0).lender)

    def test_smallest(self):
        for local in range(3000, 30048, 285):
            p = choose(self.model, local, [Offer("a", 32000, 1e9, 1)], 50, 600)
            self.assertLessEqual(self.model.footprint(40-p.shares), local)
            self.assertGreater(self.model.footprint(41-p.shares), local)
            self.assertEqual(p.loan_mib, self.model.footprint(p.shares))

    def test_rejections(self):
        for hosts in ([], [Offer("a", 100, 1e8, 0)], [Offer("a", 32000, 1e8, 0, False)]):
            with self.assertRaises(Unavailable):
                choose(self.model, 16000, hosts, 10, 400)
        with self.assertRaises(Unavailable):
            choose(self.model, 16000, [self.studio], 10, 1)
        with self.assertRaises(Unavailable):
            choose(self.model, 2048, [self.studio], 1, 300)

    def test_link(self):
        slow = Offer("slow", 24000, 1e7, 2)
        p = choose(self.model, 16000, [slow, self.studio], 1000, 2, cold=False)
        self.assertEqual(p.lender, "desktop")
        self.assertAlmostEqual(p.transfer_seconds, 1.4)
        with self.assertRaises(ValueError):
            choose(self.model, 30000, [], 3, float("nan"))

    def test_replan(self):
        place = Mock(side_effect=["a", Unavailable(), "b"])
        attempt = Mock(side_effect=[Withdrawn(), "text"])
        self.assertEqual(recover(place, attempt, poll=0.001), "text")
        self.assertEqual(attempt.call_args.args, ("b",))

    def test_bounds(self):
        attempt = Mock(side_effect=Withdrawn())
        with self.assertRaises(Withdrawn):
            recover(lambda: None, attempt)
        self.assertEqual(attempt.call_count, 2)
        with self.assertRaises(Unavailable):
            recover(Mock(side_effect=Unavailable()), attempt, wait_seconds=0)
        with self.assertRaises(ValueError):
            recover(lambda: None, Mock(side_effect=ValueError()))

    def test_stream_commit(self):
        delta = b'data: {"choices":[{"delta":{"content":"a"}}]}'
        end = b'data: {"choices":[{"finish_reason":"stop"}]}'
        done = b'data: [DONE]'
        progress = Mock()
        with self.assertRaises(EOFError):
            buffered([delta], progress)
        with self.assertRaises(ValueError):
            buffered([delta, done], progress)
        self.assertEqual(buffered([delta, end, done], progress), "a")
        progress.assert_called_with(1)

    def test_sensors(self):
        with patch("subprocess.check_output", side_effect=["1", '"HIDIdleTime" = 9000000000', "2", "1", ""]):
            self.assertEqual(idle_seconds(), 9)
            self.assertLess(idle_seconds(), 0)
            self.assertLess(idle_seconds(), 0)

    # 1 January 2027. A manual pause can overlap healthy time only.
    def test_pause_cooldown(self):
        def starts(overlap, paused, unhealthy=None, pause_at=None):
            stop = threading.Event()
            clock = 0
            history = []
            def tick(_):
                nonlocal clock
                clock += 1
                if clock > 14:
                    stop.set()
            def sample():
                if clock == pause_at:
                    paused.add(clock)
                if clock == unhealthy:
                    raise OSError("sensor unavailable")
                return 100
            def notify(line):
                if line.startswith("started"):
                    history.append(clock)
            with patch("mutua.lender.monotonic", lambda: clock), patch.object(stop, "wait", tick), \
                    patch("pathlib.Path.exists", lambda _: clock in paused), \
                    patch("subprocess.Popen") as spawn, patch("mutua.lender.stop_group"):
                spawn.return_value.poll.return_value = None
                serve(["worker"], stop, pause="pause", cooldown=5, poll=1,
                      sample=sample, notify=notify, cooldown_during_pause=overlap)
            return history

        self.assertEqual(starts(False, range(1, 9)), [0, 13])
        self.assertEqual(starts(True, range(1, 9)), [0, 9])
        self.assertEqual(starts(True, range(1, 9), 7), [0, 13])
        self.assertEqual(starts(True, range(1, 3)), [0, 7])
        self.assertEqual(starts(True, range(0, 2)), [5])
        self.assertEqual(starts(True, range(0, 20)), [])
        # Outside a manual pause, sensor recovery keeps its original deadline.
        self.assertEqual(starts(True, [], 2), starts(False, [], 2))
        # A pause arriving mid-sample must preserve an existing healthy interval.
        self.assertEqual(starts(True, {1, 2}, pause_at=5), [0, 7])
        self.assertEqual(starts(True, range(1, 5), 0), [6])

    def test_pause_during_sample(self):
        stop = threading.Event()
        with patch("pathlib.Path.exists", side_effect=[False, True]), \
                patch.object(stop, "wait", lambda _: stop.set()), patch("subprocess.Popen") as spawn:
            serve(["worker"], stop, pause="pause", sample=lambda: 100, cooldown_during_pause=True)
            spawn.assert_not_called()
        with self.assertRaises(ValueError):
            serve(["worker"], stop, cooldown_during_pause=True)

    def test_real_worker_return(self):
        stop = threading.Event()
        events = []
        def notify(msg):
            events.append(msg)
            if len(events) == 4:
                stop.set()
        serve([sys.executable, "-c", "import time; time.sleep(60)"], stop,
              idle=10, cooldown=0, poll=.02, sample=Mock(side_effect=[12, 0, OSError(), 12]), notify=notify)
        self.assertEqual([e.split()[0] for e in events],
                         ["started", "withdrawing", "released", "started", "released"])
        for e in events[::3]:
            with self.assertRaises(ProcessLookupError):
                os.kill(int(e.split()[1]), 0)

class RecoveryChecks(unittest.TestCase):
    # 1 January reverse trial. A reachable peer can already be a replacement.
    def adapter(self):
        from mutua.ring import Ring
        import ssl
        return Ring(["unused"], "m", 2, {"a": Mock()}, 12345, ssl.create_default_context())

    def test_immediate_return(self):
        from mutua import Placement
        adapter = self.adapter()
        adapter.start = Mock()
        adapter.close = Mock()
        adapter.child = Mock()
        adapter.child.poll.return_value = None
        adapter.peers["a"].reachable.return_value = True
        with patch("http.client.HTTPSConnection") as http:
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.__iter__.side_effect = [iter([]), iter([
                b'data: {"choices":[{"delta":{"content":"retry"},"finish_reason":"stop"}]}',
                b'data: [DONE]'])]
            self.assertEqual(adapter.ask(lambda: Placement("a", 1, 10, 0, 0), []), "retry")
            adapter.close.assert_called_once()

    def test_occupied_port(self):
        from mutua import Placement
        import socket
        with socket.socket() as listener, self.adapter() as adapter:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            adapter.port = listener.getsockname()[1]
            with self.assertRaisesRegex(RuntimeError, "port"):
                adapter.start(Placement(None, 0, 0, 0, 0))

    def test_bad_json(self):
        import subprocess
        result = subprocess.run([sys.executable, "-B", "-m", "mutua", "plan", "-"],
                                input="{", capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    # 1 January withdrawal review. The worker must yield even during a slow sample.
    def test_cancel_during_sample(self):
        stop = threading.Event()
        def sample():
            stop.set()
            return 100
        with patch("subprocess.Popen") as spawn, patch("mutua.lender.stop_group"):
            serve(["worker"], stop, sample=sample, notify=lambda _: None)
            spawn.assert_not_called()

    def test_release_before_notification(self):
        stop = threading.Event()
        order = []
        def notify(text):
            if text == "withdrawing":
                order.append("notice")
                stop.set()
        with patch("subprocess.Popen") as spawn, patch("mutua.lender.stop_group", side_effect=lambda _: order.append("stop")):
            spawn.return_value.poll.return_value = None
            serve(["worker"], stop, sample=Mock(side_effect=[70, 0]), poll=.001, notify=notify)
        self.assertEqual(order, ["stop", "notice"])

    def test_exit75_before_ready(self):
        from mutua import Placement
        with self.adapter() as adapter, patch("subprocess.Popen") as spawn, patch("mutua.ring.stop_group"):
            adapter.port = 0
            adapter.peers["a"].address = "example.test:1"
            adapter.peers["a"].pin = "0" * 64
            spawn.return_value.poll.return_value = 75
            with self.assertRaises(Withdrawn):
                adapter.start(Placement("a", 1, 10, 0, 0))

    def test_callback_not_a_lost_connection(self):
        from mutua import Placement
        adapter = self.adapter()
        adapter.start = adapter.close = Mock()
        adapter.child = Mock()
        with patch("http.client.HTTPSConnection") as http:
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.__iter__.return_value = [b'data: {"choices":[{"delta":{"content":"a"}}]}']
            with self.assertRaisesRegex(ConnectionError, "UI gone"):
                adapter.ask(lambda: Placement("a", 1, 10, 0, 0), [],
                            progress=Mock(side_effect=ConnectionError("UI gone")))
            http.assert_called_once()

    def test_expired_replacement(self):
        with patch("mutua.monotonic", side_effect=[0, .1, 2]), patch("mutua.sleep"):
            with self.assertRaises(Unavailable):
                recover(Mock(side_effect=[Unavailable(), "late"]), lambda x: x, wait_seconds=1)

    def test_reject_tool_stream_even_on_disconnect(self):
        from mutua import Placement
        adapter = self.adapter()
        adapter.start = adapter.close = Mock()
        adapter.child = Mock()
        adapter.peers["a"].reachable.return_value = False
        with patch("http.client.HTTPSConnection") as http:
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.__iter__.return_value = [b'data: {"choices":[{"delta":{"tool_calls":[1]}}]}']
            with self.assertRaises(ValueError):
                adapter.ask(lambda: Placement("a", 1, 10, 0, 0), [])
            http.assert_called_once()

    def test_group_empty_after_kill(self):
        from mutua.lender import stop_group
        child = Mock(pid=987654)
        with patch("mutua.lender._signal_group", side_effect=[None, None, None, ProcessLookupError()]) as signal:
            stop_group(child, grace=0)
        self.assertEqual(signal.call_count, 4)

    def test_cli_stop_flag(self):
        from mutua.__main__ import Shutdown
        flag = Shutdown()
        self.assertFalse(flag.is_set())
        flag.request(15, None)
        self.assertTrue(flag.is_set())
        self.assertTrue(flag.wait(1))

    def test_wildcard_listener(self):
        from mutua import Placement
        import socket
        with socket.socket() as listener, self.adapter() as adapter:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("", 0))
            listener.listen()
            adapter.port = listener.getsockname()[1]
            with self.assertRaisesRegex(RuntimeError, "port"):
                adapter.start(Placement(None, 0, 0, 0, 0))

    # 1 January second review. A healthy lender cannot repair a coordinator crash.
    def test_crash_is_not_reclaim(self):
        from mutua import Placement
        adapter = self.adapter()
        adapter.start, adapter.close = Mock(), Mock()
        adapter.child = Mock()
        adapter.child.poll.return_value = 2
        adapter.peers["a"].reachable.return_value = True
        with patch("http.client.HTTPSConnection") as http:
            http.return_value.request.side_effect = ConnectionResetError()
            with self.assertRaises(ConnectionResetError):
                adapter.ask(lambda: Placement("a", 1, 10, 0, 0), [])
            http.assert_called_once()
            adapter.close.assert_called_once()

    def test_final_group_check(self):
        from mutua.lender import stop_group
        with patch("mutua.lender.monotonic", side_effect=[0, 0, 0, 5]), \
             patch("mutua.lender._signal_group", side_effect=[None, None, ProcessLookupError()]) as probe:
            child = Mock(pid=987654)
            stop_group(child, grace=0)
            import signal
            self.assertEqual([c.args for c in probe.call_args_list],
                             [(987654, signal.SIGTERM), (987654, signal.SIGKILL), (987654, 0)])
            child.poll.assert_called_once()
            child.wait.assert_called_once_with(timeout=5)

    def test_exact_deadline(self):
        with patch("mutua.monotonic", side_effect=[0, 1]), self.assertRaises(Unavailable):
            recover(lambda: "late", lambda x: x, wait_seconds=1)

    def test_torn_event(self):
        with self.assertRaises(EOFError):
            buffered([b'data: {"choices": ['], lambda _: None)

    # 1 January third review. Peer withdrawal can coincide with a node failure.
    def test_peer_lost_with_node(self):
        from mutua import Placement
        adapter = self.adapter()
        adapter.start, adapter.close, adapter.child = Mock(), Mock(), Mock()
        adapter.child.poll.return_value = 2
        adapter.peers["a"].reachable.return_value = False
        with patch("http.client.HTTPSConnection") as http:
            http.return_value.request.side_effect = ConnectionResetError()
            with self.assertRaises(Withdrawn):
                adapter.ask(lambda: Placement("a", 1, 10, 0, 0), [], retries=0)
            adapter.close.assert_called_once()

    def test_bad_complete_event(self):
        with self.assertRaises(json.JSONDecodeError):
            buffered([b'data: invalid\n'], lambda _: None)
        with self.assertRaises(EOFError):
            buffered([b'data: {"value":"\xe2'], lambda _: None)

    # 1 January fourth review. Never reclassify a server error as a lost stream.
    def test_inference_error_with_peer_loss(self):
        from mutua import Placement
        adapter = self.adapter()
        adapter.start, adapter.close, adapter.child = Mock(), Mock(), Mock()
        adapter.child.poll.return_value = 2
        adapter.peers["a"].reachable.return_value = False
        with patch("http.client.HTTPSConnection") as http:
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.__iter__.return_value = [b'data: {"error":"bad inference"}\n']
            with self.assertRaisesRegex(RuntimeError, "Inference error"):
                adapter.ask(lambda: Placement("a", 1, 10, 0, 0), [])
            http.assert_called_once()

    def test_transport_loss_selects_second_peer(self):
        from mutua import Placement
        adapter = self.adapter()
        adapter.start, adapter.close, adapter.child = Mock(), Mock(), Mock()
        adapter.child.poll.return_value = 2
        adapter.peers["a"].reachable.return_value = False
        adapter.peers["b"] = Mock()
        offers = [Placement(name, 1, 10, 0, 0) for name in ("a", "b")]
        with patch("http.client.HTTPSConnection") as http:
            conn = http.return_value
            conn.request.side_effect = [ConnectionResetError(), None]
            response = conn.getresponse.return_value
            response.status = 200
            response.__iter__.return_value = [
                b'data: {"choices":[{"delta":{"content":"new"},"finish_reason":"stop"}]}',
                b'data: [DONE]']
            self.assertEqual(adapter.ask(Mock(side_effect=offers), [], retries=1), "new")
            self.assertEqual([c.args[0] for c in adapter.start.call_args_list], offers)
            self.assertEqual(conn.request.call_count, 2)
            adapter.close.assert_called_once()

    # 1 January fifth review. HTTP refusals stop the node without replay.
    def test_server_unavailable(self):
        from mutua import Placement
        adapter = self.adapter()
        adapter.start, adapter.close, adapter.child = Mock(), Mock(), Mock()
        with patch("http.client.HTTPSConnection") as http:
            http.return_value.getresponse.return_value.status = 503
            with self.assertRaisesRegex(RuntimeError, "503"):
                adapter.ask(lambda: Placement("a", 1, 10, 0, 0), [])
            http.assert_called_once()
            adapter.close.assert_called_once()
