import unittest

from callbench.caller import CallRecord, Turn
from callbench.metrics import accuracy, marked_speech, measure, pct, summary
from callbench.report import accuracy_table, summary_table, timeline


def record(turns, seconds=20.0, marks=(), clears=(), expect=None):
    frames = [b"\xff" * 160] * int(seconds / 0.02)
    return CallRecord("CA1", "test", frames, frames, turns, "agent hung up", list(clears), list(marks), expect=expect)


def say(start, end, label="say", when="reply", agent=False, speech=None):
    return Turn("say", label, when, start, end, speech or [(start, end)], agent)


class Measure(unittest.TestCase):
    def test_reply_delay_and_dead_air(self):
        rec = record([say(2.0, 4.0), say(6.0, 7.0), Turn("dtmf", "key 2", "reply", 12.0, 12.0, [], False)])
        agent = [(0.0, 1.5), (4.5, 5.5), (9.5, 11.0), (12.4, 14.0)]
        m = measure(rec, agent)
        self.assertEqual(m.replies, [(0, 0.5), (1, 2.5), (2, 0.4)])
        self.assertEqual(m.dead_air, [(1, 2.5)])
        self.assertEqual(m.talk_overs, [])
        self.assertEqual(m.barge_ins, [])

    def test_no_answer_before_the_caller_speaks_again(self):
        rec = record([say(2.0, 3.0), say(8.0, 8.5, label="hello?")])
        m = measure(rec, [(0.0, 1.0), (9.0, 10.0)])
        self.assertEqual(m.replies, [(1, 0.5)])
        self.assertEqual(m.dead_air, [(0, 5.0)])

    def test_talk_over_during_a_mid_sentence_pause(self):
        turn = say(2.0, 6.0, speech=[(2.0, 3.5), (4.3, 6.0)])  # paused 3.5-4.3
        rec = record([turn])
        m = measure(rec, [(4.0, 4.6), (6.4, 8.0)])
        self.assertEqual(m.talk_overs, [(0, 4.0)])
        self.assertEqual(m.replies, [(0, 0.4)])  # the real answer came after the caller finished

    def test_barge_in_stop(self):
        rec = record([say(1.0, 2.0), say(5.0, 6.0, when="barge", agent=True)])
        m = measure(rec, [(2.5, 5.12), (6.5, 8.0)])
        self.assertEqual(m.barge_ins, [(1, 0.12)])
        self.assertEqual(m.replies, [(0, 0.5), (1, 0.5)])

    def test_agent_that_talks_through_the_whole_turn(self):
        rec = record([say(1.0, 2.0), say(4.0, 5.0, when="barge", agent=True)])
        m = measure(rec, [(2.5, 6.0)])
        self.assertEqual(m.barge_ins, [(1, 2.0)])
        self.assertEqual(m.replies, [(0, 0.5)])  # nothing to time for turn 1: the agent never stopped
        self.assertEqual(m.dead_air, [])

    def test_task(self):
        m = measure(record([], expect="Tuesday"), [])
        self.assertFalse(m.task_done)
        m.outcome = " tuesday"
        self.assertTrue(m.task_done)
        self.assertIsNone(measure(record([]), []).task_done)


class Marks(unittest.TestCase):
    def test_spans_from_marks(self):
        marks = [(0.04, "s1:start", False), (2.28, "s1:end", False),
                 (6.32, "s2:start", False), (7.26, "s2:end", True),  # cleared at 7.26
                 (7.26, "s3:start", True), (7.26, "s3:end", True),  # never played
                 (8.56, "s4:start", False), (11.48, "s4:end", False), (11.50, "custom", False)]
        spans = marked_speech(record([], marks=marks))
        self.assertEqual([(round(a, 2), round(b, 2)) for a, b in spans], [(0.04, 2.28), (6.32, 7.26), (8.56, 11.48)])

    def test_back_to_back_prompts_merge(self):
        marks = [(1.0, "s1:start", False), (2.0, "s1:end", False), (2.0, "s2:start", False), (3.0, "s2:end", False)]
        self.assertEqual(marked_speech(record([], marks=marks)), [(1.0, 3.0)])


class Summaries(unittest.TestCase):
    def test_percentiles(self):
        self.assertIsNone(pct([], 0.5))
        self.assertEqual(pct([3.0], 0.95), 3.0)
        self.assertEqual(pct([1.0, 2.0, 3.0, 4.0], 0.5), 2.5)
        self.assertAlmostEqual(pct(list(map(float, range(1, 101))), 0.95), 95.05)

    def test_summary_and_accuracy(self):
        rec = record([say(2.0, 4.0), say(6.0, 7.0, when="barge", agent=True)], expect="Monday")
        got = measure(rec, [(4.52, 6.14), (7.5, 9.0)])
        truth = measure(rec, [(4.5, 6.12), (7.5, 9.0)])
        got.outcome = truth.outcome = "Monday"
        s = summary([got])
        self.assertEqual((s["calls"], s["task_done"], s["barge_ins"], s["stopped_1s"]), (1, 1.0, 1, 1.0))
        self.assertAlmostEqual(s["reply_p50"], 0.51)
        a = accuracy([(got, truth)])
        self.assertEqual(a["reply delay"]["pairs"], 2)
        self.assertAlmostEqual(a["reply delay"]["max_ms"], 20.0)
        self.assertEqual(a["talk-over"], {"calls": 1, "agree": 1})
        self.assertIn("| x | 1 | 100% |", summary_table({"x": s}))
        self.assertIn("reply delay | 2 turns", accuracy_table(a))

    def test_timeline_draws_every_part(self):
        turns = [say(2.0, 4.0, speech=[(2.0, 3.0), (3.6, 4.0)]), say(6.0, 7.0, when="barge", agent=True),
                 Turn("dtmf", "key 3", "reply", 9.0, 9.0, [], False)]
        rec = record(turns, seconds=12.0, clears=[6.12])
        agent = [(0.0, 1.5), (3.3, 3.8), (4.5, 6.12), (7.5, 8.5), (9.4, 11.0)]
        m = measure(rec, agent)
        svg = timeline(rec, m, agent, "a & b")
        self.assertTrue(svg.startswith("<svg") and svg.rstrip().endswith("</svg>"))
        self.assertIn("a &amp; b", svg)
        self.assertIn("talked over", svg)
        self.assertIn("stopped", svg)
        self.assertIn("key 3", svg)
        self.assertEqual(svg.count('class="agent"'), len(agent))


if __name__ == "__main__":
    unittest.main()
