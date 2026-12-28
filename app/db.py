"""SQLite storage: schema, seed data and small helpers.

The database is intentionally tiny: it only stores daily bars for the current
watchlist (at most 5 symbols), scores, decisions, orders, trades and equity
snapshots. Raw news and full-market data are never persisted.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Seed universe: a handful of liquid large caps in different sectors.
# The first run only needs the 5 default picks; other candidates are scored on
# demand and cached by (thscode, asof_date).
# ---------------------------------------------------------------------------
DEFAULT_WATCHLIST: list[str] = ["600036.SH", "000333.SZ", "601088.SH", "601318.SH", "601899.SH"]

SECTOR_CANDIDATES: list[tuple[str, str, str, int, int]] = [
    # (thscode, name, sector, is_default, sort_order)
    ("600036.SH", "招商银行", "银行", 1, 1),
    ("601398.SH", "工商银行", "银行", 0, 2),
    ("601288.SH", "农业银行", "银行", 0, 3),
    ("000333.SZ", "美的集团", "家电", 1, 10),
    ("000651.SZ", "格力电器", "家电", 0, 11),
    ("600690.SH", "海尔智家", "家电", 0, 12),
    ("601088.SH", "中国神华", "能源资源", 1, 20),
    ("601899.SH", "紫金矿业", "能源资源", 1, 21),
    ("600028.SH", "中国石化", "能源资源", 0, 22),
    ("601857.SH", "中国石油", "能源资源", 0, 23),
    ("601318.SH", "中国平安", "保险券商", 1, 30),
    ("600030.SH", "中信证券", "保险券商", 0, 31),
    ("601688.SH", "华泰证券", "保险券商", 0, 32),
    ("300059.SZ", "东方财富", "保险券商", 0, 33),
    ("600519.SH", "贵州茅台", "食品饮料", 0, 40),
    ("000858.SZ", "五粮液", "食品饮料", 0, 41),
    ("600887.SH", "伊利股份", "食品饮料", 0, 42),
    ("002415.SZ", "海康威视", "科技制造", 0, 50),
    ("300750.SZ", "宁德时代", "科技制造", 0, 51),
    ("002594.SZ", "比亚迪", "科技制造", 0, 52),
    ("600900.SH", "长江电力", "公用事业", 0, 60),
    ("600276.SH", "恒瑞医药", "医药", 0, 70),
    ("300760.SZ", "迈瑞医疗", "医药", 0, 71),
]

DEFAULT_RISK_SETTINGS: dict[str, float] = {
    "max_position_pct": 0.35,   # 单票市值上限（占账户总权益）
    "max_trade_pct": 0.20,      # 单笔交易金额上限（占账户总权益）
    "min_cash_pct": 0.10,       # 最低现金比例
    "max_drawdown_pct": 0.15,   # 账户回撤超过该值后禁止买入
    "stop_loss_pct": 0.10,      # 单票亏损达到该比例 → 次日开盘清仓（0=关闭）
    "take_profit_pct": 0.30,    # 单票盈利达到该比例 → 次日开盘清仓（0=关闭）
}

MAX_WATCHLIST = 5
MIN_WATCHLIST = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stocks (
    thscode TEXT PRIMARY KEY,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    sector TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sector_candidates (
    thscode TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sector TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 100
);

CREATE TABLE IF NOT EXISTS bars (
    thscode TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL DEFAULT 0,
    turnover REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (thscode, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_bars_date ON bars(trade_date);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    initial_capital REAL NOT NULL,
    cash REAL NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cash_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    amount REAL NOT NULL,
    kind TEXT NOT NULL,
    ref_type TEXT,
    ref_id INTEGER,
    memo TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    account_id INTEGER NOT NULL,
    thscode TEXT NOT NULL,
    shares INTEGER NOT NULL DEFAULT 0,
    avg_cost REAL NOT NULL DEFAULT 0,
    opened_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, thscode)
);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER,
    thscode TEXT NOT NULL,
    stock_name TEXT,
    signal_date TEXT NOT NULL,
    action TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    confidence REAL,
    invalidation TEXT,
    model TEXT,
    source TEXT NOT NULL DEFAULT 'ai',
    prompt_version TEXT,
    input_json TEXT,
    raw_response TEXT,
    status TEXT NOT NULL DEFAULT 'recorded',
    risk_note TEXT,
    order_id INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE (thscode, signal_date)
);
CREATE INDEX IF NOT EXISTS idx_decisions_date ON decisions(signal_date);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    thscode TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    quantity INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    decision_id INTEGER,
    signal_date TEXT,
    execute_date TEXT,
    created_at TEXT NOT NULL,
    processed_at TEXT,
    filled_qty INTEGER NOT NULL DEFAULT 0,
    filled_price REAL,
    fee REAL NOT NULL DEFAULT 0,
    reject_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    account_id INTEGER NOT NULL,
    thscode TEXT NOT NULL,
    side TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    price REAL NOT NULL,
    gross_amount REAL NOT NULL,
    fee REAL NOT NULL,
    net_amount REAL NOT NULL,
    avg_cost_after REAL,
    realized_pnl REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(trade_date);

CREATE TABLE IF NOT EXISTS scores (
    thscode TEXT NOT NULL,
    asof_date TEXT NOT NULL,
    total REAL NOT NULL,
    components_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (thscode, asof_date)
);

CREATE TABLE IF NOT EXISTS equity_snapshots (
    account_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    cash REAL NOT NULL,
    market_value REAL NOT NULL,
    total_equity REAL NOT NULL,
    nav REAL NOT NULL,
    peak_equity REAL NOT NULL,
    drawdown REAL NOT NULL,
    positions_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (account_id, trade_date)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'daily',
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    message TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_date ON runs(run_date);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_db(conn: sqlite3.Connection, initial_capital: float = 200000.0) -> None:
    conn.executescript(SCHEMA)
    for key, value in DEFAULT_RISK_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, str(value)))
    for thscode, name, sector, is_default, order in SECTOR_CANDIDATES:
        conn.execute(
            "INSERT OR IGNORE INTO sector_candidates(thscode, name, sector, is_default, sort_order) "
            "VALUES (?, ?, ?, ?, ?)",
            (thscode, name, sector, is_default, order),
        )
    has_account = conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone()
    if has_account is None:
        conn.execute(
            "INSERT INTO accounts(name, initial_capital, cash, created_at, updated_at) "
            "VALUES ('AI4Mooney 虚拟盘', ?, ?, datetime('now'), datetime('now'))",
            (float(initial_capital), float(initial_capital)),
        )
    conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('run_time', '15:10')")
    conn.commit()


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def get_risk_settings(conn: sqlite3.Connection) -> dict[str, float]:
    result = dict(DEFAULT_RISK_SETTINGS)
    for key in DEFAULT_RISK_SETTINGS:
        raw = get_setting(conn, key)
        if raw is not None:
            try:
                result[key] = float(raw)
            except ValueError:
                pass
    return result


def save_risk_settings(conn: sqlite3.Connection, values: dict[str, float]) -> None:
    for key, value in values.items():
        if key in DEFAULT_RISK_SETTINGS:
            set_setting(conn, key, value)
    conn.commit()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def get_account(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM accounts ORDER BY id LIMIT 1").fetchone()


def get_active_stocks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM stocks WHERE active = 1 ORDER BY added_at, thscode").fetchall()
    return rows_to_dicts(rows)


def get_held_codes(conn: sqlite3.Connection, account_id: int) -> set[str]:
    rows = conn.execute(
        "SELECT thscode FROM positions WHERE account_id = ? AND shares > 0", (account_id,)
    ).fetchall()
    return {r["thscode"] for r in rows}


def stock_name(conn: sqlite3.Connection, thscode: str, default: str | None = None) -> str:
    row = conn.execute("SELECT name FROM stocks WHERE thscode = ?", (thscode,)).fetchone()
    if row:
        return row["name"]
    row = conn.execute("SELECT name FROM sector_candidates WHERE thscode = ?", (thscode,)).fetchone()
    return row["name"] if row else (default or thscode)


def prune_old_data(conn: sqlite3.Connection, keep_days: int = 90) -> None:
    """Keep the SQLite file bounded: scores older than keep_days are dropped."""
    conn.execute(
        "DELETE FROM scores WHERE asof_date < date('now', ?)",
        (f"-{int(keep_days)} days",),
    )
    conn.commit()
