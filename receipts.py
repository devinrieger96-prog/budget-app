"""Turn the lines read off a receipt photo into a transaction: who it was, when, and how much.

Receipts all look different and the photo text is never perfect, so every part is a best guess that the
person checks in the Add a transaction sheet before saving. Nothing here is stored."""
import datetime as dt
import difflib
import re

# An amount with cents: 12.34, 1,234.56, 12,34, $ 12.34, 12.34- (a refund). OCR sometimes puts a space
# before the cents ("12. 34") or reads the point as a comma.
_MONEY = re.compile(r"(?<![\d/:.,])(-?)\$?\s?(\d{1,3}(?:,\d{3})+|\d{1,6})\s?[.,]\s?(\d{2})(?![\d/:%])(-?)")

# Words that mark the line with the amount paid. Higher = more sure it's the one.
_TOTAL_WORDS = [
    (5, re.compile(r"\b(grand\s*total|total\s*due|amount\s*due|balance\s*due|total\s*to\s*pay|montant\s*d[uû]|"
                   r"amount\s*paid|total\s*paid|total\s*charged|total\s*amount|total\s*sale|total\s*purchase|net\s*total|order\s*total|invoice\s*total)\b", re.I)),
    (4, re.compile(r"\b(t[o0]ta[l1]|tota|totai|t[o0]tal)\b", re.I)),
    (2, re.compile(r"\b(visa|master\s*card|mastercard|amex|american\s*express|debit|interac|credit|card|"
                   r"tend(?:er|ered)?|paid|payment|charged|purchase|approved|cash)\b", re.I)),
]
# Lines with "total" in them that aren't what was paid.
_NOT_TOTAL = re.compile(r"\b(sub\s*-?\s*t[o0]tal|subt[o0]tal|savings?|saved|you\s*saved|discount|items?\s*sold|"
                        r"number\s*of\s*items|item\s*count|tax|hst|gst|pst|qst|vat|tip|gratuity|change|"
                        r"points?|rewards?|before\s*tax|pre-?tax|tot(?:al)?\s*qty|qty|savings\s*total)\b", re.I)

_MONTHS = {m: i for i, names in enumerate([
    ("jan", "january", "janv", "janvier"), ("feb", "february", "fev", "fevr", "fevrier", "février", "févr"),
    ("mar", "march", "mars"), ("apr", "april", "avr", "avril"), ("may", "mai"), ("jun", "june", "juin"),
    ("jul", "july", "juil", "juillet"), ("aug", "august", "aou", "aout", "août"),
    ("sep", "sept", "september", "septembre"), ("oct", "october", "octobre"), ("nov", "november", "novembre"),
    ("dec", "december", "déc", "decembre", "décembre")], 1) for m in names}
_MON = "(" + "|".join(sorted(map(re.escape, _MONTHS), key=len, reverse=True)) + r")\.?"
_DATE_YMD = re.compile(r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_DATE_NUM = re.compile(r"(?<!\d)(\d{1,2})\s?[-/.]\s?(\d{1,2})\s?[-/.]\s?(\d{4}|\d{2})(?!\d)")
_DATE_MDY = re.compile(_MON + r"\s*(\d{1,2})(?:st|nd|rd|th)?,?\s*(20\d{2}|\d{2})?(?!\d)", re.I)
_DATE_DMY = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s-]*" + _MON + r"[\s,-]*(20\d{2}|\d{2})?(?!\d)", re.I)

# Lines near the top that aren't the store's name.
_NOT_NAME = re.compile(
    r"(https?:|www\.|\.com|\.ca|@|\btel\b|\bphone\b|\bph\b|\bfax\b|receipt|invoice|welcome|thank|customer|copy|"
    r"\bstore\s*#|\bstore\s*no|\bstore\s*\d|\breg\b|\bregister\b|\blane\b|\bcashier\b|\bserver\b|\btable\b|"
    r"\bguest|\border\b|\btrans\b|\btransaction\b|\bterminal\b|\bmerchant\b|\bgst\b|\bhst\b|\bbn\b|\bvat\b|"
    r"\bstreet\b|\bst\.?$|\bave\b|\bavenue\b|\bblvd\b|\broad\b|\brd\.?$|\bdrive\b|\bdr\.?$|\bhwy\b|"
    r"\bsuite\b|\bunit\b|\bdate\b|\btime\b|\bopen\b|\bhours\b|\bsale\b|\bsales\b)", re.I)
