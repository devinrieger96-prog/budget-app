"""Looking ahead and looking for patterns: what the chequing balance will do over the next 60 days, how to pay off
debt, which charges repeat (subscriptions), and costs shared with a partner.

Amounts are whole cents, negative is money out (the same as everywhere else)."""
import datetime as dt
import re
import statistics

import engine
import money
from db import now_iso

FORECAST_DAYS = 60
CASH_KINDS = ("checking", "cash")


# ---------- costs shared with a partner ----------
#
# A partner has their own category ("Neil's half"). When a cost is split with them, their share of it goes to that
# category, and when they pay you back the money coming in goes there too. So the category's running total is what
# they owe you: this is the "Neil's half" category people make by hand in Actual or YNAB, kept for you. The category
# carries a negative balance from month to month (it's money you're owed, not overspending), so it doesn't come off
# To Budget.

def people(conn, bid):
    """Everyone you share costs with, each with what they owe you now (positive) or you owe them (negative)."""
    out = []
    for p in conn.execute("SELECT p.*, c.name AS category_name FROM people p JOIN categories c ON c.id = p.category_id "
                          "WHERE p.budget_id = ? ORDER BY p.name COLLATE NOCASE", (bid,)).fetchall():
        out.append(dict(p, balance=person_balance(conn, p)))
    return out


def person_balance(conn, p):
    since = p["since"] or "0000-00-00"
    s = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE budget_id = ? AND category_id = ? "
                     "AND is_parent = 0 AND date >= ?", (p["budget_id"], p["category_id"], since)).fetchone()[0]
    return -s


def person_ledger(conn, p, limit=400):
    """Each cost shared and each payment, newest first, with what was owed after it."""
    since = p["since"] or "0000-00-00"
    rows = conn.execute(
        "SELECT t.id, t.date, t.amount, t.notes, t.parent_id, t.account_id, a.name AS account_name, "
        "COALESCE(pp.name, t.imported_payee, par.imported_payee) AS payee, COALESCE(par.amount, t.amount) AS total, "
        "COALESCE(par.notes, t.notes) AS tnotes FROM transactions t JOIN accounts a ON a.id = t.account_id "
        "LEFT JOIN transactions par ON par.id = t.parent_id LEFT JOIN payees pp ON pp.id = t.payee_id "
        "WHERE t.budget_id = ? AND t.category_id = ? AND t.is_parent = 0 AND t.date >= ? ORDER BY t.date, t.id",
        (p["budget_id"], p["category_id"], since)).fetchall()
    run, out = 0, []
    for r in rows:
        run -= r["amount"]
        out.append(dict(r, owed=run, open_id=r["parent_id"] or r["id"],
                        kind="paid" if r["amount"] > 0 else "shared"))
    out.reverse()
    return out[:limit]


def person_categories(conn, bid):
    """{category id: person name}"""
    return {r["category_id"]: r["name"] for r in conn.execute("SELECT category_id, name FROM people WHERE budget_id = ?",
                                                               (bid,))}


def add_person(conn, bid, name, share=50, category_id=None, since=None):
    """A new partner. With category_id, an existing category (like "Neil's half") becomes theirs, history and all."""
    if not category_id:
        g = conn.execute("SELECT id FROM groups WHERE budget_id = ? AND is_income = 0 AND name = 'Shared costs'",
                         (bid,)).fetchone()
        gid = g["id"] if g else conn.execute(
            "INSERT INTO groups (budget_id, name, position) VALUES (?, 'Shared costs', "
            "(SELECT COALESCE(MAX(position), 0) + 1 FROM groups WHERE budget_id = ? AND is_income = 0))",
            (bid, bid)).lastrowid
        category_id = conn.execute("INSERT INTO categories (budget_id, group_id, name, note) VALUES (?,?,?,?)",
                                   (bid, gid, "%s's half" % name, "What %s owes you for shared costs." % name)).lastrowid
    conn.execute("UPDATE categories SET carry_negative = 1, goal_type = '' WHERE id = ?", (category_id,))
    return conn.execute("INSERT INTO people (budget_id, name, category_id, share, since, created_at) VALUES (?,?,?,?,?,?)",
                        (bid, name, category_id, max(1, min(99, share)), since, now_iso())).lastrowid


