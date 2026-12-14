"""Real-time calls over a real WebSocket: slow (about a minute in all), so they run in parallel."""
import asyncio
import contextlib
import io
import json
import random
import tempfile
import threading
import unittest
from pathlib import Path

from callbench import cli, ws
from callbench.audio import frames, voice, write_stereo
from callbench.caller import Script, Step, call
from callbench.metrics import agent_speech, marked_speech, measure
from callbench.protocol import agent_media
from callbench.receptionist import Receptionist, server_url
from callbench.scenarios import booking, load


def cut_in_seed() -> int:
    """The first booking caller with a cut-in."""
    return next(s for s in range(100) if any(step.label == "cut in" for step in booking(s).steps))


class ReferenceReceptionist(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)  # real-time calls: no slow-callback warnings, no debug overhead
    async def test_three_setups_one_caller(self):
        seed = cut_in_seed()
        script = booking(seed)
        receptionists = {name: Receptionist(name, seed=1) for name in ("eager", "patient", "deaf")}
        servers = {name: await r.serve() for name, r in receptionists.items()}
        records = dict(zip(servers, await asyncio.gather(
            *(call(server_url(s), script, seed=seed) for s in servers.values()))))
        await asyncio.sleep(0.3)
        for s in servers.values():
            s.close()
            await s.wait_closed()

        results = {}
        for name, rec in records.items():
            self.assertEqual(rec.ended, "agent hung up", name)
            self.assertEqual(receptionists[name].calls[rec.call_sid]["outcome"], script.expect, name)
            got, truth = measure(rec, agent_speech(rec)), measure(rec, marked_speech(rec))
            self.assertEqual(len(got.replies), len(truth.replies), name)
            for (_, a), (_, b) in zip(got.replies, truth.replies):
                self.assertLessEqual(abs(a - b), 0.041, name)
            results[name] = got
        stop = {name: m.barge_ins[0][1] for name, m in results.items()}
        self.assertLess(stop["eager"], 0.25)  # stops 100 ms into the cut-in, plus detection
        self.assertTrue(0.3 <= stop["patient"] < 0.45)
        self.assertGreater(stop["deaf"], 1.0)  # never stops: plays the menu to the end
        self.assertTrue(all(d >= 1.0 for i, d in results["patient"].replies if records["patient"].turns[i].kind != "dtmf"))
        self.assertEqual(records["eager"].clears and len(records["eager"].clears), 1)
        self.assertEqual(records["deaf"].clears, [])

    async def test_an_agent_that_never_answers(self):
        async def mute(sock):
            while await sock.recv() is not None:
                pass

        server = await ws.serve(mute)
        hello = voice(random.Random(1), 0.6, 150)
        script = Script("mute", [Step("say", hello, label="hi"), Step("hangup")], patience=0.6, retries=2)
        rec = await call(server_url(server), script)
        server.close()
        await server.wait_closed()
        self.assertEqual(rec.ended, "no answer")
        self.assertEqual([t.label for t in rec.turns], ["hi", "hello?", "hello?"])
        m = measure(rec, agent_speech(rec))
        self.assertEqual([i for i, _ in m.dead_air], [0, 1])

    async def test_an_agent_that_hangs_up(self):
        async def rude(sock):
            msg = json.loads(await sock.recv())  # connected
            msg = json.loads(await sock.recv())  # start
            for f in frames(voice(random.Random(2), 0.8, 185).samples):
                await sock.send(agent_media(msg["streamSid"], f))

        server = await ws.serve(rude)
        script = Script("rude", [Step("say", voice(random.Random(1), 1.0, 150)), Step("hangup")], patience=3)
        rec = await call(server_url(server), script)
        server.close()
        await server.wait_closed()
        self.assertEqual(rec.ended, "agent hung up")
        self.assertLess(rec.seconds, 3.0)

    async def test_nothing_listening(self):
        rec = await call("ws://127.0.0.1:9/", booking(0))
        self.assertTrue(rec.ended.startswith("error"))


class Scripts(unittest.TestCase):
    def test_booking_callers_are_reproducible(self):
        a, b = booking(11), booking(11)
        self.assertEqual([s.label for s in a.steps], [s.label for s in b.steps])
        self.assertEqual(a.steps[0].utterance.samples, b.steps[0].utterance.samples)
        self.assertIn(a.expect, ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"))

    def test_json_script_with_a_wav_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            u = voice(random.Random(3), 1.2, 150, seed=9)
            write_stereo(Path(tmp, "hi.wav"), frames(u.samples), frames(u.samples))
            Path(tmp, "call.json").write_text(json.dumps({
                "name": "reschedule", "expect": "Tuesday", "params": {"from": "+15550100"},
                "steps": [{"say": "hi.wav"}, {"say": {"seconds": 1.0}, "when": "barge", "think": 1.2},
                          {"dtmf": "2"}, {"hangup": True}]}), encoding="utf-8")
            s = load(Path(tmp, "call.json"))
            self.assertEqual([st.action for st in s.steps], ["say", "say", "dtmf", "hangup"])
            self.assertEqual(s.steps[0].label, "hi")
            self.assertEqual(len(s.steps[0].utterance.speech), 1)
            self.assertEqual((s.steps[1].when, s.steps[1].think), ("barge", 1.2))
            self.assertEqual(s.params, {"from": "+15550100"})
            Path(tmp, "bad.json").write_text(json.dumps({"steps": [{"dtmf": "22"}]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load(Path(tmp, "bad.json"))


class CommandLine(unittest.TestCase):
    def test_gate_rules(self):
        rules = cli.parse_gate("reply_p95<=1.2, task_done>=0.95")
        self.assertEqual(cli.check_gate(rules, {"reply_p95": 1.1, "task_done": 1.0}), [])
        self.assertEqual(len(cli.check_gate(rules, {"reply_p95": 1.3, "task_done": None})), 2)
        with self.assertRaises(SystemExit):
            cli.parse_gate("latency<1")

    def test_call_command_against_a_served_receptionist(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp, "bookings.jsonl")
            ready, loop = threading.Event(), asyncio.new_event_loop()
            holder = {}

            def serve():
                asyncio.set_event_loop(loop)
                holder["server"] = loop.run_until_complete(Receptionist("eager", log=log).serve())
                ready.set()
                loop.run_forever()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            ready.wait(10)
            url = server_url(holder["server"])
            with contextlib.redirect_stdout(io.StringIO()) as shown:
                code = cli.main(["call", url, "--calls", "1", "--outcome-log", str(log), "--out", tmp, "--quiet",
                                 "--gate", "task_done>=1,talked_over<=1"])

            async def shut_down():
                holder["server"].close()
                await holder["server"].wait_closed()

            asyncio.run_coroutine_threadsafe(shut_down(), loop).result(10)
            loop.call_soon_threadsafe(loop.stop)
            thread.join(10)
            loop.close()
            self.assertEqual(code, 0)
            self.assertIn("| agent | 1 | 100% |", shown.getvalue())
            report = json.loads(Path(tmp, "calls.json").read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["task_done"], 1.0)
            self.assertTrue(Path(tmp, "timeline-001.svg").exists())


if __name__ == "__main__":
    unittest.main()
