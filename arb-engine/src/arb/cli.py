"""Command line: arb scan --once | --loop | --paper ; arb kill ; arb dashboard ; arb status."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from arb import safety
from arb.config import Settings
from arb.math.fees import FeeRegistry
from arb.risk.manager import RiskManager
from arb.safety import mode_label
from arb.storage.db import DB

WINDOW_MIN = 60.0  # paper default: games in progress or starting within the next hour


def build_connectors(
    s: Settings, record: bool = False, venues: list[str] | None = None, live_orders: bool = False
):
    from arb.venues.kalshi import KalshiConnector
    from arb.venues.odds_api import OddsAPIConnector
    from arb.venues.polymarket_us import PolymarketUSConnector

    venues = venues or ["kalshi", "polymarket_us", "odds_api"]
    out = {}
    if "kalshi" in venues:
        out["kalshi"] = KalshiConnector(s, record=record, allow_prod_orders=live_orders)
    if "polymarket_us" in venues:
        out["polymarket_us"] = PolymarketUSConnector(s, record=record, allow_orders=live_orders)
    # Without a key, book odds would come from synthetic fixtures. Never mix synthetic book
    # prices with live exchange prices: only include books when a key exists or the whole
    # run is in fixtures mode.
    if "odds_api" in venues and (s.odds_api_key or s.data_source == "fixtures"):
        out["odds_api"] = OddsAPIConnector(s)
    return out


def _print(st: dict) -> None:
    print(json.dumps(st, default=str))
    sys.stdout.flush()


async def _scan(args) -> None:
    from arb.scanner.engine import Scanner

    s = Settings()
    if args.fixtures:
        s.data_source = "fixtures"
    if args.paper:
        s.trading_mode = "paper"
    if args.ledger:
        s.ledger_path = Path(args.ledger)
    db = DB(args.db or s.db_path)
    risk = RiskManager(s, db)
    mode = risk.effective_mode()
    log = logging.getLogger("arb")
    log.info("mode %s (LIVE_TRADING_ENABLED=%s)", mode_label(mode), safety.LIVE_TRADING_ENABLED)
    conns = build_connectors(
        s,
        record=args.record,
        venues=args.venues,
        live_orders=(mode == "live" and safety.LIVE_TRADING_ENABLED),
    )
    window = None if (args.all_games or not args.paper) else WINDOW_MIN
    sc = Scanner(
        conns,
        s,
        db,
        fees=FeeRegistry(state=s.state),
        execute=not args.no_exec,
        window_min=window,
    )
    try:
        if args.once or not args.loop:
            _print(await sc.scan_once())
        else:
            await sc.loop(interval_s=args.interval, duration_s=args.duration, on_cycle=_print)
    finally:
        for c in conns.values():
            await c.aclose()


async def _run(args) -> None:
    """Paper scanner loop plus the local dashboard, in one process."""
    import uvicorn

    from arb.dashboard.app import create_app
    from arb.ledger.store import Ledger
    from arb.scanner.engine import Scanner

    s = Settings()
    if args.paper:
        s.trading_mode = "paper"
    if args.ledger:
        s.ledger_path = Path(args.ledger)
    db = DB(args.db or s.db_path)
    mode = RiskManager(s, db).effective_mode()
    conns = build_connectors(s, venues=args.venues, live_orders=False)
    window = None if args.all_games else WINDOW_MIN
    sc = Scanner(conns, s, db, fees=FeeRegistry(state=s.state), window_min=window)
    tasks = [asyncio.create_task(sc.loop(args.interval, args.duration, on_cycle=_print))]
    server = None
    if args.dashboard:
        app = create_app(s, db, conns, ledger=Ledger(s.ledger_path, s.paper_bankroll))
        cfg = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
        server = uvicorn.Server(cfg)
        tasks.append(asyncio.create_task(server.serve()))
        print(f"{mode_label(mode)} scanner running. Dashboard: http://127.0.0.1:{args.port}")
    try:
        await tasks[0]
    finally:
        if server is not None:
            server.should_exit = True
            await asyncio.gather(*tasks[1:], return_exceptions=True)
        for c in conns.values():
            await c.aclose()


async def _run_all(args) -> None:
    """All categories: universe refresh (30 min), price polls (90 s), matching after each
    refresh, strategies A/B/C, plus the fast in-play sports scan and the dashboard."""
    import uvicorn

    from arb.allmarkets.engine import AllMarketsEngine
    from arb.dashboard.app import create_app
    from arb.ledger.store import Ledger
    from arb.scanner.engine import Scanner
    from arb.universe.service import UniverseLoop, UniverseService
    from arb.xmatch.service import MatchService

    s = Settings()
    s.trading_mode = "paper"  # all-markets mode is paper only
    if args.ledger:
        s.ledger_path = Path(args.ledger)
    db = DB(args.db or s.db_path)
    ledger = Ledger(s.ledger_path, s.paper_bankroll)
    uni = UniverseService(db)
    match = MatchService(db)
    eng = AllMarketsEngine(s, db, ledger, uni, match, poll_s=args.poll)
    loop = UniverseLoop(
        uni,
        watch=eng.watch,
        on_prices=eng.cycle,
        on_refresh=lambda: match.run(),
        refresh_s=args.refresh,
        poll_s=args.poll,
    )
    tasks = [asyncio.create_task(loop.run(args.duration))]
    conns = {}
    if not args.no_sports:
        conns = build_connectors(s, venues=["kalshi", "polymarket_us"], live_orders=False)
        sc = Scanner(conns, s, db, fees=FeeRegistry(state=s.state), recorder=ledger, window_min=60)
        sc.settle_every = 0  # the all-markets engine settles every position in the ledger
        tasks.append(asyncio.create_task(sc.loop(args.sports_interval, args.duration)))
    server = None
    if args.dashboard:
        app = create_app(s, db, conns, ledger=Ledger(s.ledger_path, s.paper_bankroll))
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
        )
        tasks.append(asyncio.create_task(server.serve()))
        print(f"PAPER all-markets engine running. Dashboard: http://127.0.0.1:{args.port}")
    try:
        await asyncio.gather(*tasks[: 1 if args.no_sports else 2])
    finally:
        if server is not None:
            server.should_exit = True
            await asyncio.gather(*tasks[-1:], return_exceptions=True)
        await eng.aclose()
        await uni.aclose()
        for c in conns.values():
            await c.aclose()


async def _kill() -> None:
    s = Settings()
    db = DB(s.db_path)
    RiskManager(s, db).engage_kill("cli")
    n = 0
    for c in build_connectors(s, live_orders=True).values():
        if hasattr(c, "cancel_all"):
            try:
                n += await c.cancel_all()
            except Exception as e:  # noqa: BLE001
                print(f"cancel_all failed on {type(c).__name__}: {type(e).__name__}")
        await c.aclose()
    print(f"Kill switch engaged. cancel-all sent to {n} venue(s). Remove with: arb kill --release")


async def _universe(args) -> None:
    from arb.universe.service import VENUES, UniverseService

    s = Settings()
    svc = UniverseService(DB(args.db or s.db_path), args.venues or VENUES)
    try:
        for row in await svc.refresh():
            print(json.dumps(row))
    finally:
        await svc.aclose()


async def _settle() -> None:
    from arb.ledger.jobs import settle
    from arb.ledger.store import Ledger
    from arb.scanner.engine import Scanner

    s = Settings()
    conns = build_connectors(s, venues=["kalshi", "polymarket_us"])
    ledger = Ledger(s.ledger_path, s.paper_bankroll)
    sc = Scanner(conns, s, DB(s.db_path), recorder=ledger, execute=False)
    try:
        print(json.dumps(await settle(ledger, sc)))
        print(json.dumps(ledger.summary(), indent=2))
    finally:
        for c in conns.values():
            await c.aclose()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="arb")
    sub = p.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("scan", help="scan for arbs")
    sc.add_argument("--once", action="store_true")
    sc.add_argument("--loop", action="store_true")
    sc.add_argument("--paper", action="store_true", help="force paper mode")
    sc.add_argument("--fixtures", action="store_true", help="offline fixtures only")
    sc.add_argument("--record", action="store_true", help="record responses to fixtures/")
    sc.add_argument("--no-exec", action="store_true", help="detect and log only")
    sc.add_argument("--interval", type=float, default=30.0)
    sc.add_argument("--duration", type=float, default=None, help="seconds, for --loop")
    sc.add_argument("--venues", nargs="*", default=None)
    sc.add_argument("--db", default=None)
    sc.add_argument(
        "--all-games",
        action="store_true",
        help="scan every listed game (default with --paper: in progress or starting within 60m)",
    )
    sc.add_argument("--ledger", default=None, help="ledger path (default data/ledger.db)")
    r = sub.add_parser("run", help="paper scanner loop, optionally with the dashboard")
    r.add_argument("--paper", action="store_true", help="force paper mode (default anyway)")
    r.add_argument("--dashboard", action="store_true", help="serve the dashboard on 127.0.0.1")
    r.add_argument("--port", type=int, default=8765)
    r.add_argument("--interval", type=float, default=15.0, help="seconds between scan starts")
    r.add_argument(
        "--duration", type=float, default=None, help="seconds; default runs until Ctrl-C"
    )
    r.add_argument("--venues", nargs="*", default=None)
    r.add_argument("--db", default=None)
    r.add_argument(
        "--all-games",
        action="store_true",
        help="scan every listed game (default: in progress or starting within 60m)",
    )
    r.add_argument("--ledger", default=None)
    ra = sub.add_parser("run-all", help="all categories, paper: universe, matching, A/B/C")
    ra.add_argument("--paper", action="store_true", help="paper (the only mode for this command)")
    ra.add_argument("--dashboard", action="store_true")
    ra.add_argument("--port", type=int, default=8765)
    ra.add_argument("--refresh", type=float, default=1800.0, help="universe refresh, seconds")
    ra.add_argument("--poll", type=float, default=90.0, help="price poll, seconds")
    ra.add_argument("--sports-interval", type=float, default=15.0)
    ra.add_argument("--no-sports", action="store_true", help="skip the in-play sports scan")
    ra.add_argument("--duration", type=float, default=None)
    ra.add_argument("--db", default=None)
    ra.add_argument("--ledger", default=None)
    k = sub.add_parser("kill", help="engage kill switch and cancel all open orders")
    k.add_argument("--release", action="store_true")
    d = sub.add_parser("dashboard", help="local dashboard on 127.0.0.1")
    d.add_argument("--port", type=int, default=8765)
    sub.add_parser("status", help="print config and gating (no secrets)")
    sub.add_parser("settle", help="settle open paper positions whose markets have resolved")
    mt = sub.add_parser("match", help="find cross-venue pairs, diff their rules, queue for review")
    mt.add_argument("--db", default=None)
    mt.add_argument(
        "--reclassify", action="store_true", help="re-run the rules diff on stored pairs only"
    )
    u = sub.add_parser("universe", help="pull every open market on every venue into the DB")
    u.add_argument("--venues", nargs="*", default=None)
    u.add_argument("--db", default=None)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.cmd == "scan":
        asyncio.run(_scan(args))
    elif args.cmd == "run-all":
        try:
            asyncio.run(_run_all(args))
        except KeyboardInterrupt:
            print("stopped")
    elif args.cmd == "run":
        try:
            asyncio.run(_run(args))
        except KeyboardInterrupt:
            print("stopped")
    elif args.cmd == "kill":
        if args.release:
            s = Settings()
            RiskManager(s, DB(s.db_path)).release_kill()
            print("Kill switch released.")
        else:
            asyncio.run(_kill())
    elif args.cmd == "dashboard":
        from arb.dashboard.app import serve

        serve(port=args.port)
    elif args.cmd == "match":
        from arb.xmatch.service import MatchService

        s = Settings()
        ms = MatchService(DB(args.db or s.db_path))
        print(json.dumps(ms.reclassify() if args.reclassify else ms.run()))
    elif args.cmd == "universe":
        asyncio.run(_universe(args))
    elif args.cmd == "settle":
        asyncio.run(_settle())
    elif args.cmd == "status":
        s = Settings()
        r = RiskManager(s, DB(s.db_path))
        ok, why = r.live_allowed()
        print(
            json.dumps(
                {
                    **s.public_view(),
                    "effective_mode": r.mode_label(),
                    "LIVE_TRADING_ENABLED": safety.LIVE_TRADING_ENABLED,
                    "live_allowed": ok,
                    "live_blockers": why,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
