"""Reading bank files: CSV (with a column picker), OFX/QFX and QIF. Each gives rows of
{"date": date, "amount": cents, "payee": str, "notes": str, "imported_id": str|None}.
Then match() marks which rows are already in the account, and save() adds the rest."""
import csv
import datetime as dt
import hashlib
import io
import re

import engine
import money

DATE_FORMATS = [("%Y-%m-%d", "2026-12-31"), ("%m/%d/%Y", "12/31/2026"), ("%d/%m/%Y", "31/12/2026"),
                ("%m/%d/%y", "12/31/26"), ("%d/%m/%y", "31/12/26"), ("%Y/%m/%d", "2026/12/31"),
                ("%d-%m-%Y", "31-12-2026"), ("%m-%d-%Y", "12-31-2026"), ("%d.%m.%Y", "31.12.2026"),
                ("%Y%m%d", "20261231"), ("%b %d, %Y", "Dec 31, 2026"), ("%d %b %Y", "31 Dec 2026")]


class ImportError_(Exception):
    pass


def decode(raw):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def kind_of(filename, text):
    name = (filename or "").lower()
    head = text[:2000].upper()
    if name.endswith((".ofx", ".qfx")) or "<OFX>" in head or "OFXHEADER" in head:
        return "ofx"
    if name.endswith(".qif") or head.lstrip().startswith("!TYPE"):
        return "qif"
    return "csv"


# ---------- CSV ----------

def csv_rows(text):
    """All the rows of a CSV file as lists of strings."""
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if not rows:
        raise ImportError_("That file is empty.")
    return rows


def _parse_date(s, fmt):
    s = (s or "").strip()
    for cand in (s, re.split(r"[ T]", s)[0]):   # "2026-12-31 10:04:00" -> "2026-12-31"
        try:
            d = dt.datetime.strptime(cand, fmt).date()
        except ValueError:
            continue
        if 1900 < d.year < 2200:
            return d
    return None


def guess_date_format(values):
    best, best_n = DATE_FORMATS[0][0], -1
    vals = [v for v in values if v.strip()][:60]
    for fmt, _ in DATE_FORMATS:
        n = sum(1 for v in vals if _parse_date(v, fmt))
        if n > best_n:
            best, best_n = fmt, n
    return best


def guess_mapping(rows):
    """Which column is which, from the header row if there is one. {"header": bool, "date": i, "payee": i, ...}"""
    head = [c.strip().lower() for c in rows[0]]
    has_header = not any(money.parse(c) is not None and re.search(r"\d", c) for c in rows[0][:1]) and \
        any(re.search(r"date|desc|amount|payee|memo|debit|credit|name", c) for c in head)
    m = {"header": has_header, "date": None, "payee": None, "notes": None, "amount": None, "outflow": None,
         "inflow": None, "flip": False}

    def find(*words, avoid=()):
        for i, c in enumerate(head):
            if any(w in c for w in words) and not any(a in c for a in avoid) and i not in m.values():
                return i
        return None
    if has_header:
        m["date"] = find("date", "posted")
        m["payee"] = find("payee", "description", "merchant", "name", "desc", avoid=("account",))
        m["notes"] = find("memo", "note", "detail", "reference")
        m["amount"] = find("amount", "amt", "value")
        if m["amount"] is None:
            m["outflow"] = find("debit", "withdraw", "outflow", "out", "spent")
            m["inflow"] = find("credit", "deposit", "inflow", "in", "received")
    data = rows[1:] if has_header else rows
    width = max(len(r) for r in data[:50])
    # Fill gaps from what the columns hold.
    if m["date"] is None:
        for i in range(width):
            vals = [r[i] for r in data[:30] if i < len(r)]
            if vals and sum(1 for v in vals if any(_parse_date(v, f) for f, _ in DATE_FORMATS)) >= len(vals) * .8:
                m["date"] = i
                break
    if m["amount"] is None and m["outflow"] is None:
        for i in range(width):
            if i == m["date"]:
                continue
            vals = [r[i] for r in data[:30] if i < len(r) and r[i].strip()]
            if vals and all(money.parse(v) is not None for v in vals):
                m["amount"] = i
                break
    if m["payee"] is None:
        best, best_len = None, 0
        for i in range(width):
            if i in (m["date"], m["amount"], m["outflow"], m["inflow"]):
                continue
            vals = [r[i] for r in data[:30] if i < len(r)]
            avg = sum(len(v) for v in vals) / max(1, len(vals))
            if avg > best_len and not all(money.parse(v) is not None for v in vals if v.strip()):
                best, best_len = i, avg
        m["payee"] = best
    m["date_format"] = guess_date_format([r[m["date"]] for r in data if m["date"] is not None and m["date"] < len(r)])
    return m


