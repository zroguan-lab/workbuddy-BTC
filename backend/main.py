"""FastAPI 入口：统一 HTTP 契约 + SSE + 静态站点。"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import datafeed, db, service
from .config import load_config, public_config

STATIC = Path(__file__).resolve().parent / "static"
_cfg = load_config()
_started = False
_rebuild_lock = asyncio.Lock()
_sse_version = 0


async def _background() -> None:
    """启动回补 + 轮询 + WS（WS 失败由轮询兜底）。"""
    global _sse_version

    async def on_kline_close(k: dict) -> None:
        """WS 收盘消息：去重入库后重建；与 REST 轮询共用同一幂等路径。"""
        global _sse_version
        row = {
            "venue": "BINANCE", "symbol": "BTCUSDT", "price_type": "PERP", "tf": "4h",
            "open_ts": int(k["t"]) // 1000, "close_ts": int(k["T"]) // 1000,
            "o": float(k["o"]), "h": float(k["h"]), "l": float(k["l"]), "c": float(k["c"]),
            "v": float(k["v"]), "taker_buy_quote": float(k.get("q", 0)),
            "final": 1, "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source": "BINANCE_WS",
        }
        db.upsert_candles([row])
        async with _rebuild_lock:
            service.rebuild("paper", _cfg)
        db.upsert_source("BINANCE_WS", "exchange", 0, "4h kline close applied")
        _sse_version += 1

    async def poll_loop() -> None:
        global _sse_version
        while True:
            try:
                result = await datafeed.collect_once(_cfg, backfill=True)
                if result.get("ok"):
                    db.upsert_source(
                        "COLLECTOR", "system", 0,
                        f"poll ok · source={result.get('source')} · klines={result.get('klines')}",
                    )
                    async with _rebuild_lock:
                        service.rebuild_all(_cfg)
                        # 盘中预备事件：只产生 PREPARE_CROSS，不参与决策与账本
                        service.detect_intraday_prepare("paper")
                    _sse_version += 1
                await asyncio.sleep(max(5, int(_cfg["data"]["poll_seconds"])))
            except asyncio.CancelledError:
                return
            except Exception as exc:
                db.upsert_source("COLLECTOR", "system", None, f"{type(exc).__name__}: {exc}", failed=True)
                await asyncio.sleep(15)

    poller = asyncio.create_task(poll_loop())
    streamer = asyncio.create_task(datafeed.stream_klines(_cfg, on_kline_close))
    try:
        await poller
    finally:
        poller.cancel()
        streamer.cancel()
        for task in (poller, streamer):
            try:
                await task
            except asyncio.CancelledError:
                pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _started
    service.ensure_data(_cfg)
    service.rebuild_all(_cfg)
    _started = True
    task = asyncio.create_task(_background())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="BTC 顶底与波段裁决台", version="1.0.0", lifespan=lifespan)


@app.get("/api/dashboard")
def api_dashboard(mode: str = Query("demo", pattern="^(demo|paper|replay)$"),
                  as_of: int | None = None):
    return service.dashboard(mode, as_of, _cfg)


@app.get("/api/chart")
def api_chart(view: str = Query(..., pattern="^(cycle|4h)$"),
              mode: str = Query("demo", pattern="^(demo|paper|replay)$"),
              as_of: int | None = None, snapshot_id: str | None = None,
              window_bars: int = Query(90, ge=20, le=300),
              history_bars: int = Query(240, ge=20, le=800)):
    return service.chart(view, mode, as_of, snapshot_id, _cfg,
                         window_bars=window_bars, history_bars=history_bars)


@app.get("/api/decisions/{decision_id}")
def api_decision(decision_id: str):
    row = db.get_decision(decision_id)
    if not row:
        raise HTTPException(404, "decision not found")
    return {"ok": True, "decision": row}


@app.get("/api/trades")
def api_trades(engine: str | None = None, mode: str | None = None):
    return service.trades(engine, mode)


@app.get("/api/snapshots")
def api_snapshots(mode: str = Query("demo", pattern="^(demo|paper|replay)$"),
                  limit: int = 400):
    return service.snapshot_times("paper" if mode == "replay" else mode, limit)


@app.get("/api/events")
def api_events(after_id: int = 0):
    return service.events(after_id)


@app.get("/api/stats")
def api_stats(mode: str = Query("paper", pattern="^(demo|paper|replay)$"),
              source: str = Query("ledger", pattern="^(ledger|backtest)$"),
              years: float = Query(3, ge=0.5, le=8),
              refresh: bool = False):
    """绩效统计。source=ledger 看封存账本；source=backtest 在内存跑长样本。"""
    return service.stats(mode, source, years, _cfg, refresh)


@app.post("/api/research/backfill")
def api_research_backfill(years: float = Query(3, ge=0.5, le=8)):
    """回补 4H 长历史（后台线程，只写 candles_research）。"""
    return service.research_backfill(years)


@app.get("/api/research/status")
def api_research_status():
    return service.research_state()


@app.get("/api/health")
def api_health():
    return service.health()


@app.get("/api/config")
def api_config():
    return public_config(_cfg)


@app.get("/api/replay/verify")
def api_verify():
    return service.verify_replay(_cfg)


@app.get("/api/import/metrics")
def api_import_metrics():
    return {"metrics": [{"metric": k, "kind": v[0], "definition": v[1]}
                        for k, v in service.IMPORT_METRICS.items()]}


@app.get("/api/import/template")
def api_import_template(kind: str = Query("dvol_gex")):
    """返回 CSV 模板（含字段口径注释）。DVOL / GEX / PUT_OI_WALL 走这条通道。"""
    body = service.import_template(kind)
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{kind}-template.csv"'})


@app.post("/api/import")
async def api_import(payload: dict):
    rows = payload.get("rows", [])
    if not isinstance(rows, list):
        raise HTTPException(400, "rows must be a list")
    res = service.import_observations(rows)
    if res.get("ok"):
        # 导入后立刻重建，指标列下一次请求即可反映；重建失败只回报错误，不回滚原始观测
        try:
            async with _rebuild_lock:
                await asyncio.to_thread(service.rebuild_all, _cfg)
        except Exception as exc:  # noqa: BLE001
            res["rebuild_error"] = f"{type(exc).__name__}: {exc}"
    return res



@app.post("/api/rebuild")
async def api_rebuild():
    async with _rebuild_lock:
        return service.rebuild_all(_cfg)


@app.get("/api/stream")
async def api_stream():
    async def gen():
        global _sse_version
        # 新连接不视为一次新推送：只广播连接之后发生的快照版本变化
        last = _sse_version
        while True:
            if _sse_version != last:
                last = _sse_version
                pushed_at = int(time.time())
                db.meta_set("sse_last_push", str(pushed_at))
                yield f"event: snapshot\ndata: {json.dumps({'version': last, 'at': pushed_at})}\n\n"
            await asyncio.sleep(2)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


if STATIC.exists():
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")
else:
    @app.get("/")
    def missing_index():
        return JSONResponse(
            {"error": "前端尚未构建", "hint": "cd frontend && npm install && npm run build"},
            status_code=503,
        )