def their_part(total, share):
    """A partner's part of a cost: share percent of it, rounded to the cent (the odd cent stays with you)."""
    return int(abs(total) * share // 100) * (1 if total >= 0 else -1)


def share_tx(conn, bid, tid, person, theirs=None):
    """Split an existing transaction with a partner: their part goes to their category, the rest keeps its category.
    Returns False for transfers, splits and transactions already shared."""
    t = conn.execute("SELECT * FROM transactions WHERE id = ? AND budget_id = ?", (tid, bid)).fetchone()
    if not t or t["parent_id"] or t["is_parent"] or t["transfer_id"] or t["category_id"] == person["category_id"]:
        return False
    theirs = their_part(t["amount"], person["share"]) if theirs is None else theirs
    if not theirs or abs(theirs) >= abs(t["amount"]):
        return False
    conn.execute("UPDATE transactions SET is_parent = 1, category_id = NULL WHERE id = ?", (tid,))
    for amt, cat in ((t["amount"] - theirs, t["category_id"]), (theirs, person["category_id"])):
        conn.execute("INSERT INTO transactions (budget_id, account_id, date, amount, payee_id, category_id, notes, "
                     "cleared, reconciled, parent_id, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (bid, t["account_id"], t["date"], amt, t["payee_id"], cat, "", t["cleared"], t["reconciled"],
                      tid, t["created_by"], now_iso()))
    return True


# ---------- the next 60 days ----------

def forecast_accounts(conn, bid, accounts):
    """The accounts the forecast follows: the ones picked in the forecast's settings, or chequing and cash."""
    row = conn.execute("SELECT forecast_accounts FROM budgets WHERE id = ?", (bid,)).fetchone()
    open_ids = {a["id"] for a in accounts if not a["closed"]}
    picked = {int(x) for x in (row["forecast_accounts"] or "").split(",") if x.isdigit()} & open_ids
    if picked:
        return picked
    ids = {a["id"] for a in accounts if not a["closed"] and a["on_budget"] and a["kind"] in CASH_KINDS}
    return ids or {a["id"] for a in accounts if not a["closed"] and a["on_budget"] and a["kind"] != "credit"}


def _occurrences(start, freq, first, last):
    d, out = start, []
    while d and d <= last and len(out) < 400:
        out.append(max(d, first))
        d = engine.next_date(d, freq)
    return out


def forecast(conn, bid, accounts, today=None, days=FORECAST_DAYS, with_found=True):
    """Day by day balance of the followed accounts over the next `days` days, from bills and paycheques (and, with
    with_found, repeating charges Budget found that aren't bills yet).
    Returns {"start", "points": [{date, balance}], "events": [...], "low": {date, balance}, "account_ids"}."""
    today = today or dt.date.today()
    last = today + dt.timedelta(days=days)
    ids = forecast_accounts(conn, bid, accounts)
    start = sum(a["balance"] for a in accounts if a["id"] in ids)
    events = []
    for s in conn.execute("SELECT s.*, p.transfer_account_id FROM schedules s LEFT JOIN payees p ON p.id = s.payee_id "
                          "WHERE s.budget_id = ?", (bid,)).fetchall():
        frm, to = s["account_id"], s["transfer_account_id"]
        if to:   # a transfer: only counts if money crosses in or out of the followed accounts
            if (frm in ids) == (to in ids):
                continue
            amt = s["amount"] if frm in ids else -s["amount"]
        elif frm in ids:
            amt = s["amount"]
        else:
            continue
        nd = money.parse_date(s["next_date"])
        for d in _occurrences(nd, s["frequency"], today, last):
            events.append({"date": d, "name": s["name"], "amount": amt, "kind": "bill", "overdue": d == today and nd < today})
    if with_found:
        for sub in subscriptions(conn, bid, today=today):
            if sub["bill"] or sub["stopped"] or sub["account_id"] not in ids:
                continue
            for d in _occurrences(sub["next"], sub["freq"], today + dt.timedelta(days=1), last):
                events.append({"date": d, "name": sub["name"], "amount": sub["amount"], "kind": "found", "overdue": False})
    events.sort(key=lambda e: (e["date"], -e["amount"]))
    bal, points, i = start, [], 0
    low = {"date": today, "balance": start}
    for n in range(days + 1):
        d = today + dt.timedelta(days=n)
        while i < len(events) and events[i]["date"] == d:
            bal += events[i]["amount"]
            events[i]["balance"] = bal
            i += 1
        points.append({"date": d, "balance": bal})
        if bal < low["balance"]:
            low = {"date": d, "balance": bal}
    return {"start": start, "points": points, "events": events, "low": low, "account_ids": ids, "end": bal}


