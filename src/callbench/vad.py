"""Energy voice activity detection on 20 ms mu-law frames.

A frame is voiced when it is louder than the noise floor by a margin (and louder than an absolute
floor). The noise floor is the third-quietest frame of the last 1.5 s. Speech always has quiet
frames between words, so the floor keeps up with steady background sound even while someone is
talking (a floor that only adapts in silence never recovers once it takes steady noise for
speech), and one odd frame, such as a half-empty last frame, can't drag it down.

Speech starts after two voiced frames in a row and ends after a hangover of quiet frames, so the
short gaps between words don't split a sentence. No model: it measures when sound is present, not
whether it is speech. That is what turn timing needs, and it is also its limit: hold music or a
loud, changing background is "speech" to it.
"""
from __future__ import annotations

import heapq
from collections import deque
from dataclasses import dataclass, field

from .audio import FRAME_S, frame_db

QUIETEST_DB = -70.0  # digital silence counts as this quiet, so it can't drag the floor to -100 dB


@dataclass
class Vad:
    margin_db: float = 10.0
    floor_db: float = -48.0
    onset_frames: int = 2
    hang_frames: int = 10  # 200 ms
    window_frames: int = 75  # 1.5 s of levels for the noise floor
    speaking: bool = False
    index: int = 0
    segments: list[tuple[int, int]] = field(default_factory=list)  # (first, last + 1) frame indexes
    _levels: deque = field(default_factory=deque)
    _run: int = 0
    _quiet: int = 0
    _start: int = 0
    _last_voiced: int = -1

    @property
    def noise_db(self) -> float:
        return heapq.nsmallest(3, self._levels)[-1] if self._levels else QUIETEST_DB

    def voiced(self, db: float) -> bool:
        return db > max(self.noise_db + self.margin_db, self.floor_db)

    def push(self, frame: bytes) -> str | None:
        """Feed the next frame. Returns "start" or "end" when speech starts or ends at this frame."""
        db = frame_db(frame)
        voiced = self.voiced(db)
        self._levels.append(max(db, QUIETEST_DB))
        if len(self._levels) > self.window_frames:
            self._levels.popleft()
        event = None
        if voiced:
            self._last_voiced = self.index
            self._quiet = 0
            self._run += 1
            if not self.speaking and self._run >= self.onset_frames:
                self.speaking = True
                self._start = self.index - self.onset_frames + 1
                event = "start"
        else:
            self._run = 0
            if self.speaking:
                self._quiet += 1
                if self._quiet >= self.hang_frames:
                    self.speaking = False
                    self.segments.append((self._start, self._last_voiced + 1))
                    event = "end"
        self.index += 1
        return event

    def restart(self) -> None:
        """Forget any speech in progress (after a stretch of not listening), keep the noise floor."""
        self.speaking = False
        self._run = self._quiet = 0
        self._last_voiced = self.index - 1

    def finish(self) -> list[tuple[int, int]]:
        if self.speaking:
            self.segments.append((self._start, self._last_voiced + 1))
            self.speaking = False
        return self.segments

    @property
    def quiet_frames(self) -> int:
        """Frames since the last voiced one."""
        return self.index - 1 - self._last_voiced if self._last_voiced >= 0 else self.index


def segments(frames: list[bytes], **settings) -> list[tuple[float, float]]:
    """Speech in a whole track, as (start, end) seconds."""
    vad = Vad(**settings)
    for f in frames:
        vad.push(f)
    return [(a * FRAME_S, b * FRAME_S) for a, b in vad.finish()]
