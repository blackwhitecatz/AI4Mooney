"""FastAPI application for AI4Mooney (local web UI + JSON API)."""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import __version__
from app.config import APP_NAME, APP_VERSION, EARLIEST_DAILY_RUN_TIME, Settings, load_settings
from app.data.hithink import HithinkClient, HithinkError
from app.db import (
    connect,
    get_account,
    get_active_stocks,
    get_risk_settings,
    get_setting,
    init_db,
    rows_to_dicts,
    save_risk_settings,
    set_setting,
)
from app.jobs.daily import DailyJobError, run_daily_job
from app.services import (
    ServiceError,
    add_to_watchlist,
    dashboard_data,
    export_bundle,
    get_candidates,
    get_watchlist,
    normalize_thscode,
    onboarding_data,
    remove_from_watchlist,
    score_candidates,
    search_stocks,
)
from app.utils import iso_now, now_cst

log = logging.getLogger("ai4mooney.api")

TASK_NAME = "AI4Mooney_Daily"
WEB_DIR = Path(__file__).resolve().parent / "web"
RUN_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------
class WatchlistAdd(BaseModel):
    thscode: str


class ScoreRefresh(BaseModel):
    sectors: list[str] | None = None
    force: bool = False


class JobRun(BaseModel):
    force: bool = False


class RiskUpdate(BaseModel):
    max_position_pct: float | None = None
    max_trade_pct: float | None = None
    min_cash_pct: float | None = None
    max_drawdown_pct: float | None = None
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None


class RunTimeUpdate(BaseModel):
    run_time: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_conn(request: Request):
    conn = connect(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def _make_hithink(settings: Settings) -> HithinkClient:
    if not settings.hithink_api_key:
        raise HTTPException(status_code=400, detail="未配置 HITHINK_FINANCE_API_KEY，请在本地 .env 或环境变量中设置")
    try:
        return HithinkClient(settings.hithink_api_key, base_url=settings.hithink_base_url)
    except HithinkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def scheduler_status() -> dict[str, Any]:
    installed = False
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["schtasks", "/Query", "/TN", TASK_NAME], capture_output=True, timeout=10
            )
            installed = proc.returncode == 0
        except Exception:
            installed = False
    return {"installed": installed, "task_name": TASK_NAME}


