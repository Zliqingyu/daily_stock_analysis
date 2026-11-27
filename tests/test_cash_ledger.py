import sqlite3

from src.services.cash_ledger import compute_cash_from_db


def _db():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE portfolio_cash_ledger (id INTEGER, account_id INTEGER, event_date TEXT, direction TEXT, amount REAL)")
    con.execute("CREATE TABLE portfolio_trades (id INTEGER, account_id INTEGER, trade_date TEXT, symbol TEXT, side TEXT, quantity REAL, price REAL, fee REAL, tax REAL)")
    con.execute("INSERT INTO portfolio_cash_ledger VALUES (1,1,'2026-01-01','in',1000)")
    con.execute("INSERT INTO portfolio_trades VALUES (1,1,'2026-01-02','600000','buy',100,5,0,0)")
    con.commit()
    return con


def test_compute_cash_from_db_replays_ledger_and_trades():
    con = _db()
    assert compute_cash_from_db(con) == 500.0


def test_compute_cash_from_db_handles_sell_and_fees():
    con = _db()
    con.execute("INSERT INTO portfolio_trades VALUES (2,1,'2026-01-03','600000','sell',100,6,1,1)")
    con.commit()
    assert compute_cash_from_db(con) == 1098.0


def test_compute_cash_ignores_implausible_price():
    con = _db()
    con.execute("INSERT INTO portfolio_trades VALUES (9,1,'2026-01-04','513310','buy',100,513310,0,0)")
    con.commit()
    assert compute_cash_from_db(con) == 500.0
