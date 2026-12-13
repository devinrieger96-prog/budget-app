"""Moving a budget over from Actual Budget.

In Actual: Settings > Export data. That gives a .zip with the budget's database (db.sqlite) in it. This reads
accounts, category groups, categories, payees, transactions (with splits and transfers), what was budgeted each
month, money held for next month, and simple rules, and makes a new budget from them. Actual itself isn't touched.
"""
import io
import json
import os
import sqlite3
import tempfile
import zipfile

import engine
from db import now_iso


class ActualError(Exception):
    pass


def _cols(src, table):
    try:
        return {r[1] for r in src.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.DatabaseError:
        return set()


def _alive(src, table):
    return "COALESCE(tombstone, 0) = 0" if "tombstone" in _cols(src, table) else "1"


def _date(n):
    s = str(n or "")
    return "%s-%s-%s" % (s[:4], s[4:6], s[6:8]) if len(s) == 8 else None


def open_export(raw):
    """The bytes of Actual's export (.zip, or the db.sqlite on its own) -> path of a temporary copy of the database."""
    data = None
    if raw[:2] == b"PK":
        try:
            z = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile:
            raise ActualError("That zip file is damaged.")
        name = next((n for n in z.namelist() if n.endswith("db.sqlite")), None)
        if not name:
            raise ActualError("There's no db.sqlite in that zip. In Actual, use Settings, then Export data.")
        if z.getinfo(name).file_size > 500 * 1024 * 1024:
            raise ActualError("That budget is too big to bring over.")
        data = z.read(name)
    elif raw[:16] == b"SQLite format 3\x00":
        data = raw
    else:
        raise ActualError("That isn't an export from Actual. In Actual, use Settings, then Export data.")
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return path


def bring_over(conn, path, name, currency, user_id):
    """Make a new budget from the Actual database at path. Returns (budget id, counts)."""
    src = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    src.row_factory = sqlite3.Row
    try:
        if not _cols(src, "transactions") or not _cols(src, "accounts"):
            raise ActualError("That database doesn't look like an Actual budget.")
        return _copy(conn, src, name, currency, user_id)
    except sqlite3.DatabaseError as e:
        raise ActualError("Couldn't read that budget (%s)." % e)
    finally:
        src.close()
        try:
            os.remove(path)
        except OSError:
            pass


def _copy(conn, src, name, currency, user_id):
    bid = engine.new_budget(conn, name, currency, user_id, starter=False)
    # new_budget made an Income group; Actual's own groups replace it.
    conn.execute("DELETE FROM groups WHERE budget_id = ?", (bid,))
    counts = {"accounts": 0, "categories": 0, "transactions": 0, "rules": 0}

    # Accounts
    acct = {}
    order = "sort_order" if "sort_order" in _cols(src, "accounts") else "name"
    cols = _cols(src, "accounts")
    for i, a in enumerate(src.execute("SELECT * FROM accounts WHERE %s ORDER BY %s" % (_alive(src, "accounts"), order))):
        off = a["offbudget"] if "offbudget" in cols else 0
        closed = a["closed"] if "closed" in cols else 0
        kind = "other" if off else "checking"
        lname = (a["name"] or "").lower()
        if any(w in lname for w in ("visa", "mastercard", "amex", "credit")):
            kind = "credit"
        elif "saving" in lname:
            kind = "savings"
        elif any(w in lname for w in ("mortgage", "loan")):
            kind = "loan"
        elif any(w in lname for w in ("rrsp", "tfsa", "invest", "401k", "ira", "brokerage")):
            kind = "investment"
        aid = conn.execute("INSERT INTO accounts (budget_id, name, kind, on_budget, closed, position, created_at) "
                           "VALUES (?,?,?,?,?,?,?)", (bid, a["name"] or "Account", kind, 0 if off else 1,
                                                      1 if closed else 0, i, now_iso())).lastrowid
        acct[a["id"]] = aid
        engine.transfer_payee(conn, bid, aid)
        counts["accounts"] += 1

    # Category groups and categories
    group = {}
    gcols = _cols(src, "category_groups")
    for i, g in enumerate(src.execute("SELECT * FROM category_groups WHERE %s ORDER BY is_income, %s" % (
            _alive(src, "category_groups"), "sort_order" if "sort_order" in gcols else "name"))):
        group[g["id"]] = conn.execute(
            "INSERT INTO groups (budget_id, name, is_income, hidden, position) VALUES (?,?,?,?,?)",
            (bid, g["name"] or "Group", 1 if g["is_income"] else 0, 1 if ("hidden" in gcols and g["hidden"]) else 0,
             i)).lastrowid
    cat = {}
    ccols = _cols(src, "categories")
    for i, c in enumerate(src.execute("SELECT * FROM categories WHERE %s ORDER BY %s" % (
            _alive(src, "categories"), "sort_order" if "sort_order" in ccols else "name"))):
        gid = group.get(c["cat_group"])
        if gid is None:
            continue
        cat[c["id"]] = conn.execute(
            "INSERT INTO categories (budget_id, group_id, name, hidden, position) VALUES (?,?,?,?,?)",
            (bid, gid, c["name"] or "Category", 1 if ("hidden" in ccols and c["hidden"]) else 0, i)).lastrowid
        counts["categories"] += 1
    if "category_mapping" in {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
        for m in src.execute("SELECT id, transferId FROM category_mapping"):
            if m["id"] not in cat and m["transferId"] in cat:
                cat[m["id"]] = cat[m["transferId"]]
    if not any(True for _ in conn.execute("SELECT 1 FROM groups WHERE budget_id = ? AND is_income = 1", (bid,))):
        engine.starting_category(conn, bid)

    # Payees
    payee, transfer_to = {}, {}
    pcols = _cols(src, "payees")
    for p in src.execute("SELECT * FROM payees WHERE %s" % _alive(src, "payees")):
        if "transfer_acct" in pcols and p["transfer_acct"]:
            transfer_to[p["id"]] = p["transfer_acct"]
            if p["transfer_acct"] in acct:
                payee[p["id"]] = engine.transfer_payee(conn, bid, acct[p["transfer_acct"]])
            continue
        if p["name"]:
            payee[p["id"]] = engine.payee_id(conn, bid, p["name"])
    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "payee_mapping" in tables:
        for m in src.execute("SELECT id, targetId FROM payee_mapping"):
            if m["id"] not in payee and m["targetId"] in payee:
                payee[m["id"]] = payee[m["targetId"]]
            if m["id"] not in transfer_to and m["targetId"] in transfer_to:
                transfer_to[m["id"]] = transfer_to[m["targetId"]]

    # Transactions: parents and plain ones first, then split lines, then link the two sides of transfers.
    tcols = _cols(src, "transactions")
    has = lambda c: c in tcols  # noqa: E731
    sel = "SELECT * FROM transactions WHERE %s AND acct IS NOT NULL" % _alive(src, "transactions")
    rows = src.execute(sel + " ORDER BY %s" % ("isChild, date" if has("isChild") else "date")).fetchall()
    tx = {}
    for t in rows:
        aid = acct.get(t["acct"])
        date = _date(t["date"])
        if aid is None or not date:
            continue
        is_child = has("isChild") and t["isChild"]
        parent = tx.get(t["parent_id"]) if (is_child and has("parent_id")) else None
        if is_child and parent is None:
            continue
        is_parent = 1 if (has("isParent") and t["isParent"]) else 0
        tid = conn.execute(
            "INSERT INTO transactions (budget_id, account_id, date, amount, payee_id, category_id, notes, cleared, "
            "reconciled, parent_id, is_parent, imported_id, imported_payee, created_by, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (bid, aid, date, int(t["amount"] or 0), payee.get(t["description"]) if has("description") else None,
             None if is_parent else cat.get(t["category"]), (t["notes"] or "") if has("notes") else "",
             1 if (has("cleared") and t["cleared"]) else 0, 1 if (has("reconciled") and t["reconciled"]) else 0,
             parent, is_parent, (t["financial_id"] if has("financial_id") else None),
             (t["imported_description"] if has("imported_description") else None), user_id, now_iso())).lastrowid
        tx[t["id"]] = tid
        counts["transactions"] += 0 if is_child else 1
    if has("transferred_id"):
        for t in rows:
            if t["transferred_id"] and t["id"] in tx and t["transferred_id"] in tx:
                conn.execute("UPDATE transactions SET transfer_id = ? WHERE id = ?", (tx[t["transferred_id"]], tx[t["id"]]))

    # A tracking ("report") budget in Actual keeps its amounts in reflect_budgets instead.
    pref = None
    if "preferences" in tables:
        r = src.execute("SELECT value FROM preferences WHERE id = 'budgetType'").fetchone()
        pref = str(r["value"]).strip("\"") if r else None
    has_zero = "zero_budgets" in tables and src.execute("SELECT 1 FROM zero_budgets LIMIT 1").fetchone()
    has_reflect = "reflect_budgets" in tables and src.execute("SELECT 1 FROM reflect_budgets LIMIT 1").fetchone()
    if pref in ("report", "tracking") or (pref not in ("rollover", "envelope") and has_reflect and not has_zero):
        conn.execute("UPDATE budgets SET mode = 'tracking' WHERE id = ?", (bid,))
        if has_reflect:
            for b in src.execute("SELECT month, category, amount FROM reflect_budgets"):
                cid, m = cat.get(b["category"]), str(b["month"] or "")
                if cid and len(m) == 6 and b["amount"]:
                    engine.set_budgeted(conn, cid, "%s-%s" % (m[:4], m[4:]), int(b["amount"]))
        tables = tables - {"zero_budgets", "zero_budget_months"}

    # Budgeted amounts and money held for next month
    if "zero_budgets" in tables:
        for b in src.execute("SELECT month, category, amount FROM zero_budgets"):
            cid, m = cat.get(b["category"]), str(b["month"] or "")
            if cid and len(m) == 6 and b["amount"]:
                engine.set_budgeted(conn, cid, "%s-%s" % (m[:4], m[4:]), int(b["amount"]))
        zcols = _cols(src, "zero_budgets")
        if "carryover" in zcols:
            for b in src.execute("SELECT DISTINCT category FROM zero_budgets WHERE carryover = 1"):
                if cat.get(b["category"]):
                    conn.execute("UPDATE categories SET carry_negative = 1 WHERE id = ?", (cat[b["category"]],))
    if "zero_budget_months" in tables and "buffered" in _cols(src, "zero_budget_months"):
        for z in src.execute("SELECT id, buffered FROM zero_budget_months WHERE buffered != 0"):
            if len(str(z["id"])) == 7:
                conn.execute("INSERT OR REPLACE INTO holds (budget_id, month, amount) VALUES (?,?,?)",
                             (bid, z["id"], int(z["buffered"])))

    # Rules: the simple kinds (text matches on the payee, bank description or notes; set category or payee).
    if "rules" in tables:
        rcols = _cols(src, "rules")
        pay_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM payees WHERE budget_id = ?", (bid,))}
        for i, r in enumerate(src.execute("SELECT * FROM rules WHERE %s" % _alive(src, "rules"))):
            try:
                conds_in = json.loads(r["conditions"] or "[]")
                acts_in = json.loads(r["actions"] or "[]")
            except ValueError:
                continue
            conds, acts = [], []
            for c in conds_in:
                f, op, v = c.get("field"), c.get("op"), c.get("value")
                opmap = {"is": "is", "contains": "contains", "doesNotContain": "not_contains", "isNot": None}
                if f in ("imported_payee", "notes", "imported_description") and opmap.get(op) and isinstance(v, str):
                    conds.append({"field": "imported_payee" if f != "notes" else "notes", "op": opmap[op], "value": v})
                elif f in ("payee", "description") and op == "is" and v in payee:
                    conds.append({"field": "payee", "op": "is", "value": pay_names.get(payee[v], "")})
                elif f == "acct" and op == "is" and v in acct:
                    conds.append({"field": "account", "op": "is", "value": str(acct[v])})
            for a in acts_in:
                f, v = a.get("field"), a.get("value")
                if a.get("op") != "set":
                    continue
                if f == "category" and v in cat:
                    acts.append({"field": "category", "value": str(cat[v])})
                elif f in ("payee", "description") and v in payee:
                    acts.append({"field": "payee", "value": pay_names.get(payee[v], "")})
                elif f == "notes" and isinstance(v, str):
                    acts.append({"field": "notes", "value": v})
            if conds and acts and len(conds) == len(conds_in):
                op = (r["conditions_op"] if "conditions_op" in rcols else "and") or "and"
                conn.execute("INSERT INTO rules (budget_id, position, match, conditions, actions, created_at) "
                             "VALUES (?,?,?,?,?,?)", (bid, i, "any" if op == "or" else "all", json.dumps(conds),
                                                      json.dumps(acts), now_iso()))
                counts["rules"] += 1
    return bid, counts
