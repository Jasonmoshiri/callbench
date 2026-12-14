"""A reference receptionist: a small voice agent that books an appointment over Media Streams.

callbench is tested against it, and it doubles as a working example of the agent side of the
protocol. It listens with energy VAD, decides the caller's turn is over after a stretch of silence,
answers with prerecorded prompts, stops talking when the caller cuts in (by sending `clear`), takes
the booking as a key press, and writes what happened to a log. It understands no words: the voice
is synthetic, and a booking is a key press from 1 (Monday) to 5 (Friday).

Three setups show the usual trade-offs of turn-taking:

    eager    ends the caller's turn after 250 ms of silence: answers fast, cuts in on callers who
             pause mid-sentence; stops for an interruption after 100 ms of the caller's speech
    patient  waits 1 s of silence: never cuts in, answers slowly; stops after 300 ms of speech
    deaf     waits 600 ms, and does not listen while it talks, so it can't be interrupted

Every prompt is sent wrapped in two marks, `<id>:start` and `<id>:end`. The platform echoes a mark
when playback reaches it, so the agent knows what the caller actually heard, and the marks give
callbench an exact record of the agent's speech to check its own measurements against.
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import ws
from .audio import FRAME, FRAME_S, add_noise, frames, voice
from .protocol import agent_clear, agent_mark, agent_media
from .vad import Vad

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")

# What each prompt would say, and how long it runs. The audio is the synthetic voice.
PROMPTS: dict[str, tuple[float, str]] = {
    "greeting": (2.2, "Thanks for calling Maple Street Dental. How can I help?"),
    "menu": (3.6, "I can book you in this week. Press 1 for Monday, 2 for Tuesday, up to 5 for Friday."),
    "reprompt": (2.6, "Sorry, I can only take a key press here. Press 1 to 5, for Monday to Friday."),
    "confirm": (2.4, "You're booked for {day} at ten. Anything else?"),
    "goodbye": (1.4, "Thanks for calling. Goodbye."),
}
AGENT_F0 = 185.0
AGENT_SEED = 77


@dataclass(frozen=True)
class Setup:
    name: str
    endpoint_ms: int  # silence that ends the caller's turn
    think_ms: tuple[int, int]  # time to come up with an answer once the turn has ended
    barge_ms: int | None  # caller speech that stops the agent mid-prompt; None: it doesn't listen while talking


SETUPS = {
    "eager": Setup("eager", 250, (200, 500), 100),
    "patient": Setup("patient", 1000, (400, 1100), 300),
    "deaf": Setup("deaf", 600, (300, 700), None),
}


@lru_cache(maxsize=None)
def prompt_frames(name: str, ambience_db: float | None = None) -> tuple[bytes, ...]:
    seconds = PROMPTS[name][0]
    rng = random.Random(f"{AGENT_SEED}:{name}")
    samples = voice(rng, seconds, AGENT_F0, seed=AGENT_SEED).samples
    if ambience_db is not None:  # room sound under the voice, to the end of the last frame
        samples.extend([0] * (-len(samples) % FRAME))
        samples = add_noise(samples, random.Random(f"ambience:{name}"), ambience_db)
    return tuple(frames(samples))


@lru_cache(maxsize=None)
def ambience_frames(ambience_db: float) -> tuple[bytes, ...]:
    from array import array
    return tuple(frames(add_noise(array("h", bytes(2 * FRAME * 100)), random.Random("ambience"), ambience_db)))


class _Call:
    def __init__(self, sock: ws.WebSocket, setup: Setup, rng: random.Random, ambience_db: float | None = None,
                 seed: int = 0):
        self.sock = sock
        self.setup = setup
        self.rng = rng
        self.seed = seed
        self.ambience_db = ambience_db
        self.quiet_sent = 0
        self.stream_sid = ""
        self.call_sid = ""
        self.now = 0.0  # stream time, from the caller's media timestamps
        self.vad = Vad(hang_frames=max(1, round(setup.endpoint_ms / 20)))
        self.state = "open"  # open -> menu -> booked -> closing
        self.pending: dict[str, str] = {}  # say id -> prompt, sent and not yet played to the end
        self.said = 0
        self.speech_start = 0.0
        self.stopped_this_turn = False
        self.reply_at: float | None = None
        self.due: str | None = None  # a prompt owed regardless of state (the confirmation)
        self.interrupted: str | None = None
        self.day: str | None = None
        self.deaf_gap = False  # a half-duplex agent stopped listening while it talked
        self.events: list[dict] = []

    def log(self, event: str, **fields) -> None:
        self.events.append({"t": round(self.now, 3), "event": event, **fields})

    def think(self) -> float:
        lo, hi = self.setup.think_ms
        return self.rng.uniform(lo, hi) / 1000

    async def say(self, prompt: str) -> None:
        self.said += 1
        sid = f"s{self.said}"
        self.pending[sid] = prompt
        self.log("say", prompt=prompt, id=sid, seconds=PROMPTS[prompt][0])
        await self.sock.send(agent_mark(self.stream_sid, f"{sid}:start"))
        for frame in prompt_frames(prompt, self.ambience_db):
            await self.sock.send(agent_media(self.stream_sid, frame))
        await self.sock.send(agent_mark(self.stream_sid, f"{sid}:end"))

    async def stop_talking(self) -> None:
        self.interrupted = list(self.pending.values())[-1]
        self.pending.clear()
        self.log("clear", prompt=self.interrupted)
        await self.sock.send(agent_clear(self.stream_sid))
        if self.ambience_db is not None:
            await self.room_sound(3)

    async def respond(self) -> None:
        if self.due:
            prompt, self.due = self.due, None
        elif self.interrupted in ("confirm", "goodbye"):
            prompt = self.interrupted
        elif self.state == "open":
            prompt, self.state = "menu", "menu"
        elif self.state == "menu":
            prompt = "reprompt"
        elif self.state == "booked":
            prompt, self.state = "goodbye", "closing"
        else:
            return
        self.interrupted = None
        await self.say(prompt)

    async def on_media(self, payload: bytes, timestamp_ms: int) -> None:
        self.now = timestamp_ms / 1000
        if self.ambience_db is not None and not self.pending and self.stream_sid:
            # Some agents stream steady room sound between prompts, one frame for each frame heard.
            await self.room_sound(1)
        if self.setup.barge_ms is None:
            if self.pending:
                self.deaf_gap = True  # half duplex: what the caller says while the agent talks is never heard
                return
            if self.deaf_gap:
                self.deaf_gap = False
                self.vad.restart()  # listening again: whatever was said meanwhile is lost
        event = self.vad.push(payload)
        if event == "start":
            self.speech_start = self.now - (self.vad.onset_frames - 1) * FRAME_S
            self.stopped_this_turn = False
            if self.reply_at is not None:
                self.log("hold")  # the caller went on talking: drop the answer that was coming
            self.reply_at = None
        if (self.vad.speaking and self.pending and self.setup.barge_ms is not None and not self.stopped_this_turn
                and self.now - self.speech_start >= self.setup.barge_ms / 1000 - 1e-9):
            self.stopped_this_turn = True
            await self.stop_talking()
        if event == "end":
            self.log("turn_end")
            self.reply_at = self.now + self.think()
        if self.reply_at is not None and self.now >= self.reply_at - 1e-9 and not self.vad.speaking:
            self.reply_at = None
            await self.respond()

    async def room_sound(self, count: int) -> None:
        noise = ambience_frames(self.ambience_db)
        for _ in range(count):
            self.quiet_sent += 1
            await self.sock.send(agent_media(self.stream_sid, noise[self.quiet_sent % len(noise)]))

    async def on_mark(self, name: str) -> bool:
        """Returns True when the call is over (the goodbye was heard in full)."""
        sid, _, edge = name.partition(":")
        if edge != "end" or sid not in self.pending:
            return False  # a start mark, or one echoed by our own clear
        prompt = self.pending.pop(sid)
        self.log("heard", prompt=prompt, id=sid)
        if self.ambience_db is not None and not self.pending and prompt != "goodbye":
            await self.room_sound(3)  # a few frames ahead, so the line never runs dry
        if prompt == "menu" and self.state == "open":
            self.state = "menu"
        return prompt == "goodbye"

    async def on_dtmf(self, digit: str) -> None:
        self.log("dtmf", digit=digit)
        if self.state not in ("open", "menu") or not digit or digit not in "12345":
            return
        self.day = DAYS[int(digit) - 1]
        self.state = "booked"
        self.log("booked", day=self.day)
        if self.pending and self.setup.barge_ms is not None:
            await self.stop_talking()
            self.interrupted = None
        self.due = "confirm"
        self.reply_at = self.now + self.think()

    async def run(self) -> None:
        while (text := await self.sock.recv()) is not None:
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            event = msg.get("event")
            if event == "start":
                start = msg.get("start", {})
                self.stream_sid = start.get("streamSid") or msg.get("streamSid", "")
                self.call_sid = start.get("callSid", "")
                caller = (start.get("customParameters") or {}).get("callbench_caller")
                if caller is not None:  # the benchmark names its callers, so each gets the same agent every run
                    self.rng = random.Random(f"{self.seed}:{caller}")
                self.log("start")
                await self.say("greeting")
            elif event == "media":
                media = msg.get("media", {})
                await self.on_media(base64.b64decode(media.get("payload", "")), int(media.get("timestamp", 0)))
            elif event == "dtmf":
                await self.on_dtmf(str(msg.get("dtmf", {}).get("digit", "")))
            elif event == "mark":
                if await self.on_mark(str(msg.get("mark", {}).get("name", ""))):
                    self.log("hangup")
                    return
            elif event == "stop":
                self.log("stop")
                return


class Receptionist:
    """Serves the reference agent and keeps an outcome log (one JSON line per call)."""

    def __init__(self, setup: Setup | str, log: str | Path | None = None, seed: int = 0,
                 ambience_db: float | None = None):
        self.setup = SETUPS[setup] if isinstance(setup, str) else setup
        self.log_path = Path(log) if log else None
        self.seed = seed
        self.rng = random.Random(seed)
        self.ambience_db = ambience_db
        self.calls: dict[str, dict] = {}
        for name in PROMPTS:
            prompt_frames(name, ambience_db)  # synthesize once, before any call is on the clock
        if ambience_db is not None:
            ambience_frames(ambience_db)

    async def handle(self, sock: ws.WebSocket) -> None:
        call = _Call(sock, self.setup, random.Random(self.rng.random()), self.ambience_db, self.seed)
        try:
            await call.run()
        except (ws.WebSocketError, ConnectionError):
            call.log("dropped")
        finally:
            entry = {"call_sid": call.call_sid, "setup": self.setup.name, "outcome": call.day, "events": call.events}
            self.calls[call.call_sid] = entry
            if self.log_path:
                with self.log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")

    async def serve(self, host: str = "127.0.0.1", port: int = 0) -> asyncio.Server:
        return await ws.serve(self.handle, host, port)


def server_url(server: asyncio.Server) -> str:
    host, port = server.sockets[0].getsockname()[:2]
    return f"ws://{host}:{port}/media"
