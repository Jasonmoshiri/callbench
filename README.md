# callbench

[![tests](https://github.com/Jasonmoshiri/callbench/actions/workflows/ci.yml/badge.svg)](https://github.com/Jasonmoshiri/callbench/actions/workflows/ci.yml)

**Simulated phone callers for voice agents, measured from what a caller would actually hear.**

Phone voice agents more often fail on timing than on words. They answer a beat too late, cut in when the caller stops to think, keep talking when the caller interrupts, or leave the line silent. Transcripts hide all of it, and testing it by hand means making calls.

callbench plays the phone side of the call. It connects to your agent's Media Streams WebSocket, the protocol telephony platforms use to stream call audio to an agent, and places calls in real time:

1. **Callers who behave like callers.** They speak in 20 ms frames, pause mid-sentence, cut in, press keys, say "hello?" into long silences, and hang up after being talked over twice.
2. **The line is played back the way the platform plays it.** The agent's audio goes into a queue that plays at real speed, `clear` drops whatever is still queued, and each `mark` is echoed when playback reaches it. An agent that sends a whole reply at once and never sends `clear` keeps talking in callbench, just as it would on a real call.
3. **Turn-taking measured from the audio heard:** reply delay, talking over the caller, how fast the agent stops when interrupted, and dead air. Task completion is checked against the agent's own log, or by a command you supply.
4. **A gate for CI.** `--gate "reply_p95<=1.2,talked_over<=0.05"` fails the build when the agent gets slower or ruder.

It's plain Python 3.11 or newer, with no dependencies, no speech models, no keys and no phone number. It ships a reference receptionist to try it on.

## Try it

```console
pip install "callbench @ git+https://github.com/Jasonmoshiri/callbench"
callbench receptionist --setup eager --log bookings.jsonl     # a booking agent to call; leave it running
```

In a second terminal:

```console
callbench call ws://127.0.0.1:8765/media --calls 10 --outcome-log bookings.jsonl
```

```text
| | calls | task done | reply delay p50 | p95 | calls talked over | barge-in stop p50 | p95 | stopped within 1 s | calls with dead air |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| agent | 10 | 90% | 0.56 s | 0.74 s | 50% | 0.12 s | 0.12 s | 100% | 0% |

report: callbench-out/report.md
```

The ten calls took 42 seconds, because calls run in real time. This setup of the receptionist decides the caller has finished after 250 ms of silence, so it answers fast and stops at once when interrupted. It also cuts in when a caller only pauses: it talked over the caller in half the calls. `report.md` has a line per call, and here is the call that failed:

```text
| call | ended | task | replies (s) | talked over at (s) | barge-in stop (s) | dead air (s) |
| booking-1005 | talked over | not done (nothing) | – | 4.08, 6.12 | – | – |
```

The agent cut in at 4.08 s and again at 6.12 s, so the caller hung up before booking anything. The report folder also has timelines of the first calls:

![Timeline of a call to the eager receptionist: the agent starts talking in the caller's mid-sentence pause, stops when the caller goes on, and later stops 0.08 s after the caller cuts in](docs/timeline-eager.svg)

Above, the eager setup. The caller paused mid-sentence just after 4 s, the agent took the pause for the end of the turn and started its answer, then stopped when the caller went on. Below is the same caller with the deaf setup, which doesn't listen while it talks. The caller cut in at 9.5 s, and the agent talked through it to the end of its prompt.

![Timeline of the same call to the deaf receptionist: the caller cuts in at 9.5 s and the agent keeps talking until 11.6 s](docs/timeline-deaf.svg)

## Results

The benchmark sends the same 50 booking callers to each setup of the reference receptionist, in real time. Each setup has a known flaw built in, so the test is whether callbench's numbers show it:

| setup | built to | callbench measured |
|---|---|---|
| eager | end the turn after 250 ms of silence | talked over the caller in 44% of calls; replies in 0.55 s (median) |
| patient | wait for 1 s of silence | never talked over; replies in 1.66 s, 2.05 s at the 95th percentile; dead air in 26% of calls |
| deaf | not listen while it talks | stopped within a second of a cut-in 0 times out of 19, taking 2.18 s (median) |

| | calls | task done | reply delay p50 | p95 | calls talked over | barge-in stop p50 | p95 | stopped within 1 s | calls with dead air |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| eager | 50 | 98% | 0.55 s | 0.72 s | 44% | 0.12 s | 0.12 s | 100% | 0% |
| patient | 50 | 100% | 1.66 s | 2.05 s | 0% | 0.32 s | 0.32 s | 100% | 26% |
| deaf | 50 | 100% | 1.02 s | 1.27 s | 0% | 2.18 s | 2.44 s | 0% | 0% |

**Are the numbers right?** The receptionist wraps every prompt in two marks. callbench, playing the platform, notes the moment playback passes each one, which gives the exact span of every prompt as played. Running the same measurements on those spans gives the truth to compare with:
- **Clean line:**
  - Reply delays match on all 485 turns (0 ms error).
  - Barge-in stops are within 64 ms at the 95th percentile (80 ms worst). Here callbench reports the agent quiet slightly early, because the end of the audio before the cut was a gap between words or a fading syllable.
  - Talk-over and dead air agree on all 150 calls.
- **The agent streaming room sound at -42 dBFS:**
  - Reply delays still match (1 ms worst), and barge-in stops are within 80 ms at the 95th percentile.
  - Talk-over agrees on 148 of 150 calls. The two misses are answers the agent cut off after a single 20 ms frame, and the detector ignores anything shorter than 40 ms by design.
- **Louder room sound:** measurements hold to -32 dBFS (about 10 dB below the agent's voice), with replies 20 ms late. At -29 dBFS they fail.

Every table, the noise sweep, and the two detector flaws these checks caught are in [docs/results.md](docs/results.md).

These setups have known flaws, and callbench found each one: reply delays to the frame, stops to within about 80 ms. That doesn't show how it fares on a real agent's voice and background, which is what the noise sweep is for.

## Calling your own agent

Run the agent on your machine or a test host, and give callbench the WebSocket address your platform would connect to:

```console
callbench call ws://localhost:8080/media --calls 20 --concurrency 5 \
  --param caller=+15550100 --header "Authorization: Bearer test-token" --save-audio
```

- `--param` fills `customParameters` in the `start` message. `--header` goes on the WebSocket handshake.
- `--save-audio` writes each call as a stereo WAV, with the caller on the left and the agent on the right. Listen to the calls the report flags.
- `--timelines 3` (the default) draws the first three calls like the picture above.

**The callers.** By default every call is the built-in booking caller. It asks for an appointment (often with a hesitant pause or two), cuts in on 40% of calls while the agent lists the options, presses a key for the day, says thanks, and hangs up. Its voice is a voice-like synthetic sound with exactly known timing, not words. That's enough to test timing on any agent, but not understanding. For an agent that has to understand the caller, write a script whose lines are recordings of real speech:

```json
{
  "name": "reschedule",
  "expect": "Tuesday",
  "steps": [
    {"say": "audio/i-need-to-move-my-appointment.wav"},
    {"say": "audio/tuesday-please.wav", "when": "barge", "think": 1.2},
    {"dtmf": "2"},
    {"say": "audio/thanks.wav"},
    {"hangup": true}
  ]
}
```

```console
callbench call ws://localhost:8080/media --script reschedule.json --calls 10
```

[samples/booking-script.json](samples/booking-script.json) is the same kind of script with synthetic lines, so it runs against the reference receptionist as it is. A step waits for its moment. `"reply"` (the default) waits until the agent has answered and gone quiet for `think` seconds, `"barge"` cuts in `think` seconds after the agent starts talking, and `"now"` doesn't wait. WAV files can be 16-bit PCM at any sample rate. callbench finds the speech in them with the same detector it uses on the agent.

**Was the task done?** Timing comes from the audio, but only the agent knows what it did. Give callbench either:
- `--outcome-log bookings.jsonl`: JSON lines with `call_sid` and `outcome`, compared with the script's `expect`. The reference receptionist writes this format.
- `--outcome-cmd "python check.py {call_sid} {expected}"`: exit code 0 means done.

**In CI**, add `--gate` with any of `task_done`, `reply_p50`, `reply_p95`, `talked_over`, `barge_stop_p50`, `barge_stop_p95`, `stopped_1s` and `dead_air`. callbench exits with 1 and prints the rules that failed.

## What it measures

callbench knows its own side exactly, because it made the audio. It finds the agent's speech in what it heard with an energy detector. The noise floor is the third-quietest frame of the last 1.5 seconds, so steady background sound doesn't count as speech, and the gaps between words keep the floor up to date while someone talks. Then, for each caller turn:

| measure | definition |
|---|---|
| reply delay | from the end of the caller's speech to the agent's first sound after it |
| talked over | the agent starts speaking while the caller is mid-turn, pauses included |
| barge-in stop | the caller starts speaking while the agent talks: the time until the agent goes quiet |
| stopped within 1 s | the share of barge-ins where the agent went quiet within a second |
| dead air | a reply that took 2 s or more (`--dead-air`), or none before the caller spoke again |
| task done | the agent's outcome matches the script's `expect` |

These are per turn. The report gives medians and 95th percentiles over all turns, and for talk-over and dead air, the share of calls where it happened at least once.

## What it does not do

- **The built-in caller's voice is not speech.** It tests timing and key presses on any agent, but an agent that must understand the caller needs scripts with recorded speech. callbench doesn't transcribe the agent either: it checks when the agent spoke, not what it said.
- **It hears sound, not words.** Hold music, or a loud and changing background on the agent's line, counts as speech. Steady room sound is handled up to about -32 dBFS, roughly 10 dB below the agent's voice (see Results).
- **No network is simulated.** Calls run over whatever network lies between callbench and the agent, with no added delay, jitter, packet loss or echo. A real phone path adds delay that callbench doesn't model.
- **Scripted callers finish their sentence when talked over,** where a person might stop. They hang up after the second time.
- **Only the Media Streams message format,** with 8 kHz mu-law audio: `connected`, `start`, `media`, `dtmf`, `mark` and `stop` from the caller, and `media`, `mark` and `clear` from the agent. It follows the public format that Twilio Media Streams uses. callbench isn't affiliated with Twilio or any other platform.
- **Calls take real time.** Fifty calls of about 20 seconds each take a few minutes, even with 25 running at once.

## Related tools

Voice-agent testing is a busy field:
- **Hosted platforms,** such as Hamming, Coval and Cekura, place calls with AI callers that understand speech and judge whole conversations.
- **[Decibench](https://github.com/unforkopensource-org/decibench)** is open source. It streams speech to an agent over several connectors, including a mock of the Twilio protocol, and scores latency, barge-in, dead air and transcript quality with speech models.
- **[@absolutejs/voice-tester](https://github.com/absolutejs/voice-tester)** drives an agent over Media Streams with a caller that talks through speech-to-text, text-to-speech and an LLM.

callbench's own angle:
- the platform's playback is emulated, with `clear` and `mark` honoured, so it measures what a caller would hear rather than when messages arrived;
- turn-taking is measured with no models, keys or downloads, so it runs anywhere, CI included, and the same audio always gives the same numbers;
- talk-over during the pauses hesitant callers leave;
- a published check of its own accuracy against the agent's real speech, including where it breaks.

## Development

```console
git clone https://github.com/Jasonmoshiri/callbench && cd callbench
python -m unittest discover -s tests -v       # with PYTHONPATH=src, or after pip install -e .
callbench bench --out runs/bench              # about 3 minutes of real-time calls
callbench bench --ambience -42 --out runs/bench-room42
```

The tests cover:
- the mu-law codec against known values;
- the WebSocket client and server (the RFC handshake value, masking, large messages, ping, close and refused upgrades);
- the detector on clean speech, on room sound, when noise starts in the middle of speech, and with one odd silent frame;
- every measurement on hand-built calls;
- real calls to all three setups, an agent that never answers, an agent that hangs up, and the command line against a served receptionist.

An [Agent Skill](skills/voice-agent-call-test/SKILL.md) is included, so a coding agent working on a voice agent can run the calls and explain the report.

## How it's built

I ship software by directing AI coding agents and owning its correctness. callbench was built with Claude Code. Its numbers are checked against ground truth that the agent itself reports. The two detector flaws those checks caught are written up in [docs/results.md](docs/results.md).

## License

MIT
