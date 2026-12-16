"""The budget itself: what's been budgeted, spent and is left in each category, month by month, and the money
that's still to be given a job ("To budget"). Envelope budgeting:

* Money that comes in to an income category goes to To Budget for that month.
* Budgeting money to a category takes it out of To Budget.
* What's left in a category carries over to the next month.
* If a category is overspent, the overspending comes off next month's To Budget, and the category starts the next
  month at zero (unless it's set to carry the overspending, which credit card debt or a sinking fund might want).
* Money can be held back for next month, so this month's income can be next month's budget.
"""
import datetime as dt
import json
import re

import money
from db import now_iso

STARTER = [
    ("Bills", False, ["Rent or mortgage", "Utilities", "Phone and internet", "Insurance", "Subscriptions"]),
    ("Everyday", False, ["Groceries", "Eating out", "Transport", "Household", "Personal care"]),
    ("Fun and goals", False, ["Entertainment", "Gifts", "Travel", "Emergency fund"]),
    ("Income", True, ["Paycheque", "Other income", "Starting balances"]),
]
KINDS = [("checking", "Chequing"), ("savings", "Savings"), ("credit", "Credit card"), ("cash", "Cash"),
         ("investment", "Investment"), ("loan", "Loan or mortgage"), ("other", "Other")]
KIND_LABELS = dict(KINDS)
OFF_BUDGET_KINDS = ("investment", "loan")
FREQUENCIES = [("weekly", "Every week"), ("biweekly", "Every 2 weeks"), ("semimonthly", "Twice a month"),
               ("monthly", "Every month"), ("quarterly", "Every 3 months"), ("yearly", "Every year"), ("once", "Once")]
FREQ_LABELS = dict(FREQUENCIES)


# ---------- setting up ----------

def new_budget(conn, name, currency, user_id, starter=True, mode="envelope"):
    cur = conn.execute("INSERT INTO budgets (name, currency, mode, created_by, created_at) VALUES (?,?,?,?,?)",
                       (name, currency, mode if mode in MODES else "envelope", user_id, now_iso()))
    bid = cur.lastrowid
    conn.execute("INSERT INTO members (budget_id, user_id, role, added_at) VALUES (?,?,?,?)",
                 (bid, user_id, "owner", now_iso()))
    groups = STARTER if starter else [("Income", True, ["Income", "Starting balances"])]
    for gi, (gname, income, cats) in enumerate(groups):
        gid = conn.execute("INSERT INTO groups (budget_id, name, is_income, position) VALUES (?,?,?,?)",
                           (bid, gname, 1 if income else 0, gi)).lastrowid
        for ci, cname in enumerate(cats):
            conn.execute("INSERT INTO categories (budget_id, group_id, name, position) VALUES (?,?,?,?)",
                         (bid, gid, cname, ci))
    return bid


def starting_category(conn, bid):
    """The income category opening balances go to (made if it was deleted)."""
    row = conn.execute("SELECT c.id FROM categories c JOIN groups g ON g.id = c.group_id WHERE c.budget_id = ? "
                       "AND g.is_income = 1 AND c.name = 'Starting balances' COLLATE NOCASE", (bid,)).fetchone()
    if row:
        return row["id"]
    g = conn.execute("SELECT id FROM groups WHERE budget_id = ? AND is_income = 1 ORDER BY position LIMIT 1",
                     (bid,)).fetchone()
    gid = g["id"] if g else conn.execute("INSERT INTO groups (budget_id, name, is_income, position) VALUES (?,?,1,99)",
                                         (bid, "Income")).lastrowid
    return conn.execute("INSERT INTO categories (budget_id, group_id, name, position) VALUES (?,?,?,99)",
                        (bid, gid, "Starting balances")).lastrowid


def starting_ids(conn, bid):
    """Opening balances aren't income: they fund an envelope budget's To Budget but aren't counted as earned."""
    return {r["id"] for r in conn.execute(
        "SELECT c.id FROM categories c JOIN groups g ON g.id = c.group_id WHERE c.budget_id = ? AND g.is_income = 1 "
        "AND c.name = 'Starting balances' COLLATE NOCASE", (bid,))}


