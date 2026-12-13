"""Money and months. Amounts are kept as whole cents (int): negative is money out, positive is money in."""
import datetime as dt
import re

CURRENCIES = {
    "CAD": ("$", "Canadian dollar"), "USD": ("$", "US dollar"), "EUR": ("€", "Euro"), "GBP": ("£", "British pound"),
    "AUD": ("$", "Australian dollar"), "NZD": ("$", "New Zealand dollar"), "CHF": ("CHF ", "Swiss franc"),
    "MXN": ("$", "Mexican peso"), "INR": ("₹", "Indian rupee"), "SEK": ("kr ", "Swedish krona"),
}


def symbol(currency):
    return CURRENCIES.get(currency or "CAD", ("$",))[0]


def fmt(cents, currency="CAD", sign=False, plain=False):
    """1234567 -> "$12,345.67", -500 -> "-$5.00". sign=True puts + in front of money in. plain = no symbol."""
    cents = int(cents or 0)
    neg = cents < 0
    whole, part = divmod(abs(cents), 100)
    text = "%s%s.%02d" % ("" if plain else symbol(currency), "{:,}".format(whole), part)
    if neg:
        return "-" + text
    return ("+" + text) if sign and cents > 0 else text


def to_input(cents):
    """Cents as the plain number shown in an amount box: 1234567 -> "12345.67", 0 -> ""."""
    cents = int(cents or 0)
    if not cents:
        return ""
    whole, part = divmod(abs(cents), 100)
    return "%s%d.%02d" % ("-" if cents < 0 else "", whole, part)


_NUM = re.compile(r"^[+-]?\d*(\.\d*)?$")


def parse(text, default=None):
    """What someone typed (or a bank wrote) -> cents. Handles "$1,234.56", "1 234,56", "(12.00)", "12-", "-$5".
    Simple sums like "50+25" work too. Returns default when it isn't a number."""
    s = str(text or "").strip()
    if not s:
        return default
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    if s.endswith("-") and len(s) > 1 and not re.search(r"[+*/]", s[:-1]):
        neg, s = True, s[:-1]
    s = re.sub(r"[^\d.,+\-*/]", "", s)   # currency signs, spaces, letters
    if not s:
        return default
    if re.search(r"\d[+*/]|\d-\d", s):
        v = _sum(s, None)
        if v is None:
            return default
        return -v if neg else v
    # Decide which of . and , is the decimal mark: the last one, if it's followed by 1-2 digits.
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = (head.replace(",", "") + "." + tail) if len(tail) in (1, 2) else s.replace(",", "")
    if not _NUM.match(s) or s in ("", "+", "-", ".", "-.", "+."):
        return default
    try:
        cents = int(round(float(s) * 100))
    except ValueError:
        return default
    return -cents if neg else cents


def _sum(expr, default):
    """A tiny calculator for amount boxes: + - * / and numbers, nothing else."""
    tokens = re.findall(r"\d+(?:[.,]\d+)?|[+\-*/]", expr)
    if "".join(tokens) != expr.replace(" ", ""):
        return default
    vals, ops = [], []
    prec = {"+": 1, "-": 1, "*": 2, "/": 2}

    def apply():
        b, a, op = vals.pop(), vals.pop(), ops.pop()
        vals.append(a + b if op == "+" else a - b if op == "-" else a * b if op == "*" else (a / b if b else 0))
    expect_num, sign = True, 1
    try:
        for t in tokens:
            if t in prec:
                if expect_num:
                    if t == "-":
                        sign = -sign
                        continue
                    if t == "+":
                        continue
                    return default
                while ops and prec[ops[-1]] >= prec[t]:
                    apply()
                ops.append(t)
                expect_num = True
            else:
                vals.append(sign * float(t.replace(",", ".")))
                sign, expect_num = 1, False
        while ops:
            apply()
    except IndexError:
        return default
    if len(vals) != 1:
        return default
    return int(round(vals[0] * 100))


# ---------- months ----------

def month_of(date):
    return str(date)[:7]


def this_month():
    return dt.date.today().strftime("%Y-%m")


def valid_month(m):
    return bool(re.fullmatch(r"(19|20|21)\d\d-(0[1-9]|1[0-2])", m or ""))


def month_add(m, n):
    y, mo = int(m[:4]), int(m[5:7])
    t = y * 12 + (mo - 1) + n
    return "%04d-%02d" % (t // 12, t % 12 + 1)


def months_between(a, b):
    """How many months from a to b (b - a)."""
    return (int(b[:4]) * 12 + int(b[5:7])) - (int(a[:4]) * 12 + int(a[5:7]))


def month_range(a, b):
    out, m = [], a
    while m <= b:
        out.append(m)
        m = month_add(m, 1)
    return out


def month_name(m, short=False, year=True):
    d = dt.date(int(m[:4]), int(m[5:7]), 1)
    text = d.strftime("%b" if short else "%B")
    if year is True or (year == "auto" and m[:4] != this_month()[:4]):
        text += (" '" + d.strftime("%y")) if short else (" " + d.strftime("%Y"))
    return text


def month_end(m):
    return (dt.date(int(m[:4]), int(m[5:7]), 1).replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)


def parse_date(s, default=None):
    try:
        d = dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return default
    return d if 1900 < d.year < 2200 else default
