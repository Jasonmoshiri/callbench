"""A simulated caller. It dials a voice agent over the Media Streams protocol, talks in real time
(one 20 ms frame every 20 ms), and hears the agent the way a phone line would: audio the agent sends
is queued and played at real speed, `clear` drops what is still queued, and each `mark` is echoed
when playback reaches it.

The caller follows a script of steps (say something, press a key, hang up), each waiting for its
moment: after the agent has answered and gone quiet, or part-way through the agent's speech (a
barge-in). Like a person, it loses patience: it says "hello?" into long silences and hangs up after
being talked over too often.
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
from dataclasses import dataclass, field

from . import ws
from .audio import FRAME, FRAME_S, RATE, SILENCE, Utterance, add_noise, frames, voice
from .protocol import CallerStream
from .vad import Vad


@dataclass
class Step:
    action: str  # "say", "dtmf" or "hangup"
    utterance: Utterance | None = None
    digit: str = ""
    when: str = "reply"  # "reply": after the agent answers and goes quiet; "barge": while it speaks; "now"
    think: float = 0.6  # seconds after the agent goes quiet (reply) or starts speaking (barge)
    label: str = ""


@dataclass
class Script:
    name: str
    steps: list[Step]
    expect: str | None = None  # the outcome the call should end with, checked afterwards
    patience: float = 5.0  # silence after the caller's turn before it says "hello?"
    retries: int = 2  # how many "hello?"s before it hangs up
    talk_over_limit: int = 2  # how many times it can be talked over before it hangs up
    max_seconds: float = 90.0
    voice_f0: float = 140.0
    voice_seed: int = 1
    params: dict[str, str] = field(default_factory=dict)


@dataclass
class Turn:
    """What the caller really did, to the frame: the truth the measurements are checked against."""
    kind: str  # "say", "hello" or "dtmf"
    label: str
    when: str
    start: float
    end: float
    speech: list[tuple[float, float]]
    agent_speaking_at_start: bool


@dataclass
class CallRecord:
    call_sid: str
    script: str
    caller: list[bytes]  # frames sent
    agent: list[bytes]  # frames heard
    turns: list[Turn]
    ended: str  # "caller hung up", "talked over", "no answer", "agent hung up", "time limit", "error: ..."
    clears: list[float] = field(default_factory=list)
    marks: list[tuple[float, str, bool]] = field(default_factory=list)  # (time played or cleared, name, cleared)
    late_ms: float = 0.0  # the worst a frame was sent behind schedule
    expect: str | None = None

    @property
    def seconds(self) -> float:
        return len(self.caller) * FRAME_S


def _noise_frames(rng: random.Random, db: float, count: int = 50) -> list[bytes]:
    from array import array
    return frames(add_noise(array("h", bytes(2 * FRAME * count)), rng, db))


class _Playback:
    """The line's view of the agent: a queue played at real speed."""

    def __init__(self):
        self.queue = bytearray()
        self.queued = 0
        self.played = 0
        self.marks: list[tuple[int, str]] = []
        self.ticks = 0  # frames played so far, silence included
        self.clears: list[float] = []  # times audio was dropped
        self.reached: list[tuple[float, str, bool]] = []  # (time, mark, cleared)
        self.closed = False

    def take(self) -> tuple[bytes, list[str]]:
        chunk = bytes(self.queue[:FRAME])
        del self.queue[:FRAME]
        before, began = self.played, self.ticks * FRAME_S
        self.played += len(chunk)
        self.ticks += 1
        done = [(pos, name) for pos, name in self.marks if pos <= self.played]
        self.marks = [(pos, name) for pos, name in self.marks if pos > self.played]
        # Note the moment playback passed each mark: this frame began at `began`, one byte per sample.
        self.reached += [(began + max(pos - before, 0) / RATE, name, False) for pos, name in done]
        return chunk + bytes([SILENCE]) * (FRAME - len(chunk)), [name for _, name in done]

    def clear(self) -> list[str]:
        self.clears.append(self.ticks * FRAME_S)
        self.queue.clear()
        self.queued = self.played
        pending, self.marks = [name for _, name in self.marks], []
        self.reached += [(self.ticks * FRAME_S, name, True) for name in pending]
        return pending