def payee_id(conn, bid, name, create=True):
    name = " ".join((name or "").split())[:120]
    if not name:
        return None
    row = conn.execute("SELECT id FROM payees WHERE budget_id = ? AND name = ? AND transfer_account_id IS NULL",
                       (bid, name)).fetchone()
    if row:
        return row["id"]
    if not create:
        return None
    try:
        return conn.execute("INSERT INTO payees (budget_id, name) VALUES (?,?)", (bid, name)).lastrowid
    except Exception:  # the name belongs to a transfer payee
        return conn.execute("SELECT id FROM payees WHERE budget_id = ? AND name = ?", (bid, name)).fetchone()["id"]


def transfer_payee(conn, bid, account_id):
    """The payee that stands for "a transfer to/from this account"."""
    row = conn.execute("SELECT id FROM payees WHERE transfer_account_id = ?", (account_id,)).fetchone()
    if row:
        return row["id"]
    acct = conn.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone()
    name = "Transfer: %s" % acct["name"]
    n = 1
    while conn.execute("SELECT 1 FROM payees WHERE budget_id = ? AND name = ?", (bid, name)).fetchone():
        n += 1
        name = "Transfer: %s (%d)" % (acct["name"], n)
    return conn.execute("INSERT INTO payees (budget_id, name, transfer_account_id) VALUES (?,?,?)",
                        (bid, name, account_id)).lastrowid


def new_account(conn, bid, name, kind, on_budget, balance, date, user_id):
    pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM accounts WHERE budget_id = ?", (bid,)).fetchone()[0]
    aid = conn.execute("INSERT INTO accounts (budget_id, name, kind, on_budget, position, created_at) "
                       "VALUES (?,?,?,?,?,?)", (bid, name, kind, 1 if on_budget else 0, pos, now_iso())).lastrowid
    transfer_payee(conn, bid, aid)
    if balance:
        add_tx(conn, bid, user_id, account_id=aid, date=date, amount=balance,
               payee_id=payee_id(conn, bid, "Starting balance"),
               category_id=starting_category(conn, bid) if on_budget else None, cleared=1, learn=False)
    return aid


# ---------- transactions ----------

def add_tx(conn, bid, user_id, account_id, date, amount, payee_id=None, category_id=None, notes="", cleared=0,
           splits=None, imported_id=None, imported_payee=None, schedule_id=None, learn=True):
    """Add one transaction (with its split lines, if any). Returns its id."""
    parent = bool(splits)
    tid = conn.execute(
        "INSERT INTO transactions (budget_id, account_id, date, amount, payee_id, category_id, notes, cleared, "
        "is_parent, imported_id, imported_payee, schedule_id, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (bid, account_id, date, amount, payee_id, None if parent else category_id, notes or "", 1 if cleared else 0,
         1 if parent else 0, imported_id, imported_payee, schedule_id, user_id, now_iso())).lastrowid
    for s in splits or []:
        conn.execute(
            "INSERT INTO transactions (budget_id, account_id, date, amount, payee_id, category_id, notes, cleared, "
            "parent_id, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (bid, account_id, date, s["amount"], payee_id, s.get("category_id"), s.get("notes", ""),
             1 if cleared else 0, tid, user_id, now_iso()))
    if learn and payee_id and category_id and not parent:
        conn.execute("UPDATE payees SET category_id = ? WHERE id = ? AND transfer_account_id IS NULL",
                     (category_id, payee_id))
    return tid