def low_balance_warning(conn, bid, accounts, today=None):
    """(first date the balance goes under the warning level, that balance, level) in the next 60 days, or None."""
    row = conn.execute("SELECT low_balance FROM budgets WHERE id = ?", (bid,)).fetchone()
    level = row["low_balance"] if row else 0
    if not any(1 for _ in conn.execute("SELECT 1 FROM schedules WHERE budget_id = ? LIMIT 1", (bid,))):
        return None
    f = forecast(conn, bid, accounts, today=today)
    for p in f["points"]:
        if p["balance"] < level:
            return p["date"], p["balance"], level, f["low"]
    return None


# ---------- repeating charges ----------

CADENCES = [  # (frequency, typical days apart, lowest, highest, per year)
    ("weekly", 7, 6, 8, 52),
    ("biweekly", 14, 12, 16, 26),
    ("monthly", 30, 26, 35, 12),
    ("quarterly", 91, 83, 98, 4),
    ("yearly", 365, 350, 380, 1),
]


def _norm(text):
    """Bank descriptions carry dates and reference numbers: keep the words."""
    t = re.sub(r"[^a-z ]+", " ", (text or "").lower())
    return " ".join(w for w in t.split() if len(w) > 1)[:40]


def subscriptions(conn, bid, today=None, include_dismissed=False):
    """Charges that come round on a schedule (streaming, phone, gym, insurance), found from the last 13 months.
    Each: name, freq, amount (latest, negative), yearly cost, last and next dates, a price change if there was one,
    whether it's already a bill, and whether it seems to have stopped."""
    today = today or dt.date.today()
    since = (today - dt.timedelta(days=400)).isoformat()
    rows = conn.execute(
        "SELECT t.id, t.date, t.amount, t.payee_id, t.account_id, t.imported_payee, p.name AS payee, "
        "COALESCE(t.category_id, (SELECT k.category_id FROM transactions k WHERE k.parent_id = t.id "
        "ORDER BY ABS(k.amount) DESC LIMIT 1)) AS category_id FROM transactions t "
        "LEFT JOIN payees p ON p.id = t.payee_id WHERE t.budget_id = ? AND t.parent_id IS NULL AND t.amount < 0 "
        "AND t.transfer_id IS NULL AND t.date >= ? AND t.date <= ? AND COALESCE(p.name, '') != 'Starting balance' "
        "ORDER BY t.date", (bid, since, today.isoformat())).fetchall()
    groups = {}
    for r in rows:
        key = "p:%d" % r["payee_id"] if r["payee_id"] else ("i:" + _norm(r["imported_payee"]) if _norm(r["imported_payee"]) else None)
        if key:
            groups.setdefault(key, []).append(r)
    dismissed = {r["key"] for r in conn.execute("SELECT key FROM sub_dismissed WHERE budget_id = ?", (bid,))}
    bills = {r["payee_id"] for r in conn.execute("SELECT payee_id FROM schedules WHERE budget_id = ? AND payee_id IS NOT NULL",
                                                 (bid,))}
    cats = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM categories WHERE budget_id = ?", (bid,))}
    out = []
    for key, txs in groups.items():
        if key in dismissed and not include_dismissed:
            continue
        found = _cadence(txs)
        if not found:
            continue
        freq, typical, per_year, used = found
        last = used[-1]
        amounts = [r["amount"] for r in used]
        change = None
        for prev in reversed(used[:-1]):
            if prev["amount"] != last["amount"]:
                # Only a change if it stuck: the charge before the new price had been steady.
                change = {"from": prev["amount"], "to": last["amount"], "date": last["date"],
                          "up": abs(last["amount"]) > abs(prev["amount"])}
                break
        last_date = money.parse_date(last["date"])
        nxt = last_date
        while nxt and nxt <= today:
            nxt = engine.next_date(nxt, freq)
        stopped = (today - last_date).days > typical * 1.6 + 5
        name = last["payee"] or (last["imported_payee"] or "").strip()[:60] or "Unknown"
        out.append({
            "key": key, "name": name, "freq": freq, "freq_label": engine.FREQ_LABELS[freq], "amount": last["amount"],
            "yearly": -last["amount"] * per_year, "monthly": -last["amount"] * per_year // 12, "count": len(used),
            "first": used[0]["date"], "last": last["date"], "next": nxt, "change": change, "stopped": stopped,
            "bill": bool(last["payee_id"] and last["payee_id"] in bills), "payee_id": last["payee_id"],
            "account_id": last["account_id"], "category_id": last["category_id"],
            "category": cats.get(last["category_id"], ""), "dismissed": key in dismissed,
            "varies": len(set(amounts[-3:] if change else amounts)) > 1,
        })
    out.sort(key=lambda s: (s["stopped"], -s["yearly"]))
    return out


