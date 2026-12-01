"""Local dashboard. Binds to 127.0.0.1 only. No auth, no credential or payment fields."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import case, select

from arb import safety
from arb.config import Settings
from arb.dashboard import charts, views
from arb.ledger.store import Ledger
from arb.risk.manager import RiskManager
from arb.storage.db import DB, BetSlip, Opportunity, ReviewItem

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _money(v) -> str:
    return "" if v is None else f"${v:,.2f}"


def _smoney(v) -> str:
    if v is None:
        return ""
    return f"{'+' if v > 0 else ('-' if v < 0 else '')}${abs(v):,.2f}"


def _pct(v) -> str:
    return "" if v is None else f"{v * 100:.1f}%"


def _sign(v) -> str:
    return "" if not v else ("pos" if v > 0 else "neg")


def _secs(v) -> str:
    return f"{v:,.0f}s" if isinstance(v, int | float) else "n/a"


def _secs1(v) -> str:
    return f"{v:,.1f}s" if isinstance(v, int | float) else "n/a"


TEMPLATES.env.filters.update(
    money=_money, smoney=_smoney, pct=_pct, sign=_sign, secs=_secs, secs1=_secs1
)


_RATES = None


def _rates_view() -> dict:
    global _RATES
    from arb.allmarkets.economics import Rates

    if _RATES is None:
        _RATES = Rates()
    return _RATES.describe()


def _csv(text: str, name: str) -> Response:
    return Response(
        text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def create_app(
    settings: Settings | None = None,
    db: DB | None = None,
    connectors=None,
    ledger: Ledger | None = None,
) -> FastAPI:
    s = settings or Settings()
    database = db or DB(s.db_path)
    led = ledger or Ledger(s.ledger_path, s.paper_bankroll)
    risk = RiskManager(s, database)
    app = FastAPI(title="arb-engine", docs_url=None, redoc_url=None)
    app.state.balances = {}

    def context(request: Request) -> dict:
        with database.session() as ses:
            # active first, then the best annualized return (shadow rows included, labeled)
            opps = list(
                ses.scalars(
                    select(Opportunity)
                    .order_by(
                        Opportunity.active.desc(),
                        # matched pairs and same-venue sets before unmatched shadows
                        case((Opportunity.match_class.in_(["MISMATCH", "UNSURE"]), 1), else_=0),
                        Opportunity.annualized.desc().nulls_last(),
                        Opportunity.last_seen.desc(),
                    )
                    .limit(400)
                )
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
        v = views.build(led, database)
        sources = {o.data_source for o in opps} | {r["data_source"] for r in v["rows"]}
        fixtures = "fixtures" in sources or s.data_source == "fixtures"
        source_label = "fixtures" if fixtures else ("live" if sources else "no data yet")
        return {
            "cfg": s.public_view(),
            "mode": risk.mode_label(),
            "live_lock": not safety.LIVE_TRADING_ENABLED,
            "killed": risk.killed,
            "live_ok": risk.live_allowed(),
            "opps": opps,
            "slips": slips,
            "review": review,
            "rows": v["rows"],
            "s": v["summary"],
            "groups": v["groups"],
            "stats": v["stats"],
            "health": views.scan_health(database),
            "review_pending": views.pending_pairs(database),
            "capital": views.capital_view(led),
            "filters": views.opp_filters(opps),
            "rates": _rates_view(),
            "cum_svg": charts.cumulative_svg(v["cum"]),
            "scatter_svg": charts.scatter_svg(v["scatter"]),
            "fixtures": fixtures,
            "source_label": source_label,
            "balances": app.state.balances,
            "now": datetime.now(UTC).strftime("%H:%M:%S"),
        }

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return TEMPLATES.TemplateResponse(request, "index.html", context(request))

    @app.get("/fragment", response_class=HTMLResponse)
    def fragment(request: Request):
        return TEMPLATES.TemplateResponse(request, "_content.html", context(request))

    @app.get("/api/summary")
    def api_summary():
        return JSONResponse(led.summary())

    @app.get("/export/blotter.csv")
    def export_blotter():
        rows = views.build(led, None, limit=100_000)["rows"]
        return _csv(views.blotter_csv(rows), "blotter.csv")

    @app.get("/export/{table}.csv")
    def export_table(table: str):
        if table not in {"ledger_entries", "legs", "settlements", "trades", "marks"}:
            return JSONResponse({"error": "unknown table"}, status_code=404)
        return _csv(views.table_csv(led, table), f"{table}.csv")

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

    @app.get("/review", response_class=HTMLResponse)
    def review_page(
        request: Request,
        status: str = "pending",
        cls: str = "",
        category: str = "",
        pair: str = "",
        tradable: str = "",
        limit: int = 50,
    ):
        from arb.xmatch import llm

        rows, total, counts, cats, pairs = views.pair_queue(
            database, status, cls, category, pair, bool(tradable), limit
        )
        return TEMPLATES.TemplateResponse(
            request,
            "review.html",
            {
                "rows": rows,
                "total": total,
                "counts": counts,
                "categories": cats,
                "pairs": pairs,
                "f": {
                    "status": status,
                    "cls": cls,
                    "category": category,
                    "pair": pair,
                    "tradable": bool(tradable),
                },
                "mode": risk.mode_label(),
                "llm": llm.available(),
                "held_sets": views.held_sets(database),
            },
        )

    @app.post("/sets/{group_id}/{action}")
    def set_action(group_id: int, action: str):
        from arb.storage.db import UniverseGroup

        if action in {"approve", "keep"}:
            with database.session() as ses:
                g = ses.get(UniverseGroup, group_id)
                if g is not None:
                    g.review_status = "approved" if action == "approve" else "held"
                    g.review_note = (g.review_note or "") + f" | {action} by reviewer"
                    ses.commit()
            database.audit("set_" + action, {"group_id": group_id})
        return RedirectResponse("/review#sets", status_code=303)

    @app.post("/pairs/{pair_id}/{action}")
    def pair_action(pair_id: int, action: str):
        from arb.storage.db import PairReview
        from arb.xmatch.service import TRADE_CLASSES, MatchService

        with database.session() as ses:
            r = ses.get(PairReview, pair_id)
            ok = r is not None and (action == "reject" or r.classification in TRADE_CLASSES)
        if ok and action in {"approve", "reject"}:
            MatchService(database, use_llm=False).decide(pair_id, action == "approve")
            database.audit("pair_" + action, {"pair_id": pair_id})
        return RedirectResponse(f"/review#p{pair_id}", status_code=303)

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

    uvicorn.run(create_app(connectors=connectors), host="127.0.0.1", port=port, log_level="warning")