def add_transfer(conn, bid, user_id, from_id, to_id, date, amount, notes="", cleared=0, category_id=None):
    """Money moving between two accounts: two linked rows. amount > 0 is what leaves from_id. A category is only
    used when exactly one side is off budget (money leaving the budget is spending)."""
    a = conn.execute("SELECT on_budget FROM accounts WHERE id = ?", (from_id,)).fetchone()
    b = conn.execute("SELECT on_budget FROM accounts WHERE id = ?", (to_id,)).fetchone()
    cat_out = category_id if (a["on_budget"] and not b["on_budget"]) else None
    cat_in = category_id if (b["on_budget"] and not a["on_budget"]) else None
    t1 = add_tx(conn, bid, user_id, from_id, date, -abs(amount), transfer_payee(conn, bid, to_id), cat_out, notes,
                cleared, learn=False)
    t2 = add_tx(conn, bid, user_id, to_id, date, abs(amount), transfer_payee(conn, bid, from_id), cat_in, notes,
                cleared, learn=False)
    conn.execute("UPDATE transactions SET transfer_id = ? WHERE id = ?", (t2, t1))
    conn.execute("UPDATE transactions SET transfer_id = ? WHERE id = ?", (t1, t2))
    return t1


def delete_tx(conn, bid, tid):
    row = conn.execute("SELECT transfer_id, parent_id FROM transactions WHERE id = ? AND budget_id = ?",
                       (tid, bid)).fetchone()
    if not row:
        return
    if row["parent_id"]:
        tid = row["parent_id"]
    conn.execute("DELETE FROM transactions WHERE parent_id = ? AND budget_id = ?", (tid, bid))
    if row["transfer_id"]:
        conn.execute("DELETE FROM transactions WHERE id = ? AND budget_id = ?", (row["transfer_id"], bid))
    conn.execute("DELETE FROM transactions WHERE id = ? AND budget_id = ?", (tid, bid))


def balances(conn, bid):
    """{account_id: {"balance", "cleared"}}"""
    out = {}
    for r in conn.execute("SELECT account_id, SUM(amount) AS bal, SUM(CASE WHEN cleared = 1 THEN amount ELSE 0 END) AS clr "
                          "FROM transactions WHERE budget_id = ? AND parent_id IS NULL GROUP BY account_id", (bid,)):
        out[r["account_id"]] = {"balance": r["bal"] or 0, "cleared": r["clr"] or 0}
    return out


def uncategorized_count(conn, bid):
    """On-budget money in or out that isn't in a category (and isn't a transfer inside the budget)."""
    return conn.execute(
        "SELECT COUNT(*) FROM transactions t JOIN accounts a ON a.id = t.account_id "
        "LEFT JOIN transactions o ON o.id = t.transfer_id LEFT JOIN accounts oa ON oa.id = o.account_id "
        "WHERE t.budget_id = ? AND a.on_budget = 1 AND t.is_parent = 0 AND t.category_id IS NULL "
        "AND NOT (t.transfer_id IS NOT NULL AND oa.on_budget = 1)", (bid,)).fetchone()[0]


UNCATEGORIZED_SQL = ("t.category_id IS NULL AND t.is_parent = 0 AND a.on_budget = 1 AND NOT (t.transfer_id IS NOT NULL "
                     "AND (SELECT oa.on_budget FROM transactions o JOIN accounts oa ON oa.id = o.account_id "
                     "WHERE o.id = t.transfer_id) = 1)")


# ---------- the monthly budget ----------

def categories(conn, bid):
    """Groups in order, each with its categories: [(group row, [category rows])]."""
    groups = conn.execute("SELECT * FROM groups WHERE budget_id = ? ORDER BY is_income, position, id", (bid,)).fetchall()
    cats = conn.execute("SELECT * FROM categories WHERE budget_id = ? ORDER BY position, id", (bid,)).fetchall()
    by_group = {}
    for c in cats:
        by_group.setdefault(c["group_id"], []).append(c)
    return [(g, by_group.get(g["id"], [])) for g in groups]


def first_month(conn, bid):
    row = conn.execute("SELECT MIN(date) FROM transactions WHERE budget_id = ?", (bid,)).fetchone()[0]
    row2 = conn.execute("SELECT MIN(b.month) FROM budgeted b JOIN categories c ON c.id = b.category_id "
                        "WHERE c.budget_id = ?", (bid,)).fetchone()[0]
    created = conn.execute("SELECT created_at FROM budgets WHERE id = ?", (bid,)).fetchone()[0]
    months = [m for m in (money.month_of(row) if row else None, row2, money.month_of(created)) if m]
    return min(months)


