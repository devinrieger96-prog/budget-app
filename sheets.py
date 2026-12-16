"""Budget spreadsheets (Excel, Google Sheets, CSV): find the past budget amounts and transactions in them.

read() turns the file into sheets of cells. find_tables() looks for three kinds of table in each sheet:
  "tx"      a list of transactions: a heading row with a date column and an amount column
  "months"  categories down the side and months across the top (an annual budget)
  "plan"    categories with a Budget/Planned column, and maybe an Actual one, for one month
Each table is then used as transactions ("tx"), budgeted amounts ("budget"), what was spent each month ("spent",
added as one transaction per category and month) or skipped. plan() works out what would be added without
writing anything, so it can be shown for review, and save() adds it.

Cells are None, numbers, text, or dates written as "YYYY-MM-DD" (so the state can be kept as JSON)."""
import collections
import datetime as dt
import hashlib
import io
import re
import zipfile

import engine
import importers
import money

MAX_ROWS, MAX_COLS, MAX_SHEETS = 20000, 60, 40
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
USES = {"tx": "Transactions", "budget": "Budget amounts", "spent": "Spending totals", "skip": "Skip"}
SIGNS = [("auto", "Work it out"), ("out", "All money out (spending)"), ("in", "All money in (income)"),
         ("asis", "Minus is money out"), ("flip", "Minus is money in")]

DATE_H = re.compile(r"^((transaction|trans|posted|posting|purchase|payment)\s*)?date$|^date\b|^day$|^when$")
AMOUNT_H = re.compile(r"^(amount|amt|cost|price|value|sum|\$|total|amount \(.*\))$|\bamount\b")
OUT_H = re.compile(r"debit|withdraw|expense|spent|spending|outflow|money out|^out$|^paid$|payment")
IN_H = re.compile(r"credit|deposit|income|inflow|money in|^in$|received|earned")
PAYEE_H = re.compile(r"payee|desc|merchant|vendor|store|^name$|^item|details|^what$|^transaction$|place|^where$|shop")
CAT_H = re.compile(r"categor|^type$|bucket|envelope|^class|^group$")
NOTES_H = re.compile(r"note|memo|comment|^reference")
ACCT_H = re.compile(r"account|^card$|paid with|payment method|^method$|^source$|^bank$")
PLAN_H = re.compile(r"^(planned|plan|budget|budgeted|projected|projection|estimated?|expected|allocated|target|"
                    r"goal|monthly budget|budget amount|planned amount)(\s*\(.*\))?$")
ACTUAL_H = re.compile(r"^(actual|actuals|spent|actual spent|actual amount|real|amount spent)(\s*\(.*\))?$")
SKIP_LABEL = re.compile(r"\btotal|^sum\b|^net\b|balance|remaining|left ?over|^difference|^diff\b|savings rate|^%|"
                        r"^grand|^subtotal|^variance|^over ?/ ?under|^cash flow")
INCOME_W = re.compile(r"income|salary|paycheque|paycheck|wage|earn|revenue|bonus|dividend|interest earned")
DIRECTION = {"expense": -1, "expenses": -1, "debit": -1, "out": -1, "withdrawal": -1, "spending": -1, "spent": -1,
             "income": 1, "credit": 1, "in": 1, "deposit": 1, "earned": 1, "refund": 1}


class SheetError(Exception):
    pass


# ---------- reading the file ----------

def read(filename, raw):
    """[{"name": sheet name, "rows": [[cell, ...], ...]}] for an .xlsx or .csv file."""
    name = (filename or "").lower()
    if name.endswith((".xls", ".ods", ".numbers")):
        raise SheetError("Save it as .xlsx (Excel workbook) or .csv first. In Google Sheets: File, Download, "
                         "Microsoft Excel.")
    if name.endswith((".xlsx", ".xlsm")) or raw[:2] == b"PK":
        return _read_xlsx(raw)
    rows = importers.csv_rows(importers.decode(raw))
    base = re.sub(r"\.(csv|tsv|txt)$", "", filename or "Sheet", flags=re.I)
    return [{"name": base[:60] or "Sheet", "rows": [[_cell(c) for c in r[:MAX_COLS]] for r in rows[:MAX_ROWS]]}]