def _http_error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------
def create_app(
    settings: Settings | None = None,
    now_provider: Callable[[], datetime] | None = None,
) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = connect(app.state.settings.db_path)
        try:
            init_db(conn, initial_capital=app.state.settings.initial_capital)
        finally:
            conn.close()
        yield

    app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
    app.state.settings = settings
    app.state.job_lock = threading.Lock()
    app.state.now_provider = now_provider or now_cst

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(str(WEB_DIR / "index.html"))

    # -- meta / onboarding --------------------------------------------------
    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "app": APP_NAME, "version": APP_VERSION, "time": iso_now()}

    @app.get("/api/onboarding")
    def onboarding(conn=Depends(get_conn)) -> dict[str, Any]:
        return onboarding_data(conn)

    @app.get("/api/candidates")
    def candidates(
        sector: str | None = Query(default=None),
        sectors: str | None = Query(default=None),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        wanted: list[str] = []
        if sector:
            wanted.append(sector)
        if sectors:
            wanted.extend(s.strip() for s in sectors.split(",") if s.strip())
        return {"candidates": get_candidates(conn, wanted or None)}

    @app.post("/api/scores/refresh")
    def scores_refresh(body: ScoreRefresh, request: Request, conn=Depends(get_conn)) -> dict[str, Any]:
        local_settings: Settings = request.app.state.settings
        try:
            with _make_hithink(local_settings) as client:
                return score_candidates(conn, client, sectors=body.sectors or None, force=body.force)
        except ServiceError as exc:
            raise _http_error(exc) from exc
        except HithinkError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # -- watchlist / search / bars -------------------------------------------
    @app.get("/api/watchlist")
    def watchlist(conn=Depends(get_conn)) -> dict[str, Any]:
        return {"watchlist": get_watchlist(conn)}

    @app.post("/api/watchlist")
    def watchlist_add(body: WatchlistAdd, request: Request, conn=Depends(get_conn)) -> dict[str, Any]:
        local_settings: Settings = request.app.state.settings
        client: HithinkClient | None = None
        try:
            if local_settings.hithink_api_key:
                client = HithinkClient(
                    local_settings.hithink_api_key, base_url=local_settings.hithink_base_url
                )
            item = add_to_watchlist(conn, body.thscode, client)
            return {"item": item, "watchlist": get_watchlist(conn)}
        except ServiceError as exc:
            raise _http_error(exc) from exc
        except HithinkError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            if client is not None:
                client.close()

    @app.delete("/api/watchlist/{thscode}")
    def watchlist_remove(thscode: str, conn=Depends(get_conn)) -> dict[str, Any]:
        try:
            remove_from_watchlist(conn, thscode)
        except ServiceError as exc:
            raise _http_error(exc) from exc
        return {"ok": True, "watchlist": get_watchlist(conn)}

    @app.get("/api/stocks/search")
    def stocks_search(request: Request, q: str = Query(default=""), conn=Depends(get_conn)) -> dict[str, Any]:
        local_settings: Settings = request.app.state.settings
        client: HithinkClient | None = None
        try:
            if local_settings.hithink_api_key:
                client = HithinkClient(
                    local_settings.hithink_api_key, base_url=local_settings.hithink_base_url
                )
            return {"results": search_stocks(conn, q, client)}
        finally:
            if client is not None:
                client.close()

    @app.get("/api/stocks/{thscode}/history")
    def stock_history(
        thscode: str,
        limit: int = Query(default=180, ge=20, le=800),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            code = normalize_thscode(thscode)
        except ServiceError as exc:
            raise _http_error(exc) from exc
        rows = conn.execute(
            "SELECT trade_date, open, high, low, close, volume, turnover FROM bars WHERE thscode = ? "
            "ORDER BY trade_date DESC LIMIT ?",
            (code, limit),
        ).fetchall()
        bars = list(reversed(rows_to_dicts(rows)))
        trade_rows = conn.execute(
            "SELECT id, order_id, side, trade_date, quantity, price, fee, realized_pnl "
            "FROM trades WHERE thscode = ? ORDER BY trade_date, id",
            (code,),
        ).fetchall()
        name_row = conn.execute(
            "SELECT name FROM stocks WHERE thscode = ? UNION ALL SELECT name FROM sector_candidates WHERE thscode = ? LIMIT 1",
            (code, code),
        ).fetchone()
        return {
            "thscode": code,
            "name": name_row["name"] if name_row else code,
            "bars": bars,
            "trades": rows_to_dicts(trade_rows),
        }

    # -- dashboard / records -------------------------------------------------
    @app.get("/api/dashboard")
    def dashboard(conn=Depends(get_conn)) -> dict[str, Any]:
        try:
            data = dashboard_data(conn)
        except ServiceError as exc:
            raise _http_error(exc) from exc
        running = getattr(app.state.job_lock, "locked", lambda: False)()
        data["job_running"] = bool(running)
        return data

    @app.get("/api/decisions")
    def decisions(
        limit: int = Query(default=30, ge=1, le=200),
        thscode: str | None = Query(default=None),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        names = {
            r["thscode"]: r["name"]
            for r in conn.execute("SELECT thscode, name FROM stocks UNION ALL SELECT thscode, name FROM sector_candidates").fetchall()
        }
        if thscode:
            try:
                code = normalize_thscode(thscode)
            except ServiceError as exc:
                raise _http_error(exc) from exc
            rows = conn.execute(
                "SELECT * FROM decisions WHERE thscode = ? ORDER BY id DESC LIMIT ?", (code, limit)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        result = rows_to_dicts(rows)
        for d in result:
            d.pop("input_json", None)
            d.pop("raw_response", None)
            d["name"] = names.get(d["thscode"], d.get("stock_name") or d["thscode"])
        return {"decisions": result}

    @app.get("/api/decisions/{decision_id}")
    def decision_detail(decision_id: int, conn=Depends(get_conn)) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="决策记录不存在")
        return {"decision": dict(row)}

    @app.get("/api/orders")
    def orders(
        limit: int = Query(default=50, ge=1, le=200),
        status: str | None = Query(default=None),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        names = {
            r["thscode"]: r["name"]
            for r in conn.execute("SELECT thscode, name FROM stocks UNION ALL SELECT thscode, name FROM sector_candidates").fetchall()
        }
        if status:
            rows = conn.execute(
                "SELECT * FROM orders WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        result = rows_to_dicts(rows)
        for o in result:
            o["name"] = names.get(o["thscode"], o["thscode"])
        return {"orders": result}

    @app.get("/api/trades")
    def trades(
        limit: int = Query(default=50, ge=1, le=300), conn=Depends(get_conn)
    ) -> dict[str, Any]:
        names = {
            r["thscode"]: r["name"]
            for r in conn.execute("SELECT thscode, name FROM stocks").fetchall()
        }
        result = rows_to_dicts(conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)).fetchall())
        for t in result:
            t["name"] = names.get(t["thscode"], t["thscode"])
        return {"trades": result}

    @app.get("/api/equity")
    def equity(conn=Depends(get_conn)) -> dict[str, Any]:
        rows = conn.execute(
            "SELECT trade_date, cash, market_value, total_equity, nav, peak_equity, drawdown "
            "FROM equity_snapshots ORDER BY trade_date"
        ).fetchall()
        return {"equity": rows_to_dicts(rows)}

    # -- risk / settings -----------------------------------------------------
    @app.get("/api/risk")
    def risk_get(conn=Depends(get_conn)) -> dict[str, Any]:
        return {"risk": get_risk_settings(conn)}

    @app.put("/api/risk")
    def risk_put(body: RiskUpdate, conn=Depends(get_conn)) -> dict[str, Any]:
        current = get_risk_settings(conn)
        updates = {k: float(v) for k, v in body.model_dump(exclude_none=True).items()}
        merged = {**current, **updates}
        if not (0.05 <= merged["max_position_pct"] <= 1.0):
            raise HTTPException(status_code=400, detail="单票仓位上限需在 5% ~ 100% 之间")
        if not (0.01 <= merged["max_trade_pct"] <= 1.0):
            raise HTTPException(status_code=400, detail="单笔交易上限需在 1% ~ 100% 之间")
        if not (0.0 <= merged["min_cash_pct"] <= 0.9):
            raise HTTPException(status_code=400, detail="最低现金比例需在 0% ~ 90% 之间")
        if not (0.01 <= merged["max_drawdown_pct"] <= 0.9):
            raise HTTPException(status_code=400, detail="最大回撤阈值需在 1% ~ 90% 之间")
        if not (0.0 <= merged["stop_loss_pct"] <= 0.9):
            raise HTTPException(status_code=400, detail="止损线需在 0% ~ 90% 之间（0 表示关闭）")
        if not (0.0 <= merged["take_profit_pct"] <= 3.0):
            raise HTTPException(status_code=400, detail="止盈线需在 0% ~ 300% 之间（0 表示关闭）")
        if merged["min_cash_pct"] + merged["max_position_pct"] <= 0:
            raise HTTPException(status_code=400, detail="风险参数组合无效")
        save_risk_settings(conn, merged)
        return {"risk": get_risk_settings(conn)}

    @app.get("/api/settings")
    def settings_get(request: Request, conn=Depends(get_conn)) -> dict[str, Any]:
        local_settings: Settings = request.app.state.settings
        return {
            "app_version": __version__,
            "run_time": get_setting(conn, "run_time", local_settings.run_time),
            "model": local_settings.deepseek_model,
            "scheduler": scheduler_status(),
            "keys": {
                "deepseek": bool(local_settings.deepseek_api_key),
                "hithink": bool(local_settings.hithink_api_key),
            },
        }

    @app.put("/api/settings")
    def settings_put(body: RunTimeUpdate, conn=Depends(get_conn)) -> dict[str, Any]:
        run_time = body.run_time.strip()
        if not RUN_TIME_RE.match(run_time):
            raise HTTPException(status_code=400, detail="运行时间格式应为 HH:MM（24 小时制）")
        if run_time < EARLIEST_DAILY_RUN_TIME:
            raise HTTPException(
                status_code=400,
                detail=f"每日运行时间不得早于 {EARLIEST_DAILY_RUN_TIME}（北京时间收盘后）",
            )
        set_setting(conn, "run_time", run_time)
        conn.commit()
        return {"ok": True, "run_time": run_time, "note": "修改已保存；已安装的 Windows 计划任务需重新运行 scripts/install_task.ps1 才会采用新时间"}

    # -- job / export --------------------------------------------------------
    @app.post("/api/run/daily")
    def run_now(body: JobRun, request: Request, conn=Depends(get_conn)) -> dict[str, Any]:
        local_settings: Settings = request.app.state.settings
        lock: threading.Lock = request.app.state.job_lock
        if not lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="每日任务正在运行中，请稍候")
        try:
            try:
                return run_daily_job(
                    conn,
                    local_settings,
                    force=body.force,
                    sleep_seconds=0.4,
                    now=request.app.state.now_provider(),
                )
            except DailyJobError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            lock.release()

    @app.get("/api/export")
    def export(conn=Depends(get_conn)) -> dict[str, Any]:
        try:
            return export_bundle(conn)
        except ServiceError as exc:
            raise _http_error(exc) from exc

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    _settings = load_settings()
    uvicorn.run("app.main:app", host=_settings.host, port=_settings.port, reload=False)
