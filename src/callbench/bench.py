"""The benchmark: the same booking callers against the reference receptionist in each setup.

Every call runs in real time over a real WebSocket. Two things come out:

  1. What callbench reports for each setup (task done, reply delay, talk-over, barge-in, dead air),
     which should tell the setups' known flaws apart.
  2. How accurate those numbers are: the receptionist marks every prompt, and the platform echoes
     the marks as playback reaches them, so the agent's real speech is known to the frame. The
     same measurements are run on it and compared with what callbench found from the audio alone.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path

from .caller import CallRecord, Script, call
from .metrics import CallMetrics, accuracy, agent_speech, marked_speech, measure, summary
from .receptionist import SETUPS, Receptionist, server_url
from .report import accuracy_table, summary_table, timeline
from .scenarios import booking


async def run_calls(url: str, scripts: list[Script], *, concurrency: int, seed: int, noise_db: float = -60.0,
                    headers: dict[str, str] | None = None, progress: Callable[[int, int], None] | None = None) -> list[CallRecord]:
    """Place one call per script, at most `concurrency` at a time."""
    gate = asyncio.Semaphore(concurrency)
    records: list[CallRecord | None] = [None] * len(scripts)
    done = 0

    async def one(i: int) -> None:
        nonlocal done
        async with gate:
            records[i] = await call(url, scripts[i], line_noise_db=noise_db, seed=seed * 1000 + i, headers=headers)
        done += 1
        if progress:
            progress(done, len(scripts))

    await asyncio.gather(*(one(i) for i in range(len(scripts))))
    return [r for r in records if r is not None]


def example_index(records: dict[str, list[CallRecord]], measured: dict[str, list[CallMetrics]]) -> int:
    """The call to draw in every setup: one where the caller cut in and some setup talked over the
    caller for the longest stretch (up to 1.5 s), else the first with either."""
    n = min(len(v) for v in measured.values())

    def score(i: int) -> tuple:
        cut_in = any(m[i].barge_ins for m in measured.values())
        longest = 0.0
        for name, calls in measured.items():
            spans = agent_speech(records[name][i])
            for _, when in calls[i].talk_overs:
                end = next((b for a, b in spans if abs(a - when) < 1e-6), when)
                longest = max(longest, min(end - when, 1.5))
        return (cut_in and longest > 0, longest, cut_in, -i)

    return max(range(n), key=score) if n else 0


async def run(setups: list[str], calls: int = 50, concurrency: int = 25, seed: int = 7,
              out: Path | None = None, log: Callable[[str], None] = print, ambience_db: float | None = None) -> dict:
    receptionists = {name: Receptionist(name, seed=seed, ambience_db=ambience_db) for name in setups}
    servers = {name: await r.serve() for name, r in receptionists.items()}
    scripts = [booking(seed * 1000 + i) for i in range(calls)]
    for i, script in enumerate(scripts):
        script.params["callbench_caller"] = str(i)
    line = "" if ambience_db is None else f", agent streaming room sound at {ambience_db:g} dBFS"
    log(f"{len(setups)} setups x {calls} calls, {concurrency} at a time, in real time{line}")
    began = time.monotonic()
    gate = asyncio.Semaphore(concurrency)
    records: dict[str, list[CallRecord | None]] = {name: [None] * calls for name in setups}
    finished = 0

    async def one(name: str, i: int) -> None:
        nonlocal finished
        async with gate:
            records[name][i] = await call(server_url(servers[name]), scripts[i], seed=seed * 1000 + i)
        finished += 1
        if finished % 10 == 0 or finished == calls * len(setups):
            log(f"  {finished}/{calls * len(setups)} calls  ({time.monotonic() - began:.0f} s)")

    # Interleave the setups so they share the same load.
    await asyncio.gather(*(one(name, i) for i in range(calls) for name in setups))
    await asyncio.sleep(0.5)  # let the receptionist finish writing its log
    for server in servers.values():
        server.close()
        await server.wait_closed()

    results: dict = {"seed": seed, "calls": calls, "ambience_db": ambience_db, "setups": {},
                     "seconds": round(time.monotonic() - began, 1)}
    pairs: list[tuple[CallMetrics, CallMetrics]] = []
    measured_by_setup: dict[str, list[CallMetrics]] = {}
    worst_late = 0.0
    for name in setups:
        measured, truth = [], []
        for rec in records[name]:
            assert rec is not None
            outcome = receptionists[name].calls.get(rec.call_sid, {}).get("outcome")
            got = measure(rec, agent_speech(rec))
            real = measure(rec, marked_speech(rec))
            got.outcome = real.outcome = outcome
            measured.append(got)
            truth.append(real)
            pairs.append((got, real))
            worst_late = max(worst_late, rec.late_ms)
        measured_by_setup[name] = measured
        results["setups"][name] = {"setup": vars(SETUPS[name]), "measured": summary(measured), "truth": summary(truth),
                                   "calls": [m.to_dict() for m in measured], "truth_calls": [m.to_dict() for m in truth]}
    results["accuracy"] = accuracy(pairs)
    results["worst_late_ms"] = round(worst_late, 1)

    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
        i = example_index(records, measured_by_setup)
        for name in setups:
            rec = records[name][i]
            m = measured_by_setup[name][i]
            title = f"{name}: {scripts[i].name}, {'task done' if m.task_done else 'task not done'}"
            (out / f"timeline-{name}.svg").write_text(timeline(rec, m, agent_speech(rec), title), encoding="utf-8")
        (out / "report.md").write_text(markdown(results), encoding="utf-8")
    return results


def markdown(results: dict) -> str:
    setups = results["setups"]
    lines = [
        "# callbench: reference receptionist", "",
        f"{results['calls']} booking callers (seed {results['seed']}) against each setup, in real time"
        + ("" if results.get("ambience_db") is None else
           f", with the agent streaming steady room sound at {results['ambience_db']:g} dBFS") + ". "
        f"Worst frame lateness: {results['worst_late_ms']:.0f} ms.", "",
        "## What callbench measured", "",
        summary_table({name: s["measured"] for name, s in setups.items()}), "",
        "## The same measurements on the agent's real speech (from its marks)", "",
        summary_table({name: s["truth"] for name, s in setups.items()}), "",
        "## Measurement error", "",
        accuracy_table(results["accuracy"]), "",
        "## How the calls ended", "",
        "| | " + " | ".join(setups) + " |", "|---|" + "---:|" * len(setups),
    ]
    endings = sorted({e for s in setups.values() for e in s["measured"]["ended"]})
    for e in endings:
        lines.append(f"| {e} | " + " | ".join(str(s["measured"]["ended"].get(e, 0)) for s in setups.values()) + " |")
    return "\n".join(lines) + "\n"
