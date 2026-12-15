"""SQLite WAL 持久化层。单写入连接，读连接按需创建。"""
from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterable

from .config import DB_PATH, ensure_dirs

_WRITE_LOCK = threading.RLock()

# 4: paper_orders 增加 provenance，用于区分「回补推演」与「启动后实际观察」
SCHEMA_VERSION = 4


def connect() -> sqlite3.Connection:
    ensure_dirs()
    con = sqlite3.connect(str(DB_PATH), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=30000")
    return con


@contextmanager
def write_tx():
    con = connect()
    try:
        with _WRITE_LOCK:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


@contextmanager
def read_tx():
    con = connect()
    try:
        yield con
    finally:
        con.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY, value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS candles (
  venue TEXT NOT NULL, symbol TEXT NOT NULL, price_type TEXT NOT NULL, tf TEXT NOT NULL,
  open_ts INTEGER NOT NULL, close_ts INTEGER NOT NULL,
  o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL, v REAL NOT NULL,
  taker_buy_quote REAL, final INTEGER NOT NULL DEFAULT 1,
  received_at TEXT NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (venue, symbol, price_type, tf, open_ts)
);
CREATE INDEX IF NOT EXISTS idx_candles_tf_ts ON candles(venue, symbol, price_type, tf, open_ts);

-- 研究用长历史 4H：只服务内存回测，不进 candles，不参与快照重建
CREATE TABLE IF NOT EXISTS candles_research (
  venue TEXT NOT NULL, symbol TEXT NOT NULL, price_type TEXT NOT NULL, tf TEXT NOT NULL,
  open_ts INTEGER NOT NULL, close_ts INTEGER NOT NULL,
  o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL, v REAL NOT NULL,
  taker_buy_quote REAL, final INTEGER NOT NULL DEFAULT 1,
  received_at TEXT NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (venue, symbol, price_type, tf, open_ts)
);
CREATE INDEX IF NOT EXISTS idx_research_tf_ts ON candles_research(tf, open_ts);

CREATE TABLE IF NOT EXISTS observations (
  source TEXT NOT NULL, metric TEXT NOT NULL, symbol TEXT NOT NULL,
  observed_at INTEGER NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
  available_at INTEGER NOT NULL, received_at TEXT NOT NULL,
  unit TEXT, value REAL, quality TEXT, method TEXT,
  PRIMARY KEY (source, metric, symbol, observed_at, revision)
);
CREATE INDEX IF NOT EXISTS idx_obs_lookup ON observations(symbol, metric, observed_at, available_at);

CREATE TABLE IF NOT EXISTS levels (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL, label TEXT, price REAL NOT NULL,
  effective_from INTEGER NOT NULL, effective_to INTEGER,
  source TEXT NOT NULL, author TEXT, reason TEXT, created_at TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'demo'
);
-- 同一 模式/种类/标签/价位/生效起点 只保留一条；重复写入由唯一索引挡住（见 init_db 去重）

CREATE TABLE IF NOT EXISTS snapshots (
  snapshot_id TEXT PRIMARY KEY, mode TEXT NOT NULL, as_of INTEGER NOT NULL,
  basis TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_mode_asof ON snapshots(mode, as_of);

CREATE TABLE IF NOT EXISTS decisions (
  decision_id TEXT PRIMARY KEY, engine TEXT NOT NULL, version TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'demo', config_hash TEXT NOT NULL, as_of INTEGER NOT NULL, bar_ts INTEGER NOT NULL,
  inputs TEXT, state TEXT, rule_results TEXT, next_trigger TEXT, invalidation TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(engine, version, as_of)
);
CREATE INDEX IF NOT EXISTS idx_decisions_asof ON decisions(as_of, engine);

CREATE TABLE IF NOT EXISTS paper_orders (
  order_id TEXT PRIMARY KEY, signal_id TEXT, engine TEXT NOT NULL, mode TEXT NOT NULL,
  side TEXT NOT NULL, status TEXT NOT NULL, qty REAL, entry REAL, entry_ts INTEGER,
  initial_stop REAL, initial_risk REAL, exit_price REAL, exit_ts INTEGER,
  close_reason TEXT, fee REAL, funding REAL, pnl REAL, net_r REAL,
  mae_r REAL, mfe_r REAL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_engine ON paper_orders(engine, entry_ts);

CREATE TABLE IF NOT EXISTS fills (
  fill_id TEXT PRIMARY KEY, order_id TEXT, ts INTEGER NOT NULL, side TEXT NOT NULL,
  price REAL NOT NULL, qty REAL NOT NULL, fee REAL NOT NULL, liquidity TEXT NOT NULL,
  note TEXT
);

CREATE TABLE IF NOT EXISTS stops (
  stop_id TEXT PRIMARY KEY, order_id TEXT, ts INTEGER NOT NULL, price REAL NOT NULL,
  stage TEXT NOT NULL, reason TEXT NOT NULL, effective_from INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
  alert_id TEXT PRIMARY KEY, event_id TEXT, kind TEXT NOT NULL, as_of INTEGER NOT NULL,
  state TEXT NOT NULL, title TEXT, payload TEXT, send_status TEXT NOT NULL,
  queued_at TEXT, accepted_at TEXT, channel TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, device_status TEXT,
  mode TEXT NOT NULL DEFAULT 'demo'
);

CREATE TABLE IF NOT EXISTS events (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, engine TEXT NOT NULL,
  kind TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL, detail TEXT,
  decision_id TEXT, snapshot_id TEXT, dedup_key TEXT UNIQUE,
  mode TEXT NOT NULL DEFAULT 'demo'
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind, ts);

CREATE TABLE IF NOT EXISTS sources (
  source TEXT PRIMARY KEY, kind TEXT NOT NULL, last_success INTEGER,
  consecutive_failures INTEGER NOT NULL DEFAULT 0, latency_ms INTEGER,
  expected_frequency_s INTEGER, status TEXT NOT NULL, note TEXT
);

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, mode TEXT NOT NULL, strategy_version TEXT NOT NULL,
  config_hash TEXT NOT NULL, started_at TEXT, finished_at TEXT,
  bars INTEGER, trades INTEGER, net_r REAL, max_dd REAL, note TEXT
);
"""


def _schema_version() -> int:
    """读取当前库的 schema 版本；库不存在或读不到时返回 0。"""
    if not DB_PATH.exists() or DB_PATH.stat().st_size == 0:
        return 0
    try:
        con = sqlite3.connect(str(DB_PATH), timeout=10)
        con.row_factory = sqlite3.Row
        try:
            row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            return int(row["value"]) if row else 0
        finally:
            con.close()
    except sqlite3.Error:
        return 0


def backup_database(tag: str = "migration") -> str | None:
    """迁移前热备份整库（含 WAL 内容），返回备份文件名。失败返回 None 但不阻断启动。"""
    if not DB_PATH.exists() or DB_PATH.stat().st_size == 0:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = DB_PATH.with_name(f"{DB_PATH.name}.{tag}-{stamp}.bak")
    try:
        src = sqlite3.connect(str(DB_PATH), timeout=30)
        try:
            out = sqlite3.connect(str(dst))
            try:
                src.backup(out)          # 官方 backup API，WAL 也能拿到一致快照
            finally:
                out.close()
        finally:
            src.close()
        return dst.name
    except Exception:
        try:
            shutil.copy2(DB_PATH, dst)
            return dst.name
        except Exception:
            return None


def migration_report() -> dict:
    with read_tx() as con:
        row = con.execute("SELECT value FROM meta WHERE key='migration_report'").fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["value"])
    except Exception:
        return {}


def init_db() -> None:
    before = _schema_version()
    backup = backup_database("pre-v%d" % SCHEMA_VERSION) if 0 < before < SCHEMA_VERSION else None
    marked = 0
    with write_tx() as con:
        con.executescript(SCHEMA)
        cols = [r["name"] for r in con.execute("PRAGMA table_info(decisions)").fetchall()]
        if "mode" not in cols:
            con.execute("ALTER TABLE decisions ADD COLUMN mode TEXT NOT NULL DEFAULT 'demo'")
        ecols = [r["name"] for r in con.execute("PRAGMA table_info(events)").fetchall()]
        if "mode" not in ecols:
            con.execute("ALTER TABLE events ADD COLUMN mode TEXT NOT NULL DEFAULT 'demo'")
        acols = [r["name"] for r in con.execute("PRAGMA table_info(alerts)").fetchall()]
        if "attempts" not in acols:
            con.execute("ALTER TABLE alerts ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
        if "device_status" not in acols:
            con.execute("ALTER TABLE alerts ADD COLUMN device_status TEXT")
        if "mode" not in acols:
            con.execute("ALTER TABLE alerts ADD COLUMN mode TEXT NOT NULL DEFAULT 'demo'")
        # 观察位：增加 mode 隔离（演示观察位不得出现在在线研究里），并去重防重复写入
        lcols = [r["name"] for r in con.execute("PRAGMA table_info(levels)").fetchall()]
        if "mode" not in lcols:
            con.execute("ALTER TABLE levels ADD COLUMN mode TEXT NOT NULL DEFAULT 'demo'")
        con.execute(
            """DELETE FROM levels WHERE id NOT IN (
                 SELECT MIN(id) FROM levels GROUP BY mode, kind, label, price, effective_from)"""
        )
        con.execute("DROP INDEX IF EXISTS ux_levels")
        con.execute(
            "CREATE UNIQUE INDEX ux_levels "
            "ON levels(mode, kind, label, price, effective_from)"
        )
        ocols = [r["name"] for r in con.execute("PRAGMA table_info(paper_orders)").fetchall()]
        if "mae_r" not in ocols:
            con.execute("ALTER TABLE paper_orders ADD COLUMN mae_r REAL")
        if "mfe_r" not in ocols:
            con.execute("ALTER TABLE paper_orders ADD COLUMN mfe_r REAL")
        # 成交来源：LIVE=启动后实际观察到的收盘、BACKFILL=回补历史推演、UNKNOWN=来源不可考
        if "provenance" not in ocols:
            con.execute("ALTER TABLE paper_orders ADD COLUMN provenance TEXT")
        marked = con.execute(
            "SELECT COUNT(*) c FROM paper_orders WHERE provenance IS NULL OR provenance=''"
        ).fetchone()["c"]
        con.execute(
            "UPDATE paper_orders SET provenance='UNKNOWN' "
            "WHERE provenance IS NULL OR provenance=''"
        )
        con.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)",
            (str(SCHEMA_VERSION),),
        )
        if before < SCHEMA_VERSION:
            con.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('migration_report',?)",
                (json.dumps({
                    "from": before, "to": SCHEMA_VERSION,
                    "backup": backup, "unknown_marked": marked,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }, ensure_ascii=False),),
            )


def meta_get(key: str, default: str | None = None) -> str | None:
    with read_tx() as con:
        row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def insert_events(events: list[dict]) -> int:
    """插入运行时事件（盘中预备等）；dedup_key 冲突则忽略。"""
    if not events:
        return 0
    with write_tx() as con:
        before = con.total_changes
        con.executemany(
            """INSERT OR IGNORE INTO events(ts,engine,kind,severity,title,detail,
               decision_id,snapshot_id,dedup_key,mode)
               VALUES(:ts,:engine,:kind,:severity,:title,:detail,:decision_id,
               :snapshot_id,:dedup_key,:mode)""",
            [dict(e, mode=e.get("mode", "paper")) for e in events],
        )
        return con.total_changes - before


def meta_set(key: str, value: str) -> None:
    with write_tx() as con:
        con.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def upsert_candles(rows: Iterable[dict]) -> int:
    n = 0
    with write_tx() as con:
        for r in rows:
            con.execute(
                """INSERT INTO candles(venue,symbol,price_type,tf,open_ts,close_ts,o,h,l,c,v,
                   taker_buy_quote,final,received_at,source)
                   VALUES(:venue,:symbol,:price_type,:tf,:open_ts,:close_ts,:o,:h,:l,:c,:v,
                   :taker_buy_quote,:final,:received_at,:source)
                   ON CONFLICT(venue,symbol,price_type,tf,open_ts) DO UPDATE SET
                   close_ts=excluded.close_ts,o=excluded.o,h=excluded.h,l=excluded.l,c=excluded.c,
                   v=excluded.v,taker_buy_quote=excluded.taker_buy_quote,final=excluded.final,
                   received_at=excluded.received_at,source=excluded.source""",
                r,
            )
            n += 1
    return n


def load_candles(tf: str, price_type: str = "PERP", venue: str = "BINANCE",
                 symbol: str = "BTCUSDT") -> list[dict]:
    with read_tx() as con:
        rows = con.execute(
            """SELECT open_ts,close_ts,o,h,l,c,v,taker_buy_quote,final,source,received_at
               FROM candles WHERE venue=? AND symbol=? AND price_type=? AND tf=?
               AND final=1 ORDER BY open_ts""",
            (venue, symbol, price_type, tf),
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_research_candles(rows: Iterable[dict]) -> int:
    """写入研究用长历史 K 线（candles_research）。与生产 candles 完全隔离。"""
    n = 0
    with write_tx() as con:
        for r in rows:
            con.execute(
                """INSERT INTO candles_research(venue,symbol,price_type,tf,open_ts,close_ts,
                   o,h,l,c,v,taker_buy_quote,final,received_at,source)
                   VALUES(:venue,:symbol,:price_type,:tf,:open_ts,:close_ts,:o,:h,:l,:c,:v,
                   :taker_buy_quote,:final,:received_at,:source)
                   ON CONFLICT(venue,symbol,price_type,tf,open_ts) DO UPDATE SET
                   close_ts=excluded.close_ts,o=excluded.o,h=excluded.h,l=excluded.l,c=excluded.c,
                   v=excluded.v,taker_buy_quote=excluded.taker_buy_quote,final=excluded.final,
                   received_at=excluded.received_at,source=excluded.source""",
                r,
            )
            n += 1
    return n


def load_research_candles(tf: str = "4h", price_type: str = "SPOT",
                          venue: str = "BINANCE", symbol: str = "BTCUSDT") -> list[dict]:
    with read_tx() as con:
        rows = con.execute(
            """SELECT open_ts,close_ts,o,h,l,c,v,taker_buy_quote,final,source,received_at
               FROM candles_research WHERE venue=? AND symbol=? AND price_type=? AND tf=?
               AND final=1 ORDER BY open_ts""",
            (venue, symbol, price_type, tf),
        ).fetchall()
    return [dict(r) for r in rows]


def research_coverage(tf: str = "4h") -> dict:
    with read_tx() as con:
        row = con.execute(
            "SELECT COUNT(*) n, MIN(open_ts) a, MAX(open_ts) b FROM candles_research WHERE tf=?",
            (tf,),
        ).fetchone()
    n = row["n"] if row else 0
    return {"bars": n, "from": row["a"] if n else None, "to": row["b"] if n else None}


def upsert_observations(rows: Iterable[dict]) -> int:
    n = 0
    with write_tx() as con:
        for r in rows:
            con.execute(
                """INSERT INTO observations(source,metric,symbol,observed_at,revision,available_at,
                   received_at,unit,value,quality,method)
                   VALUES(:source,:metric,:symbol,:observed_at,:revision,:available_at,
                   :received_at,:unit,:value,:quality,:method)
                   ON CONFLICT(source,metric,symbol,observed_at,revision) DO UPDATE SET
                   available_at=excluded.available_at,received_at=excluded.received_at,
                   unit=excluded.unit,value=excluded.value,quality=excluded.quality,method=excluded.method""",
                r,
            )
            n += 1
    return n


def load_observations(metric: str, symbol: str = "BTCUSDT") -> list[dict]:
    with read_tx() as con:
        rows = con.execute(
            """SELECT source,metric,observed_at,revision,available_at,received_at,unit,value,quality,method
               FROM observations WHERE symbol=? AND metric=? ORDER BY observed_at, revision""",
            (symbol, metric),
        ).fetchall()
    return [dict(r) for r in rows]


def replace_snapshots(mode: str, rows: list[dict]) -> None:
    """整批替换某一模式的快照（确定性重建）。"""
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with write_tx() as con:
        con.execute("DELETE FROM snapshots WHERE mode=?", (mode,))
        con.executemany(
            "INSERT INTO snapshots(snapshot_id,mode,as_of,basis,payload,created_at) VALUES(?,?,?,?,?,?)",
            [
                (
                    r["snapshot_id"], mode, r["as_of"], r.get("basis", "closed_4h"),
                    json.dumps(r, ensure_ascii=False, separators=(",", ":")), now,
                )
                for r in rows
            ],
        )


def get_snapshot(mode: str, as_of: int | None = None) -> dict | None:
    with read_tx() as con:
        if as_of is None:
            row = con.execute(
                "SELECT payload FROM snapshots WHERE mode=? ORDER BY as_of DESC LIMIT 1", (mode,)
            ).fetchone()
        else:
            row = con.execute(
                "SELECT payload FROM snapshots WHERE mode=? AND as_of<=? ORDER BY as_of DESC LIMIT 1",
                (mode, as_of),
            ).fetchone()
    return json.loads(row["payload"]) if row else None


def snapshot_at(mode: str, as_of: int) -> dict | None:
    with read_tx() as con:
        row = con.execute(
            "SELECT payload FROM snapshots WHERE mode=? AND as_of=?", (mode, as_of)
        ).fetchone()
    return json.loads(row["payload"]) if row else None


def snapshot_range(mode: str) -> dict | None:
    with read_tx() as con:
        row = con.execute(
            "SELECT MIN(as_of) AS lo, MAX(as_of) AS hi, COUNT(*) AS n FROM snapshots WHERE mode=?",
            (mode,),
        ).fetchone()
    return {"min": row["lo"], "max": row["hi"], "count": row["n"]} if row and row["n"] else None


def replace_derived(mode: str, decisions: list[dict], orders: list[dict],
                    fills: list[dict], stops: list[dict], alerts: list[dict],
                    events: list[dict]) -> None:
    """替换由重建生成的派生表。events 用 dedup_key 保留历史人工记录。"""
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with write_tx() as con:
        con.execute("DELETE FROM decisions WHERE mode=?", (mode,))
        con.execute("DELETE FROM paper_orders WHERE mode=?", (mode,))
        con.execute("DELETE FROM fills WHERE order_id NOT IN (SELECT order_id FROM paper_orders)")
        con.execute("DELETE FROM stops WHERE order_id NOT IN (SELECT order_id FROM paper_orders)")
        con.execute("DELETE FROM alerts WHERE channel='internal' AND mode=?", (mode,))
        con.executemany(
            """INSERT OR REPLACE INTO decisions(decision_id,engine,version,mode,config_hash,as_of,bar_ts,
               inputs,state,rule_results,next_trigger,invalidation,created_at)
               VALUES(:decision_id,:engine,:version,:mode,:config_hash,:as_of,:bar_ts,:inputs,:state,
               :rule_results,:next_trigger,:invalidation,:created_at)""",
            [dict(d, created_at=now) for d in decisions],
        )
        con.executemany(
            """INSERT INTO paper_orders(order_id,signal_id,engine,mode,side,status,qty,entry,entry_ts,
               initial_stop,initial_risk,exit_price,exit_ts,close_reason,fee,funding,pnl,net_r,
               mae_r,mfe_r,created_at,provenance)
               VALUES(:order_id,:signal_id,:engine,:mode,:side,:status,:qty,:entry,:entry_ts,
               :initial_stop,:initial_risk,:exit_price,:exit_ts,:close_reason,:fee,:funding,:pnl,:net_r,
               :mae_r,:mfe_r,:created_at,:provenance)""",
            [dict(o, created_at=now, mae_r=o.get("mae_r"), mfe_r=o.get("mfe_r")) for o in orders],
        )
        con.executemany(
            """INSERT INTO fills(fill_id,order_id,ts,side,price,qty,fee,liquidity,note)
               VALUES(:fill_id,:order_id,:ts,:side,:price,:qty,:fee,:liquidity,:note)""",
            fills,
        )
        con.executemany(
            """INSERT INTO stops(stop_id,order_id,ts,price,stage,reason,effective_from)
               VALUES(:stop_id,:order_id,:ts,:price,:stage,:reason,:effective_from)""",
            stops,
        )
        con.executemany(
            """INSERT OR REPLACE INTO alerts(alert_id,event_id,kind,as_of,state,title,payload,send_status,
               queued_at,accepted_at,channel,attempts,device_status,mode)
               VALUES(:alert_id,:event_id,:kind,:as_of,:state,:title,:payload,:send_status,
               :queued_at,:accepted_at,:channel,:attempts,:device_status,:mode)""",
            [dict(a, channel=a.get("channel", "internal"),
                  queued_at=a.get("queued_at"), accepted_at=a.get("accepted_at"),
                  attempts=a.get("attempts", 0),
                  device_status=a.get("device_status", "站内预览"),
                  mode=a.get("mode", mode)) for a in alerts],
        )
        con.executemany(
            """INSERT OR IGNORE INTO events(ts,engine,kind,severity,title,detail,decision_id,snapshot_id,dedup_key,mode)
               VALUES(:ts,:engine,:kind,:severity,:title,:detail,:decision_id,:snapshot_id,:dedup_key,:mode)""",
            [dict(e, mode=e.get("mode", mode)) for e in events],
        )


def list_events(after_id: int = 0, limit: int = 200) -> list[dict]:
    with read_tx() as con:
        if after_id:
            rows = con.execute(
                "SELECT * FROM events WHERE event_id>? ORDER BY event_id LIMIT ?", (after_id, limit)
            ).fetchall()
        else:
            # 默认给最新 N 条（按 event_id 倒序再翻转，保持时间正序展示）
            rows = con.execute(
                "SELECT * FROM events ORDER BY event_id DESC LIMIT ?", (limit,)
            ).fetchall()[::-1]
    return [dict(r) for r in rows]


def list_similar_events(kinds: list[str], before_ts: int, mode: str | None = None,
                        limit: int = 5) -> list[dict]:
    """按事件类型查最近同类事件；before_ts 防未来函数。"""
    if not kinds:
        return []
    marks = ",".join("?" for _ in kinds)
    sql = (f"SELECT event_id,ts,engine,kind,severity,title,decision_id,snapshot_id FROM events "
           f"WHERE kind IN ({marks}) AND ts<=?")
    args: list[Any] = list(kinds) + [before_ts]
    if mode:
        sql += " AND mode=?"
        args.append(mode)
    sql += " ORDER BY ts DESC, event_id DESC LIMIT ?"
    args.append(limit)
    with read_tx() as con:
        rows = con.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def list_alert_outbox(kind: str, before_ts: int, mode: str | None = None,
                      limit: int = 5) -> list[dict]:
    """查某类警报的实际发送记录：渠道接受与设备送达分开。"""
    sql = ("SELECT alert_id,event_id,kind,as_of,state,send_status,queued_at,accepted_at,"
           "channel,attempts,device_status FROM alerts WHERE kind=? AND as_of<=?")
    args: list[Any] = [kind, before_ts]
    if mode:
        sql += " AND mode=?"
        args.append(mode)
    sql += " ORDER BY as_of DESC LIMIT ?"
    args.append(limit)
    with read_tx() as con:
        rows = con.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def list_trades(engine: str | None = None, limit: int = 300, mode: str | None = None) -> list[dict]:
    with read_tx() as con:
        sql = "SELECT * FROM paper_orders WHERE 1=1"
        args: list = []
        if engine:
            sql += " AND engine=?"
            args.append(engine)
        if mode:
            sql += " AND mode=?"
            args.append(mode)
        sql += " ORDER BY entry_ts DESC LIMIT ?"
        args.append(limit)
        rows = con.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def get_decision(decision_id: str) -> dict | None:
    with read_tx() as con:
        row = con.execute("SELECT * FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
    return dict(row) if row else None


def upsert_source(source: str, kind: str, latency_ms: int | None, note: str = "",
                  expected_frequency_s: int | None = None, failed: bool = False) -> None:
    with write_tx() as con:
        row = con.execute("SELECT * FROM sources WHERE source=?", (source,)).fetchone()
        now = int(time.time())
        if row is None:
            con.execute(
                """INSERT INTO sources(source,kind,last_success,consecutive_failures,latency_ms,
                   expected_frequency_s,status,note) VALUES(?,?,?,?,?,?,?,?)""",
                (source, kind, None if failed else now, 1 if failed else 0,
                 latency_ms, expected_frequency_s, "error" if failed else "ok", note),
            )
        else:
            fails = row["consecutive_failures"] + 1 if failed else 0
            con.execute(
                """UPDATE sources SET last_success=?,consecutive_failures=?,latency_ms=?,status=?,note=?,
                   expected_frequency_s=COALESCE(?,expected_frequency_s) WHERE source=?""",
                (row["last_success"] if failed else now, fails, latency_ms,
                 "error" if failed else "ok", note, expected_frequency_s, source),
            )


def list_sources() -> list[dict]:
    with read_tx() as con:
        rows = con.execute("SELECT * FROM sources ORDER BY source").fetchall()
    return [dict(r) for r in rows]
