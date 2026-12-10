from contextlib import closing
import sqlite3
import os
import json
import time
from typing import Dict, Any, List, Optional

DB_PATH = os.environ.get("APEX_DB_PATH") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "apex_terminal.db")

def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Initialize SQLite tables for persistent financial data and analysis records."""
    conn = get_connection()
    cursor = conn.cursor()

    # 1. Ticker Quotes & Overview
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticker_overview (
            symbol TEXT PRIMARY KEY,
            name TEXT,
            sector TEXT,
            industry TEXT,
            current_price REAL,
            previous_close REAL,
            day_high REAL,
            day_low REAL,
            fifty_two_week_high REAL,
            fifty_two_week_low REAL,
            change REAL,
            change_pct REAL,
            market_cap INTEGER,
            pe_ratio REAL,
            forward_pe REAL,
            peg_ratio REAL,
            beta REAL,
            dividend_yield REAL,
            target_mean_price REAL,
            recommendation_key TEXT,
            updated_at REAL
        )
    """)

    # 2. Daily OHLCV Bars (Persistent Historical Data)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ohlcv_bars (
            symbol TEXT,
            date TEXT,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume INTEGER,
            PRIMARY KEY (symbol, date)
        )
    """)

    # 3. AI Analysis Reports History (Track past decisions & score drift)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS analysis_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT,
            composite_score REAL,
            recommendation TEXT,
            target_price REAL,
            expected_return REAL,
            rsi REAL,
            intrinsic_value REAL,
            executive_summary TEXT,
            full_payload_json TEXT,
            created_at REAL
        )
    """)

    # 4. User Watchlist
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS watchlist (
            symbol TEXT PRIMARY KEY,
            added_at REAL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sourced_prices_v1 (
            symbol TEXT, period TEXT, interval TEXT, fetched_at REAL NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY (symbol, period, interval)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS analysis_receipts_v1 (
            analysis_id INTEGER PRIMARY KEY REFERENCES analysis_history(id)
        )
    """)
    conn.commit()
    conn.close()

def save_bundle_to_db(bundle, period, interval):
    overview = bundle["overview"]
    with closing(get_connection()) as conn, conn:
        conn.execute("""
            INSERT INTO sourced_prices_v1 VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(symbol, period, interval) DO UPDATE SET
                fetched_at = excluded.fetched_at, payload = excluded.payload
            WHERE excluded.fetched_at >= sourced_prices_v1.fetched_at
        """, (overview["symbol"], period, interval, bundle["fetchedAt"],
              json.dumps(bundle, allow_nan=False)))


def get_bundle_from_db(symbol, period, interval):
    with closing(get_connection()) as conn:
        row = conn.execute("""
            SELECT payload FROM sourced_prices_v1 WHERE symbol=? AND period=? AND interval=?
        """, (symbol, period, interval)).fetchone()
    return json.loads(row["payload"]) if row else None


def save_analysis_to_db(symbol, full_payload):
    """Insert a completed verdict and its provenance receipt in the same transaction."""
    if full_payload["analysisStatus"] != "complete" or full_payload["issues"]:
        raise ValueError("Cannot save an incomplete opinion")
    for source in ("listing", "prices", "financials", "news"):
        if not full_payload["sources"][source]["source"]:
            raise ValueError("Missing source")
    cio = full_payload["committee"]["cio"]
    with closing(get_connection()) as conn, conn:
        row = conn.execute("""
            INSERT INTO analysis_history (symbol, composite_score, recommendation, target_price,
                expected_return, rsi, intrinsic_value, executive_summary, full_payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (symbol, cio["compositeScore"], cio["recommendation"], cio["targetPrice"],
              cio["expectedReturn"], full_payload["technicalIndicators"]["rsi"],
              full_payload["committee"]["fundamental"]["intrinsicValue"], cio["executiveSummary"],
              json.dumps(full_payload, allow_nan=False), time.time()))
        conn.execute("INSERT INTO analysis_receipts_v1 VALUES (?)", (row.lastrowid,))


def get_recent_analysis_history(symbol: Optional[str] = None, limit: int = 10) -> List[Dict[str, Any]]:
    with closing(get_connection()) as conn:
        rows = conn.execute("""
            SELECT h.id, h.symbol, h.created_at, h.composite_score, h.recommendation,
                   h.target_price, h.expected_return, h.rsi, h.intrinsic_value, r.analysis_id
            FROM analysis_history h LEFT JOIN analysis_receipts_v1 r
            ON h.id = r.analysis_id WHERE (? IS NULL OR h.symbol = ?)
            ORDER BY h.created_at DESC, h.id DESC LIMIT ?
        """, (symbol.upper().strip() if symbol else None,
              symbol.upper().strip() if symbol else None, min(200, max(1, limit)))).fetchall()
    history = []
    for row in rows:
        verified = row["analysis_id"] is not None
        item = {"id": row["id"], "symbol": row["symbol"], "createdAt": row["created_at"],
                "timeFormatted": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["created_at"])),
                "trustStatus": "sourced_inputs" if verified else "legacy_unverified"}
        for key, column in (("score", "composite_score"), ("recommendation", "recommendation"),
                            ("targetPrice", "target_price"), ("expectedReturn", "expected_return"),
                            ("rsi", "rsi"), ("intrinsicValue", "intrinsic_value")):
            item[key] = row[column] if verified else None
        history.append(item)
    return history


# Watchlist Management
def toggle_watchlist_symbol(symbol: str) -> bool:
    """Add or remove a symbol from watchlist. Returns True if now in watchlist."""
    clean_sym = symbol.upper().strip()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT symbol FROM watchlist WHERE symbol = ?", (clean_sym,))
    existing = cursor.fetchone()
    if existing:
        cursor.execute("DELETE FROM watchlist WHERE symbol = ?", (clean_sym,))
        in_watchlist = False
    else:
        cursor.execute("INSERT INTO watchlist (symbol, added_at) VALUES (?, ?)", (clean_sym, time.time()))
        in_watchlist = True
    conn.commit()
    conn.close()
    return in_watchlist

def get_watchlist_symbols() -> List[str]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT symbol FROM watchlist ORDER BY added_at DESC")
    rows = cursor.fetchall()
    conn.close()
    return [r["symbol"] for r in rows]

# Auto-initialize DB on import
init_db()
