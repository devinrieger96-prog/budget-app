"""Investments: what's held in investment accounts, priced from the market.

* A trade is a buy or a sell of a stock, ETF or fund in an investment account: how many shares, at what price, on
  what day. A buy can come out of the account's cash (a transaction is added to the account for it) and a sale can
  put the money back in.
* An investment account is then worth its cash (its transactions, as before) plus what its shares are worth today.
* Prices come from Yahoo Finance (no key needed): today's price every 15 minutes, and the daily closes since the
  first trade, for the performance charts. Splits are followed. Shares priced in another currency are converted
  to the budget's currency at that day's rate. Something Yahoo doesn't know (a GIC, a work pension fund) can
  have its price typed in instead.
"""
import bisect
import datetime as dt
import logging
import os
import threading
import time
import urllib.parse

import requests

from db import connect, now_iso

log = logging.getLogger("budget.invest")

REFRESH_MINUTES = int(os.environ.get("PRICE_REFRESH_MINUTES", "15") or 15)
HOSTS = ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com")
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/131.0 Safari/537.36", "Accept": "application/json"}
# Exchanges that quote in the small unit (pence, cents).
SUBUNITS = {"GBp": ("GBP", 100), "GBX": ("GBP", 100), "ZAc": ("ZAR", 100), "ILA": ("ILS", 100)}

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,                  -- as Yahoo writes it: AAPL, XEQT.TO, VFV.TO
    date TEXT NOT NULL,                    -- YYYY-MM-DD
    shares REAL NOT NULL,                  -- positive: bought, negative: sold
    price REAL NOT NULL,                   -- per share, in the security's own currency
    fees REAL NOT NULL DEFAULT 0,          -- in the security's currency
    rate REAL NOT NULL DEFAULT 1,          -- the security's currency -> the budget's, on the day
    tx_id INTEGER,                         -- the cash transaction it made in the account, if any
    notes TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trades_acct ON trades (account_id, date);
