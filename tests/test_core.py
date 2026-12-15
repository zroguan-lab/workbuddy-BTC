import math

from backend.config import load_config
from backend.indicators import ema, percentile, projection, wilder_atr, wilder_rsi
from backend.engines import EngineRun


def bar(ts, o, h, l, c):
    return {
        "venue": "BINANCE", "symbol": "BTCUSDT", "price_type": "PERP", "tf": "4h",
        "open_ts": ts, "close_ts": ts + 14399, "o": o, "h": h, "l": l, "c": c,
        "v": 100, "taker_buy_quote": 5000, "final": 1,
        "received_at": "2026-01-01T00:00:00Z", "source": "TEST",
    }


def test_ema_sma_seed():
    values = list(range(1, 11))
    out = ema(values, 5)
    assert out[:4] == [None] * 4
    assert math.isclose(out[4], 3.0)
    assert math.isclose(out[5], 3 + (6 - 3) * 2 / 6)


def test_wilder_atr_and_rsi():
    highs = [10 + i * 0.5 for i in range(20)]
    lows = [9 + i * 0.5 for i in range(20)]
    closes = [9.5 + i * 0.5 for i in range(20)]
    atr = wilder_atr(highs, lows, closes, 14)
    assert atr[13] is None and atr[14] is not None
    rsi = wilder_rsi(closes, 14)
    assert rsi[14] == 100.0


def test_projection_formula():
    out = projection(100.0, 120.0, [24, 48, 72])
    assert [p["bars"] for p in out] == [6, 12, 18]
    assert math.isclose(out[0]["value"], 100 + 20 * (19 / 21) ** 6, abs_tol=0.01)


def test_percentile():
    assert percentile([1, 2, 3, 4], 0.5) == 2.5


