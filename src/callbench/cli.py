"""callbench command line: call an agent, serve the reference receptionist, or run the benchmark."""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, bench
from .audio import write_stereo
from .metrics import CallMetrics, agent_speech, measure, summary
from .receptionist import SETUPS, Receptionist, server_url
from .report import calls_table, summary_table, timeline
from .scenarios import booking, load

GATE_KEYS = ("task_done", "reply_p50", "reply_p95", "talked_over", "barge_stop_p50", "barge_stop_p95",
             "stopped_1s", "dead_air")


def _pairs(values: list[str], sep: str, what: str) -> dict[str, str]:
    out = {}
    for v in values:
        key, found, value = v.partition(sep)
        if not found or not key.strip():
            raise SystemExit(f"callbench: {what} must look like name{sep}value, got {v!r}")
        out[key.strip()] = value.strip()
    return out


def parse_gate(text: str) -> list[tuple[str, str, float]]:
    rules = []
    for part in filter(None, (p.strip() for p in text.split(","))):
        m = re.fullmatch(r"([a-z_0-9]+)\s*(<=|>=|<|>)\s*([0-9.]+)", part)
        if not m or m.group(1) not in GATE_KEYS:
            raise SystemExit(f"callbench: can't read gate rule {part!r}; use e.g. reply_p95<=1.2 with one of: "
                             + ", ".join(GATE_KEYS))
        rules.append((m.group(1), m.group(2), float(m.group(3))))
    return rules


def check_gate(rules: list[tuple[str, str, float]], s: dict) -> list[str]:
    failed = []
    for key, op, limit in rules:
        value = s.get(key)
        ok = value is not None and {"<=": value <= limit, ">=": value >= limit, "<": value < limit, ">": value > limit}[op]
        if not ok:
            failed.append(f"{key} {op} {limit:g} (got {'nothing' if value is None else f'{value:.3g}'})")
    return failed


def outcomes_from_log(path: Path) -> dict[str, str | None]:
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("call_sid"):
            found[entry["call_sid"]] = entry.get("outcome")
    return found


def outcome_from_cmd(template: str, call_sid: str, expected: str | None) -> str | None:
    args = [a.replace("{call_sid}", call_sid).replace("{expected}", expected or "") for a in shlex.split(template)]
    run = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if run.returncode == 0:
        return expected
    return run.stdout.strip() or None


def cmd_call(a: argparse.Namespace) -> int:
    if a.script:
        scripts = [load(a.script, seed=a.seed * 1000 + i) for i in range(a.calls)]
    else:
        scripts = [booking(a.seed * 1000 + i) for i in range(a.calls)]
    for s in scripts:
        s.params.update(_pairs(a.param, "=", "--param"))
    headers = _pairs(a.header, ":", "--header")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    began = time.monotonic()

    def progress(done: int, total: int) -> None:
        if not a.quiet:
            print(f"\r  {done}/{total} calls ({time.monotonic() - began:.0f} s)", end="", file=sys.stderr, flush=True)

    records = asyncio.run(bench.run_calls(a.url, scripts, concurrency=a.concurrency, seed=a.seed,
                                          noise_db=a.noise, headers=headers, progress=progress))
    if not a.quiet:
        print(file=sys.stderr)
    found: dict[str, str | None] = {}
    if a.outcome_log:
        time.sleep(1.0)  # give the agent a moment to write its last lines
        found = outcomes_from_log(Path(a.outcome_log))
    measured: list[CallMetrics] = []
    for n, rec in enumerate(records, 1):
        m = measure(rec, agent_speech(rec), dead_air_s=a.dead_air)
        if a.outcome_cmd:
            m.outcome = outcome_from_cmd(a.outcome_cmd, rec.call_sid, rec.expect)
        elif a.outcome_log:
            m.outcome = found.get(rec.call_sid)
        else:
            m.expect = None  # nothing to check the task against
        measured.append(m)
        if n <= a.timelines:
            (out / f"timeline-{n:03}.svg").write_text(timeline(rec, m, agent_speech(rec), f"call {n}: {rec.script}"),
                                                      encoding="utf-8")
        if a.save_audio:
            write_stereo(out / f"call-{n:03}.wav", rec.caller, rec.agent)
    s = summary(measured)
    errors = [r for r in records if r.ended.startswith("error")]
    report = "\n".join([
        f"# callbench: {len(records)} calls to {a.url}", "",
        summary_table({"agent": s}), "", "## Calls", "", calls_table(measured), "",
        "Worst frame lateness: " + f"{max((r.late_ms for r in records), default=0):.0f} ms", ""])
    (out / "report.md").write_text(report, encoding="utf-8")
    (out / "calls.json").write_text(json.dumps({"summary": s, "calls": [m.to_dict() for m in measured]}, indent=1),
                                    encoding="utf-8")
    print(summary_table({"agent": s}))
    print(f"\nreport: {out / 'report.md'}")
    if errors:
        print(f"{len(errors)} call(s) failed: {errors[0].ended}", file=sys.stderr)
    failed = check_gate(parse_gate(a.gate), s) if a.gate else []
    for f in failed:
        print(f"gate failed: {f}", file=sys.stderr)
    return 1 if failed or len(errors) == len(records) else 0


