"""The Media Streams WebSocket protocol, as a telephony platform speaks it to a voice agent.

The caller side sends connected, start, media (base64 mu-law, 8 kHz, 20 ms per message), dtmf,
mark (when audio the agent queued has been played) and stop. The agent sends media to be played,
mark to be told when playback reaches a point, and clear to drop whatever is still queued.
All ids are made up, in the usual format.
"""
from __future__ import annotations

import base64
import json
import secrets

ACCOUNT_SID = "AC" + "0" * 32


def sid(prefix: str) -> str:
    return prefix + secrets.token_hex(16)


class CallerStream:
    """Messages from the caller's side of one call."""

    def __init__(self, call_sid: str | None = None, params: dict[str, str] | None = None):
        self.call_sid = call_sid or sid("CA")
        self.stream_sid = sid("MZ")
        self.params = params or {}
        self.sequence = 0
        self.chunk = 0

    def _msg(self, body: dict) -> str:
        self.sequence += 1
        return json.dumps({**body, "sequenceNumber": str(self.sequence)}, separators=(",", ":"))

    def connected(self) -> str:
        return json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"})

    def start(self) -> str:
        return self._msg({
            "event": "start",
            "start": {
                "accountSid": ACCOUNT_SID,
                "streamSid": self.stream_sid,
                "callSid": self.call_sid,
                "tracks": ["inbound"],
                "customParameters": self.params,
                "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1},
            },
            "streamSid": self.stream_sid,
        })

    def media(self, frame: bytes, timestamp_ms: int) -> str:
        self.chunk += 1
        return self._msg({
            "event": "media",
            "media": {"track": "inbound", "chunk": str(self.chunk), "timestamp": str(timestamp_ms),
                      "payload": base64.b64encode(frame).decode()},
            "streamSid": self.stream_sid,
        })

    def dtmf(self, digit: str) -> str:
        return self._msg({"event": "dtmf", "streamSid": self.stream_sid, "dtmf": {"track": "inbound_track", "digit": digit}})

    def mark(self, name: str) -> str:
        return self._msg({"event": "mark", "streamSid": self.stream_sid, "mark": {"name": name}})

    def stop(self) -> str:
        return self._msg({"event": "stop", "streamSid": self.stream_sid,
                          "stop": {"accountSid": ACCOUNT_SID, "callSid": self.call_sid}})


# Messages from the agent's side.

def agent_media(stream_sid: str, payload: bytes) -> str:
    return json.dumps({"event": "media", "streamSid": stream_sid, "media": {"payload": base64.b64encode(payload).decode()}},
                      separators=(",", ":"))


def agent_mark(stream_sid: str, name: str) -> str:
    return json.dumps({"event": "mark", "streamSid": stream_sid, "mark": {"name": name}})


def agent_clear(stream_sid: str) -> str:
    return json.dumps({"event": "clear", "streamSid": stream_sid})
