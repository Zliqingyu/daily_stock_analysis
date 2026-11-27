"""Cash calculation by replaying the same event log that panel.py uses.

PortfolioService.total_cash double-counts trades on this dataset; panel.py's
event replay is the authoritative source for available cash.
"""
from typing import Union


def compute_cash_from_db(con, account_id: int = 1) -> float:
    events = []
    for row in con.execute(
        "SELECT id, event_date, direction, amount FROM portfolio_cash_ledger "
        "WHERE account_id=?", (account_id,)):
        events.append((row[1], 0, row[0], "cash", row))
    for row in con.execute(
        "SELECT id, trade_date, symbol, side, quantity, price, fee, tax "
        "FROM portfolio_trades WHERE account_id=?", (account_id,)):
        events.append((row[1], 1, row[0], "trade", row))
    events.sort(key=lambda e: (e[0], e[1], e[2]))

    cash = 0.0
    for _, _, _, kind, row in events:
        if kind == "cash":
            cash += float(row[3]) if row[2] == "in" else -float(row[3])
            continue
        _, _, _, side, qty, price, fee, tax = row
        price = float(price or 0)
        # A bad record once stored the stock code (513310) as the price,
        # inflating cash by 51M. Ignore implausible prices at the source.
        if price <= 0 or price > 10000:
            continue
        cost = float(fee or 0) + float(tax or 0)
        if side == "buy":
            cash -= float(qty) * float(price) + cost
        else:
            cash += float(qty) * float(price) - cost
    return round(cash, 2)
