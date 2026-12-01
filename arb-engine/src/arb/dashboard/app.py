"""Local dashboard. Binds to 127.0.0.1 only. No auth, no credential or payment fields."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

from arb import safety
from arb.config import Settings
from arb.risk.manager import RiskManager
from arb.storage.db import DB, BetSlip, Opportunity, OrderRecord, PaperTrade, ReviewItem

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def pnl_series(trades: list[PaperTrade]) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = defaultdict(list)
    run: dict[str, float] = defaultdict(float)
    for t in sorted(trades, key=lambda x: x.ts):
        if t.status not in {"filled", "unwound", "partial", "naked"}:
            continue
        run[t.strategy] += t.locked_pnl
        out[t.strategy].append((t.ts.isoformat(timespec="seconds"), round(run[t.strategy], 2)))
    return dict(out)


def svg_chart(series: dict[str, list[tuple[str, float]]], w: int = 640, h: int = 180) -> str:
    pts = [v for s in series.values() for _, v in s]
    if not pts:
        return '<p class="muted">No paper trades yet.</p>'
    lo, hi = min(0.0, *pts), max(0.0, *pts)
    span = (hi - lo) or 1.0
    colors = {"A": "var(--a)", "B": "var(--b)"}
    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="Paper P&L">']
    zero_y = h - 10 - (0 - lo) / span * (h - 20)
    parts.append(f'<line x1="0" x2="{w}" y1="{zero_y:.1f}" y2="{zero_y:.1f}" class="axis"/>')
    for name, s in series.items():
        n = max(len(s) - 1, 1)
        coords = " ".join(
            f"{i / n * (w - 10) + 5:.1f},{h - 10 - (v - lo) / span * (h - 20):.1f}"
            for i, (_, v) in enumerate(s)
        )
        parts.append(
            f'<polyline points="{coords}" fill="none" stroke="{colors.get(name, "gray")}"'
            ' stroke-width="2"/>'
        )
    parts.append("</svg>")
    return "".join(parts)


def create_app(settings: Settings | None = None, db: DB | None = None, connectors=None) -> FastAPI:
    s = settings or Settings()
    database = db or DB(s.db_path)
    risk = RiskManager(s, database)
    app = FastAPI(title="arb-engine", docs_url=None, redoc_url=None)
    app.state.balances = {}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        with database.session() as ses:
            opps = list(
                ses.scalars(select(Opportunity).order_by(Opportunity.last_seen.desc()).limit(300))
            )
            slips = list(
                ses.scalars(
                    select(BetSlip)
                    .where(BetSlip.status == "open")
                    .order_by(BetSlip.ts.desc())
                    .limit(50)
                )
            )
            review = list(ses.scalars(select(ReviewItem).where(ReviewItem.status == "pending")))
            trades = list(ses.scalars(select(PaperTrade).order_by(PaperTrade.ts.desc()).limit(500)))
            orders = list(
                ses.scalars(select(OrderRecord).order_by(OrderRecord.ts.desc()).limit(50))
            )
        series = pnl_series(trades)
        totals = {k: (v[-1][1] if v else 0.0) for k, v in series.items()}
        sources = {o.data_source for o in opps} | {t.data_source for t in trades}
        fixtures = "fixtures" in sources or s.data_source == "fixtures"
        source_label = "fixtures" if fixtures else ("live" if sources else "no data yet")
        return TEMPLATES.TemplateResponse(
            request,
            "index.html",
            {
                "cfg": s.public_view(),
                "mode": risk.mode_label(),
                "live_lock": not safety.LIVE_TRADING_ENABLED,
                "killed": risk.killed,
                "live_ok": risk.live_allowed(),
                "opps": opps,
                "slips": slips,
                "review": review,
                "trades": trades[:100],
                "orders": orders,
                "chart": svg_chart(series),
                "totals": totals,
                "fixtures": fixtures,
                "source_label": source_label,
                "balances": app.state.balances,
            },
        )

    @app.get("/api/opportunities")
    def api_opps():
        with database.session() as ses:
            rows = ses.scalars(select(Opportunity).where(Opportunity.active))
            return JSONResponse(
                [
                    {
                        "key": o.key,
                        "league": o.league,
                        "event": o.event_title,
                        "market": o.market_type,
                        "venues": o.venue_pair,
                        "gross_edge": o.gross_edge,
                        "net_edge": o.net_edge,
                        "max_payout": o.max_profitable_payout,
                        "persisted_s": o.persisted_s,
                        "status": o.status,
                        "legs": o.legs,
                    }
                    for o in rows
                ]
            )

    @app.post("/kill")
    async def kill():
        risk.engage_kill("dashboard button")
        for c in (connectors or {}).values():
            if hasattr(c, "cancel_all"):
                try:
                    await c.cancel_all()
                except Exception:  # noqa: BLE001
                    database.audit("kill_cancel_error", type(c).__name__)
        return RedirectResponse("/", status_code=303)

    @app.post("/kill/release")
    def release():
        risk.release_kill()
        return RedirectResponse("/", status_code=303)

    @app.post("/review/{item_id}/{action}")
    def review_action(item_id: int, action: str):
        if action in {"approved", "rejected"}:
            with database.session() as ses:
                item = ses.get(ReviewItem, item_id)
                if item:
                    item.status = action
                    ses.commit()
        return RedirectResponse("/", status_code=303)

    @app.post("/slips/{slip_id}/{action}")
    def slip_action(slip_id: int, action: str):
        if action in {"placed", "skipped"}:
            with database.session() as ses:
                slip = ses.get(BetSlip, slip_id)
                if slip:
                    slip.status = action
                    ses.commit()
        return RedirectResponse("/", status_code=303)

    @app.post("/balances/refresh")
    async def balances():
        out = {}
        for k, c in (connectors or {}).items():
            if hasattr(c, "get_balance") and getattr(c, "has_keys", False):
                try:
                    out[k] = await c.get_balance()
                except Exception as e:  # noqa: BLE001
                    out[k] = {"error": type(e).__name__}
        app.state.balances = out
        return RedirectResponse("/", status_code=303)

    return app


def serve(port: int = 8765, connectors=None) -> None:
    import uvicorn

    uvicorn.run(create_app(connectors=connectors), host="127.0.0.1", port=port, log_level="info")
