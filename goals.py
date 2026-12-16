"""Savings goals: saving up for something, like an emergency fund, a vacation or a set amount in savings.

A goal is a budget category (goal_type 'save') in the Goals group, so it shows up on the budget like any other line
and you put money in it by budgeting to it each month. It has a target amount, and can have a date to reach it by
and a set amount to put in each month. "Fill up to goals" budgets that month's amount for you.

What's saved so far is the category's available balance. A goal can count a savings account's balance instead,
for an emergency fund that just sits in its own account. Amounts are whole cents."""
import datetime as dt

import money

KINDS = [("emergency", "Emergency fund", "shield"), ("vacation", "Vacation", "plane"),
         ("savings", "Savings target", "piggy"), ("purchase", "Something to buy", "gift")]
KIND_LABELS = {k: lbl for k, lbl, _ in KINDS}
KIND_ICONS = {k: ic for k, _, ic in KINDS}
GROUP = "Goals"


def goals_group(conn, bid):
    """The Goals group on the budget, made the first time it's needed."""
    g = conn.execute("SELECT id FROM groups WHERE budget_id = ? AND is_income = 0 AND name = ? COLLATE NOCASE",
                     (bid, GROUP)).fetchone()
    if g:
        return g["id"]
    return conn.execute("INSERT INTO groups (budget_id, name, position) VALUES (?, ?, "
                        "(SELECT COALESCE(MAX(position), 0) + 1 FROM groups WHERE budget_id = ? AND is_income = 0))",
                        (bid, GROUP, bid)).lastrowid


def save_goal(conn, bid, name, kind, target, by_month=None, monthly=0, account_id=None, category_id=None,
              adopt=False):
    """Make a goal (a new category in Goals), or turn an existing category into one (adopt: it moves to Goals,
    with its money and history). Returns the category id."""
    kind = kind if kind in KIND_LABELS else "savings"
    if adopt and category_id:
        gid = goals_group(conn, bid)
        conn.execute("UPDATE categories SET group_id = ?, position = (SELECT COALESCE(MAX(position), 0) + 1 FROM "
                     "categories WHERE group_id = ?) WHERE id = ? AND budget_id = ? AND group_id != ?",
                     (gid, gid, category_id, bid, gid))
    if not category_id:
        gid = goals_group(conn, bid)
        category_id = conn.execute(
            "INSERT INTO categories (budget_id, group_id, name, position) VALUES (?, ?, ?, "
            "(SELECT COALESCE(MAX(position), 0) + 1 FROM categories WHERE group_id = ?))",
            (bid, gid, name, gid)).lastrowid
    conn.execute("UPDATE categories SET name = ?, hidden = 0, goal_type = 'save', goal_amount = ?, goal_month = ?, "
                 "goal_monthly = ?, goal_kind = ?, goal_account = ? WHERE id = ? AND budget_id = ?",
                 (name, max(0, target), by_month, max(0, monthly), kind, account_id, category_id, bid))
    return category_id


def stop_goal(conn, bid, cid):
    """It's no longer a goal: the category and its money stay on the budget."""
    conn.execute("UPDATE categories SET goal_type = '', goal_amount = 0, goal_month = NULL, goal_monthly = 0, "
                 "goal_kind = '', goal_account = NULL WHERE id = ? AND budget_id = ?", (cid, bid))


def monthly_spending(conn, bid, month, skip=(), n=3):
    """Average spending a month over the n full months before `month` (positive cents), leaving out the
    categories in `skip` (goals, partner tabs). An emergency fund is usually 3 to 6 times this."""
    start = money.month_add(month, -n)
    q = ("SELECT COALESCE(SUM(t.amount), 0) FROM transactions t JOIN accounts a ON a.id = t.account_id "
         "JOIN categories c ON c.id = t.category_id JOIN groups g ON g.id = c.group_id "
         "WHERE t.budget_id = ? AND a.on_budget = 1 AND t.is_parent = 0 AND g.is_income = 0 "
         "AND t.date >= ? AND t.date < ?")
    args = [bid, start + "-01", month + "-01"]
    if skip:
        q += " AND t.category_id NOT IN (%s)" % ",".join("?" * len(skip))
        args += list(skip)
    return max(0, int(round(-conn.execute(q, args).fetchone()[0] / n)))


