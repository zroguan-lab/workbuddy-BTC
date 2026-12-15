"""数据源隔离验收：演示 / 现货镜像 / 永续三者的边界。

对应验收场景：
1. 空库断网启动（只有演示序列）→ paper 不产生任何订单；
2. 永续断线但现货可用 → paper 仍然 0 笔，且现货只用于展示；
3. 永续恢复并且重复收到同一根收盘线 → 不重复生成信号或订单。
"""
from backend import db, service
from backend.config import load_config
from tests.conftest import seed_real_market


def _decision_count() -> int:
    with db.read_tx() as con:
        return con.execute(
            "SELECT COUNT(*) c FROM decisions WHERE mode='paper'").fetchone()["c"]


def _paper_orders() -> int:
    with db.read_tx() as con:
        return con.execute("SELECT COUNT(*) c FROM paper_orders WHERE mode='paper'").fetchone()["c"]


def test_empty_db_demo_only_generates_no_paper_orders(no_real_market):
    """场景 1：空库 + 只有演示行情。"""
    cfg = load_config()
    assert _paper_orders() == 0
    res = service.rebuild("paper", cfg)
    assert res["ok"] is False, "没有真实永续行情时 paper 必须停摆"
    assert "永续" in res["error"] or "现货" in res["error"]
    assert _paper_orders() == 0, "演示序列不得写进 paper 账本"

    # 演示账本照常可用，两者互不串味
    demo = service.rebuild("demo", cfg)
    assert demo["ok"] is True
    assert demo["provenance"].get("DEMO", 0) > 0


def test_spot_only_cannot_write_perp_ledger(fresh_db):
    """场景 2：永续断线，现货镜像可用——可展示，不可入永续账本。"""
    cfg = load_config()
    seed_real_market(market="SPOT", source="BINANCE_PUBLIC")
    res = service.rebuild("paper", cfg)
    assert res["ok"] is False, "现货 4H 不得顶替永续 4H 撮合"
    assert _paper_orders() == 0

    state = service._market_status("paper", service._REBUILD_STATE["paper"])
    assert state["paused"] is True
    assert state["bar_market"] is None
    assert "现货" in state["note"] or "永续" in state["note"]


def test_duplicate_close_line_does_not_duplicate_signals(fresh_db):
    """场景 3：永续恢复后重复收到同一根收盘线，不重复产生信号或订单。"""
    cfg = load_config()
    seed_real_market()                       # 首次回补
    first = service.rebuild("paper", cfg)
    assert first["ok"] is True
    orders_a = _paper_orders()
    signals_a = _decision_count()

    seed_real_market()                       # 同一批 K 线再写一次（重复收盘推送）
    second = service.rebuild("paper", cfg)
    assert second["ok"] is True
    orders_b = _paper_orders()
    signals_b = _decision_count()

    assert orders_b == orders_a, f"重复收盘线导致订单从 {orders_a} 变成 {orders_b}"
    assert signals_b == signals_a, f"重复收盘线导致决策从 {signals_a} 变成 {signals_b}"


def test_paper_ledger_marks_provenance(fresh_db):
    """回补推演出来的成交必须与实时观察区分开。"""
    cfg = load_config()
    seed_real_market()
    res = service.rebuild("paper", cfg)
    assert res["ok"] is True
    prov = res["provenance"]
    assert prov, "每笔成交都要带来源标记"
    assert set(prov) <= {"LIVE", "BACKFILL", "UNKNOWN", "DEMO"}
    with db.read_tx() as con:
        rows = con.execute("SELECT DISTINCT provenance FROM paper_orders WHERE mode='paper'").fetchall()
    assert all(r["provenance"] for r in rows), "订单不得留空的 provenance"
