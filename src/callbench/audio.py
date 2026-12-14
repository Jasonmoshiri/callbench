"""Phone audio: 8 kHz G.711 mu-law in 20 ms frames, WAV files, and a synthetic voice.

The synthetic voice is not speech. It is a voice-like signal (a harmonic tone with formants, shaped
into syllables, words and pauses) whose speech and silence are known to the millisecond. That is what
timing measurements need, and it needs no speech model. To test an agent that must understand the
caller, give callbench recordings of real speech instead (see scenarios.py).
"""
from __future__ import annotations

import math
import random
import wave
from array import array
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

RATE = 8000
FRAME = 160  # samples in 20 ms
FRAME_S = FRAME / RATE
SILENCE = 0xFF  # mu-law byte for 0


# ---------------------------------------------------------------- G.711 mu-law (no audioop since 3.13)

def _encode_sample(s: int) -> int:
    sign = 0x80 if s < 0 else 0
    s = min(abs(s), 32635) + 0x84
    exponent = 7
    while exponent > 0 and not s & (0x4000 >> (7 - exponent)):
        exponent -= 1
    mantissa = (s >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def _decode_byte(u: int) -> int:
    u = ~u & 0xFF
    s = (((u & 0x0F) << 3) + 0x84) << ((u >> 4) & 0x07)
    return 0x84 - s if u & 0x80 else s - 0x84


DECODE = array("h", [_decode_byte(i) for i in range(256)])
_ENCODE = bytes(_encode_sample(s) for s in range(-32768, 32768))
_SQUARE = [d * d for d in DECODE]


def encode(samples: array) -> bytes:
    table = _ENCODE
    return bytes([table[s + 32768] for s in samples])


def decode(data: bytes) -> array:
    return array("h", [DECODE[b] for b in data])


def frame_db(data: bytes) -> float:
    """Loudness of one mu-law frame in dB relative to full scale."""
    energy = sum(map(_SQUARE.__getitem__, data)) / max(len(data), 1)
    return 10 * math.log10(energy / 32768**2) if energy > 0 else -100.0


def frames(samples: array) -> list[bytes]:
    """Cut 8 kHz samples into mu-law 20 ms frames, padding the last one with silence."""
    data = encode(samples)
    data += bytes([SILENCE]) * (-len(data) % FRAME)
    return [data[i:i + FRAME] for i in range(0, len(data), FRAME)]


# ---------------------------------------------------------------- WAV files

def read_wav(path: str | Path) -> array:
    """A 16-bit PCM WAV file (any rate, mono or stereo) as 8 kHz mono samples."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path}: only 16-bit PCM WAV files are supported")
        channels, rate = w.getnchannels(), w.getframerate()
        raw = array("h", w.readframes(w.getnframes()))
    if channels > 1:
        raw = array("h", [sum(raw[i:i + channels]) // channels for i in range(0, len(raw), channels)])
    if rate == RATE:
        return raw
    n = int(len(raw) * RATE / rate)
    out = array("h", bytes(2 * n))
    for i in range(n):
        x = i * rate / RATE
        j = int(x)
        a = raw[j] if j < len(raw) else 0
        b = raw[j + 1] if j + 1 < len(raw) else a
        out[i] = int(a + (b - a) * (x - j))
    return out


def write_stereo(path: str | Path, left: list[bytes], right: list[bytes]) -> None:
    """Write two mu-law frame tracks as a 16-bit stereo WAV (left: caller, right: agent)."""
    a, b = decode(b"".join(left)), decode(b"".join(right))
    n = max(len(a), len(b))
    out = array("h", bytes(4 * n))
    for i in range(n):
        out[2 * i] = a[i] if i < len(a) else 0
        out[2 * i + 1] = b[i] if i < len(b) else 0
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(out.tobytes())


# ---------------------------------------------------------------- a synthetic voice

@dataclass
class Utterance:
    samples: array
    speech: list[tuple[float, float]] = field(default_factory=list)  # (start, end) seconds of sound

    @property
    def seconds(self) -> float:
        return len(self.samples) / RATE


_SINE = [math.sin(2 * math.pi * i / 4096) for i in range(4096)]


def _syllable(rng: random.Random, f0: float, seconds: float, level: float) -> list[float]:
    n = int(seconds * RATE)
    f1, f2 = rng.uniform(350, 850), rng.uniform(900, 2300)
    harmonics = []
    k = 1
    while k * f0 * 1.1 < 3400:
        fk = k * f0
        weight = math.exp(-((fk - f1) / 180) ** 2) + 0.6 * math.exp(-((fk - f2) / 260) ** 2) + 0.15 / k
        harmonics.append((k, weight))
        k += 1
    total = sum(w for _, w in harmonics)
    harmonics = [(k, w / total) for k, w in harmonics]
    attack, release = int(0.025 * RATE), int(0.045 * RATE)
    phase = rng.random()
    glide = rng.uniform(-0.12, 0.08)
    out = []
    for i in range(n):
        t = i / max(n - 1, 1)
        f = f0 * (1 + glide * t + 0.015 * math.sin(2 * math.pi * 5.5 * i / RATE))
        phase = (phase + f / RATE) % 1.0
        value = 0.0
        for k, w in harmonics:
            value += w * _SINE[int(phase * k * 4096) % 4096]
        env = min(1.0, i / attack, (n - i) / release) if attack and release else 1.0
        out.append(level * env * (value + rng.uniform(-0.03, 0.03)))
    return out


@lru_cache(maxsize=8)
def _words(f0: float, seed: int, count: int = 36) -> tuple[tuple[float, ...], ...]:
    """A fixed set of words for one voice, made once and reused, since synthesis is slow in Python."""
    rng = random.Random(seed)
    words = []
    for _ in range(count):
        word: list[float] = []
        for _ in range(rng.choice((1, 2, 2, 3))):
            word += _syllable(rng, f0 * rng.uniform(0.92, 1.08), rng.uniform(0.11, 0.24), 0.32)
        words.append(tuple(word))
    return tuple(words)


def voice(rng: random.Random, seconds: float, f0: float = 140.0, pauses: tuple[float, ...] = (), seed: int = 1) -> Utterance:
    """About `seconds` of voice-like sound, with the given pauses (in seconds) spread through it.

    Words are 40-110 ms apart, as in running speech; the pauses are the long gaps a hesitant speaker
    leaves mid-sentence, which an agent should not mistake for the end of the turn.
    """
    words = _words(f0, seed)
    chunks = [seconds / (len(pauses) + 1)] * (len(pauses) + 1)
    out: list[float] = []
    speech: list[tuple[float, float]] = []
    for c, target in enumerate(chunks):
        start = len(out)
        while (len(out) - start) / RATE < target - 0.15 or len(out) == start:
            if len(out) > start:
                out += [0.0] * int(rng.uniform(0.04, 0.11) * RATE)
            out += words[rng.randrange(len(words))]
        speech.append((start / RATE, len(out) / RATE))
        if c < len(pauses):
            out += [0.0] * int(pauses[c] * RATE)
    samples = array("h", [max(-32767, min(32767, int(v * 32767))) for v in out])
    return Utterance(samples, speech)


def add_noise(samples: array, rng: random.Random, db: float) -> array:
    """Add steady line noise at `db` dB relative to full scale (around -55 is a quiet phone line)."""
    if db <= -90:
        return samples
    sigma = 32768 * 10 ** (db / 20)
    return array("h", [max(-32767, min(32767, int(s + rng.gauss(0, sigma)))) for s in samples])