def _cadence(txs):
    """(frequency, days apart, per year, the charges that follow it) when the charges come round regularly at a
    steady-ish price, else None. Variable spending at one store (groceries) doesn't."""
    if len(txs) < 2:
        return None
    for freq, typical, lo, hi, per_year in CADENCES:
        # Walk back from the newest charge, keeping the ones a period apart (a refund or extra charge in between
        # doesn't break the chain).
        chain = [txs[-1]]
        for r in reversed(txs[:-1]):
            gap = (money.parse_date(chain[-1]["date"]) - money.parse_date(r["date"])).days
            if lo <= gap <= hi:
                chain.append(r)
            elif gap > hi:
                break
        chain.reverse()
        need = 2 if freq in ("quarterly", "yearly") else 3
        if len(chain) < need:
            continue
        # Most of the charges in that time are part of the chain (not a store you shop at every few days).
        first = chain[0]["date"]
        within = [r for r in txs if r["date"] >= first]
        if len(chain) < 0.75 * len(within):
            continue
        amts = [abs(r["amount"]) for r in chain]
        med = statistics.median(amts)
        if med <= 0 or sum(1 for a in amts if abs(a - med) <= med * 0.2) < len(amts) * 2 / 3:
            continue
        if freq == "yearly" and len(chain) == 2 and abs(amts[0] - amts[1]) > med * 0.25:
            continue
        return freq, typical, per_year, chain
    return None


# ---------- paying off debt ----------

