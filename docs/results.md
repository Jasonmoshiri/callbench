# Results

Everything here was produced by the benchmark, in real time over local WebSockets:

```console
callbench bench --out runs/bench
callbench bench --ambience -42 --out runs/bench-room42
callbench bench --calls 10 --ambience -38 --out runs/sweep-38     # and -35, -32, -29
```

Each call is a booking caller (seed 7) calling the reference receptionist. Callers and agent timings are seeded per caller, so a rerun differs only by network timing: one 20 ms frame, here and there.

The ground truth comes from the receptionist. It wraps every prompt in two marks, and callbench, playing the platform, echoes each mark during the frame that reaches it, or at once when `clear` drops the audio. That gives the exact span of every prompt as played. The truth rows run the same measurements on those spans.

## Clean line

50 booking callers (seed 7) against each setup, in real time. Worst frame lateness: 8 ms.

### What callbench measured

| | calls | task done | reply delay p50 | p95 | calls talked over | barge-in stop p50 | p95 | stopped within 1 s | calls with dead air |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| eager | 50 | 98% | 0.55 s | 0.72 s | 44% | 0.12 s | 0.12 s | 100% | 0% |
| patient | 50 | 100% | 1.66 s | 2.05 s | 0% | 0.32 s | 0.32 s | 100% | 26% |
| deaf | 50 | 100% | 1.02 s | 1.27 s | 0% | 2.18 s | 2.44 s | 0% | 0% |

### The same measurements on the agent's real speech (from its marks)

| | calls | task done | reply delay p50 | p95 | calls talked over | barge-in stop p50 | p95 | stopped within 1 s | calls with dead air |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| eager | 50 | 98% | 0.55 s | 0.72 s | 44% | 0.12 s | 0.12 s | 100% | 0% |
| patient | 50 | 100% | 1.66 s | 2.05 s | 0% | 0.32 s | 0.32 s | 100% | 26% |
| deaf | 50 | 100% | 1.02 s | 1.27 s | 0% | 2.20 s | 2.46 s | 0% | 0% |

### Measurement error

| measure | compared | median error | p95 error | worst | not matched |
|---|---:|---:|---:|---:|---:|
| reply delay | 485 turns | 0 ms | 0 ms | 0 ms | 0 |
| barge-in stop | 57 turns | 0 ms | 64 ms | 80 ms | 0 |
| talk-over (per call) | 150 calls | agrees on 150 of 150 | | | |
| dead air (per call) | 150 calls | agrees on 150 of 150 | | | |

### How the calls ended

| | eager | patient | deaf |
|---|---:|---:|---:|
| agent hung up | 49 | 50 | 50 |
| talked over | 1 | 0 | 0 |

## The agent streams steady room sound at -42 dBFS

Some agents send background sound between prompts. This receptionist sends one frame of it for each frame it hears, and keeps three frames queued ahead.

50 booking callers (seed 7) against each setup, in real time, with the agent streaming steady room sound at -42 dBFS. Worst frame lateness: 19 ms.

### What callbench measured

| | calls | task done | reply delay p50 | p95 | calls talked over | barge-in stop p50 | p95 | stopped within 1 s | calls with dead air |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| eager | 50 | 98% | 0.62 s | 0.80 s | 40% | 0.12 s | 0.12 s | 100% | 0% |
| patient | 50 | 100% | 1.73 s | 2.13 s | 0% | 0.32 s | 0.32 s | 100% | 50% |
| deaf | 50 | 100% | 1.10 s | 1.35 s | 0% | 2.18 s | 2.44 s | 0% | 0% |

### The same measurements on the agent's real speech (from its marks)

| | calls | task done | reply delay p50 | p95 | calls talked over | barge-in stop p50 | p95 | stopped within 1 s | calls with dead air |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| eager | 50 | 98% | 0.62 s | 0.80 s | 44% | 0.12 s | 0.12 s | 100% | 0% |
| patient | 50 | 100% | 1.73 s | 2.13 s | 0% | 0.32 s | 0.32 s | 100% | 50% |
| deaf | 50 | 100% | 1.10 s | 1.35 s | 0% | 2.20 s | 2.46 s | 0% | 0% |

### Measurement error

| measure | compared | median error | p95 error | worst | not matched |
|---|---:|---:|---:|---:|---:|
| reply delay | 485 turns | 0 ms | 0 ms | 1 ms | 0 |
| barge-in stop | 57 turns | 0 ms | 80 ms | 100 ms | 0 |
| talk-over (per call) | 150 calls | agrees on 148 of 150 | | | |
| dead air (per call) | 150 calls | agrees on 150 of 150 | | | |

### How the calls ended

| | eager | patient | deaf |
|---|---:|---:|---:|
| agent hung up | 49 | 50 | 50 |
| talked over | 1 | 0 | 0 |

## How much noise the detector takes

The agent's voice averages -22 dBFS while it speaks. Room sound at -32 dBFS is about 10 dB below it, and -29 dBFS is about 7 dB below.

| agent's room sound | reply delay error, median / p95 | barge-in stop error, p95 / worst | talk-over agrees | dead air agrees | task done |
|---|---:|---:|---:|---:|---:|
| none (clean) | 0 ms / 0 ms | 64 ms / 80 ms | 150 of 150 | 150 of 150 | 149 of 150 |
| -42 dBFS | 0 ms / 0 ms | 80 ms / 100 ms | 148 of 150 | 150 of 150 | 149 of 150 |
| -38 dBFS | 0 ms / 0 ms | 69 ms / 80 ms | 29 of 30 | 30 of 30 | 30 of 30 |
| -35 dBFS | 20 ms / 20 ms | 89 ms / 100 ms | 28 of 30 | 29 of 30 | 30 of 30 |
| -32 dBFS | 20 ms / 20 ms | 109 ms / 120 ms | 28 of 30 | 29 of 30 | 30 of 30 |
| -29 dBFS | 320 ms / 1020 ms (31 unmatched) | – / – (28 unmatched) | 25 of 30 | 12 of 30 | 22 of 30 |

At -29 dBFS the detector takes the room sound for speech: callers wait for a silence that doesn't come, replies can't be timed, and calls fail. The simulated callers use the same detector, so a line this noisy breaks the callers as well as the measurements.

## What the checks caught in the detector

- **The first version tracked the noise floor only while nobody was speaking.** At -42 dBFS it took the room sound for speech from the first frame, so the floor never learned the noise, and every call stalled until the time limit. The floor now comes from the quietest frames of the last 1.5 seconds. The gaps between words reveal the noise even while someone is talking.
- **The second version used the single quietest frame.** The ground-truth comparison showed an agent segment running 1.5 seconds past the agent's real speech. One half-empty frame at the end of a prompt had dragged the floor down until it left the window. The floor is now the third-quietest frame, and a test pins that case down.

Every number above comes from the current version.