def _read_xlsx(raw):
    import openpyxl   # only needed here
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise SheetError("That file couldn't be opened as an Excel workbook (%s)." % e.__class__.__name__)
    out = []
    for ws in wb.worksheets[:MAX_SHEETS]:
        rows = []
        for r in ws.iter_rows(values_only=True, max_row=MAX_ROWS):
            row = [_cell(v) for v in r[:MAX_COLS]]
            while row and row[-1] is None:
                row.pop()
            rows.append(row)
        while rows and not rows[-1]:
            rows.pop()
        if rows:
            out.append({"name": str(ws.title)[:60], "rows": rows})
    wb.close()
    if not out:
        raise SheetError("That workbook is empty.")
    return out


def _cell(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if 1900 < v.year < 2200 else None
    if isinstance(v, dt.date):
        return v.isoformat() if 1900 < v.year < 2200 else None
    if isinstance(v, (int, float)):
        return None if v != v else v   # NaN
    if isinstance(v, (dt.time, dt.timedelta)):
        return None
    s = " ".join(str(v).split())
    return s or None


def text(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def norm(s):
    return re.sub(r"[^a-z0-9%$]+", " ", text(s).lower()).strip()


_ISO = re.compile(r"^\d{4}-\d\d-\d\d$")
_AMOUNTISH = re.compile(r"^[+-]?\(?[+-]?(\d[\d,. ]*|\.\d+)\)?-?$")


def num(v):
    """A cell -> cents, or None when it isn't an amount."""
    if isinstance(v, (int, float)):
        return int(round(v * 100))
    if not isinstance(v, str) or _ISO.match(v):
        return None
    t = re.sub(r"[$€£¥₹\s]|\b(CAD|USD|EUR|GBP|AUD|NZD)\b", "", v, flags=re.I)
    if not _AMOUNTISH.match(t):
        return None
    return money.parse(v)


def date_of(v, fmt=None):
    if isinstance(v, str):
        if _ISO.match(v):
            return money.parse_date(v)
        return importers._parse_date(v, fmt) if fmt else None
    if isinstance(v, (int, float)) and 20000 < v < 80000:   # an Excel date that lost its date formatting
        return dt.date(1899, 12, 30) + dt.timedelta(days=int(v))
    return None


def month_of_cell(v):
    """(year or None, month) for a month heading: "Jan", "January 2024", "Jan-24", "2024-01", a date."""
    if isinstance(v, str) and _ISO.match(v):
        d = money.parse_date(v)
        return (d.year, d.month) if d else None
    if not isinstance(v, str):
        return None
    s = v.strip().lower()
    m = re.fullmatch(r"([a-z]{3})[a-z]*\.?(?:[\s\-'/,]+'?(\d{4}|\d{2}))?", s)
    if m and m.group(1) in MONTHS and (len(s) <= 4 or _full_month(s)):
        y = m.group(2)
        return (_year(y) if y else None, MONTHS.index(m.group(1)) + 1)
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})", s)
    if m and 1 <= int(m.group(2)) <= 12:
        return int(m.group(1)), int(m.group(2))
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{4})", s)
    if m and 1 <= int(m.group(1)) <= 12:
        return int(m.group(2)), int(m.group(1))
    return None


_FULL = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
         "november", "december", "sept"]


def _full_month(s):
    word = re.match(r"[a-z]+", s).group(0)
    return any(f.startswith(word) for f in _FULL)


def _year(y):
    y = int(y)
    return y + 2000 if y < 100 else y