def cmd_receptionist(a: argparse.Namespace) -> int:
    async def main() -> None:
        r = Receptionist(a.setup, log=a.log, seed=a.seed, ambience_db=a.ambience)
        server = await r.serve(a.host, a.port)
        print(f"reference receptionist ({a.setup}) on {server_url(server)}"
              + (f", logging bookings to {a.log}" if a.log else ""), flush=True)
        async with server:
            await server.serve_forever()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    return 0


def cmd_bench(a: argparse.Namespace) -> int:
    setups = [s.strip() for s in a.setups.split(",") if s.strip()]
    unknown = [s for s in setups if s not in SETUPS]
    if unknown:
        raise SystemExit(f"callbench: unknown setup {unknown[0]!r}; choose from {', '.join(SETUPS)}")
    results = asyncio.run(bench.run(setups, a.calls, a.concurrency, a.seed, Path(a.out), ambience_db=a.ambience))
    print()
    print(Path(a.out, "report.md").read_text(encoding="utf-8"))
    return 0 if results else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="callbench", description=(
        "Simulated phone callers for voice agents. Calls an agent over the Media Streams WebSocket protocol in "
        "real time and measures reply delay, talk-over, interruptions, dead air and task completion from the "
        "audio it hears."))
    p.add_argument("--version", action="version", version=f"callbench {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("call", help="call an agent and report on the calls")
    c.add_argument("url", help="the agent's Media Streams WebSocket address, ws:// or wss://")
    c.add_argument("--script", help="a JSON call script (default: the built-in booking caller)")
    c.add_argument("--calls", type=int, default=10)
    c.add_argument("--concurrency", type=int, default=5)
    c.add_argument("--seed", type=int, default=1)
    c.add_argument("--noise", type=float, default=-60.0, help="line noise under the caller's voice, dBFS (default -60)")
    c.add_argument("--param", action="append", default=[], metavar="KEY=VALUE", help="a customParameters entry in start")
    c.add_argument("--header", action="append", default=[], metavar="NAME:VALUE", help="an HTTP header for the WebSocket handshake")
    c.add_argument("--outcome-log", metavar="FILE", help="JSON lines with call_sid and outcome, written by your agent")
    c.add_argument("--outcome-cmd", metavar="CMD", help="run per call with {call_sid} and {expected}; exit 0 means done")
    c.add_argument("--dead-air", type=float, default=2.0, metavar="SECONDS", help="silence that counts as dead air (default 2)")
    c.add_argument("--gate", metavar="RULES", help="fail (exit 1) unless e.g. 'reply_p95<=1.2,talked_over<=0.05,task_done>=0.95'")
    c.add_argument("--out", default="callbench-out")
    c.add_argument("--timelines", type=int, default=3, help="draw this many calls as SVG timelines (default 3)")
    c.add_argument("--save-audio", action="store_true", help="save each call as a stereo WAV (left caller, right agent)")
    c.add_argument("--quiet", action="store_true")
    c.set_defaults(fn=cmd_call)

    r = sub.add_parser("receptionist", help="serve the reference receptionist (a booking agent) locally")
    r.add_argument("--setup", choices=sorted(SETUPS), default="eager")
    r.add_argument("--host", default="127.0.0.1")
    r.add_argument("--port", type=int, default=8765)
    r.add_argument("--log", metavar="FILE", help="append one JSON line per call (call_sid, outcome, events)")
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--ambience", type=float, metavar="DBFS", help="stream steady room sound at this level")
    r.set_defaults(fn=cmd_receptionist)

    b = sub.add_parser("bench", help="the benchmark: booking callers against each receptionist setup")
    b.add_argument("--setups", default="eager,patient,deaf")
    b.add_argument("--calls", type=int, default=50, help="calls per setup (default 50)")
    b.add_argument("--concurrency", type=int, default=25)
    b.add_argument("--seed", type=int, default=7)
    b.add_argument("--ambience", type=float, metavar="DBFS", help="the agent streams steady room sound at this level")
    b.add_argument("--out", default="runs/bench")
    b.set_defaults(fn=cmd_bench)

    a = p.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # tables use dashes a Windows code page can't show
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