-- Market data, shared by every budget (it's public).
CREATE TABLE IF NOT EXISTS securities (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT '',
    exchange TEXT NOT NULL DEFAULT '',
    price REAL,                            -- the latest price
    prev_close REAL,                       -- yesterday's close, for today's change
    price_at TEXT,
    history_from TEXT,                     -- daily closes are kept from this day
    error TEXT,                            -- why the last look-up failed
    checked_at TEXT
);
CREATE TABLE IF NOT EXISTS prices (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    close REAL NOT NULL,
    PRIMARY KEY (symbol, date)
);
CREATE TABLE IF NOT EXISTS splits (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    ratio REAL NOT NULL,                   -- 4.0 for a 4-for-1
    PRIMARY KEY (symbol, date)
);
-- Prices typed in for something the market doesn't know. Private to the budget.
CREATE TABLE IF NOT EXISTS manual_prices (
    budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    price REAL NOT NULL,
    PRIMARY KEY (budget_id, symbol, date)
);
"""


def init(conn):
    conn.executescript(SCHEMA)


def clean_symbol(s):
    s = "".join(ch for ch in str(s or "").strip().upper() if ch.isalnum() or ch in ".-=^:")
    return s[:24]


def fx_symbol(frm, to):
    return "%s%s=X" % (frm, to)


# ---------- Yahoo ----------

def _get(path, params):
    last = None
    for host in HOSTS:
        try:
            r = requests.get(host + path, params=params, headers=HEADERS, timeout=12)
            if r.status_code == 404:
                return r.json() if r.headers.get("content-type", "").startswith("application/json") else None
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            last = e
    raise RuntimeError("Couldn't reach Yahoo Finance (%s)" % last)


def search(q):
    """Symbols for what someone typed: [{symbol, name, exchange, type}]."""
    q = (q or "").strip()
    if len(q) < 1:
        return []
    data = _get("/v1/finance/search", {"q": q, "quotesCount": 8, "newsCount": 0, "listsCount": 0})
    out = []
    for x in (data or {}).get("quotes") or []:
        if not x.get("symbol") or x.get("quoteType") not in ("EQUITY", "ETF", "MUTUALFUND", "INDEX", "CRYPTOCURRENCY"):
            continue
        out.append({"symbol": x["symbol"], "name": x.get("longname") or x.get("shortname") or "",
                    "exchange": x.get("exchDisp") or x.get("exchange") or "", "type": x.get("typeDisp") or ""})
    return out


def _chart(symbol, start=None):
    params = {"interval": "1d", "events": "split", "includePrePost": "false"}
    if start:
        params["period1"] = int(time.mktime((start - dt.timedelta(days=7)).timetuple()))
        params["period2"] = int(time.time()) + 86400
    else:
        params["range"] = "5d"
    data = _get("/v8/finance/chart/" + urllib.parse.quote(symbol, safe=""), params)
    chart = (data or {}).get("chart") or {}
    res = chart.get("result")
    if not res:
        err = (chart.get("error") or {}).get("description") or "not found"
        raise LookupError(err)
    return res[0]


def refresh(conn, symbol, need_from=None):
    """Look a symbol up and keep its price and daily closes. need_from: the earliest day the charts need."""
    row = conn.execute("SELECT * FROM securities WHERE symbol = ?", (symbol,)).fetchone()
    if row is None:
        conn.execute("INSERT OR IGNORE INTO securities (symbol) VALUES (?)", (symbol,))
        row = conn.execute("SELECT * FROM securities WHERE symbol = ?", (symbol,)).fetchone()
    have_from = row["history_from"]
    last = conn.execute("SELECT MAX(date) FROM prices WHERE symbol = ?", (symbol,)).fetchone()[0]
    start = None
    if need_from and (not have_from or need_from < have_from):
        start = dt.date.fromisoformat(need_from)
    elif last:
        start = dt.date.fromisoformat(last) - dt.timedelta(days=5)
    elif need_from:
        start = dt.date.fromisoformat(need_from)
    try:
        res = _chart(symbol, start)
    except LookupError as e:
        conn.execute("UPDATE securities SET error = ?, checked_at = ? WHERE symbol = ?", (str(e)[:200], now_iso(), symbol))
        return False
    meta = res.get("meta") or {}
    cur, div = meta.get("currency") or "", 1
    if cur in SUBUNITS:
        cur, div = SUBUNITS[cur]
    off = int(meta.get("gmtoffset") or 0)
    stamps = res.get("timestamp") or []
    closes = (((res.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
    rows = []
    for ts, c in zip(stamps, closes):
        if c is None:
            continue
        rows.append((symbol, dt.datetime.utcfromtimestamp(ts + off).date().isoformat(), c / div))
    conn.executemany("INSERT OR REPLACE INTO prices (symbol, date, close) VALUES (?,?,?)", rows)
    for sp in ((res.get("events") or {}).get("splits") or {}).values():
        num, den = sp.get("numerator") or 0, sp.get("denominator") or 0
        if num and den:
            conn.execute("INSERT OR REPLACE INTO splits (symbol, date, ratio) VALUES (?,?,?)",
                         (symbol, dt.datetime.utcfromtimestamp(sp["date"] + off).date().isoformat(), num / den))
    price = meta.get("regularMarketPrice")
    price = price / div if price is not None else (rows[-1][2] if rows else None)
    mt = meta.get("regularMarketTime")
    market_day = dt.datetime.utcfromtimestamp(mt + off).date().isoformat() if mt else (rows[-1][1] if rows else "")
    before = [r[2] for r in rows if r[1] < market_day]
    prev = before[-1] if before else ((meta.get("chartPreviousClose") or 0) / div or None)
    new_from = have_from
    if start and (not have_from or start.isoformat() < have_from):
        new_from = (start - dt.timedelta(days=7)).isoformat()
    if not new_from and rows:
        new_from = rows[0][1]
    conn.execute("UPDATE securities SET name = COALESCE(NULLIF(?, ''), name), currency = ?, exchange = ?, price = ?, "
                 "prev_close = ?, price_at = ?, history_from = ?, error = NULL, checked_at = ? WHERE symbol = ?",
                 (meta.get("longName") or meta.get("shortName") or "", cur, meta.get("fullExchangeName") or
                  meta.get("exchangeName") or "", price, prev, now_iso(), new_from, now_iso(), symbol))
    return True


def needed(conn):
    """{symbol: earliest day needed} for every symbol in a trade, and the exchange rates they need."""
    want = {}
    for r in conn.execute("SELECT t.symbol, MIN(t.date) AS d, b.currency FROM trades t JOIN budgets b ON b.id = t.budget_id "
                          "GROUP BY t.symbol, b.currency"):
        want[r["symbol"]] = min(want.get(r["symbol"], r["d"]), r["d"])
        sec = conn.execute("SELECT currency FROM securities WHERE symbol = ?", (r["symbol"],)).fetchone()
        if sec and sec["currency"] and sec["currency"] != r["currency"]:
            fx = fx_symbol(sec["currency"], r["currency"])
            want[fx] = min(want.get(fx, r["d"]), r["d"])
    return want


def refresh_all(conn, force=False):
    """Every symbol anyone holds, then the exchange rates (they depend on the currencies just looked up)."""
    done = set()
    for _ in range(2):
        for sym, start in needed(conn).items():
            if sym in done:
                continue
            row = conn.execute("SELECT checked_at, error FROM securities WHERE symbol = ?", (sym,)).fetchone()
            if not force and row and row["checked_at"] and row["error"] and \
                    row["checked_at"] > (dt.datetime.utcnow() - dt.timedelta(hours=6)).isoformat():
                done.add(sym)
                continue   # not found a little while ago: don't keep asking
            try:
                refresh(conn, sym, start)
            except Exception as e:
                log.warning("couldn't price %s: %s", sym, e)
            done.add(sym)
            conn.commit()


def ensure(conn, symbol, date, budget_currency):
    """Right after a trade is saved: price it (and its exchange rate) now, so the page shows it straight away."""
    try:
        sec = conn.execute("SELECT history_from, currency FROM securities WHERE symbol = ?", (symbol,)).fetchone()
        if not sec or not sec["history_from"] or date < sec["history_from"] or not sec["currency"]:
            refresh(conn, symbol, date)
        sec = conn.execute("SELECT currency FROM securities WHERE symbol = ?", (symbol,)).fetchone()
        if sec and sec["currency"] and sec["currency"] != budget_currency:
            fx = fx_symbol(sec["currency"], budget_currency)
            f = conn.execute("SELECT history_from FROM securities WHERE symbol = ?", (fx,)).fetchone()
            if not f or not f["history_from"] or date < f["history_from"]:
                refresh(conn, fx, date)
    except Exception as e:
        log.warning("couldn't price %s: %s", symbol, e)


def quote_on(conn, symbol, date):
    """For the trade form: the security's name, currency and closing price on a day (looking it up if needed)."""
    sec = conn.execute("SELECT * FROM securities WHERE symbol = ?", (symbol,)).fetchone()
    if not sec or not sec["history_from"] or date < sec["history_from"] or not sec["checked_at"] or \
            sec["checked_at"] < (dt.datetime.utcnow() - dt.timedelta(minutes=REFRESH_MINUTES)).isoformat():
        if not refresh(conn, symbol, date):
            conn.commit()
            return None
        conn.commit()
        sec = conn.execute("SELECT * FROM securities WHERE symbol = ?", (symbol,)).fetchone()
    p = conn.execute("SELECT close FROM prices WHERE symbol = ? AND date <= ? ORDER BY date DESC LIMIT 1",
                     (symbol, date)).fetchone()
    price = sec["price"] if date >= dt.date.today().isoformat() else (p["close"] if p else None)
    # A price on that day is in that day's shares: undo splits since.
    for s in conn.execute("SELECT ratio FROM splits WHERE symbol = ? AND date > ?", (symbol, date)):
        if price:
            price *= s["ratio"]
    return {"symbol": symbol, "name": sec["name"], "currency": sec["currency"], "exchange": sec["exchange"],
            "price": round(price, 4) if price else None}


# ---------- prices as of a day ----------

class Prices:
    """Every price a budget's holdings need, loaded once: close(symbol, day) and rate(currency, day)."""

    def __init__(self, conn, bid, symbols, currency):
        self.currency = currency
        self.secs = {r["symbol"]: dict(r) for r in conn.execute(
            "SELECT * FROM securities WHERE symbol IN (%s)" % ",".join("?" * len(symbols)), list(symbols))} if symbols else {}
        want = set(symbols)
        for s in self.secs.values():
            if s["currency"] and s["currency"] != currency:
                want.add(fx_symbol(s["currency"], currency))
        for s in conn.execute("SELECT * FROM securities WHERE symbol IN (%s)" % ",".join("?" * len(want)), list(want)) if want else []:
            self.secs[s["symbol"]] = dict(s)
        self.series = {}
        for sym in want:
            rows = conn.execute("SELECT date, close FROM prices WHERE symbol = ? ORDER BY date", (sym,)).fetchall()
            if rows:
                self.series[sym] = ([r[0] for r in rows], [r[1] for r in rows])
        self.manual = {}
        for r in conn.execute("SELECT symbol, date, price FROM manual_prices WHERE budget_id = ? ORDER BY date", (bid,)):
            d, v = self.manual.setdefault(r["symbol"], ([], []))
            d.append(r["date"])
            v.append(r["price"])
        self.split_list = {}
        for r in conn.execute("SELECT symbol, date, ratio FROM splits ORDER BY date"):
            self.split_list.setdefault(r["symbol"], []).append((r["date"], r["ratio"]))
        self.today = dt.date.today().isoformat()

    @staticmethod
    def _at(series, day):
        if not series:
            return None
        i = bisect.bisect_right(series[0], day) - 1
        return series[1][i] if i >= 0 else None

    def is_manual(self, sym):
        return sym in self.manual or not self.series.get(sym)

    def close(self, sym, day):
        """The price of one share (today's shares) on a day, in the security's currency."""
        if sym in self.manual:
            v = self._at(self.manual[sym], day)
            if v is not None:
                return v
        sec = self.secs.get(sym)
        if day >= self.today and sec and sec.get("price") and not sec.get("error"):
            return sec["price"]
        return self._at(self.series.get(sym), day)

    def currency_of(self, sym):
        sec = self.secs.get(sym)
        return (sec or {}).get("currency") or self.currency

    def rate(self, cur, day):
        if not cur or cur == self.currency:
            return 1.0
        fx = fx_symbol(cur, self.currency)
        if day >= self.today and self.secs.get(fx, {}).get("price"):
            return self.secs[fx]["price"]
        v = self._at(self.series.get(fx), day)
        if v is None and self.series.get(fx):
            v = self.series[fx][1][0]
        return v if v else 1.0

    def split_factor(self, sym, after):
        """Shares bought on `after` are this many of today's shares."""
        f = 1.0
        for d, r in self.split_list.get(sym, []):
            if d > after:
                f *= r
        return f


def load_trades(conn, bid, account_ids=None):
    q = "SELECT * FROM trades WHERE budget_id = ?"
    args = [bid]
    if account_ids is not None:
        if not account_ids:
            return []
        q += " AND account_id IN (%s)" % ",".join("?" * len(account_ids))
        args += list(account_ids)
    return [dict(r) for r in conn.execute(q + " ORDER BY date, id", args)]


def positions(trades, P, upto=None):
    """{(account_id, symbol): {shares, cost (budget currency), cost_native, realized}} after the trades up to a day.
    Shares are in today's shares (splits applied). Cost is the average cost of what's still held."""
    pos = {}
    for t in trades:
        if upto and t["date"] > upto:
            break
        k = (t["account_id"], t["symbol"])
        p = pos.setdefault(k, {"shares": 0.0, "cost": 0.0, "cost_native": 0.0, "realized": 0.0, "first": t["date"]})
        f = P.split_factor(t["symbol"], t["date"]) if P else 1.0
        sh = t["shares"] * f
        if sh > 0:
            p["shares"] += sh
            p["cost_native"] += t["shares"] * t["price"] + t["fees"]
            p["cost"] += (t["shares"] * t["price"] + t["fees"]) * t["rate"]
        elif sh < 0 and p["shares"] > 1e-9:
            part = min(1.0, -sh / p["shares"])
            gone, gone_native = p["cost"] * part, p["cost_native"] * part
            proceeds = (-t["shares"] * t["price"] - t["fees"]) * t["rate"]
            p["realized"] += proceeds - gone
            p["cost"] -= gone
            p["cost_native"] -= gone_native
            p["shares"] += sh
            if p["shares"] < 1e-9:
                p["shares"], p["cost"], p["cost_native"] = 0.0, 0.0, 0.0
    return pos


def holdings(conn, bid, currency, account_ids=None):
    """What's held now, per account: {account_id: {"rows": [...], "value", "cost", "day"}} (cents)."""
    trades = load_trades(conn, bid, account_ids)
    syms = {t["symbol"] for t in trades}
    P = Prices(conn, bid, syms, currency)
    pos = positions(trades, P)
    today = P.today
    yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    last_trade = {}
    for t in trades:
        last_trade[(t["account_id"], t["symbol"])] = t
    out = {}
    for (aid, sym), p in pos.items():
        acc = out.setdefault(aid, {"rows": [], "value": 0, "cost": 0, "day": 0, "realized": 0})
        acc["realized"] += int(round(p["realized"] * 100))
        if p["shares"] <= 1e-9:
            continue
        sec = P.secs.get(sym) or {}
        cur = P.currency_of(sym)
        price = P.close(sym, today)
        priced = price is not None
        if not priced:   # nothing known: what was last paid
            lt = last_trade[(aid, sym)]
            price = lt["price"] / P.split_factor(sym, lt["date"])
        rate = P.rate(cur, today)
        value = p["shares"] * price * rate
        prev = None
        if sym in P.manual:
            prev = P._at(P.manual[sym], yesterday)
        elif sec.get("prev_close") and not sec.get("error"):
            prev = sec["prev_close"]
        day = p["shares"] * (price - prev) * rate if prev else 0.0
        cost = p["cost"]
        acc["rows"].append({
            "account_id": aid, "symbol": sym, "name": sec.get("name") or "", "currency": cur, "shares": p["shares"],
            "price": price, "priced": priced, "manual": sym in P.manual, "error": sec.get("error"),
            "price_at": sec.get("price_at"), "avg": p["cost_native"] / p["shares"] if p["shares"] else 0,
            "value": int(round(value * 100)), "cost": int(round(cost * 100)), "day": int(round(day * 100)),
            "day_pct": ((price - prev) / prev * 100) if prev else None,
            "gain": int(round((value - cost) * 100)), "gain_pct": ((value - cost) / cost * 100) if cost else None,
            "foreign": cur != currency})
        acc["value"] += int(round(value * 100))
        acc["cost"] += int(round(cost * 100))
        acc["day"] += int(round(day * 100))
    for acc in out.values():
        acc["rows"].sort(key=lambda r: -r["value"])
        for r in acc["rows"]:
            r["weight"] = (r["value"] / acc["value"] * 100) if acc["value"] else 0
    return out


def values_on(conn, bid, currency, days):
    """{day: {account_id: cents}}: what each account's shares were worth at the end of each day."""
    trades = load_trades(conn, bid)
    if not trades:
        return {d: {} for d in days}
    P = Prices(conn, bid, {t["symbol"] for t in trades}, currency)
    out = {}
    for d in days:
        vals = {}
        for (aid, sym), p in positions(trades, P, d).items():
            if p["shares"] <= 1e-9:
                continue
            price = P.close(sym, d)
            if price is None:
                vals[aid] = vals.get(aid, 0) + int(round(p["cost"] * 100))
                continue
            vals[aid] = vals.get(aid, 0) + int(round(p["shares"] * price * P.rate(P.currency_of(sym), d) * 100))
        out[d] = vals
    return out


RANGES = [("1m", "1M"), ("3m", "3M"), ("6m", "6M"), ("ytd", "YTD"), ("1y", "1Y"), ("5y", "5Y"), ("all", "All")]


def range_start(key, first):
    today = dt.date.today()
    if key == "all":
        return first
    if key == "ytd":
        start = dt.date(today.year, 1, 1)
    else:
        n = int(key[:-1])
        start = today - dt.timedelta(days=30 * n if key.endswith("m") else 365 * n)
    return max(start, first)


def performance(conn, bid, currency, account_ids, key):
    """Points for the chart: [{date, value, cost}] in cents. value = cash + shares at market;
    cost = cash + what the shares cost. The gap between the two lines is the gain."""
    trades = load_trades(conn, bid, account_ids)
    txs = conn.execute("SELECT date, amount FROM transactions WHERE parent_id IS NULL AND account_id IN (%s) "
                       "ORDER BY date" % ",".join("?" * len(account_ids)), list(account_ids)).fetchall() if account_ids else []
    firsts = [t["date"] for t in trades[:1]] + [txs[0]["date"] if txs else None]
    firsts = [f for f in firsts if f]
    today = dt.date.today()
    if not firsts:
        return []
    first = dt.date.fromisoformat(min(firsts))
    start = range_start(key, first)
    span = (today - start).days
    step = 1 if span <= 400 else 7 if span <= 2000 else 30
    days = []
    d = start
    while d < today:
        days.append(d.isoformat())
        d += dt.timedelta(days=step)
    days.append(today.isoformat())
    P = Prices(conn, bid, {t["symbol"] for t in trades}, currency)
    cash_dates = [r["date"] for r in txs]
    cash_cum = []
    run = 0
    for r in txs:
        run += r["amount"]
        cash_cum.append(run)
    out = []
    for day in days:
        i = bisect.bisect_right(cash_dates, day) - 1
        cash = cash_cum[i] if i >= 0 else 0
        val, cost = 0.0, 0.0
        for (aid, sym), p in positions(trades, P, day).items():
            if p["shares"] <= 1e-9:
                continue
            price = P.close(sym, day)
            cost += p["cost"]
            val += p["shares"] * price * P.rate(P.currency_of(sym), day) if price is not None else p["cost"]
        out.append({"date": day, "value": cash + int(round(val * 100)), "cost": cash + int(round(cost * 100))})
    return out


# ---------- saving a trade ----------

def rate_for(conn, frm, to, day):
    if not frm or frm == to:
        return 1.0
    fx = fx_symbol(frm, to)
    r = conn.execute("SELECT close FROM prices WHERE symbol = ? AND date <= ? ORDER BY date DESC LIMIT 1", (fx, day)).fetchone()
    if r:
        return r[0]
    r = conn.execute("SELECT price FROM securities WHERE symbol = ?", (fx,)).fetchone()
    return r[0] if r and r[0] else 1.0


def describe(t, currency_sym=""):
    n = ("%f" % abs(t["shares"])).rstrip("0").rstrip(".")
    return "%s %s %s at %s%s" % ("Bought" if t["shares"] > 0 else "Sold", n, "share" if n == "1" else "shares",
                                 currency_sym, "{:,.2f}".format(t["price"]))


# ---------- the background refresh ----------

def _loop():
    time.sleep(20)
    while True:
        conn = connect()
        try:
            refresh_all(conn)
        except Exception:
            log.exception("couldn't refresh prices")
        finally:
            conn.close()
        time.sleep(REFRESH_MINUTES * 60)


def start():
    if os.environ.get("NO_WORKER") or os.environ.get("NO_PRICES"):
        return
    threading.Thread(target=_loop, name="prices", daemon=True).start()