def _tracking_saved(conn, cid, month):
    """A tracking budget doesn't carry money over, so what's set aside is everything budgeted to the goal up to
    this month, less what was spent from it."""
    b = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM budgeted WHERE category_id = ? AND month <= ?",
                     (cid, month)).fetchone()[0]
    a = conn.execute("SELECT COALESCE(SUM(t.amount), 0) FROM transactions t JOIN accounts a ON a.id = t.account_id "
                     "WHERE t.category_id = ? AND t.is_parent = 0 AND a.on_budget = 1 AND t.date <= ?",
                     (cid, money.month_end(month).isoformat())).fetchone()[0]
    return b + a


def _recent_budgeted(conn, cid, month, n=3):
    """Average put in a month over the n months before this one, for a pace when no monthly amount is set."""
    s = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM budgeted WHERE category_id = ? AND month >= ? "
                     "AND month < ?", (cid, money.month_add(month, -n), month)).fetchone()[0]
    return max(0, s // n)


def _ceil_div(a, b):
    return -(-a // b)


def goal_list(conn, bid, data, month, accounts):
    """Every goal with how it's going: saved, left, this month's amount, when it'll be reached."""
    acct = {a["id"]: a for a in accounts}
    out = []
    rows = conn.execute("SELECT c.*, g.name AS group_name FROM categories c JOIN groups g ON g.id = c.group_id "
                        "WHERE c.budget_id = ? AND c.goal_type = 'save' ORDER BY g.position, c.position, c.id",
                        (bid,)).fetchall()
    for c in rows:
        d = data["cats"].get(c["id"], {"budgeted": 0, "spent": 0, "carry": 0, "available": 0})
        a = acct.get(c["goal_account"]) if c["goal_account"] else None
        if a:
            saved = a["balance"]
        elif data["mode"] == "tracking":
            saved = _tracking_saved(conn, c["id"], month)
        else:
            saved = d["available"]
        # Money budgeted this month is already in a budget line's balance, but not yet in an account's.
        counted = 0 if a else d["budgeted"]
        target = c["goal_amount"]
        left = max(0, target - saved)
        months_left = None
        need = None   # a month to make the date
        if c["goal_month"]:
            months_left = money.months_between(month, c["goal_month"]) + 1
            if months_left >= 1:
                # What it takes from the start of this month, the same sum "Fill up to goals" uses.
                need = _ceil_div(max(0, left + counted), months_left)
        pace = c["goal_monthly"] or need or _recent_budgeted(conn, c["id"], month)
        if left <= 0:
            reach = month
        elif pace > 0:
            # This month's amount is counted once: what's budgeted so far is in what's saved (for a budget line).
            after = left - max(0, pace - counted)
            reach = month if after <= 0 else money.month_add(month, _ceil_div(after, pace))
        else:
            reach = None
        status = "reached" if left <= 0 else "none"
        if left > 0 and c["goal_month"]:
            if c["goal_month"] < month:
                status = "late"
            elif reach and reach <= c["goal_month"]:
                status = "on_track"
            else:
                status = "behind"
        elif left > 0 and reach:
            status = "on_track"
        out.append({
            "id": c["id"], "name": c["name"], "kind": c["goal_kind"] or "savings", "hidden": c["hidden"],
            "group_name": c["group_name"], "target": target, "saved": saved, "left": left,
            "frac": 1.0 if target <= 0 else max(0.0, min(1.0, saved / target)),
            "by_month": c["goal_month"], "monthly": c["goal_monthly"], "need": need, "months_left": months_left,
            "pace": pace, "reach": reach, "status": status, "this_month": d["budgeted"], "spent": d["spent"],
            "account": a, "account_id": c["goal_account"], "note": c["note"],
        })
    return out


def totals(goals):
    return {"saved": sum(max(0, x["saved"]) for x in goals), "target": sum(x["target"] for x in goals),
            "this_month": sum(x["this_month"] for x in goals),
            "planned": sum(min(x["pace"] or 0, x["left"]) for x in goals if x["status"] != "reached")}