_POSTAL = re.compile(r"\b[A-Z]\d[A-Z]\s?\d[A-Z]\d\b|\b\d{5}(?:-\d{4})?\b|\b[A-Z]{2}\s+\d{5}\b", re.I)
_PHONE = re.compile(r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")


def amounts(line):
    """Every amount with cents on a line, in cents (money out is positive here)."""
    out = []
    for m in _MONEY.finditer(line):
        whole = re.sub(r"[,\s]", "", m.group(2))
        cents = int(whole) * 100 + int(m.group(3))
        out.append(-cents if (m.group(1) or m.group(4)) else cents)
    return out


def find_total(lines):
    """The amount paid, in cents, or None. Looks for the total line; failing that, the card payment line;
    failing that, the biggest amount on the receipt."""
    best = None   # (score, position, cents)
    for i, line in enumerate(lines):
        for score, pat in _TOTAL_WORDS:
            if not pat.search(line):
                continue
            if score >= 4 and _NOT_TOTAL.search(line):
                break
            if score == 2 and _NOT_TOTAL.search(line) and not re.search(r"total", line, re.I):
                break
            found = [a for a in amounts(line) if a > 0]
            # "TOTAL" on one line and the number on the next (a big font that wrapped).
            if not found and score >= 4 and i + 1 < len(lines) and not re.search(r"[a-z]{3}", lines[i + 1], re.I):
                found = [a for a in amounts(lines[i + 1]) if a > 0]
            if found:
                cand = (score, max(found), -i)
                # Several "TOTAL" lines (total, then total paid): the biggest, then the lowest on the page.
                if best is None or cand > best:
                    best = cand
            break
    if best:
        return best[1]
    every = [a for line in lines for a in amounts(line) if 0 < a < 10_000_00]
    return max(every) if every else None


def _year(y, today):
    if y is None:
        return today.year
    y = int(y)
    return y + 2000 if y < 100 else y


def _fits(d, today):
    """A receipt date: not in the future (a day's grace for time zones) and not more than two years old."""
    return today - dt.timedelta(days=730) <= d <= today + dt.timedelta(days=1)


def _make(y, m, d):
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def find_date(lines, today=None):
    """The date on the receipt, or None. Numeric dates like 03/04/26 could be March 4 or April 3: the one
    closest to today (and not in the future) wins, which is nearly always right for a receipt kept a day or two."""
    today = today or dt.date.today()
    found = []
    for i, line in enumerate(lines):
        text = line.replace("O", "0") if re.search(r"\d[O]\d|[O]\d[/-]|\d[/-][O]", line) else line
        for m in _DATE_YMD.finditer(text):
            found.append((i, [_make(int(m.group(1)), int(m.group(2)), int(m.group(3)))]))
        for m in _DATE_NUM.finditer(text):
            a, b, y = int(m.group(1)), int(m.group(2)), _year(m.group(3), today)
            found.append((i, [_make(y, a, b), _make(y, b, a)]))
        for m in _DATE_MDY.finditer(text):
            found.append((i, [_make(_year(m.group(3), today), _MONTHS[m.group(1).lower()], int(m.group(2)))]))
        for m in _DATE_DMY.finditer(text):
            found.append((i, [_make(_year(m.group(3), today), _MONTHS[m.group(2).lower()], int(m.group(1)))]))
    best = None
    for i, options in found:
        for d in options:
            if d and _fits(d, today):
                key = ((today - d).days, i)
                if best is None or key < best[0]:
                    best = (key, d)
    return best[1] if best else None


def _tidy(name):
    name = re.sub(r"[^\w&'.\- ]", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .-'")
    # Specks at either end that the photo read as a letter ("r METRO", "COSTCO i").
    words = name.split()
    while len(words) > 1 and re.fullmatch(r"[a-z|!.,'\-]", words[0]):
        words.pop(0)
    while len(words) > 1 and re.fullmatch(r"[a-z|!.,'\-]", words[-1]):
        words.pop()
    name = " ".join(words)
    if name.isupper() or name.islower():
        name = " ".join(w if (len(w) <= 3 and w.isupper() and not w.isalpha()) else w.capitalize()
                        for w in name.split())
    return name[:80]


def find_payee(lines, known=()):
    """(payee, raw line) from the top of the receipt. A payee already in the budget wins when the receipt
    mentions it, so its usual category comes along."""
    top = [ln for ln in lines[:12] if ln.strip()]
    text = " ".join(top).lower()
    squeezed = re.sub(r"[^a-z0-9]", "", text)
    # 1. A payee they already use, written somewhere near the top ("COSTCO WHOLESALE #123" -> Costco).
    hits = []
    for name in known:
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        if len(key) >= 4 and key in squeezed:
            hits.append((len(key), name))
    if hits:
        name = max(hits)[1]
        raw = next((ln for ln in top if re.sub(r"[^a-z0-9]", "", ln.lower()).find(
            re.sub(r"[^a-z0-9]", "", name.lower())) >= 0), name)
        return name, raw
    # 2. The first line that looks like a name: mostly letters, not an address, phone number or date.
    for ln in top[:8]:
        if _NOT_NAME.search(ln) or _POSTAL.search(ln) or _PHONE.search(ln) or amounts(ln):
            continue
        if find_date([ln]):
            continue
        letters = sum(c.isalpha() for c in ln)
        if letters < 3 or letters < 0.6 * len(ln.replace(" ", "")):
            continue
        name = _tidy(ln)
        if len(name) < 3:
            continue
        # 3. Close to a payee they already use (the photo read one letter wrong)?
        close = difflib.get_close_matches(name.lower(), [k.lower() for k in known], n=1, cutoff=0.82)
        if close:
            name = next(k for k in known if k.lower() == close[0])
        return name, ln
    return "", ""


def read(lines, known_payees=(), today=None):
    """{"payee", "raw_payee", "date" (date or None), "total" (cents or None)} from the receipt's lines."""
    payee, raw = find_payee(lines, known_payees)
    return {"payee": payee, "raw_payee": raw, "date": find_date(lines, today), "total": find_total(lines)}