def debts(accounts):
    """Credit cards and loans that have a balance owing, with their rate and minimum payment."""
    out = []
    for a in accounts:
        if a["closed"] or a["kind"] not in ("credit", "loan") or a["balance"] >= 0:
            continue
        owed = -a["balance"]
        guessed = not a.get("min_payment")
        rate = (a.get("apr") or 0) / 10000 / 12
        if a.get("min_payment"):
            minimum = monthly_equivalent(a["min_payment"], a.get("pay_freq") or "monthly")
        elif a["kind"] == "loan":   # a guess: what pays it off in about 5 years
            minimum = int(owed / 60) if not rate else int(owed * rate / (1 - (1 + rate) ** -60))
        else:   # cards: about 2% of the balance plus the interest
            minimum = max(2500, owed * 2 // 100 + int(owed * rate))
        out.append({"id": a["id"], "name": a["name"], "kind": a["kind"], "owed": owed, "apr": a.get("apr") or 0,
                    "min": min(minimum, owed), "min_guessed": guessed})
    return out


def payoff(debt_list, extra, method, start=None):
    """Pay every minimum, put `extra` on one debt at a time and roll each paid-off debt's payment onto the next.
    method: snowball (smallest balance first), avalanche (highest interest first) or minimums (no extra, no rolling).
    Returns {"months", "interest", "paid_off": {id: month index}, "order": [ids], "never": bool, "timeline"}."""
    if method == "snowball":
        order = sorted(debt_list, key=lambda d: (d["owed"], -d["apr"]))
    else:
        order = sorted(debt_list, key=lambda d: (-d["apr"], d["owed"]))
    bal = {d["id"]: d["owed"] for d in debt_list}
    budget = sum(d["min"] for d in debt_list) + (extra if method != "minimums" else 0)
    interest, paid_off, month, timeline = 0, {}, 0, []
    while any(v > 0 for v in bal.values()) and month < 600:
        month += 1
        for d in debt_list:
            if bal[d["id"]] > 0:
                i = round(bal[d["id"]] * d["apr"] / 10000 / 12)
                bal[d["id"]] += i
                interest += i
        left = budget if method != "minimums" else None
        for d in debt_list:   # minimums first
            if bal[d["id"]] > 0:
                pay = min(d["min"], bal[d["id"]])
                bal[d["id"]] -= pay
                if left is not None:
                    left -= pay
        if left:
            for d in order:   # then everything left, one debt at a time
                if left <= 0:
                    break
                if bal[d["id"]] > 0:
                    pay = min(left, bal[d["id"]])
                    bal[d["id"]] -= pay
                    left -= pay
        for d in debt_list:
            if bal[d["id"]] <= 0 and d["id"] not in paid_off:
                paid_off[d["id"]] = month
        timeline.append(sum(max(0, v) for v in bal.values()))
    never = any(v > 0 for v in bal.values())
    return {"months": month, "interest": interest, "paid_off": paid_off, "never": never, "timeline": timeline,
            "order": [d["id"] for d in sorted(debt_list, key=lambda d: paid_off.get(d["id"], 10 ** 6))]}


# ---------- a mortgage (or any loan) ----------

PAY_FREQS = {   # how often a mortgage payment comes out: (label, payments a year)
    "monthly": ("Monthly", 12),
    "biweekly": ("Bi-weekly", 26),
    "accelerated": ("Accelerated bi-weekly", 26),
}


COMPOUNDING = {"semiannual": ("Twice a year (fixed-rate mortgages in Canada)", 2),
               "monthly": ("Monthly (most variable-rate mortgages, and in the US)", 12)}


def compounding_for(account, currency):
    """How many times a year a loan's interest compounds: as set, else twice a year for Canadian dollars (the law
    for fixed-rate mortgages there), else monthly."""
    c = account.get("compounding") or ("semiannual" if currency == "CAD" else "monthly")
    return c if c in COMPOUNDING else "monthly"


def period_rate(apr, periods, comp=None):
    """The interest rate for one payment period. A rate quoted compounded `comp` times a year (semi-annually for a
    Canadian mortgage) is turned into the matching rate for each of the `periods` payments a year."""
    if not comp or comp == periods:
        return apr / 10000 / periods
    return (1 + apr / 10000 / comp) ** (comp / periods) - 1


def payment_to_clear(owed, apr, periods, n, comp=None):
    """The payment that pays off `owed` in `n` payments."""
    if n <= 0:
        return owed
    r = period_rate(apr, periods, comp)
    return int(round(owed / n)) if not r else int(round(owed * r / (1 - (1 + r) ** -n)))


def amortize(owed, apr, payment, extra=0, lump=0, periods=12, limit=720, renewal=None, comp=None):
    """Pay `payment` every period (12 or 26 a year), plus `extra` a month spread over the payments and `lump` now,
    until it's paid. renewal = (payments until it, new rate, new payment or None to keep the payment) changes the
    rate part way. Returns {"months", "interest", "balances", "never", "payments", "renew_payment"}; balances are
    what's owed at the end of each month."""
    bal = max(0, owed - lump)
    per_extra = extra * 12 // periods
    interest, n, by_month = 0, 0, {}
    start = bal
    renew_payment = renew_min = None
    while bal > 0 and n < limit * periods // 12:
        if renewal and n == renewal[0]:
            apr = renewal[1]
            if renewal[2]:
                # The lender resets the payment to finish on the original schedule. Keeping the payment you
                # have (when that's more) pays it off sooner, so extra paid before then still shortens it.
                renew_min = renewal[2](bal, apr)
                payment = renew_payment = max(payment, renew_min)
            start = bal   # the check below starts again from here
        n += 1
        i = round(bal * period_rate(apr, periods, comp))
        interest += i
        bal = bal + i - min(bal + i, payment + per_extra)
        if bal < 100:   # cents left over from rounding the payment
            bal = 0
        by_month[(n * 12 - 1) // periods] = bal
        if n in (periods // 4 + 2, (renewal[0] if renewal else 0) + periods // 4 + 2) and bal >= start:
            return {"months": None, "interest": None, "balances": [], "never": True, "payments": n,
                    "renew_payment": renew_payment, "renew_min": renew_min}   # the payment doesn't cover the interest
    months = max(by_month) + 1 if by_month else 0
    balances = [by_month.get(m) for m in range(months)]
    for m in range(1, months):
        if balances[m] is None:
            balances[m] = balances[m - 1]
    return {"months": months if bal <= 0 else None, "interest": interest, "balances": balances, "never": bal > 0,
            "payments": n, "renew_payment": renew_payment, "renew_min": renew_min}


def monthly_equivalent(payment, freq):
    """What a payment on this schedule comes to as the monthly payment it's based on."""
    if freq == "biweekly":
        return payment * 26 // 12
    if freq == "accelerated":
        return payment * 2
    return payment


def payment_for(monthly, freq):
    """Each payment on this schedule for a mortgage whose monthly payment is `monthly`. Bi-weekly spreads the same
    yearly amount over 26 payments; accelerated bi-weekly pays half the monthly amount 26 times, which comes to one
    extra monthly payment a year."""
    if freq == "biweekly":
        return monthly * 12 // 26
    if freq == "accelerated":
        return monthly // 2
    return monthly


def loan_payments(conn, account_id, today=None):
    """Each payment into a loan account, oldest first: [{"date", "amount", "kind"}]. The ones in the budget (money
    into the account) and the ones typed in as history; kind is "lump" for a lump sum typed in, else "regular"."""
    rows = [dict(r, kind="regular", entered=False) for r in conn.execute(
        "SELECT date, amount FROM transactions WHERE account_id = ? AND parent_id IS NULL AND amount > 0 "
        "AND COALESCE(payee_id, 0) NOT IN (SELECT id FROM payees WHERE name IN ('Starting balance', 'Reconciliation adjustment')) ORDER BY date, id",
        (account_id,))]
    rows += [dict(r, entered=True) for r in conn.execute(
        "SELECT date, amount, kind FROM loan_history WHERE account_id = ? AND kind != 'change' ORDER BY date, id",
        (account_id,))]
    rows.sort(key=lambda r: r["date"])
    return rows


def add_loan_history(conn, bid, account_id, start, end, amount, freq, kind="regular", note=""):
    """Type in past payments: one payment on `start`, or (with `end` and a frequency) every payment from `start` to
    `end`. Returns how many were added."""
    batch = now_iso() + ":%d" % account_id if end and freq else None
    d, n = start, 0
    while d and n < 2000:
        conn.execute("INSERT INTO loan_history (budget_id, account_id, date, amount, kind, batch, note, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?)", (bid, account_id, d.isoformat(), amount, kind, batch, note, now_iso()))
        n += 1
        if not (end and freq):
            break
        d = engine.next_date(d, "biweekly" if freq in ("biweekly", "accelerated") else freq)
        if d > end:
            break
    return n


def payment_changes(conn, account_id):
    """The dates the payment changed (at a renewal, say): [{"date", "amount" (the new payment), "apr" (0 = not
    given)}], oldest first."""
    return [dict(r) for r in conn.execute(
        "SELECT id, date, amount, apr FROM loan_history WHERE account_id = ? AND kind = 'change' ORDER BY date, id",
        (account_id,))]


def _pay_date(start, k, freq):
    """The k-th payment date after a loan starts: a month apart, or 2 weeks apart."""
    if freq in ("biweekly", "accelerated"):
        return start + dt.timedelta(days=14 * k)
    m = money.month_add(start.strftime("%Y-%m"), k)
    y, mo = int(m[:4]), int(m[5:7])
    last = (dt.date(y + mo // 12, mo % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, mo, min(start.day, last))


def loan_estimate(original, start, today, freq, rates, payments, paid=(), assume_until=None, comp=None):
    """What's owed today on a loan of `original` from `start`, paying the regular payment every period.
    rates / payments are [(from date, value)], oldest first, and say what applied when. paid is [(date, amount)]
    actually paid (transfers in the budget, lump sums); from assume_until on, only those count, before it the
    regular payment is assumed as well. Returns (owed, interest charged so far)."""
    periods = PAY_FREQS[freq][1]
    paid = sorted(paid)
    bal, k, pi, interest = original, 0, 0, 0
    while bal > 0 and k < 1300:
        k += 1
        d = _pay_date(start, k, freq)
        if d > today:
            break
        rate = [v for f, v in rates if f <= d][-1:] or [rates[0][1]]
        pay = [v for f, v in payments if f <= d][-1:] or [payments[0][1]]
        i = round(max(0, bal) * period_rate(rate[0], periods, comp))
        interest += i
        bal += i
        if not assume_until or d < assume_until:
            bal -= pay[0]
        # What was paid since the last payment date comes off now (no interest credit for the part of the
        # period before it was paid, so this errs on the side of a little more interest).
        while pi < len(paid) and paid[pi][0] <= d:
            bal -= paid[pi][1]
            pi += 1
    bal -= sum(a for _, a in paid[pi:])
    return max(0, bal), interest


def loan_history_entries(conn, account_id):
    """What's been typed in, for the list with remove buttons: runs of regular payments as one line each, and
    each lump sum or single payment on its own."""
    out = []
    for r in conn.execute(
            "SELECT batch, MIN(id) AS id, MIN(date) AS first, MAX(date) AS last, COUNT(*) AS n, MIN(amount) AS amount, "
            "SUM(amount) AS total, kind, MAX(note) AS note, MAX(apr) AS apr FROM loan_history WHERE account_id = ? "
            "GROUP BY COALESCE(batch, 'one:' || id) ORDER BY first DESC", (account_id,)):
        out.append(dict(r))
    return out


def mortgage(conn, account, today=None):
    """Where a loan stands: the payment schedule and regular payment (as set, or worked out from the payments in
    the budget), the extra paid on top of it, when it'll be paid off, what the extra has saved, and how the other
    payment schedules would do."""
    today = today or dt.date.today()
    owed = max(0, -account["balance"])
    apr = account.get("apr") or 0
    freq = account.get("pay_freq") if account.get("pay_freq") in PAY_FREQS else "monthly"
    periods = PAY_FREQS[freq][1]
    pays = loan_payments(conn, account["id"], today)
    start_d = money.parse_date(account.get("loan_start") or "")
    years = account.get("amort_years") or 0
    amort_end = None
    if start_d and years:
        amort_end = start_d.replace(year=start_d.year + years) if not (start_d.month == 2 and start_d.day == 29) \
            else dt.date(start_d.year + years, 2, 28)
    renew_d = money.parse_date(account.get("renewal_date") or "")
    renew_d = renew_d if renew_d and renew_d > today else None
    renew_apr = account.get("renewal_apr") or apr
    comp_key = compounding_for(account, (conn.execute("SELECT currency FROM budgets WHERE id = ?",
                                                      (account["budget_id"],)).fetchone() or {"currency": "CAD"})["currency"])
    comp = COMPOUNDING[comp_key][1]

    def renewal_for(key):
        """(payments until renewal, new rate, new payment) for amortize on this payment schedule, or None."""
        if not renew_d:
            return None
        periods_ = PAY_FREQS[key][1]
        if periods_ == 12:
            k = money.months_between(today.strftime("%Y-%m"), renew_d.strftime("%Y-%m"))
        else:
            k = (renew_d - today).days // 14
        new_pay = None
        if amort_end and amort_end > renew_d:   # the payment is reset to finish on the original schedule
            if key == "accelerated":   # half of what the monthly payment would be
                left = money.months_between(renew_d.strftime("%Y-%m"), amort_end.strftime("%Y-%m"))
                new_pay = lambda bal, rate: payment_to_clear(bal, rate, 12, left, comp) // 2
            else:
                left = (amort_end - renew_d).days * periods_ // 365
                new_pay = lambda bal, rate: payment_to_clear(bal, rate, periods_, left, comp)
        return (max(0, k), renew_apr, new_pay)

    changes = payment_changes(conn, account["id"])
    regular = account.get("min_payment") or (changes[-1]["amount"] if changes else 0)
    guessed = not regular
    if guessed and pays:
        if freq == "monthly":
            by = {}
            for p in pays:
                if p["kind"] == "lump":
                    continue
                by[p["date"][:7]] = by.get(p["date"][:7], 0) + p["amount"]
            recent = [v for m, v in sorted(by.items()) if m < today.strftime("%Y-%m")][-6:] or list(by.values())[-6:]
        else:
            recent = [p["amount"] for p in pays if p["kind"] == "regular"][-10:]
        regular = int(statistics.median(recent)) if recent else 0
    # A payment close to the regular one (or bigger) is a regular payment; anything above it, or a smaller payment
    # (a lump sum on its own), is extra.
    history = {}
    for p in pays:
        h = history.setdefault(p["date"][:7], {"month": p["date"][:7], "paid": 0, "regular": 0, "extra": 0, "count": 0})
        h["paid"] += p["amount"]
        h["count"] += 1
        # Payments made on another schedule (monthly ones from before a switch to bi-weekly) are regular too.
        fits = [c for c in (monthly_equivalent(regular, freq), regular) if regular and p["amount"] >= c * 0.9]
        reg = min(p["amount"], max(fits)) if fits else 0
        if p["kind"] == "lump":
            reg = 0
        elif not regular:
            reg = p["amount"]
        p["reg"] = reg
        h["regular"] += reg
        h["extra"] += p["amount"] - reg
        h["entered"] = h.get("entered") or p["entered"]
    history = [history[k] for k in sorted(history)]
    extra_paid = sum(h["extra"] for h in history)
    # With the start date, original amount and rate, what's owed is worked out from them: the regular payment
    # every period (as it was then: it changes on the dates typed in), and every extra payment taken off on its
    # day. Without them it's the account's balance, and the extra payments are already in that.
    original = account.get("loan_original") or 0
    account_owed = owed
    estimate = without_owed = None
    past_int = past_int_without = 0
    first_pay = None
    if original and start_d and start_d < today and apr:
        start_apr = account.get("loan_start_apr") or apr
        rates = [(start_d, start_apr)]
        for i, c in enumerate(changes):
            d = money.parse_date(c["date"])
            r = c["apr"] or (apr if i == len(changes) - 1 else None)
            if d and r:
                rates.append((d, r))
        if not changes and start_apr != apr:
            rates.append((today, apr))
        # The payment from the start: the payment now if it never changed, else (until the first change) what
        # clears the loan over its amortization at the starting rate. A change on the start date overrides it.
        first_pay = regular
        if changes and years:
            first_pay = payment_for(payment_to_clear(original, start_apr, 12, years * 12, comp), freq)
        payments = [(start_d, first_pay)] + [(money.parse_date(c["date"]), c["amount"]) for c in changes
                                             if money.parse_date(c["date"])]
        if first_pay:
            real = [p for p in pays if p["kind"] != "lump"]
            actual = [(money.parse_date(p["date"]), p["amount"]) for p in real]
            lumps = [(money.parse_date(p["date"]), p["amount"]) for p in pays if p["kind"] == "lump"]
            until = min((d for d, _ in actual), default=None)
            estimate, past_int = loan_estimate(original, start_d, today, freq, rates, payments, actual + lumps,
                                               until, comp)
            # Only ever the regular payment: no lump sums, and transfers capped at the regular payment.
            capped = [(money.parse_date(p["date"]), p["reg"]) for p in real]
            without_owed, past_int_without = loan_estimate(original, start_d, today, freq, rates, payments, capped,
                                                           until, comp)
            if account.get("loan_owed_from", "details") != "account":
                owed = estimate
            if not regular:
                regular = payments[-1][1]
                guessed = True
    now = amortize(owed, apr, regular, periods=periods, renewal=renewal_for(freq), comp=comp) if regular else None
    # Without the extra payments: from the loan's details, or the balance higher by about what was paid extra
    # (and its interest since).
    without = None
    if regular and extra_paid:
        if without_owed is not None and estimate is not None:
            added = without_owed - estimate
        else:
            added = 0
            for h in history:
                if h["extra"]:
                    months_ago = money.months_between(h["month"], today.strftime("%Y-%m"))
                    added += round(h["extra"] * (1 + period_rate(apr, 12, comp)) ** months_ago)
        without = amortize(owed + max(0, added), apr, regular, periods=periods, renewal=renewal_for(freq), comp=comp)
    # Interest saved by the extra payments: what's been charged already (when it's worked out from the details)
    # plus what's still to come.
    interest_saved = None
    if without and now and not without["never"] and not now["never"]:
        interest_saved = (past_int_without + without["interest"]) - (past_int + now["interest"])
    # The same mortgage on each schedule, from the monthly payment this one is based on.
    schedules = []
    if regular and apr:
        base = monthly_equivalent(regular, freq)
        for k, (label, n) in PAY_FREQS.items():
            pay = regular if k == freq else payment_for(base, k)
            schedules.append(dict(amortize(owed, apr, pay, periods=n, renewal=renewal_for(k), comp=comp), key=k, label=label, payment=pay,
                                  yearly=pay * n, current=k == freq))
    paid_down = max(0, original - owed) if original else None
    return {"id": account["id"], "name": account["name"], "owed": owed, "apr": apr, "regular": regular,
            "original": original, "start": account.get("loan_start"), "paid_down": paid_down,
            "since": history[0]["month"] if history else None, "amort_years": years, "amort_end": amort_end,
            "renewal": renew_d, "renewal_apr": renew_apr if renew_d else None, "renewal_for": renewal_for,
            "renew_payment": now["renew_payment"] if now else None, "renew_min": now["renew_min"] if now else None,
            "renew_months": money.months_between(today.strftime("%Y-%m"), renew_d.strftime("%Y-%m")) if renew_d else None,
            "freq": freq, "freq_label": PAY_FREQS[freq][0], "periods": periods, "regular_guessed": guessed,
            "history": history, "extra_paid": extra_paid, "estimate": estimate, "without_owed": without_owed, "comp": comp, "comp_key": comp_key, "interest_saved": interest_saved,
            "interest_paid": past_int if estimate is not None else None, "account_owed": account_owed,
            "owed_from": "details" if estimate is not None and owed == estimate else "account", "changes": changes,
            "first_pay": first_pay, "now": now, "without": without, "schedules": schedules}


def month_after(today, months):
    """The month `months` from now, as YYYY-MM."""
    return money.month_add(today.strftime("%Y-%m"), months)
