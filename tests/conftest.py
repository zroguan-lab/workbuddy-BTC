"""测试夹具：所有用例跑在独立的临时数据库上，绝不碰 data/workbench.sqlite3。

同时提供两类夹具：
- session 级 `real_market`：临时库 + 演示序列 + 合成「真实永续行情」，
  让依赖 paper 账本的用例有可撮合的数据；
- function 级 `fresh_db`：一张全新的空库，用于验证空库/断源场景下的隔离行为。
"""
import time
from datetime import datetime, timezone

import pytest

from backend import config, db


def iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _candle(open_ts: int, o, h, l, c, *, market="PERP", tf="4h", source="BINANCE", recv_lag=60):
    close_ts = open_ts + (14399 if tf == "4h" else 86399)
    return {
        "venue": "BINANCE", "symbol": "BTCUSDT", "price_type": market, "tf": tf,
        "open_ts": open_ts, "close_ts": close_ts, "o": o, "h": h, "l": l, "c": c,
        "v": 120.0, "taker_buy_quote": 6000.0, "final": 1,
        "received_at": iso(close_ts + recv_lag), "source": source,
    }


def _price_path(n: int, price: float = 42000.0, drift: float = 60.0, wave: float = 400.0):
    """确定性的趋势+波动路径，避免依赖随机种子；漂移要足够突破通道。"""
    out = []
    for i in range(n):
        p = price + drift * i + wave * __import__("math").sin(i / 37.0)
        out.append(p)
    return out


def seed_real_market(days: int = 420, market: str = "PERP", source: str = "BINANCE") -> dict:
    """写入合成「真实行情」：日线 + 4H，市场类型显式标记。"""
    now = int(time.time())
    last_4h = (now // 14400) * 14400 - 14400
    total_4h = days * 6
    prices = _price_path(total_4h)
    rows4 = []
    for k in range(total_4h):
        open_ts = last_4h - (total_4h - 1 - k) * 14400
        p = prices[k]
        rows4.append(_candle(open_ts, p, p * 1.0002, p * 0.9998, p,
                             market=market, source=source))
    db.upsert_candles(rows4)

    last_day = (now // 86400) * 86400 - 86400
    dprices = _price_path(days)
    rows1 = []
    for k in range(days):
        open_ts = last_day - (days - 1 - k) * 86400
        p = dprices[k]
        rows1.append(_candle(open_ts, p, p * 1.005, p * 0.995, p,
                             market=market, tf="1d", source=source))
    db.upsert_candles(rows1)
    return {"bars4": len(rows4), "bars1": len(rows1), "market": market}


@pytest.fixture(scope="session", autouse=True)
def temp_workspace(tmp_path_factory):
    """把 DB_PATH 指向一次性临时库，全套测试结束后还原。"""
    path = tmp_path_factory.mktemp("wb-db") / "workbench.sqlite3"
    old_config, old_db = config.DB_PATH, db.DB_PATH
    config.DB_PATH = path
    db.DB_PATH = path
    db.init_db()
    from backend import demo
    demo.generate_demo()
    seed_real_market()
    yield path
    config.DB_PATH, db.DB_PATH = old_config, old_db


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    """每个用例一张全新的空库，用于验证空库/断源场景。"""
    path = tmp_path / "fresh.sqlite3"
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    return path


@pytest.fixture()
def no_real_market(fresh_db, monkeypatch):
    """空库 + 只有演示序列，没有任何真实永续行情。"""
    from backend import demo
    demo.generate_demo()
    return fresh_db