def month_in_text(s):
    """A month named somewhere in a title or sheet name: "January 2024", "Budget - Mar 24", "2024-03"."""
    s = text(s).lower()
    m = re.search(r"\b(\d{4})[-/.](0?[1-9]|1[0-2])\b", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:[\s\-'/,]+'?(\d{4}|\d{2}))?\b", s)
    if m and _full_month(m.group(0)):
        return (_year(m.group(2)) if m.group(2) else None), MONTHS.index(m.group(1)) + 1
    return None


def year_in_text(s):
    m = re.search(r"\b(19[89]\d|20\d\d|21\d\d)\b", text(s))
    return int(m.group(1)) if m else None


# ---------- finding the tables ----------

def find_tables(sheets, filename=""):
    tables = []
    for si, sh in enumerate(sheets):
        found = _tables_in(sh["rows"])
        if not found:
            found = _fallback(sh["rows"])
        for t in found:
            t["sheet"] = si
            t["id"] = "t%d" % len(tables)
            t["title"] = _title(sh["rows"], t) or ""
            tables.append(t)
    years = collections.Counter()
    months = collections.Counter()
    for t in tables:
        if t["type"] == "tx":
            for d in _tx_dates(sheets[t["sheet"]]["rows"], t):
                years[d.year] += 1
                months["%04d-%02d" % (d.year, d.month)] += 1
    common_year = years.most_common(1)[0][0] if years else dt.date.today().year
    common_month = months.most_common(1)[0][0] if months else money.this_month()
    has_tx = any(t["type"] == "tx" for t in tables)
    for t in tables:
        sh = sheets[t["sheet"]]
        where = " ".join([sh["name"], t["title"], filename])
        t["use"] = "tx"
        if t["type"] == "months":
            y = year_in_text(sh["name"]) or year_in_text(t["title"]) or year_in_text(filename) or \
                _year_near_top(sh["rows"]) or common_year
            t["year"] = y
            low = where.lower()
            t["use"] = "spent" if (re.search(r"actual|spent|spending|tracker|expenses$|^income", sh["name"].lower())
                                   and not re.search(r"budget|plan|forecast|projected", low)) else "budget"
        elif t["type"] == "plan":
            mo = month_in_text(sh["name"]) or month_in_text(t["title"]) or _month_near_top(sh["rows"], t["head"])
            if mo:
                y = mo[0] or year_in_text(sh["name"]) or year_in_text(filename) or _year_near_top(sh["rows"]) or common_year
                t["month"], t["month_guessed"] = "%04d-%02d" % (y, mo[1]), False
            else:
                t["month"], t["month_guessed"] = common_month, True
            t["use"] = "budget"
            t["with_actual"] = bool(t["cols"].get("actual") is not None and not has_tx)
        t["sign"] = "auto"
        if t["type"] == "tx":
            t["date_format"] = _date_format(sh["rows"], t)
    return tables


def _header_kind(row):
    """What sort of heading row this is, if any: ("months", cols) / ("tx", [date cols]) / ("plan", cols) / None."""
    mcols = [(c, month_of_cell(v)) for c, v in enumerate(row)]
    mcols = [(c, m) for c, m in mcols if m]
    if len({m[1] for _, m in mcols}) >= 3:
        return "months", mcols
    heads = [(c, norm(v)) for c, v in enumerate(row) if isinstance(v, str)]
    if len(heads) < 2:
        return None
    dates = [c for c, h in heads if DATE_H.search(h)]
    amounts = [c for c, h in heads if AMOUNT_H.search(h) or OUT_H.search(h) or IN_H.search(h) or ACTUAL_H.search(h)]
    if dates and amounts:
        return "tx", dates
    plans = [c for c, h in heads if PLAN_H.search(h)]
    if plans:
        return "plan", plans
    return None


def _tables_in(rows):
    found = []
    for r, row in enumerate(rows[:5000]):
        k = _header_kind(row)
        if not k:
            continue
        kind, cols = k
        width = len(row)
        if kind == "months":
            first = cols[0][0]
            found.append({"type": "months", "head": r, "span": [0, max(width, first + 1)],
                          "months": [[c, m[0], m[1]] for c, m in cols]})
        elif kind == "tx":
            spans = _split(row, cols)
            for c0, c1 in spans:
                cmap = _tx_cols(row, c0, c1)
                if cmap.get("date") is not None and (cmap.get("amount") is not None or cmap.get("outflow") is not None
                                                     or cmap.get("inflow") is not None):
                    found.append({"type": "tx", "head": r, "span": [c0, c1], "cols": cmap, "header": True})
        else:
            for c0, c1 in _split(row, cols):
                plan = next(c for c in cols if c0 <= c < c1)
                actual = next((c for c in range(c0, c1) if c < len(row) and ACTUAL_H.search(norm(row[c]))), None)
                found.append({"type": "plan", "head": r, "span": [c0, c1], "cols": {"plan": plan, "actual": actual}})
    # A "Type" column holding Expense/Income says which way the money went; it isn't a category.
    for t in found:
        if t["type"] != "tx":
            continue
        cm = t["cols"]
        for c in range(t["span"][0], t["span"][1]):
            if c in cm.values() and c != cm.get("category"):
                continue
            vals = [norm(r[c]) for r in rows[t["head"] + 1:t["head"] + 200] if c < len(r) and r[c] is not None]
            if vals and sum(1 for v in vals if v in DIRECTION) >= len(vals) * .8:
                cm["direction"] = c
                if cm.get("category") == c:
                    cm["category"] = None
                break
    # A table runs until the next heading row that overlaps it.
    for t in found:
        t["end"] = len(rows)
        for o in found:
            if o is not t and o["head"] > t["head"] and o["head"] < t["end"] and \
                    o["span"][0] < t["span"][1] and t["span"][0] < o["span"][1]:
                t["end"] = o["head"]
        if t["type"] in ("months", "plan"):
            valcols = [c for c, _, _ in t["months"]] if t["type"] == "months" else [t["cols"]["plan"]]
            t["label"] = _label_col(rows, t, min(valcols))
    return [t for t in found if t["type"] == "tx" or t.get("label") is not None]


def _split(row, keys):
    """Heading rows with two tables side by side (Expenses | Income): each ends at the first blank column after
    its key column, and the next starts just after that (so its unlabelled category column is included)."""
    spans, start = [], 0
    for i, k in enumerate(keys):
        nxt = keys[i + 1] if i + 1 < len(keys) else None
        if nxt is None:
            end = max(len(row), k + 1)
        else:
            blanks = [c for c in range(k + 1, nxt) if row[c] is None]
            end = blanks[0] if blanks else nxt
        spans.append((start, end))
        start = end + 1 if (nxt is not None and end < nxt) else end
    return spans


def _tx_cols(row, c0, c1):
    m = {"date": None, "payee": None, "category": None, "notes": None, "amount": None, "outflow": None,
         "inflow": None, "account": None, "direction": None}
    heads = [(c, norm(row[c])) for c in range(c0, min(c1, len(row))) if isinstance(row[c], str)]

    def pick(key, rx, avoid=None):
        if m[key] is not None:
            return
        for c, h in heads:
            if rx.search(h) and c not in m.values() and not (avoid and avoid.search(h)):
                m[key] = c
                return
    pick("date", DATE_H)
    pick("amount", AMOUNT_H)
    if m["amount"] is None:
        pick("outflow", OUT_H)
        pick("inflow", IN_H)
        if m["outflow"] is None and m["inflow"] is None:
            pick("amount", ACTUAL_H)
    pick("category", re.compile(r"categor"))
    pick("category", CAT_H)
    pick("account", ACCT_H)
    pick("payee", PAYEE_H, avoid=ACCT_H)
    pick("notes", NOTES_H)
    return m


def _label_col(rows, t, first_val):
    """The column with the category names: the one left of the amounts holding the most text."""
    best, best_n = None, 0
    lo = t["span"][0]
    for c in range(lo, first_val):
        n = sum(1 for r in rows[t["head"] + 1:t["end"]] if c < len(r) and isinstance(r[c], str) and num(r[c]) is None)
        if n > best_n:
            best, best_n = c, n
    return best


def _fallback(rows):
    """A sheet without heading words: a plain list of transactions (like a bank's CSV), if it is one."""
    srows = [[text(c) for c in r] for r in rows[:20000] if any(c is not None for c in r)]
    if len(srows) < 2:
        return []
    try:
        g = importers.guess_mapping(srows)
    except (ValueError, IndexError):
        return []
    if g["date"] is None or (g["amount"] is None and g["outflow"] is None):
        return []
    cols = {"date": g["date"], "payee": g["payee"], "category": None, "notes": g["notes"], "amount": g["amount"],
            "outflow": g["outflow"], "inflow": g["inflow"], "account": None, "direction": None}
    head = 0 if g["header"] else -1
    return [{"type": "tx", "head": head, "end": len(rows), "span": [0, max(len(r) for r in rows)], "cols": cols,
             "header": g["header"]}]


def _title(rows, t):
    """Text just above a table ("Expenses", "Income", "January 2024")."""
    for r in range(t["head"] - 1, max(-1, t["head"] - 4), -1):
        row = rows[r] if r >= 0 else []
        for c in range(t["span"][0], min(t["span"][1], len(row))):
            if isinstance(row[c], str) and num(row[c]) is None and not _ISO.match(row[c]):
                return row[c][:60]
    return ""


def _year_near_top(rows):
    for row in rows[:6]:
        for v in row:
            y = year_in_text(v) if isinstance(v, str) else None
            if y:
                return y
    return None


def _month_near_top(rows, before):
    for row in rows[:min(before, 8)]:
        for v in row:
            if isinstance(v, str):
                m = month_in_text(v)
                if m and m[0]:
                    return m
    return None


def _tx_dates(rows, t):
    fmt = _date_format(rows, t)
    for r in rows[t["head"] + 1:t["end"]]:
        c = t["cols"].get("date")
        if c is not None and c < len(r):
            d = date_of(r[c], fmt)
            if d:
                yield d


def _date_format(rows, t):
    c = t["cols"].get("date")
    vals = [r[c] for r in rows[t["head"] + 1:t["end"]][:200] if c is not None and c < len(r) and isinstance(r[c], str)
            and not _ISO.match(r[c])]
    return importers.guess_date_format(vals) if vals else "%Y-%m-%d"


# ---------- what would be added ----------

def _key(name):
    return norm(re.sub(r"[^\w\s&/-]", "", text(name)))   # emoji and stray marks don't stop a match


def plan(conn, bid, state):
    """Everything the import would add, worked out without writing. Rows already in the budget are marked."""
    sheets, tables, opts = state["sheets"], state["tables"], state.get("opts", {})
    existing, income_cats, groups = {}, set(), {}
    for g, cats in engine.categories(conn, bid):
        groups[_key(g["name"])] = g
        for c in cats:
            existing.setdefault(_key(c["name"]), c["id"])
            if g["is_income"]:
                income_cats.add(_key(c["name"]))
    cats = {}          # key -> {"name", "group", "income", "id" (existing) or None}

    def cat(name, group=None, income=False):
        k = _key(name)
        if not k:
            return None
        if k not in cats:
            cats[k] = {"name": " ".join(text(name).split())[:80], "group": group, "income": income or k in income_cats,
                       "id": existing.get(k)}
        elif group and not cats[k]["group"]:
            cats[k]["group"] = group
        return k

    budget, spent, txs, skipped = [], [], [], 0
    per = {}
    # Budget grids first, so the categories keep their groups when transactions use them too.
    for t in tables:
        if t["type"] == "tx" or t["use"] == "skip":
            continue
        rows = sheets[t["sheet"]]["rows"]
        sname = sheets[t["sheet"]]["name"]
        section_income = bool(INCOME_W.search((t.get("title") or "").lower()) or INCOME_W.search(sname.lower()))
        group, group_income = None, False
        if t["type"] == "months":
            cols = [(c, "%04d-%02d" % (y or t["year"], m)) for c, y, m in t["months"]]
        else:
            cols = [(t["cols"]["plan"], t["month"])]
            actual = t["cols"].get("actual")
        found = []
        for r in rows[t["head"] + 1:t["end"]]:
            label = text(r[t["label"]]) if t["label"] < len(r) else ""
            if not label.strip() or num(label) is not None:
                continue
            vals = [(mo, num(r[c]) if c < len(r) else None) for c, mo in cols]
            act = num(r[actual]) if t["type"] == "plan" and actual is not None and actual < len(r) else None
            if all(v is None for _, v in vals) and act is None:
                if not SKIP_LABEL.search(label.lower()):
                    group, group_income = label[:60], bool(INCOME_W.search(label.lower()))
                continue
            if SKIP_LABEL.search(label.lower()):
                continue
            income = group_income or section_income
            k = cat(label, group or (None if not t.get("title") or _generic(t["title"]) else t["title"]), income)
            if not k:
                continue
            if t["type"] == "plan":
                if vals[0][1]:
                    budget.append((k, vals[0][0], abs(vals[0][1])))
                    found.append((label, vals[0][0], vals[0][1]))
                if t.get("with_actual") and act:
                    spent.append((k, t["month"], abs(act), sname))
            else:
                for mo, v in vals:
                    if v:
                        (budget if t["use"] == "budget" else spent).append(
                            (k, mo, abs(v)) if t["use"] == "budget" else (k, mo, abs(v), sname))
                        found.append((label, mo, v))
        per[t["id"]] = {"count": len(found), "preview": found[:12],
                        "months": sorted({f[1] for f in found})}

    for t in tables:
        if t["type"] != "tx" or t["use"] == "skip":
            continue
        rows = sheets[t["sheet"]]["rows"]
        sname = sheets[t["sheet"]]["name"]
        c = t["cols"]
        fmt = t.get("date_format") or _date_format(rows, t)
        title = ((t.get("title") or "") + " " + sname).lower()
        signed = c.get("amount") is not None and any(
            (num(r[c["amount"]]) or 0) < 0 for r in rows[t["head"] + 1:t["end"]] if c["amount"] < len(r))
        found, bad = [], 0

        def get(r, key):
            i = c.get(key)
            return r[i] if i is not None and i < len(r) else None
        for r in rows[t["head"] + 1:t["end"]]:
            if not any(v is not None for v in r[t["span"][0]:t["span"][1]]):
                continue
            d = date_of(get(r, "date"), fmt)
            if c.get("amount") is not None:
                amt = num(get(r, "amount"))
                two = False
            else:
                o, i = num(get(r, "outflow")), num(get(r, "inflow"))
                amt = None if o is None and i is None else abs(i or 0) - abs(o or 0)
                two = True
            payee, catname = text(get(r, "payee")), text(get(r, "category"))
            if d is None or amt is None or not amt:
                if get(r, "date") is not None or get(r, "amount") is not None:
                    bad += 1
                continue
            if SKIP_LABEL.search(payee.lower()) and not catname or SKIP_LABEL.search(catname.lower()):
                continue
            k = _key(catname)
            income = bool(k and (k in income_cats or (k in cats and cats[k]["income"])))
            sign = t.get("sign", "auto")
            if sign == "auto":
                direction = DIRECTION.get(norm(get(r, "direction"))) if c.get("direction") is not None else None
                if two or signed:
                    sign = "asis"
                elif direction:
                    amt = direction * abs(amt)
                    sign = "asis"
                elif re.search(r"\bincome|deposit|earning", title) and not re.search(r"expense|spending", title):
                    sign = "in"
                elif re.search(r"expense|spending|purchase", title):
                    sign = "out"
                else:
                    sign = "in" if income else "out"
            if sign == "out":
                amt = -abs(amt)
            elif sign == "in":
                amt = abs(amt)
            elif sign == "flip":
                amt = -amt
            if catname:
                k = cat(catname, None, income or (amt > 0 and sign == "in"))
            notes = text(get(r, "notes"))
            if not payee and notes:
                payee, notes = notes, ""
            found.append({"date": d, "amount": amt, "payee": payee[:120], "notes": notes[:300], "cat": k or None,
                          "account": text(get(r, "account"))[:60], "table": t["id"]})
        skipped += bad
        txs.extend(found)
        per[t["id"]] = {"count": len(found), "bad": bad, "preview": found[:12],
                        "months": sorted({money.month_of(f["date"].isoformat()) for f in found})}

    # A new category that only came from transactions is income when most of its money came in.
    flow = collections.defaultdict(int)
    for tx in txs:
        if tx["cat"]:
            flow[tx["cat"]] += 1 if tx["amount"] > 0 else -1
    for k, v in cats.items():
        if v["id"] is None and not v["group"] and k in flow:
            v["income"] = flow[k] > 0

    # Monthly totals become one transaction per category and month, on the month's last day.
    today = dt.date.today()
    for k, mo, cents, sname in spent:
        d = min(money.month_end(mo), today)
        income = cats[k]["income"]
        txs.append({"date": d, "amount": cents if income else -cents, "payee": "Monthly total",
                    "notes": "From %s" % sname, "cat": k, "account": "", "table": "spent",
                    "imported_id": "g:" + _sha("%s|%s|%s" % (mo, k, sname))})

    # Which account each transaction goes to.
    accts = conn.execute("SELECT id, name FROM accounts WHERE budget_id = ? AND closed = 0 ORDER BY position, id",
                         (bid,)).fetchall()
    by_name = {_key(a["name"]): a["id"] for a in accts}
    target = opts.get("account")
    new_name = (opts.get("new_account") or "From spreadsheet").strip()[:60] or "From spreadsheet"
    use_col = opts.get("account_col", True)
    new_accounts = []
    for tx in txs:
        name = tx["account"] if use_col else ""
        if name:
            aid = by_name.get(_key(name))
            tx["acct"] = aid if aid else "new:" + name
            if not aid and name not in new_accounts:
                new_accounts.append(name)
        elif target and str(target).isdigit() and int(target) in by_name.values():
            tx["acct"] = int(target)
        else:
            tx["acct"] = "new:" + new_name
            if new_name not in new_accounts:
                new_accounts.append(new_name)

    # Keys that make importing the same file twice add nothing, then what's already in each account.
    seen = collections.Counter()
    for tx in txs:
        if not tx.get("imported_id"):
            base = "%s|%s|%s|%s" % (tx["date"], tx["amount"], tx["payee"].lower(), tx["cat"] or "")
            seen[base] += 1
            tx["imported_id"] = "s:" + _sha("%s|%d" % (base, seen[base]))
    for aid in {tx["acct"] for tx in txs if isinstance(tx["acct"], int)}:
        importers.match(conn, aid, [tx for tx in txs if tx["acct"] == aid])
    for tx in txs:
        tx.setdefault("dupe", False)
        tx.setdefault("match_id", None)
        tx["key"] = tx["imported_id"]

    # Budget amounts that are already set are kept unless asked to replace them.
    overwrite = bool(opts.get("overwrite"))
    have = {}
    if budget:
        for b in conn.execute("SELECT b.category_id, b.month, b.amount FROM budgeted b JOIN categories c "
                              "ON c.id = b.category_id WHERE c.budget_id = ?", (bid,)):
            have[(b["category_id"], b["month"])] = b["amount"]
    merged = {}
    for k, mo, cents in budget:
        merged[(k, mo)] = cents   # the same category and month in two tables: the later one wins
    entries, kept = [], 0
    for (k, mo), cents in sorted(merged.items(), key=lambda x: (x[0][1], x[0][0])):
        cid = cats[k]["id"]
        if cid and (cid, mo) in have and not overwrite:
            if have[(cid, mo)] != cents:
                kept += 1
            continue
        entries.append({"cat": k, "month": mo, "amount": cents})

    used = {e["cat"] for e in entries} | {tx["cat"] for tx in txs if tx["cat"] and not tx["dupe"]}
    new_cats = [dict(v, key=k) for k, v in cats.items() if v["id"] is None and k in used]
    for nc in new_cats:
        nc["group"] = nc["group"] or ("Income" if nc["income"] else "From spreadsheet")
        nc["new_group"] = _key(nc["group"]) not in groups
    new_tx = [tx for tx in txs if not tx["dupe"]]
    all_months = sorted({e["month"] for e in entries})
    tx_dates = [tx["date"] for tx in new_tx]
    return {"cats": cats, "new_cats": new_cats, "budget": entries, "budget_kept": kept, "budget_months": all_months,
            "txs": txs, "new_tx": len(new_tx), "matched": sum(1 for tx in txs if tx["match_id"]),
            "dupes": sum(1 for tx in txs if tx["dupe"] and not tx["match_id"]), "skipped": skipped,
            "new_accounts": [n for n in new_accounts if any(tx["acct"] == "new:" + n and not tx["dupe"] for tx in txs)],
            "tx_from": min(tx_dates) if tx_dates else None, "tx_to": max(tx_dates) if tx_dates else None,
            "per": per, "uncategorized": sum(1 for tx in new_tx if not tx["cat"])}


def _generic(title):
    if month_in_text(title) or year_in_text(title):
        return True
    return bool(re.fullmatch(r"(monthly |annual |yearly |my )?(budget|expenses?|spending|categories|category|"
                             r"summary|planned|plan|overview|sheet\d*)( \d{4})?", norm(title)))


def _sha(s):
    return hashlib.sha1(s.encode()).hexdigest()[:20]


# ---------- adding it ----------

def save(conn, bid, user_id, p):
    """Add what plan() found. Returns counts."""
    counts = {"categories": 0, "groups": 0, "budgeted": 0, "transactions": 0, "matched": 0, "accounts": 0}
    gids = {_key(g["name"]): g["id"] for g, _ in engine.categories(conn, bid)}
    income_gid = conn.execute("SELECT id FROM groups WHERE budget_id = ? AND is_income = 1 ORDER BY position, id "
                              "LIMIT 1", (bid,)).fetchone()
    cat_ids = {k: v["id"] for k, v in p["cats"].items() if v["id"]}
    for nc in p["new_cats"]:
        gk = _key(nc["group"])
        if nc["income"] and income_gid and (gk == "income" or gk not in gids):
            gid = income_gid["id"]
        elif gk in gids:
            gid = gids[gk]
        else:
            pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM groups WHERE budget_id = ?",
                               (bid,)).fetchone()[0]
            gid = conn.execute("INSERT INTO groups (budget_id, name, is_income, position) VALUES (?,?,?,?)",
                               (bid, nc["group"][:60], 1 if nc["income"] else 0, pos)).lastrowid
            gids[gk] = gid
            counts["groups"] += 1
            if nc["income"] and not income_gid:
                income_gid = {"id": gid}
        pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM categories WHERE group_id = ?",
                           (gid,)).fetchone()[0]
        cat_ids[nc["key"]] = conn.execute("INSERT INTO categories (budget_id, group_id, name, position) VALUES (?,?,?,?)",
                                          (bid, gid, nc["name"], pos)).lastrowid
        counts["categories"] += 1
    for e in p["budget"]:
        engine.set_budgeted(conn, cat_ids[e["cat"]], e["month"], e["amount"])
        counts["budgeted"] += 1

    acct_ids = {}
    on_budget = {r["id"]: r["on_budget"] for r in conn.execute("SELECT id, on_budget FROM accounts WHERE budget_id = ?",
                                                                (bid,))}
    rules = conn.execute("SELECT * FROM rules WHERE budget_id = ? AND enabled = 1 ORDER BY position, id",
                         (bid,)).fetchall()
    for tx in sorted(p["txs"], key=lambda x: x["date"]):
        if tx["match_id"]:
            conn.execute("UPDATE transactions SET cleared = 1, imported_id = ? WHERE id = ? AND budget_id = ?",
                         (tx["key"], tx["match_id"], bid))
            counts["matched"] += 1
            continue
        if tx["dupe"]:
            continue
        aid = tx["acct"]
        if not isinstance(aid, int):
            if aid not in acct_ids:
                acct_ids[aid] = engine.new_account(conn, bid, aid[4:], "checking", True, 0, tx["date"].isoformat(),
                                                   user_id)
                on_budget[acct_ids[aid]] = 1
                counts["accounts"] += 1
            aid = acct_ids[aid]
        cid = cat_ids.get(tx["cat"]) if tx["cat"] else None
        payee = importers.tidy_payee(tx["payee"]) if tx["table"] != "spent" else tx["payee"]
        if cid is None:
            t = {"payee": payee, "imported_payee": tx["payee"], "notes": tx["notes"], "amount": tx["amount"],
                 "account_id": aid, "category_id": None, "cleared": 1}
            engine.apply_rules(conn, bid, t, rules)
            payee, cid = t["payee"], t["category_id"]
        pid = engine.payee_id(conn, bid, payee) if payee else None
        if cid is None and pid:
            row = conn.execute("SELECT category_id FROM payees WHERE id = ?", (pid,)).fetchone()
            cid = row["category_id"] if row else None
        ob = on_budget.get(aid, 1)
        engine.add_tx(conn, bid, user_id, aid, tx["date"].isoformat(), tx["amount"], pid, cid if ob else None,
                      tx["notes"], 1, imported_id=tx["key"], imported_payee=tx["payee"] or None,
                      learn=bool(cid) and tx["table"] != "spent")
        counts["transactions"] += 1
    return counts