async def call(url: str, script: Script, *, line_noise_db: float = -60.0, seed: int = 0,
               headers: dict[str, str] | None = None) -> CallRecord:
    rng = random.Random(seed)
    stream = CallerStream(params=script.params)
    record = CallRecord(stream.call_sid, script.name, [], [], [], "caller hung up", expect=script.expect)
    try:
        sock = await ws.connect(url, headers)
    except ws.WebSocketError as err:
        record.ended = f"error: {err}"
        return record

    playback = _Playback()
    tick = 0

    async def send(text: str) -> None:
        if not sock.closed:  # once the agent has hung up there is no one to tell
            try:
                await sock.send(text)
            except (ws.WebSocketError, ConnectionError):
                # The line is gone. The receiver still reads what arrived before (perhaps the agent's
                # close frame) and ends the call; until then the caller just stops talking.
                sock.closed = True

    async def receive() -> None:
        while True:
            text = await sock.recv()
            if text is None:
                playback.closed = True
                return
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            event = msg.get("event")
            if event == "media":
                payload = base64.b64decode(msg.get("media", {}).get("payload", ""))
                playback.queue += payload
                playback.queued += len(payload)
            elif event == "mark":
                playback.marks.append((playback.queued, str(msg.get("mark", {}).get("name", ""))))
            elif event == "clear":
                for name in playback.clear():  # cleared marks are reported straight away
                    await send(stream.mark(name))

    noise = _noise_frames(rng, line_noise_db)
    hello = voice(rng, 0.5, script.voice_f0, seed=script.voice_seed)
    agent_vad = Vad()
    steps = list(script.steps)
    current: tuple[Step, list[bytes], int, int] | None = None  # step, its frames, next frame, start tick
    turn_ended = 0  # tick the caller's last turn ended
    agent_since_turn = False  # has the agent started speaking since then
    agent_started = -1  # tick of the agent's latest onset
    hellos = talked_over = 0
    hang_up_after_turn = False
    loop = asyncio.get_running_loop()

    await sock.send(stream.connected())
    await sock.send(stream.start())
    receiver = asyncio.create_task(receive())
    began = loop.time()
    try:
        while True:
            delay = began + tick * FRAME_S - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                record.late_ms = max(record.late_ms, -delay * 1000)
            now = tick * FRAME_S

            heard, marks_done = playback.take()
            for name in marks_done:
                await send(stream.mark(name))
            event = agent_vad.push(heard)
            if event == "start":
                agent_started = tick
                agent_since_turn = True
                if current and current[0].action == "say":  # a new start while the caller talks
                    talked_over += 1
                    if talked_over >= script.talk_over_limit:
                        hang_up_after_turn = True

            # Decide what the caller does at this frame.
            if current is None and steps:
                step = steps[0]
                quiet = (not agent_vad.speaking) and agent_vad.quiet_frames * FRAME_S >= step.think
                ready = (step.when == "now"
                         or (step.when == "reply" and agent_since_turn and quiet)
                         or (step.when == "barge" and agent_vad.speaking and (tick - agent_started) * FRAME_S >= step.think)
                         or (step.when == "barge" and agent_since_turn and quiet and step.think > 0
                             and (tick - agent_started) * FRAME_S >= step.think))  # it finished before the caller cut in
                waited = (tick - turn_ended) * FRAME_S
                if not ready and step.when == "reply" and not agent_since_turn and waited >= script.patience and record.turns:
                    if hellos >= script.retries:
                        record.ended = "no answer"
                        break
                    hellos += 1
                    steps.insert(0, Step("say", hello, when="now", label="hello?"))
                    step, ready = steps[0], True
                if not ready and not record.turns and waited >= script.patience:
                    ready = True  # the agent never spoke first: the caller goes ahead
                if ready:
                    steps.pop(0)
                    if step.action == "hangup":
                        break
                    if step.action == "dtmf":
                        await send(stream.dtmf(step.digit))
                        record.turns.append(Turn("dtmf", step.label, step.when, now, now, [], agent_vad.speaking))
                        turn_ended, agent_since_turn = tick, agent_vad.speaking
                    else:
                        audio = step.utterance or hello
                        kind = "hello" if step.label == "hello?" else "say"
                        record.turns.append(Turn(kind, step.label, step.when, now, now + audio.seconds,
                                                 [(now + a, now + b) for a, b in audio.speech], agent_vad.speaking))
                        current = (step, frames(add_noise(audio.samples, rng, line_noise_db)), 0, tick)
            if current is not None:
                step, fs, i, _ = current
                out = fs[i]
                current = (step, fs, i + 1, current[3]) if i + 1 < len(fs) else None
                if current is None:
                    # If the agent is already talking (it started during the turn), that is its answer.
                    turn_ended, agent_since_turn = tick + 1, agent_vad.speaking
                    if hang_up_after_turn:
                        record.ended = "talked over"
            else:
                out = noise[tick % len(noise)]
            await send(stream.media(out, round(now * 1000)))
            record.caller.append(out)
            record.agent.append(heard)
            tick += 1
            if current is None and record.ended == "talked over":
                break
            if playback.closed and not playback.queue:
                record.ended = "error: connection lost" if sock.dropped else "agent hung up"
                break
            if now >= script.max_seconds:
                record.ended = "time limit"
                break
            if current is None and not steps:
                break
    except (ws.WebSocketError, ConnectionError) as err:
        record.ended = f"error: {err}"
    finally:
        record.clears = playback.clears
        record.marks = playback.reached
        try:
            if not sock.closed:
                await sock.send(stream.stop())
        except (ws.WebSocketError, ConnectionError):
            pass
        await sock.close()
        receiver.cancel()
        try:
            await receiver
        except (asyncio.CancelledError, ws.WebSocketError, ConnectionError):
            pass
    return record