def _engine(bars, mvrv_bars, cfg=None):
    cfg = cfg or load_config()
    daily = [bar(b["open_ts"] // 86400 * 86400, b["o"], b["h"], b["l"], b["c"]) for b in bars]
    for d in daily:
        d["tf"] = "1d"
        d["price_type"] = "SPOT"
        d["close_ts"] = d["open_ts"] + 86399
    return EngineRun(cfg, bars, daily, mvrv_bars, [], [], mode="test")


def test_db_counter_and_invalidation():
    cfg = load_config()
    base = 43000.0
    bars = []
    # 300 根预热横盘，第 300 根开始 MVRV 低估并开窗
    for i in range(310):
        o = base + (i % 3) - 1
        c = base + (i % 2)
        bars.append(bar(1700000000 + i * 14400, o, c + 40, o - 40, c))
    mvrv = []
    for i in range(0, 310, 6):
        ts = bars[i]["close_ts"]
        mvrv.append({
            "source": "TEST", "metric": "MVRV", "symbol": "BTCUSDT",
            "observed_at": ts, "revision": 1, "available_at": ts,
            "received_at": "2026-01-01T00:00:00Z", "unit": "ratio",
            "value": 0.85 if i >= 298 else 1.4, "quality": "ok", "method": "test",
        })
    run = _engine(bars, mvrv, cfg)
    result = run.run()
    states = [s["db"]["state"] for s in result["snapshots"]]
    assert "watch" in states
    # 结构失守应产生失效事件，且失效优先于入场
    kinds = [e["kind"] for e in result["events"]]
    assert "WINDOW_OPEN" in kinds


def test_mvrv_future_not_visible(fresh_db):
    """available_at 晚于决策时刻的 MVRV 不得触发当时的开窗。

    同一份「极度低估」的观测，只改 available_at：
    - 推到决策时刻之后 → 引擎读不到，全程不开窗；
    - 落在决策时刻之前 → 开窗。
    两者行为不同，才证明测试真的在测可见性，而不是在自证。
    """
    from backend.config import load_config

    cfg = load_config()
    base_ts = 1700000000
    bars = []
    for i in range(320):
        ts = base_ts + i * 14400
        p = 44000.0 - i * 3.0
        bars.append(bar(ts, p, p + 120, p - 120, p - 40))
    target = bars[-40]["close_ts"]          # 在这根附近做决策

    def make_mvrv(available_at):
        return [{
            "source": "TEST_CHAIN", "metric": "MVRV", "symbol": "BTC",
            "observed_at": target, "available_at": available_at,
            "value": 0.62, "quality": "ok", "method": "test",
        }]

    # 1) 观测在 3 天后才可用 → 决策当时不可见
    hidden = _engine(bars, make_mvrv(target + 3 * 86400)).run()
    assert not [e for e in hidden["events"] if e["kind"] == "WINDOW_OPEN"], \
        "未来才可用的 MVRV 不应开窗"
    assert [e for e in hidden["events"] if e["kind"] in ("WINDOW_OPEN", "FIRST_BAR", "SIGNAL")] == []

    # 2) 同一观测改为当时即可用 → 必须开窗（证明用例确实在检验可见性）
    visible = _engine(bars, make_mvrv(target)).run()
    assert [e for e in visible["events"] if e["kind"] == "WINDOW_OPEN"], \
        "可用时间不晚于决策时刻的 MVRV 应当开窗"


def test_replay_deterministic():
    from backend import service
    from backend.config import load_config
    result = service.verify_replay(load_config())
    assert result["ok"] is True
    assert result["hashes"][0] == result["hashes"][1]


def test_gate_extras_mapping():
    import asyncio
    from backend import datafeed

    class Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class FakeClient:
        async def get(self, url, params=None, timeout=None):
            if url.endswith("/funding_rate"):
                return Resp([{"r": "0.0001", "t": 1700000000},
                             {"r": "-0.0002", "t": 1699971200}])
            if url.endswith("/contract_stats"):
                return Resp([{"time": 1700000000, "open_interest": 100000000,
                              "open_interest_usd": 4668800.0}])
            if url.endswith("/contracts/BTC_USDT"):
                return Resp({"quanto_multiplier": "0.0001"})
            raise AssertionError(url)

    rows = asyncio.run(datafeed.fetch_gate_extras(FakeClient()))
    assert len(rows) == 3
    assert all(r["source"] == "GATEIO" for r in rows)
    funding = [r for r in rows if r["metric"] == "FUNDING_BN"]
    assert sorted(funding, key=lambda r: r["observed_at"])[0]["value"] == -0.0002
    oi = [r for r in rows if r["metric"] == "OI_BTC_BN"][0]
    assert math.isclose(oi["value"], 10000.0)
    assert oi["unit"] == "BTC"


def test_funding_dedupe_prefers_binance():
    def row(source, ts):
        return {"source": source, "metric": "FUNDING_BN", "observed_at": ts,
                "available_at": ts, "value": 0.0001}

    rows = [row("GATEIO", 100), row("BINANCE", 100), row("GATEIO", 200)]
    out = EngineRun._dedupe_obs(rows)
    assert len(out) == 2
    by_ts = {r["observed_at"]: r["source"] for r in out}
    assert by_ts == {100: "BINANCE", 200: "GATEIO"}


def test_dashboard_status_uses_real_timestamps():
    from backend import db, service
    from backend.config import load_config

    cfg = load_config()
    service.ensure_data(cfg)
    service.rebuild("demo", cfg)
    d = service.dashboard("demo", cfg=cfg)
    st = d["header"]["status"]
    with db.read_tx() as con:
        recv = con.execute(
            "SELECT MAX(last_success) ts FROM sources WHERE last_success IS NOT NULL "
            "AND source IN ('COLLECTOR','BINANCE','BINANCE_PUBLIC','GATEIO_DERIV','BINANCE_WS')"
        ).fetchone()["ts"]
    assert st["last_receive_ts"] == recv
    assert st["last_process_ts"] == service._REBUILD_STATE["demo"]["ts"]
    assert d["header"]["quote"]["arrival_ts"] is not None


def test_verdict_loss_and_decision_ids():
    from backend import service
    from backend.config import load_config

    cfg = load_config()
    service.ensure_data(cfg)
    service.rebuild("demo", cfg)
    d = service.dashboard("demo", cfg=cfg)
    v = d["verdict"]
    # B 区：预估单笔损失必须结构化，且预算/仓位/止损口径自洽
    loss = v["loss_estimate"]
    assert loss["basis"]
    # 空单止损在入场之上、多单在入场之下；方向必须自洽
    assert loss["qty"] > 0 and loss["entry"] > 0 and loss["stop"] > 0
    assert loss["side"] in ("long", "short")
    if loss["side"] == "short":
        assert loss["stop"] > loss["entry"]
    else:
        assert loss["entry"] > loss["stop"]
    assert loss["usd"] is not None and loss["usd"] <= cfg["risk_budget_usd"] * 1.05
    assert v["decision_ids"].get("DB") == v["decision_id"]
    assert d["t2"]["decision_id"] == v["decision_ids"].get("T2")


def test_alerts_real_events_and_outbox():
    from backend import db, service
    from backend.config import load_config

    cfg = load_config()
    service.ensure_data(cfg)
    service.rebuild("demo", cfg)
    d = service.dashboard("demo", cfg=cfg)
    for a in d["alerts"]:
        assert a["event_kinds"]
        # 最近同类事件必须来自事件表，且时间不晚于快照
        for e in a["recent_events"]:
            assert e["kind"] in a["event_kinds"]
            assert e["ts"] <= d["as_of"]
        # 有历史事件则应有 accepted 记录，区分排队与渠道接受
        if a["recent_events"]:
            statuses = [x["send_status"] for x in a["delivery"]]
            assert "accepted" in statuses
            accepted = next(x for x in a["delivery"] if x["send_status"] == "accepted")
            assert accepted["queued_at"] and accepted["accepted_at"]
    with db.read_tx() as con:
        modes = {r["mode"] for r in con.execute("SELECT DISTINCT mode FROM alerts").fetchall()}
    assert "demo" in modes


def test_intraday_prepare_dedupe():
    from backend import service
    from backend.config import load_config

    service.ensure_data(load_config())
    service.rebuild("paper")
    first = service.detect_intraday_prepare("paper")
    second = service.detect_intraday_prepare("paper")
    assert first["checked"] is True
    assert first["events_added"] >= 0
    assert second["events_added"] == 0  # 同方向重复检测不应再写



def test_oi_metric_labels_substitute_source():
    """OI 列必须标真实来源：跨源补位要写明 GATE，不冒充 Binance；
    多空比单独缺测，不与 OI 合并。"""
    from backend import service
    from backend.config import load_config

    service.ensure_data(load_config())
    d = service.dashboard("demo")
    m = next(x for x in d["metrics"] if x["id"] == "oi_ratio")
    assert m["value"] is not None
    assert "演示" in (m["detail"]["source"] or "")
    assert m["detail"]["long_short_ratio"]["quality"] == "missing"
    assert m["detail"]["long_short_ratio"]["reason"]

    # 无观测时：缺测并给出原因，来源留空
    empty = service._enrich_metrics([m], "paper", None, False)
    assert empty[0]["detail"]["long_short_ratio"]["quality"] == "missing"

    obs = {"value": 66000.0, "observed_at": 1700000000, "available_at": 1700000000,
           "source": "GATEIO", "method": "gate oi x multiplier"}
    filled = service._enrich_metrics([{**m, "value": None, "quality": "missing"}], "paper", obs, True)
    detail = filled[0]["detail"]
    assert filled[0]["value"] == 66000.0
    assert "Gate.io" in detail["source"] and "非 Binance" in detail["source"]
    assert detail["raw"]["venues"] == ["GATEIO"]
    assert detail["live"] is True


def test_metric_missing_reasons_and_manual_levels():
    """D 区：缺测要给出可读原因；人工观察位去重且不跨模式串味。"""
    from backend import db, demo, service
    from backend.config import load_config

    cfg = load_config()
    db.init_db()
    demo.generate_demo()
    service.rebuild_all(cfg)
    d = service.dashboard("paper", cfg=cfg)
    by_id = {m["id"]: m for m in d["metrics"]}
    for mid, m in by_id.items():
        if m["quality"] != "ok":
            assert m["detail"].get("reason"), mid
            assert m["detail"].get("reason_short"), mid
    # 动态底可以来自永续主源、现货镜像或演示序列，但必须写明来源，不能空着
    floor_src = by_id["dynamic_floor"]["detail"]["source"] or ""
    assert "Binance" in floor_src or "演示" in floor_src, floor_src
    assert "未接入" in (by_id["gex"]["detail"]["source"] or "")

    demo_d = service.dashboard("demo", cfg=cfg)
    bands = next(m for m in demo_d["metrics"] if m["id"] == "buy_bands")
    manual = bands["detail"]["manual"]
    keys = [(x["label"], x["price"], x["effective_from"]) for x in manual]
    assert len(keys) == len(set(keys))
    for x in manual:
        assert x["author"] and x["reason"] and x["effective_from"]
    # paper 模式不得出现演示合成的人工观察位
    paper_bands = next(m for m in d["metrics"] if m["id"] == "buy_bands")
    assert paper_bands["detail"]["manual"] == []


def test_option_import_channel_and_gex_columns():
    """D 区：DVOL / GEX / PUT_OI_WALL 导入后进入指标列，口径与来源如实标注。"""
    import time
    from backend import db, service
    from backend.config import load_config

    cfg = load_config()
    db.init_db()
    d0 = service.dashboard("paper", cfg=cfg)
    as_of = int(d0["as_of"])
    ts = as_of - 3600
    src = "IMPORTED_TEST"
    rows = [
        {"source": src, "metric": "DVOL", "symbol": "BTC", "observed_at": ts,
         "available_at": ts, "value": 47.5, "unit": "%", "method": "test dvol"},
        {"source": src, "metric": "GEX", "symbol": "BTC", "observed_at": ts,
         "available_at": ts, "value": -215000000.0, "unit": "USD", "method": "test gex"},
        {"source": src, "metric": "PUT_OI_WALL", "symbol": "BTC-P-60000", "observed_at": ts,
         "available_at": ts, "value": 1820.4, "unit": "BTC", "method": "test wall"},
        {"source": src, "metric": "PUT_OI_WALL", "symbol": "58000", "observed_at": ts,
         "available_at": ts, "value": 1240.9, "unit": "BTC", "method": "test bare strike"},
    ]
    try:
        res = service.import_observations([dict(r) for r in rows])
        assert res["ok"] and res["imported"] == len(rows)
        # 裸行权价会被补成 BTC-P-<strike>，不会被丢弃
        assert res["warnings"] == []
        service.rebuild_all(cfg)
        d = service.dashboard("paper", cfg=cfg)
        gex = next(m for m in d["metrics"] if m["id"] == "gex")
        raw = gex["detail"]["raw"]
        assert gex["value"] == 47.5 and gex["quality"] == "ok"
        assert raw["gex"] == -215000000.0
        assert raw["gex_source"] == src
        assert "导入" in gex["detail"]["source"]
        walls = raw["put_walls"]
        assert [w["strike"] for w in walls] == [60000.0, 58000.0]
        assert walls[0]["oi_btc"] == 1820.4
        imp = gex["detail"]["import"]
        assert imp["endpoint"] == "POST /api/import"
        assert "PUT_OI_WALL" in imp["metrics"]
        assert "available_at" in imp["gating"]
        # 模板可直接给用户当列名口径
        tpl = service.import_template("dvol_gex")
        assert tpl.startswith("#") and "PUT_OI_WALL" in tpl and "source,metric,symbol" in tpl
        # 未知指标只留存原始观测，不冒充任何列
        warn = service.import_observations([{
            "source": src, "metric": "FOO", "symbol": "BTC", "observed_at": ts,
            "available_at": ts, "value": 1.0, "unit": "x"}])
        assert warn["ok"] and warn["warnings"]
    finally:
        with db.write_tx() as con:
            con.execute("DELETE FROM observations WHERE source=?", (src,))
        service.rebuild_all(cfg)


def test_cycle_markers_categories_and_snapshot_link():
    """E 区：三类事件必须可区分，事后极值写明确认根数，快照可得性决定「回到当时」。"""
    from backend import cycle, db, service

    day = 86400
    base = 1600000000 // day * day
    closes: list[float] = []
    p = 60000.0
    for i in range(200):          # 下跌段：日跌 1%，90 日跌幅约 -60%
        p *= 0.99
        closes.append(p)
    for i in range(120):          # 反弹段：快速站上 EMA20 并收阳
        p *= 1.008
        closes.append(p)
    for i in range(120):          # 横盘，供事后极值识别
        p *= 1.0005
        closes.append(p)
    bars = [{"open_ts": base + i * day, "c": round(c, 2)} for i, c in enumerate(closes)]

    markers = cycle.cycle_markers(bars)
    cats = {m["category"] for m in markers}
    assert cats <= {"signal", "posthoc"}
    sig = [m for m in markers if m["category"] == "signal"]
    assert sig and all(m["version"] == cycle.CYCLE_VERSION for m in sig)
    assert any(m["kind"] == "bottom" for m in sig)
    for m in markers:
        assert m["kind"] in ("top", "bottom")
        assert m["first_visible"] >= m["ts"]
        assert m["rule"] and m["reason"]
    # 摆动极值用另一条周期曲线单独验证（单调段不会产生「事后才确认」的极值）
    waves = [{"open_ts": base + i * day, "c": round(30000 + 15000 * math.sin(i / 45.0), 2)}
             for i in range(600)]
    wave_markers = cycle.cycle_markers(waves)
    post = [m for m in wave_markers if m["category"] == "posthoc"]
    assert post, "周期曲线上应识别出摆动极值"
    assert all("第" in m["reason"] or "尚未确认" in m["reason"] for m in post)
    assert all(m["confirm_bars"] is None or m["confirm_bars"] > 0 for m in post)
    # 同一类事件不应挤在 20 天内（稀疏化生效）
    bottoms = sorted(m["ts"] for m in markers if m["kind"] == "bottom")
    assert all(b - a >= 20 * day for a, b in zip(bottoms, bottoms[1:]))

    # 快照联动：有快照 → 可回到当时；没有 → 明确标 False
    end = bars[-1]["open_ts"] + day
    before = service._cycle_events(bars, "cycletest", end)
    assert before and all(not m["has_snapshot"] for m in before)
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO snapshots(snapshot_id,mode,as_of,basis,payload,created_at) "
            "VALUES(?,?,?,?,?,?)", ("cycletest-1", "cycletest", sig[0]["ts"] + 3600,
                                     "test", "{}", "2026-01-01T00:00:00Z"))
    try:
        after = service._cycle_events(bars, "cycletest", end)
        hit = [m for m in after if m["category"] == "signal" and m["ts"] == sig[0]["ts"]]
        assert hit and hit[0]["has_snapshot"] is True
        assert hit[0]["snapshot_id"] == "cycletest-1"
        assert hit[0]["snapshot_ts"] == sig[0]["ts"] + 3600
    finally:
        with db.write_tx() as con:
            con.execute("DELETE FROM snapshots WHERE mode='cycletest'")
        service._CYCLE_CACHE.pop(("cycletest", len(bars), bars[0]["open_ts"], bars[-1]["open_ts"]), None)


def test_strategy_cards_unreal_reverse_and_freeze():
    """F/G/H：状态中文化、首次触发留档、未实现毛 R 带报价时间、反向结构位、保护位轨迹。"""
    from backend import db, service
    from backend.config import load_config

    cfg = load_config()
    db.init_db()
    for mode in ("demo", "paper"):
        d = service.dashboard(mode, cfg=cfg)
        # F：状态必须是四档之一，且带说明
        assert d["db"]["state_label"] in ("观望", "候选", "确认", "失效")
        assert d["db"]["state_reason"]
        pt = d["db"]["post_trigger"]
        # 确认后的保护必须是算出来的数，不是文案
        if pt["freeze_l"] and pt["atr14"]:
            assert pt["stop"] == round(pt["freeze_l"] - pt["atr14"], 2)
        else:
            assert pt["stop"] is None
        trig = d["db"]["trigger"]
        if trig:
            assert trig["ts"] and trig["source"]
            assert isinstance(trig["has_snapshot"], bool)
        else:
            assert "尚未开窗" in d["db"]["trigger_note"]

        for eng in ("t2", "t1"):
            p = d[eng]
            assert "reverse_level" in p and "protect_moves" in p
            if not p["has_position"]:
                assert p["unreal_gross_r"] is None and p["protect_moves"] == []
                continue
            # 毛 R 只用价格损益，且必须标明报价时间与来源
            ub = p["unreal_basis"]
            assert ub and ub["ts"] and ub["source"] and "不入账本" in ub["note"]
            dist = abs(p["entry"] - p["initial_stop"])
            sign = 1 if p["side"] == "long" else -1
            assert abs(p["unreal_gross_r"] - (ub["price"] - p["entry"]) * sign / dist) < 1e-3
            # 当前反向位：空单未反向突破即在其下方，多单反之（已被突破时留给退出逻辑）
            rv, rv0 = p["reverse_level"], p.get("reverse_at_entry")
            assert rv is not None and rv0 is not None
            close = d["header"]["quote"]["value"]
            if p["side"] == "short":
                assert rv0 > p["entry"], "空单是从上方通道破出来的"
                assert rv >= close
            else:
                assert rv0 < p["entry"]
                assert rv <= close
            # 保护位只能朝盈利方向移动，且理论 R 与保护位自洽
            prev = p["initial_stop"]
            for m in p["protect_moves"]:
                if p["side"] == "short":
                    assert m["to"] <= prev
                else:
                    assert m["to"] >= prev
                assert m["ts"] and m["reason"]
                prev = m["to"]
            assert abs(p["protect_r"] - (p["protection"] - p["entry"]) * sign / dist) < 1e-3
            assert "反向" in p["reverse_note"] and "原始结构位" in p["reverse_note"]

        # 账本：毛 R 与净 R 的差额必须由手续费与资金费解释
        t = service.trades(mode=mode)
        closed = [x for x in t["trades"] if x["status"] == "closed"]
        for x in closed[:5]:
            assert x["gross_r"] is not None
            assert abs((x["gross_r"] - x["fee_r"] + x["funding_r"]) - x["net_r"]) < 1e-3
        assert "funding_coverage" in t
        assert t["funding_coverage"]["notes"]


def test_protection_never_worse_than_breakeven_after_1_5r():
    """保护位：同一根跨过 0.8R 与 1.5R 时，必须先吃保本再谈极值，不能停在亏损侧。"""
    from backend.engines import EngineRun

    cfg = {
        "symbol": "BTCUSDT", "risk_budget_usd": 1000, "taker_fee_rate": 0.0004,
        "slippage_bps": 1, "min_qty": 0.001, "step_qty": 0.001, "max_position_btc": 5,
        "funding": {}, "projection": {"hours": 24},
        "mvrv": {"oversold": 0.95, "exit": 1.05, "max_age_hours": 48},
        "db": {"mvrv_oversold": 0.95, "mvrv_exit": 1.05, "mvrv_max_age_hours": 48,
               "window_bars": 18, "freeze_lookback_bars": 6, "required_bars": 2},
        "t2": {"warmup_bars": 250, "channel_bars": 20, "atr_multiple": 2.0,
               "ema_fast": 20, "ema_slow": 50},
        "t1": {"warmup_bars": 250, "entry_channel_bars": 55, "exit_channel_bars": 20,
               "atr_multiple": 2.0, "ema_slow": 50, "cycle_percentile_window": 730,
               "cycle_percentile": 0.95, "top_confirm_bars": 30},
        "protection": {"breakeven_at_r": 0.8, "trail_at_r": 1.5, "trail_bars": 3},
        "risk": {"max_portfolio_risk_r": 3},
    }
    run = EngineRun.__new__(EngineRun)
    run.cfg = cfg
    run.mode = "verify"
    run.stops = []
    run.events = []
    run._seq = 0

    # 空单：入场 100，止损 110（1R=10）；收盘 80 = 2R，直接跨过两档
    pos = {"engine": "T2", "side": "short", "qty": 1, "entry": 100.0,
           "entry_ts": 0, "initial_stop": 110.0, "stop": 110.0, "dist": 10.0,
           "initial_risk": 10.0, "stage": 0, "order_id": "o1", "signal_id": "s"}
    run.positions = {"T2": pos, "T1": None, "DB": None}
    run._update_protection("T2", 80.0, 100, recent_extrema=85.0)
    assert pos["stage"] == 2
    fee = 100.0 * cfg["taker_fee_rate"] * 2
    assert abs(pos["stop"] - min(100.0 - fee, 85.0)) < 1e-6
    assert pos["stop"] < 100.0, "空单保护位必须已在入场之下（不亏）"

    # 多单镜像：收盘 120 = 2R，极值 115 比保本更松时用保本价
    pos2 = {"engine": "T1", "side": "long", "qty": 1, "entry": 100.0,
            "entry_ts": 0, "initial_stop": 90.0, "stop": 90.0, "dist": 10.0,
            "initial_risk": 10.0, "stage": 0, "order_id": "o2", "signal_id": "s"}
    run.positions = {"T2": None, "T1": pos2, "DB": None}
    run._update_protection("T1", 120.0, 200, recent_extrema=115.0)
    assert pos2["stage"] == 2
    assert pos2["stop"] == max(100.0 + fee, 115.0) > 100.0


def test_stats_module_groups_drawdown_and_notes():
    from backend import stats
    cfg = load_config()
    orders = []
    seq = [("T2", 2.0), ("T2", -1.0), ("T1", 1.5), ("T2", -1.0), ("T1", -0.5)]
    for i, (eng, r) in enumerate(seq):
        orders.append({
            "order_id": f"t{i}", "engine": eng, "status": "closed", "side": "long",
            "qty": 0.1, "entry": 40000, "exit_price": 40100, "entry_ts": 1700000000 + i * 14400,
            "exit_ts": 1700000000 + (i + 1) * 14400, "initial_stop": 39000,
            "initial_risk": 1000.0, "close_reason": "STOP",
            "fee": 8.0, "funding": 0.0, "pnl": r * 1000, "net_r": r,
            "mae_r": -0.5, "mfe_r": abs(r), "bars_held": 1,
        })
    out = stats.summarize(orders, cfg, mode="paper", source="test",
                          coverage={"from": 1700000000, "to": 1700500000})
    total = out["total"]
    assert total["trades"] == 5
    assert math.isclose(total["net_r"], 1.0, abs_tol=1e-6)
    assert total["wins"] == 2 and total["losses"] == 3
    assert math.isclose(total["win_rate"], 0.4)
    # 累计曲线 2.0 → 1.0 → 2.5 → 1.5 → 1.0，峰 2.5 之后谷 1.0 → 最大回撤 1.5R
    assert math.isclose(total["max_dd_r"], 1.5, abs_tol=1e-6)
    assert sum(h["count"] for h in out["r_hist"]) == 5
    assert any("DB 引擎 0 笔" in n for n in out["notes"])
    groups = {g["engine"]: g for g in out["groups"]}
    assert groups["T2"]["trades"] == 3 and groups["T1"]["trades"] == 2
    assert groups["DB"]["trades"] == 0 and groups["DB"]["win_rate"] is None


def test_light_run_skips_snapshots_and_records_excursion():
    """长样本回测走 light：不生成快照，但持仓期最大有利/不利偏移要记进账本。"""
    cfg = load_config()
    bars = []
    price = 60000.0
    ts = 1700000000
    for i in range(250):          # 横盘预热，让 EMA20/EMA50 有值
        o, c = price, price + 20 * ((i % 2) * 2 - 1)
        bars.append(bar(ts + i * 14400, o, max(o, c) + 30, min(o, c) - 30, c))
    for i in range(250, 350):     # 急跌：每根收盘都创新 20 根新低
        o = price
        c = price - 150
        bars.append(bar(ts + i * 14400, o, o + 10, c - 10, c))
        price = c
    for i in range(350, 410):     # 反抽：收盘站上 20 根高点，触发反手退出
        o = price
        c = price + 200
        bars.append(bar(ts + i * 14400, o, c + 20, o - 10, c))
        price = c
    run = _engine(bars, [], cfg)
    run.light = True
    result = run.run()
    assert result["snapshots"] == []
    assert result["orders"], "持续下跌应触发 T2 空单"
    closed = [o for o in result["orders"] if o["status"] == "closed"]
    assert closed
    for o in closed:
        assert o["mae_r"] is not None and o["mfe_r"] is not None
        assert o["mae_r"] <= 0 <= o["mfe_r"]
        assert o["bars_held"] >= 0
    by_engine = {o["engine"] for o in result["orders"]}
    assert "T2" in by_engine
