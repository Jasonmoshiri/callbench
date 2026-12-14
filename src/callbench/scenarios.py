"""Call scripts: the built-in booking caller, and scripts from a JSON file for your own agent.

The booking caller is the benchmark's population. Every call asks for an appointment, often with a
hesitant pause or two mid-sentence, sometimes cuts in while the agent reads the options, presses a
key for the day, says thanks and hangs up. The voices differ in pitch and the timings are random but
seeded, so the same seed gives the same callers to every agent under test.

A JSON script describes one caller:

    {
      "name": "reschedule",
      "expect": "Tuesday",
      "params": {"from": "+15550100"},
      "patience": 5,
      "steps": [
        {"say": "audio/hi-i-need-to-move-my-appointment.wav"},
        {"say": {"seconds": 1.0}, "when": "barge", "think": 1.2},
        {"dtmf": "2"},
        {"say": "audio/thanks.wav", "think": 0.5},
        {"hangup": true}
      ]
    }

A "say" is a WAV file (16-bit PCM, any rate; its speech is found by the VAD) or synthetic voice
({"seconds": 2.5, "pauses": [0.6]}). "when" is "reply" (default: after the agent has answered and
gone quiet for "think" seconds), "barge" (cut in "think" seconds after the agent starts talking)
or "now". Paths are relative to the script file.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from .audio import Utterance, frames, read_wav, voice
from .caller import Script, Step
from .receptionist import DAYS
from .vad import segments

VOICES = (115.0, 150.0, 205.0)  # caller pitches (Hz): low, middle, high


def booking(seed: int) -> Script:
    """One booking caller. 0-2 hesitant pauses in the request; 40% cut in during the options."""
    rng = random.Random(seed)
    f0 = rng.choice(VOICES)
    vseed = 1000 + VOICES.index(f0)
    pauses = tuple(round(rng.uniform(0.3, 0.9), 2) for _ in range(rng.choice((0, 1, 1, 2))))
    request = voice(rng, rng.uniform(2.2, 3.4), f0, pauses, seed=vseed)
    digit = str(rng.randint(1, 5))
    steps = [Step("say", request, when="reply", think=rng.uniform(0.3, 0.8), label="request")]
    if rng.random() < 0.4:
        steps.append(Step("say", voice(rng, rng.uniform(0.6, 1.0), f0, seed=vseed), when="barge",
                          think=rng.uniform(0.8, 1.8), label="cut in"))
    steps += [
        Step("dtmf", digit=digit, when="reply", think=rng.uniform(0.4, 1.0), label=f"key {digit}"),
        Step("say", voice(rng, rng.uniform(0.7, 1.2), f0, seed=vseed), when="reply",
             think=rng.uniform(0.3, 0.8), label="thanks"),
        Step("hangup", when="reply", think=1.5, label="hang up"),
    ]
    return Script(f"booking-{seed}", steps, expect=DAYS[int(digit) - 1], voice_f0=f0, voice_seed=vseed)


def from_wav(path: str | Path) -> Utterance:
    samples = read_wav(path)
    speech = segments(frames(samples))
    if not speech:
        raise ValueError(f"{path}: no speech found (is it silent, or very quiet?)")
    return Utterance(samples, speech)


def load(path: str | Path, seed: int = 0) -> Script:
    """A caller from a JSON script file (format above)."""
    path = Path(path)
    spec = json.loads(path.read_text(encoding="utf-8"))
    rng = random.Random(seed)
    f0 = float(spec.get("voice_f0", 150.0))
    steps = []
    for n, raw in enumerate(spec.get("steps", []), 1):
        when, think = raw.get("when", "reply"), float(raw.get("think", 0.6))
        if when not in ("reply", "barge", "now"):
            raise ValueError(f"{path}: step {n}: 'when' must be reply, barge or now")
        if "say" in raw:
            what = raw["say"]
            if isinstance(what, str):
                utterance = from_wav(path.parent / what)
                label = Path(what).stem
            else:
                utterance = voice(rng, float(what.get("seconds", 1.5)), f0, tuple(what.get("pauses", ())))
                label = what.get("label", f"say {n}")
            steps.append(Step("say", utterance, when=when, think=think, label=raw.get("label", label)))
        elif "dtmf" in raw:
            digit = str(raw["dtmf"])
            if len(digit) != 1 or digit not in "0123456789*#ABCD":
                raise ValueError(f"{path}: step {n}: dtmf must be one key")
            steps.append(Step("dtmf", digit=digit, when=when, think=think, label=raw.get("label", f"key {digit}")))
        elif raw.get("hangup"):
            steps.append(Step("hangup", when=when, think=think, label="hang up"))
        else:
            raise ValueError(f"{path}: step {n} needs say, dtmf or hangup")
    if not steps:
        raise ValueError(f"{path}: no steps")
    return Script(
        spec.get("name", path.stem), steps, expect=spec.get("expect"),
        patience=float(spec.get("patience", 5.0)), retries=int(spec.get("retries", 2)),
        talk_over_limit=int(spec.get("talk_over_limit", 2)), max_seconds=float(spec.get("max_seconds", 90.0)),
        voice_f0=f0, params={str(k): str(v) for k, v in spec.get("params", {}).items()},
    )