def csv_parse(rows, m):
    """Rows of the file -> transactions, using mapping m. Rows that can't be read are counted in skipped."""
    out, skipped = [], 0
    data = rows[1:] if m.get("header") else rows

    def col(r, key):
        i = m.get(key)
        return r[i].strip() if i is not None and 0 <= i < len(r) else ""
    for r in data:
        d = _parse_date(col(r, "date"), m.get("date_format") or "%Y-%m-%d")
        if m.get("amount") is not None:
            amt = money.parse(col(r, "amount"))
        else:
            o, i = money.parse(col(r, "outflow"), 0), money.parse(col(r, "inflow"), 0)
            amt = (abs(i) - abs(o)) if (col(r, "outflow") or col(r, "inflow")) else None
        if d is None or amt is None:
            skipped += 1
            continue
        if m.get("flip"):
            amt = -amt
        out.append({"date": d, "amount": amt, "payee": col(r, "payee"), "notes": col(r, "notes"), "imported_id": None})
    return out, skipped


# ---------- OFX / QFX ----------

def _tag(block, name):
    mm = re.search(r"<%s>([^<\r\n]*)" % name, block, re.I)
    return mm.group(1).strip() if mm else ""


def ofx_parse(text):
    out = []
    for block in re.findall(r"<STMTTRN>(.*?)(?=</STMTTRN>|<STMTTRN>|</BANKTRANLIST>)", text, re.I | re.S):
        d = re.match(r"(\d{8})", _tag(block, "DTPOSTED") or _tag(block, "DTUSER"))
        amt = money.parse(_tag(block, "TRNAMT"))
        if not d or amt is None:
            continue
        try:
            date = dt.datetime.strptime(d.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        name = _unescape(_tag(block, "NAME") or _tag(block, "PAYEE"))
        memo = _unescape(_tag(block, "MEMO"))
        if not name:
            name, memo = memo, ""
        out.append({"date": date, "amount": amt, "payee": name, "notes": memo if memo != name else "",
                    "imported_id": _tag(block, "FITID") or None})
    if not out and "<OFX>" not in text.upper():
        raise ImportError_("That doesn't look like an OFX or QFX file.")
    return out


def _unescape(s):
    return s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")


# ---------- QIF ----------

def qif_parse(text, date_format=None):
    out, cur = [], {}
    dates = re.findall(r"^D(.+)$", text, re.M)
    fmt = date_format or _qif_date_format(dates)
    for line in text.splitlines():
        if not line:
            continue
        code, val = line[0], line[1:].strip()
        if code == "^":
            if cur.get("date") and cur.get("amount") is not None:
                out.append({"date": cur["date"], "amount": cur["amount"], "payee": cur.get("payee", ""),
                            "notes": cur.get("notes", ""), "imported_id": None})
            cur = {}
        elif code == "D":
            cur["date"] = _parse_date(val.replace("'", "/").replace(" ", ""), fmt)
        elif code in ("T", "U"):
            cur["amount"] = money.parse(val)
        elif code == "P":
            cur["payee"] = val
        elif code == "M":
            cur["notes"] = val
    return out


def _qif_date_format(values):
    vals = [v.replace("'", "/").replace(" ", "") for v in values]
    return guess_date_format(vals)


# ---------- matching and saving ----------

def match(conn, account_id, rows):
    """Mark rows that are already in the account: the same bank id, or the same amount within 3 days of an
    existing transaction that hasn't been matched to a bank row yet. Sets row["dupe"] (True/False) and
    row["match_id"] (an existing transaction to mark cleared)."""
    if not rows:
        return rows
    lo = min(r["date"] for r in rows) - dt.timedelta(days=4)
    hi = max(r["date"] for r in rows) + dt.timedelta(days=4)
    existing = conn.execute("SELECT id, date, amount, imported_id FROM transactions WHERE account_id = ? "
                            "AND parent_id IS NULL AND date BETWEEN ? AND ?", (account_id, lo.isoformat(),
                                                                               hi.isoformat())).fetchall()
    ids = {e["imported_id"] for e in existing if e["imported_id"]}
    ids |= {r[0] for r in conn.execute("SELECT imported_id FROM transactions WHERE account_id = ? AND imported_id "
                                       "IS NOT NULL", (account_id,))}
    used = set()
    for r in rows:
        r["dupe"], r["match_id"] = False, None
        r["key"] = r["imported_id"] or _hash(r)
        if r["key"] in ids:
            r["dupe"] = True
            continue
        for e in existing:
            if e["id"] in used or e["imported_id"] or e["amount"] != r["amount"]:
                continue
            if abs((money.parse_date(e["date"]) - r["date"]).days) <= 3:
                used.add(e["id"])
                r["dupe"], r["match_id"] = True, e["id"]
                break
    return rows


def _hash(r):
    """A stand-in bank id for files that don't have one (CSV, QIF), so importing the same file twice adds nothing."""
    return "h:" + hashlib.sha1(("%s|%s|%s" % (r["date"], r["amount"], (r["payee"] or "").lower())).encode()).hexdigest()[:20]


def save(conn, bid, user_id, account_id, rows):
    """Add the rows that aren't already there. Rules and each payee's usual category fill in the category.
    Returns (added, matched)."""
    rules = conn.execute("SELECT * FROM rules WHERE budget_id = ? AND enabled = 1 ORDER BY position, id",
                         (bid,)).fetchall()
    on_budget = conn.execute("SELECT on_budget FROM accounts WHERE id = ?", (account_id,)).fetchone()["on_budget"]
    added = matched = 0
    seen = set()
    for r in rows:
        if r.get("match_id"):
            conn.execute("UPDATE transactions SET cleared = 1, imported_id = ?, imported_payee = COALESCE(imported_payee, ?) "
                         "WHERE id = ? AND budget_id = ?", (r["key"], r["payee"], r["match_id"], bid))
            matched += 1
            continue
        if r.get("dupe") or r["key"] in seen:
            continue
        seen.add(r["key"])
        tx = {"payee": tidy_payee(r["payee"]), "imported_payee": r["payee"], "notes": r["notes"],
              "amount": r["amount"], "account_id": account_id, "category_id": None, "cleared": 1}
        engine.apply_rules(conn, bid, tx, rules)
        pid = engine.payee_id(conn, bid, tx["payee"]) if tx["payee"] else None
        cat = tx["category_id"]
        if cat is None and pid and on_budget:
            row = conn.execute("SELECT category_id FROM payees WHERE id = ?", (pid,)).fetchone()
            cat = row["category_id"] if row else None
        engine.add_tx(conn, bid, user_id, account_id, r["date"].isoformat(), r["amount"], pid,
                      cat if on_budget else None, tx["notes"], 1, imported_id=r["key"],
                      imported_payee=r["payee"], learn=False)
        added += 1
    return added, matched


def tidy_payee(s):
    """Bank descriptions are often shouty and full of reference numbers: "POS PURCHASE COSTCO WHOLESALE #123"."""
    s = " ".join((s or "").split())
    s = re.sub(r"^(POS|PURCHASE|DEBIT|CREDIT|VISA|INTERAC|PAYMENT|PRE-AUTH|PREAUTH|PAP|e-?Transfer)\s+(PURCHASE\s+)?", "",
               s, flags=re.I)
    s = re.sub(r"\s*(#\s*\d+|\d{4,})\s*$", "", s)
    if s.isupper() and len(s) > 3:
        s = " ".join(w.capitalize() if len(w) > 2 or not w.isalpha() else w for w in s.split())
    return s[:120]
