"""Observability dashboard: `python -m ordr.web.metrics`, http://127.0.0.1:8009/

Read-only. It reads the events the store, gate, bot, agent endpoint and home page record
in METRICS_DB_PATH (see ordr/metrics.py) and shows traffic, errors, latency and active
users, refreshed every second. It records nothing itself, so watching it adds no traffic.
It also reads the gate's database (DB_PATH) read-only for Ordr's order flow (web/flow.py).

    GET /                 the dashboard
    GET /api/summary      JSON. ?window=<minutes> (default 15), ?polls=1 to count page refreshes
    GET /metrics          Prometheus text format, last 5 minutes
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from ordr import metrics
from ordr.web import flow

HOST = "127.0.0.1"
PAGE = Path(__file__).parent / "static" / "metrics.html"
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def create_metrics_app(
    db_path: str | Path,
    ordr_db: str | Path | None = None,
    services: list[tuple[str, list[int]]] | None = None,
) -> Starlette:
    """`db_path`: the metrics file. `ordr_db`: the gate's database, None for no order panel.
    `services`: (name, ports) to show as up or down, None for no status row."""
    path = Path(db_path)
    page = PAGE.read_bytes()

    def open_db() -> sqlite3.Connection:
        return metrics.connect(path)  # creates the file and table if no process ran yet

    def order_flow(window: int) -> dict:
        return flow.read_flow(ordr_db, window_min=window) if ordr_db else {"available": False}

    async def index(request: Request) -> Response:
        return Response(page, media_type="text/html; charset=utf-8", headers=HEADERS)

    def summary(request: Request) -> Response:  # sync: port checks run in a thread
        try:
            window = int(request.query_params.get("window", "15"))
        except ValueError:
            window = 15
        polls = request.query_params.get("polls") == "1"
        con = open_db()
        try:
            body = metrics.summary(con, window_min=window, include_polls=polls)
            body["status"] = metrics.service_status(con, services) if services else []
        finally:
            con.close()
        body["flow"] = order_flow(body["window_min"])
        return JSONResponse(body, headers=HEADERS)

    async def prometheus(request: Request) -> Response:
        con = open_db()
        try:
            text = metrics.prometheus(con)
        finally:
            con.close()
        extra = flow.prometheus_lines(order_flow(5))
        return PlainTextResponse(text + "".join(f"{line}\n" for line in extra), headers=HEADERS)

    return Starlette(
        routes=[
            Route("/", index, methods=["GET"]),
            Route("/api/summary", summary, methods=["GET"]),
            Route("/metrics", prometheus, methods=["GET"]),
        ]
    )


def expected_services(settings: Any) -> list[tuple[str, list[int]]]:
    """The processes python -m ordr.start runs, plus the home page, and the ports each opens."""
    store = [8001] + ([settings.store_app_port] if settings.store_app_port else [])
    gate = [8002] + ([settings.agent_port] if settings.agent_port else [])
    bot = {"meta": [8003], "vonage": [8003], "console": [8006]}.get(settings.channel, [])
    return [("store", store), ("gate", gate), ("bot", bot), ("home", [settings.home_port])]


def main() -> None:
    import uvicorn

    from ordr.config import Settings

    settings = Settings()
    db = settings.metrics_db_path or "metrics.db"
    print(f"Observability dashboard: http://{HOST}:{settings.metrics_port}/  (reading {db})")
    app = create_metrics_app(db, settings.db_path, expected_services(settings))
    uvicorn.run(app, host=HOST, port=settings.metrics_port, access_log=False)


if __name__ == "__main__":
    main()
