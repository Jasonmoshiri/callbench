---
name: voice-agent-call-test
description: Call a phone voice agent with simulated callers using callbench, and explain its turn-taking (reply delay, talking over the caller, stopping when interrupted, dead air) and task completion. Use when someone builds or changes a voice agent that speaks the Media Streams WebSocket protocol, or wants a CI check on how it handles callers.
---

# Testing a voice agent with callbench

Install: `pip install "callbench @ git+https://github.com/Jasonmoshiri/callbench"`. Python 3.11+, no dependencies, no keys.

## 1. Point it at the agent

callbench plays the telephony platform: it opens the agent's Media Streams WebSocket (the address the platform would connect to) and sends `connected`, `start`, then 20 ms mu-law `media` frames in real time. Run the agent locally or on a test host; never use a production endpoint that books real things.

```console
callbench call ws://localhost:8080/media --calls 20 --save-audio
```

Use `--param key=value` for `customParameters` the agent reads from `start`, and `--header "Name: value"` if the handshake needs one.

## 2. Pick the callers

- The built-in booking caller tests timing on any agent: it pauses mid-sentence, sometimes cuts in, presses a key, says thanks. Its voice is synthetic sound, not words.
- If the agent must understand the caller, write a JSON script whose `say` steps are WAV recordings of real speech (format in `scenarios.py`). Record or synthesize them yourself.

## 3. Check the task

Timing is measured from audio. Whether the job got done needs the agent's side: `--outcome-log file.jsonl` (lines with `call_sid` and `outcome`) or `--outcome-cmd "python check.py {call_sid} {expected}"` (exit 0 means done).

## 4. Read the report

`report.md` has one line per call, and the timelines (`timeline-001.svg`) show both sides. What each number usually means:
- **reply delay p95 high:** the agent's end-of-turn silence is long, or its model or speech synthesis is slow. Compare with the end-of-turn setting before blaming the model.
- **talked over:** the end-of-turn silence is shorter than callers' pauses. Look at which turn and the time, then listen to that call's WAV.
- **barge-in stop slow, or "stopped within 1 s" low:** the agent doesn't send `clear` when the caller speaks, or it waits too long to decide it's an interruption.
- **dead air:** replies of 2 s or more, or none before the caller had to speak again.

Say which call and which second, not just the averages. callbench hears sound, not words: background music or loud room sound on the agent's line confuses it (it holds up to about -32 dBFS of steady noise).

## 5. Gate it in CI

```console
callbench call ws://localhost:8080/media --calls 20 --gate "reply_p95<=1.5,talked_over<=0.1,stopped_1s>=0.9"
```

Exit code 1 means a rule failed; the failing rules are printed.
