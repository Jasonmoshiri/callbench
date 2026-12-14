"""Reports: a Markdown summary of a batch of calls, and an SVG timeline of one call."""
from __future__ import annotations

from html import escape

from .caller import CallRecord
from .metrics import CallMetrics, Segments

# ---------------------------------------------------------------- Markdown


def _s(x: float | None) -> str:
    return "–" if x is None else f"{x:.2f} s"


def _p(x: float | None) -> str:
    return "–" if x is None else f"{100 * x:.0f}%"


SUMMARY_HEAD = ("| | calls | task done | reply delay p50 | p95 | calls talked over | barge-in stop p50 | p95 "
                "| stopped within 1 s | calls with dead air |\n|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")


def summary_row(name: str, s: dict) -> str:
    return (f"| {name} | {s['calls']} | {_p(s['task_done'])} | {_s(s['reply_p50'])} | {_s(s['reply_p95'])} "
            f"| {_p(s['talked_over'])} | {_s(s['barge_stop_p50'])} | {_s(s['barge_stop_p95'])} "
            f"| {_p(s['stopped_1s'])} | {_p(s['dead_air'])} |")


def summary_table(rows: dict[str, dict]) -> str:
    return "\n".join([SUMMARY_HEAD, *(summary_row(k, v) for k, v in rows.items())])


def accuracy_table(acc: dict) -> str:
    lines = ["| measure | compared | median error | p95 error | worst | not matched |", "|---|---:|---:|---:|---:|---:|"]
    for name in ("reply delay", "barge-in stop"):
        a = acc[name]
        lines.append(f"| {name} | {a['pairs']} turns | {_ms(a['p50_ms'])} | {_ms(a['p95_ms'])} | {_ms(a['max_ms'])} | {a['unmatched']} |")
    for name in ("talk-over", "dead air"):
        a = acc[name]
        lines.append(f"| {name} (per call) | {a['calls']} calls | agrees on {a['agree']} of {a['calls']} | | | |")
    return "\n".join(lines)


def _ms(x: float | None) -> str:
    return "–" if x is None else f"{x:.0f} ms"


def calls_table(calls: list[CallMetrics]) -> str:
    lines = ["| call | ended | task | replies (s) | talked over at (s) | barge-in stop (s) | dead air (s) |",
             "|---|---|---|---|---|---|---|"]
    for c in calls:
        task = {True: "done", False: f"not done ({c.outcome or 'nothing'})", None: "–"}[c.task_done]
        lines.append(
            f"| {c.script} | {c.ended} | {task} | {', '.join(f'{d:.2f}' for _, d in c.replies) or '–'} "
            f"| {', '.join(f'{t:.2f}' for _, t in c.talk_overs) or '–'} "
            f"| {', '.join(f'{s:.2f}' for _, s in c.barge_ins) or '–'} "
            f"| {', '.join(f'{s:.2f}' for _, s in c.dead_air) or '–'} |")
    return "\n".join(lines)


# ---------------------------------------------------------------- SVG timeline

_STYLE = """
.t{font:12px system-ui,-apple-system,"Segoe UI",sans-serif;fill:#191919}
.m{fill:#666666}.bg{fill:#ffffff}.grid{stroke:#e4e4e4}.axis{stroke:#9c9c9c}
.caller{fill:#257de0}.agent{fill:#f47230}.lane{fill:#f6f6f6}
.over{fill:#dc3c3d;fill-opacity:.16;stroke:#dc3c3d;stroke-width:1.5}
.cut{stroke:#191919;stroke-width:1.5;stroke-dasharray:3 2}.gap{stroke:#666666;stroke-width:1}
@media (prefers-color-scheme:dark){
.t{fill:#efefef}.m{fill:#9c9c9c}.bg{fill:#191919}.grid{stroke:#2e2e2e}.axis{stroke:#666666}
.caller{fill:#338ced}.agent{fill:#e76624}.lane{fill:#222222}
.over{fill:#dc3c3d;fill-opacity:.22}.cut{stroke:#efefef}.gap{stroke:#9c9c9c}}
"""