MODES = {
    "envelope": ("Envelope budgeting",
                 "Give every dollar you have a job. Money left in a category rolls into next month, and "
                 "overspending comes out of what you have to budget next month."),
    "tracking": ("Tracking budget",
                 "Plan how much you expect to earn and spend each month, then see how you did. Each month "
                 "starts fresh: nothing rolls over."),
}


def budget_mode(conn, bid):
    r = conn.execute("SELECT mode FROM budgets WHERE id = ?", (bid,)).fetchone()
    return r["mode"] if r and r["mode"] in MODES else "envelope"


def compute(conn, bid, upto, mode=None):
    """Every month from the budget's first up to `upto`: {month: {...}} with each category's budgeted, spent,
    carried in and available, and the month's To Budget.

    A tracking budget works month by month instead: what's budgeted is a plan, income categories get an
    expected amount too, nothing carries over and there's no To Budget."""
    mode = mode or budget_mode(conn, bid)
    if mode == "tracking":
        return _compute_tracking(conn, bid, upto)
    start = min(first_month(conn, bid), upto)
    groups = categories(conn, bid)
    starting = starting_ids(conn, bid)
    income_ids = {c["id"] for g, cs in groups if g["is_income"] for c in cs} - starting
    expense = [c for g, cs in groups if not g["is_income"] for c in cs]
    activity = {}
    for r in conn.execute(
            "SELECT t.category_id AS cid, substr(t.date, 1, 7) AS m, SUM(t.amount) AS s FROM transactions t "
            "JOIN accounts a ON a.id = t.account_id WHERE t.budget_id = ? AND a.on_budget = 1 AND t.is_parent = 0 "
            "AND t.category_id IS NOT NULL AND t.date <= ? GROUP BY 1, 2", (bid, money.month_end(upto).isoformat())):
        activity[(r["cid"], r["m"])] = r["s"] or 0
    budgeted = {}
    for r in conn.execute("SELECT b.category_id AS cid, b.month AS m, b.amount FROM budgeted b JOIN categories c "
                          "ON c.id = b.category_id WHERE c.budget_id = ? AND b.month <= ?", (bid, upto)):
        budgeted[(r["cid"], r["m"])] = r["amount"]
    holds = {r["month"]: r["amount"] for r in conn.execute("SELECT month, amount FROM holds WHERE budget_id = ?", (bid,))}
    out = {}
    prev_bal = {c["id"]: 0 for c in expense}
    prev_tb = prev_hold = prev_over = 0
    for m in money.month_range(start, upto):
        cats = {}
        over = 0
        total_b = total_a = total_bal = 0
        for c in expense:
            cid = c["id"]
            carry = prev_bal[cid] if (prev_bal[cid] > 0 or c["carry_negative"]) else 0
            b = budgeted.get((cid, m), 0)
            a = activity.get((cid, m), 0)
            bal = carry + b + a
            cats[cid] = {"budgeted": b, "spent": a, "carry": carry, "available": bal}
            if bal < 0 and not c["carry_negative"]:
                over += -bal
            total_b += b
            total_a += a
            total_bal += bal
            prev_bal[cid] = bal
        income = sum(activity.get((cid, m), 0) for cid in income_ids)
        opening = sum(activity.get((cid, m), 0) for cid in starting)
        for cid in income_ids | starting:
            cats[cid] = {"budgeted": 0, "spent": activity.get((cid, m), 0), "carry": 0, "available": 0}
        hold = holds.get(m, 0)
        available_funds = prev_tb + prev_hold + income + opening
        tb = available_funds - prev_over - total_b - hold
        out[m] = {"month": m, "mode": "envelope", "cats": cats, "income": income, "budgeted": total_b,
                  "spent": total_a, "available": total_bal, "overspent_prev": prev_over,
                  "carried_tb": prev_tb + prev_hold, "available_funds": available_funds, "hold": hold,
                  "to_budget": tb, "overspent": over, "income_planned": 0, "starting": opening}
        prev_tb, prev_hold, prev_over = tb, hold, over
    return out


