"""Turn-taking measurements, from the audio the caller heard.

callbench knows its own side exactly (it made the audio) and finds the agent's speech with the VAD,
the same way for any agent. From the two it measures, per caller turn:

  reply delay   from the end of the caller's speech to the agent's first sound after it
  talk-over     the agent starts speaking while the caller is mid-turn (including mid-sentence pauses)
  barge-in stop the caller cuts in while the agent speaks: time until the agent goes quiet
  dead air      a reply that takes 2 s or more, or none before the caller has to speak again

The same functions run on the agent's real speech when that is known (the reference receptionist
marks every prompt), which is how the benchmark checks callbench's own accuracy.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

from .caller import CallRecord, Turn
from .vad import segments

DEAD_AIR_S = 2.0
STOP_WITHIN_S = 1.0

Segments = list[tuple[float, float]]


@dataclass
class CallMetrics:
    call_sid: str
    script: str
    ended: str
    seconds: float
    replies: list[tuple[int, float]] = field(default_factory=list)  # (turn, delay)
    talk_overs: list[tuple[int, float]] = field(default_factory=list)  # (turn, when)
    barge_ins: list[tuple[int, float]] = field(default_factory=list)  # (turn, seconds until quiet)
    dead_air: list[tuple[int, float]] = field(default_factory=list)  # (turn, silence)
    expect: str | None = None
    outcome: str | None = None

    @property
    def task_done(self) -> bool | None:
        if self.expect is None:
            return None
        return self.outcome is not None and self.outcome.strip().casefold() == self.expect.strip().casefold()

    def to_dict(self) -> dict:
        return {**asdict(self), "task_done": self.task_done}


def agent_speech(record: CallRecord) -> Segments:
    """The agent's speech as the caller heard it, found by the VAD."""
    return segments(record.agent)


def marked_speech(record: CallRecord) -> Segments:
    """The agent's speech from `<id>:start` / `<id>:end` marks, when the agent sends them.

    callbench notes the moment playback passes each mark (or the moment `clear` drops it), so
    this is the exact span of each prompt as played: the ground truth for the benchmark.
    """
    starts: dict[str, float] = {}
    out: Segments = []
    for when, name, cleared in record.marks:
        sid, _, edge = name.partition(":")
        if edge == "start" and not cleared:
            starts[sid] = when
        elif edge == "end" and sid in starts:
            a = starts.pop(sid)
            if when > a:
                out.append((a, when))
    out.sort()
    merged: Segments = []
    for a, b in out:
        if merged and a <= merged[-1][1] + 1e-9:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def _speech_end(turn: Turn) -> float:
    return turn.speech[-1][1] if turn.speech else turn.start


def measure(record: CallRecord, agent: Segments, *, dead_air_s: float = DEAD_AIR_S) -> CallMetrics:
    m = CallMetrics(record.call_sid, record.script, record.ended, record.seconds, expect=record.expect)
    turns = record.turns
    for i, turn in enumerate(turns):
        end = _speech_end(turn)
        nxt = turns[i + 1].start if i + 1 < len(turns) else record.seconds
        if turn.kind != "dtmf" and turn.speech:
            first = turn.speech[0][0]
            for a, b in agent:
                if first < a < end - 1e-9:
                    m.talk_overs.append((i, round(a, 3)))
                if a <= first < b:
                    m.barge_ins.append((i, round(b - first, 3)))
        if any(a < end < b for a, b in agent):
            continue  # the agent was already talking as the caller finished
        reply = next((a for a, _ in agent if end - 1e-9 <= a < nxt), None)
        if reply is not None:
            delay = reply - end
            m.replies.append((i, round(delay, 3)))
            if delay >= dead_air_s:
                m.dead_air.append((i, round(delay, 3)))
        elif i + 1 < len(turns):
            m.dead_air.append((i, round(nxt - end, 3)))  # no answer before the caller spoke again
    return m


# ---------------------------------------------------------------- summaries

def pct(values: list[float], q: float) -> float | None:
    """Percentile by linear interpolation; None for no values."""
    if not values:
        return None
    v = sorted(values)
    x = (len(v) - 1) * q
    lo = math.floor(x)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (x - lo)


def summary(calls: list[CallMetrics]) -> dict:
    replies = [d for c in calls for _, d in c.replies]
    stops = [s for c in calls for _, s in c.barge_ins]
    done = [c.task_done for c in calls if c.task_done is not None]
    n = len(calls)
    ended: dict[str, int] = {}
    for c in calls:
        key = c.ended if not c.ended.startswith("error") else "error"
        ended[key] = ended.get(key, 0) + 1
    return {
        "calls": n,
        "task_done": sum(done) / len(done) if done else None,
        "reply_p50": pct(replies, 0.5),
        "reply_p95": pct(replies, 0.95),
        "replies": len(replies),
        "talked_over": sum(1 for c in calls if c.talk_overs) / n if n else None,
        "talk_overs": sum(len(c.talk_overs) for c in calls),
        "barge_ins": len(stops),
        "barge_stop_p50": pct(stops, 0.5),
        "barge_stop_p95": pct(stops, 0.95),
        "stopped_1s": sum(1 for s in stops if s <= STOP_WITHIN_S) / len(stops) if stops else None,
        "dead_air": sum(1 for c in calls if c.dead_air) / n if n else None,
        "ended": ended,
    }


def accuracy(pairs: list[tuple[CallMetrics, CallMetrics]]) -> dict:
    """How far callbench's measurements (first) are from the truth (second), turn by turn."""
    def errors(attr: str) -> tuple[list[float], int]:
        diffs, missing = [], 0
        for got, truth in pairs:
            mine = dict(getattr(got, attr))
            for turn, value in getattr(truth, attr):
                if turn in mine:
                    diffs.append(abs(mine[turn] - value))
                else:
                    missing += 1
            missing += sum(1 for turn in mine if turn not in dict(getattr(truth, attr)))
        return diffs, missing

    out = {}
    for name, attr in (("reply delay", "replies"), ("barge-in stop", "barge_ins")):
        diffs, missing = errors(attr)
        out[name] = {"pairs": len(diffs), "unmatched": missing,
                     "p50_ms": _ms(pct(diffs, 0.5)), "p95_ms": _ms(pct(diffs, 0.95)), "max_ms": _ms(max(diffs, default=None))}
    for name, attr in (("talk-over", "talk_overs"), ("dead air", "dead_air")):
        agree = sum(1 for got, truth in pairs if bool(getattr(got, attr)) == bool(getattr(truth, attr)))
        out[name] = {"calls": len(pairs), "agree": agree}
    return out


def _ms(x: float | None) -> float | None:
    return None if x is None else round(x * 1000, 1)