def timeline(record: CallRecord, m: CallMetrics, agent: Segments, title: str = "", width: int = 960) -> str:
    left, right = 64, 16
    span = max(record.seconds, 1.0)
    x = lambda t: left + (width - left - right) * t / span  # noqa: E731
    yc, ya, h = 44, 92, 22  # lane tops
    height = 172
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
           f'role="img" aria-label="{escape(title or record.script)}">',
           f"<style>{_STYLE}</style>", f'<rect class="bg" width="{width}" height="{height}"/>']
    if title:
        out.append(f'<text class="t" x="{left}" y="20" font-weight="600">{escape(title)}</text>')
    # lanes and grid
    for y, name in ((yc, "Caller"), (ya, "Agent")):
        out.append(f'<rect class="lane" x="{left}" y="{y}" width="{width - left - right}" height="{h}"/>')
        out.append(f'<text class="t" x="{left - 8}" y="{y + 15}" text-anchor="end">{name}</text>')
    step = 2 if span <= 30 else 5
    t = 0
    while t <= span + 1e-9:
        out.append(f'<line class="grid" x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{yc - 4}" y2="{ya + h + 4}"/>')
        out.append(f'<text class="t m" x="{x(t):.1f}" y="{ya + h + 20}" text-anchor="middle">{t:g}</text>')
        t += step
    out.append(f'<text class="t m" x="{width - right}" y="{ya + h + 36}" text-anchor="end">seconds</text>')
    # talk-over bands, under the speech
    for i, when in m.talk_overs:
        turn = record.turns[i]
        end = min(turn.speech[-1][1], next(b for a, b in agent if abs(a - when) < 1e-6))
        out.append(f'<rect class="over" x="{x(when):.1f}" y="{yc - 6}" width="{max(x(end) - x(when), 3):.1f}" '
                   f'height="{ya + h - yc + 12}" rx="3"><title>talked over at {when:.2f} s</title></rect>')
        out.append(f'<text class="t" x="{x(when):.1f}" y="{yc - 10}">⚠ talked over</text>')
    # speech
    for turn in record.turns:
        for a, b in turn.speech:
            out.append(f'<rect class="caller" x="{x(a):.1f}" y="{yc + 3}" width="{max(x(b) - x(a), 2):.1f}" height="{h - 6}" rx="3">'
                       f'<title>caller ({escape(turn.label)}) {a:.2f}–{b:.2f} s</title></rect>')
        if turn.kind == "dtmf":
            cx = x(turn.start)
            out.append(f'<path class="caller" d="M{cx:.1f} {yc + 2} l7 9 l-7 9 l-7 -9 z"><title>{escape(turn.label)} at {turn.start:.2f} s</title></path>')
            out.append(f'<text class="t" x="{cx + 10:.1f}" y="{yc + 15}">{escape(turn.label)}</text>')
    for a, b in agent:
        out.append(f'<rect class="agent" x="{x(a):.1f}" y="{ya + 3}" width="{max(x(b) - x(a), 2):.1f}" height="{h - 6}" rx="3">'
                   f'<title>agent {a:.2f}–{b:.2f} s</title></rect>')
    # interruptions: where the agent's audio was dropped
    for c in record.clears:
        out.append(f'<line class="cut" x1="{x(c):.1f}" x2="{x(c):.1f}" y1="{ya - 2}" y2="{ya + h + 2}"/>')
        out.append(f'<text class="t" x="{x(c) + 5:.1f}" y="{ya + 15}" font-size="11">stopped</text>')
    # reply delays, between the lanes
    for i, delay in m.replies:
        end = record.turns[i].speech[-1][1] if record.turns[i].speech else record.turns[i].start
        mid = yc + h + (ya - yc - h) / 2
        out.append(f'<line class="gap" x1="{x(end):.1f}" x2="{x(end + delay):.1f}" y1="{mid:.1f}" y2="{mid:.1f}"/>')
        if x(end + delay) - x(end) > 26:
            out.append(f'<text class="t m" x="{(x(end) + x(end + delay)) / 2:.1f}" y="{mid - 3:.1f}" text-anchor="middle" '
                       f'font-size="11">{delay:.2f}</text>')
    out.append("</svg>")
    return "\n".join(out)