def _activity(conn, bid, first, last):
    out = {}
    for r in conn.execute(
            "SELECT t.category_id AS cid, substr(t.date, 1, 7) AS m, SUM(t.amount) AS s FROM transactions t "
            "JOIN accounts a ON a.id = t.account_id WHERE t.budget_id = ? AND a.on_budget = 1 AND t.is_parent = 0 "
            "AND t.category_id IS NOT NULL AND t.date BETWEEN ? AND ? GROUP BY 1, 2",
            (bid, first + "-01", money.month_end(last).isoformat())):
        out[(r["cid"], r["m"])] = r["s"] or 0
    return out


def _compute_tracking(conn, bid, upto):
    """Months stand alone, so only the month asked for and the one before it (for quick amounts) are worked out."""
    prev = money.month_add(upto, -1)
    groups = categories(conn, bid)
    starting = starting_ids(conn, bid)
    activity = _activity(conn, bid, prev, upto)
    budgeted = {}
    for r in conn.execute("SELECT b.category_id AS cid, b.month AS m, b.amount FROM budgeted b JOIN categories c "
                          "ON c.id = b.category_id WHERE c.budget_id = ? AND b.month IN (?, ?)", (bid, prev, upto)):
        budgeted[(r["cid"], r["m"])] = r["amount"]
    out = {}
    for m in (prev, upto):
        cats = {}
        total_b = total_a = total_bal = over = income = planned_in = 0
        for g, cs in groups:
            for c in cs:
                cid = c["id"]
                b = budgeted.get((cid, m), 0)
                a = activity.get((cid, m), 0)
                if cid in starting:
                    cats[cid] = {"budgeted": 0, "spent": a, "carry": 0, "available": 0}
                elif g["is_income"]:
                    # Expected vs received: what's still to come in (negative once more arrived than expected).
                    cats[cid] = {"budgeted": b, "spent": a, "carry": 0, "available": a - b}
                    income += a
                    planned_in += b
                else:
                    bal = b + a
                    cats[cid] = {"budgeted": b, "spent": a, "carry": 0, "available": bal}
                    total_b += b
                    total_a += a
                    total_bal += bal
                    over += -bal if bal < 0 else 0
        out[m] = {"month": m, "mode": "tracking", "cats": cats, "income": income, "income_planned": planned_in,
                  "budgeted": total_b, "spent": total_a, "available": total_bal, "overspent_prev": 0,
                  "carried_tb": 0, "available_funds": income, "hold": 0, "to_budget": 0, "overspent": over,
                  "planned_saving": planned_in - total_b, "saved": income + total_a, "starting": 0}
    return out


