"""Server-rendered SVG charts. Hover text lives in data-tip (escaped); the page script shows it."""

from __future__ import annotations

from html import escape

SERIES = {"A": "var(--s1)", "B": "var(--s2)"}
NAMES = {"A": "A taker-taker", "B": "B maker-taker"}


def _fmt(v: float) -> str:
    return f"{v:+,.2f}" if v else "0.00"


def cumulative_svg(series: dict[str, list[tuple[str, float]]], w: int = 640, h: int = 220) -> str:
    pts = [(t, v) for s in series.values() for t, v in s]
    if not pts:
        return '<p class="muted">No closed trades yet. Realized P&amp;L appears when a trade settles, unwinds or fails.</p>'
    times = sorted({t for t, _ in pts})
    t_index = {t: i for i, t in enumerate(times)}
    lo, hi = min(0.0, *(v for _, v in pts)), max(0.0, *(v for _, v in pts))
    span = (hi - lo) or 1.0
    L, R, T, B = 56, 96, 12, 28
    pw, ph = w - L - R, h - T - B

    def x(t: str) -> float:
        n = max(len(times) - 1, 1)
        return L + t_index[t] / n * pw

    def y(v: float) -> float:
        return T + (hi - v) / span * ph

    out = [
        f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" '
        'aria-label="Cumulative realized net P&amp;L by strategy">'
    ]
    for v in sorted({lo, 0.0, hi}):
        out.append(
            f'<line x1="{L}" x2="{L + pw}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
            f'<text x="{L - 6}" y="{y(v) + 4:.1f}" class="tick" text-anchor="end">${v:,.0f}</text>'
        )
    out.append(
        f'<text x="{L}" y="{h - 8}" class="tick">{escape(times[0][5:16].replace("T", " "))}</text>'
        f'<text x="{L + pw}" y="{h - 8}" class="tick" text-anchor="end">'
        f"{escape(times[-1][5:16].replace('T', ' '))} UTC</text>"
    )
    for name, s in series.items():
        col = SERIES.get(name, "var(--muted)")
        path = []
        prev = 0.0
        for i, (t, v) in enumerate(s):
            xx = x(t)
            if i == 0:
                path.append(f"M{x(times[0]) if len(s) > 1 else xx:.1f},{y(0):.1f}")
            path.append(f"L{xx:.1f},{y(prev):.1f} L{xx:.1f},{y(v):.1f}")
            prev = v
        out.append(f'<path d="{" ".join(path)}" fill="none" stroke="{col}" stroke-width="2"/>')
        for t, v in s:
            tip = f"{_fmt(v)} cumulative\n{NAMES.get(name, name)}\n{t[:19].replace('T', ' ')} UTC"
            out.append(
                f'<circle cx="{x(t):.1f}" cy="{y(v):.1f}" r="4" fill="{col}" class="pt"/>'
                f'<circle cx="{x(t):.1f}" cy="{y(v):.1f}" r="12" class="hit" tabindex="0" '
                f'data-tip="{escape(tip)}"/>'
            )
        last_t, last_v = s[-1]
        out.append(
            f'<text x="{x(last_t) + 8:.1f}" y="{y(last_v) + 4:.1f}" class="lbl">'
            f"{escape(name)} {_fmt(last_v)}</text>"
        )
    out.append("</svg>")
    return "".join(out)


def scatter_svg(points: list[dict], w: int = 640, h: int = 260) -> str:
    if not points:
        return '<p class="muted">No closed trades with fills yet.</p>'
    xs = [p["x"] for p in points]
    ys = [p["y"] for p in points]
    lo = min(0.0, *xs, *ys) - 0.5
    hi = max(0.0, *xs, *ys) + 0.5
    L, R, T, B = 48, 16, 12, 36
    pw, ph = w - L - R, h - T - B

    def X(v: float) -> float:
        return L + (v - lo) / (hi - lo) * pw

    def Y(v: float) -> float:
        return T + (hi - v) / (hi - lo) * ph

    out = [
        f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" '
        'aria-label="Expected edge after fees versus realized return per trade">'
    ]
    out.append(
        f'<line x1="{X(lo):.1f}" y1="{Y(lo):.1f}" x2="{X(hi):.1f}" y2="{Y(hi):.1f}" class="ref"/>'
        f'<text x="{X(hi) - 4:.1f}" y="{Y(hi) + 14:.1f}" class="tick" text-anchor="end">'
        "kept all expected edge</text>"
    )
    out.append(
        f'<line x1="{L}" x2="{L + pw}" y1="{Y(0):.1f}" y2="{Y(0):.1f}" class="grid"/>'
        f'<line x1="{X(0):.1f}" x2="{X(0):.1f}" y1="{T}" y2="{T + ph}" class="grid"/>'
    )
    for v in (lo + 0.5, 0.0, hi - 0.5):
        out.append(
            f'<text x="{L - 6}" y="{Y(v) + 4:.1f}" class="tick" text-anchor="end">{v:.1f}%</text>'
            f'<text x="{X(v):.1f}" y="{T + ph + 14}" class="tick" text-anchor="middle">'
            f"{v:.1f}%</text>"
        )
    out.append(
        f'<text x="{L + pw / 2:.1f}" y="{h - 4}" class="tick" text-anchor="middle">'
        "expected edge after fees at detection</text>"
        f'<text x="12" y="{T + ph / 2:.1f}" class="tick" text-anchor="middle" '
        f'transform="rotate(-90 12 {T + ph / 2:.1f})">realized return</text>'
    )
    for p in points:
        col = SERIES.get(p["strategy"], "var(--muted)")
        tip = (
            f"realized {p['y']:+.2f}% vs expected {p['x']:+.2f}%\n"
            f"{NAMES.get(p['strategy'], p['strategy'])} {p['id']}\n{p['game']}"
        )
        out.append(
            f'<circle cx="{X(p["x"]):.1f}" cy="{Y(p["y"]):.1f}" r="4" fill="{col}" class="pt"/>'
            f'<circle cx="{X(p["x"]):.1f}" cy="{Y(p["y"]):.1f}" r="12" class="hit" tabindex="0" '
            f'data-tip="{escape(tip)}"/>'
        )
    out.append("</svg>")
    return "".join(out)