def goal_target(cat, month_data, m):
    """How much this category should get budgeted this month to stay on track with its goal (cents), or None."""
    t = cat["goal_type"]
    g = cat["goal_amount"] or 0
    if not t or g <= 0:
        return None
    d = month_data["cats"].get(cat["id"], {})
    if t == "monthly":
        return g
    if t == "by_date":
        if not cat["goal_month"] or cat["goal_month"] < m:
            return max(0, g - d.get("carry", 0))
        left = money.months_between(m, cat["goal_month"]) + 1
        need = g - d.get("carry", 0)
        return max(0, -(-need // left))   # round up so the goal is met on time
    if t == "balance":
        return max(0, g - d.get("carry", 0) - d.get("spent", 0))
    if t == "save":
        # A savings goal: put the set amount in each month (or what makes the date) until the target is reached.
        left = g - d.get("carry", 0) - d.get("spent", 0)
        if left <= 0:
            return 0
        if cat["goal_monthly"]:
            return min(cat["goal_monthly"], left)
        if cat["goal_month"]:
            if cat["goal_month"] < m:
                return left
            return -(-left // (money.months_between(m, cat["goal_month"]) + 1))
        return None
    return None


def goal_progress(cat, month_data, m):
    """(fraction 0..1, words) for the goal bar under a category, or None."""
    target = goal_target(cat, month_data, m)
    if target is None:
        return None
    d = month_data["cats"].get(cat["id"], {})
    t, g = cat["goal_type"], cat["goal_amount"]
    if t == "balance":
        frac = 1.0 if g <= 0 else max(0.0, min(1.0, d.get("available", 0) / g))
    elif target <= 0:
        frac = 1.0
    else:
        frac = max(0.0, min(1.0, d.get("budgeted", 0) / target))
    return frac, target


def set_budgeted(conn, cid, month, amount):
    if amount:
        conn.execute("INSERT INTO budgeted (category_id, month, amount) VALUES (?,?,?) "
                     "ON CONFLICT(category_id, month) DO UPDATE SET amount = excluded.amount", (cid, month, amount))
    else:
        conn.execute("DELETE FROM budgeted WHERE category_id = ? AND month = ?", (cid, month))


def average_spent(conn, bid, cid, month, n=3, income=False):
    """What the category spent (or, for income, received) on average over the n months before `month`
    (positive cents)."""
    start = money.month_add(month, -n)
    s = conn.execute("SELECT COALESCE(SUM(t.amount), 0) FROM transactions t JOIN accounts a ON a.id = t.account_id "
                     "WHERE t.budget_id = ? AND t.category_id = ? AND a.on_budget = 1 AND t.is_parent = 0 "
                     "AND t.date >= ? AND t.date < ?", (bid, cid, start + "-01", month + "-01")).fetchone()[0]
    return max(0, int(round((s if income else -s) / n)))


# ---------- rules ----------

TEXT_FIELDS = [("payee", "Payee"), ("imported_payee", "Bank description"), ("notes", "Notes")]
FIELDS = TEXT_FIELDS + [("amount", "Amount"), ("account", "Account")]
TEXT_OPS = [("contains", "contains"), ("is", "is"), ("starts", "starts with"), ("ends", "ends with"),
            ("not_contains", "doesn't contain")]
AMOUNT_OPS = [("is", "is"), ("gt", "is more than"), ("lt", "is less than")]
ACTIONS = [("category", "Set category"), ("payee", "Rename payee to"), ("notes", "Set notes"), ("cleared", "Mark cleared")]


def _text_match(op, have, want):
    have, want = (have or "").lower(), (want or "").lower().strip()
    if op == "is":
        return have == want
    if op == "starts":
        return have.startswith(want)
    if op == "ends":
        return have.endswith(want)
    if op == "not_contains":
        return want not in have
    return want in have


def rule_matches(rule, tx):
    """tx: {"payee", "imported_payee", "notes", "amount", "account_id"}"""
    conds = json.loads(rule["conditions"] or "[]")
    if not conds:
        return False
    results = []
    for c in conds:
        f, op, v = c.get("field"), c.get("op"), c.get("value")
        if f in ("payee", "imported_payee", "notes"):
            have = tx.get(f) or ""
            if f == "payee" and not have:
                have = tx.get("imported_payee") or ""
            results.append(_text_match(op, have, v))
        elif f == "amount":
            want = money.parse(v)
            if want is None:
                results.append(False)
                continue
            have, want = abs(tx.get("amount") or 0), abs(want)
            results.append(have == want if op == "is" else have > want if op == "gt" else have < want)
        elif f == "account":
            results.append(str(tx.get("account_id")) == str(v))
        else:
            results.append(False)
    return all(results) if rule["match"] != "any" else any(results)


def apply_rules(conn, bid, tx, rules=None):
    """Change tx (a dict) in place by every rule that matches it. Returns True if any did."""
    if rules is None:
        rules = conn.execute("SELECT * FROM rules WHERE budget_id = ? AND enabled = 1 ORDER BY position, id",
                             (bid,)).fetchall()
    hit = False
    for r in rules:
        if not rule_matches(r, tx):
            continue
        hit = True
        for a in json.loads(r["actions"] or "[]"):
            f, v = a.get("field"), a.get("value")
            if f == "category" and v:
                tx["category_id"] = int(v)
            elif f == "payee" and v:
                tx["payee"] = v
            elif f == "notes":
                tx["notes"] = v or ""
            elif f == "cleared":
                tx["cleared"] = 1
    return hit


def describe_rule(rule, cat_names, acct_names):
    field_l, ops = dict(FIELDS), dict(TEXT_OPS)
    parts = []
    for c in json.loads(rule["conditions"] or "[]"):
        f, op, v = c.get("field"), c.get("op"), c.get("value", "")
        if f == "account":
            parts.append("account is %s" % acct_names.get(int(v) if str(v).isdigit() else v, "?"))
        elif f == "amount":
            parts.append("amount %s %s" % (dict(AMOUNT_OPS).get(op, op), v))
        else:
            parts.append('%s %s "%s"' % (field_l.get(f, f).lower(), ops.get(op, op), v))
    acts = []
    for a in json.loads(rule["actions"] or "[]"):
        f, v = a.get("field"), a.get("value", "")
        if f == "category":
            acts.append("category: %s" % cat_names.get(int(v) if str(v).isdigit() else v, "?"))
        elif f == "payee":
            acts.append('payee: "%s"' % v)
        elif f == "notes":
            acts.append('notes: "%s"' % v)
        elif f == "cleared":
            acts.append("mark cleared")
    joiner = " and " if rule["match"] != "any" else " or "
    return joiner.join(parts), ", ".join(acts)


# ---------- bills and paycheques ----------

def next_date(d, freq):
    if freq == "weekly":
        return d + dt.timedelta(days=7)
    if freq == "biweekly":
        return d + dt.timedelta(days=14)
    if freq == "semimonthly":   # the 1st and the 15th
        if d.day < 15:
            return d.replace(day=15)
        return money.month_end(d.strftime("%Y-%m")) + dt.timedelta(days=1)
    months = {"monthly": 1, "quarterly": 3, "yearly": 12}.get(freq)
    if not months:
        return None
    m = money.month_add(d.strftime("%Y-%m"), months)
    last = money.month_end(m).day
    return dt.date(int(m[:4]), int(m[5:7]), min(d.day, last))


def post_schedule(conn, s, user_id, on=None):
    """Add the bill's transaction for its next date and move the date on. Returns the new transaction's id."""
    date = on or s["next_date"]
    payee = conn.execute("SELECT * FROM payees WHERE id = ?", (s["payee_id"],)).fetchone() if s["payee_id"] else None
    if payee is not None and payee["transfer_account_id"]:
        if s["amount"] < 0:
            tid = add_transfer(conn, s["budget_id"], user_id, s["account_id"], payee["transfer_account_id"], date,
                               -s["amount"], s["notes"], category_id=s["category_id"])
        else:
            tid = add_transfer(conn, s["budget_id"], user_id, payee["transfer_account_id"], s["account_id"], date,
                               s["amount"], s["notes"], category_id=s["category_id"])
    else:
        splits = None
        person = conn.execute("SELECT * FROM people WHERE id = ?", (s["share_id"],)).fetchone() \
            if "share_id" in s.keys() and s["share_id"] else None
        if person:   # split with a partner: their part goes to their category
            theirs = int(abs(s["amount"]) * person["share"] // 100) * (1 if s["amount"] >= 0 else -1)
            if theirs and abs(theirs) < abs(s["amount"]):
                splits = [{"amount": s["amount"] - theirs, "category_id": s["category_id"]},
                          {"amount": theirs, "category_id": person["category_id"]}]
        tid = add_tx(conn, s["budget_id"], user_id, s["account_id"], date, s["amount"], s["payee_id"],
                     s["category_id"], s["notes"], schedule_id=s["id"], learn=False, splits=splits)
    advance_schedule(conn, s)
    return tid


def advance_schedule(conn, s):
    nd = next_date(money.parse_date(s["next_date"]), s["frequency"])
    if nd is None:
        conn.execute("DELETE FROM schedules WHERE id = ?", (s["id"],))
    else:
        conn.execute("UPDATE schedules SET next_date = ?, alerted = NULL WHERE id = ?", (nd.isoformat(), s["id"]))


def clean_name(s, limit=80):
    return re.sub(r"\s+", " ", (s or "").strip())[:limit]
