"""Read the text off a photo (here, a receipt). The same reader as the Pantry app's recipe photos.

Everything happens on the server with Tesseract, so photos never leave it. The page is read once to
find the words; they're put back into lines here (which copes with a page photographed at an angle),
and if the page is in two columns (ingredients beside the method) each column is then read again on
its own, which is far more accurate than reading across both."""
import io
import os
import re
import statistics
import subprocess
import tempfile

from PIL import Image, ImageChops, ImageFilter, ImageOps

try:  # iPhone photos (HEIC) when the browser sends them as they are
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:  # pragma: no cover
    pass

LANG = os.environ.get("OCR_LANG", "eng").strip() or "eng"
LONG_EDGE = 2400      # big enough for small print, small enough to read in a few seconds
TIMEOUT = 60
Image.MAX_IMAGE_PIXELS = 80_000_000


class OcrFailed(Exception):
    pass


class Line:
    """One line of text and where it sits on the page."""
    __slots__ = ("text", "x0", "y0", "x1", "y1", "size")

    def __init__(self, words):
        self.text = " ".join(w["text"] for w in words)
        self.x0 = min(w["x"] for w in words)
        self.y0 = min(w["y"] for w in words)
        self.x1 = max(w["x"] + w["w"] for w in words)
        self.y1 = max(w["y"] + w["h"] for w in words)
        # Letter height, ignoring commas and other specks: this is how the title is told from the rest.
        heights = [w["h"] for w in words if len(w["text"]) > 1] or [w["h"] for w in words]
        self.size = statistics.median(heights)


def available():
    try:
        subprocess.run(["tesseract", "--version"], capture_output=True, timeout=10, check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _prepare(data):
    try:
        im = Image.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im)   # phones store "this side up" beside the picture
        im = im.convert("L")
    except Exception:
        raise OcrFailed("That file isn't a photo Budget can open. Try a JPEG or PNG.")
    w, h = im.size
    if min(w, h) < 200:
        raise OcrFailed("That photo is too small to read.")
    scale = LONG_EDGE / max(w, h)
    if scale < 1 or scale > 1.3:
        im = im.resize((max(1, round(w * min(scale, 2.5))), max(1, round(h * min(scale, 2.5)))), Image.LANCZOS)
    return ImageOps.autocontrast(_flatten(im), cutoff=1)


def _flatten(im):
    """Even out shadows and uneven light: take away the brightness of the paper around each spot, so the
    writing is dark on white everywhere, even in the corner your hand was shading."""
    w, h = im.size
    small = im.resize((max(1, w // 16), max(1, h // 16)), Image.BOX)
    paper = small.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(4)).resize((w, h), Image.BILINEAR)
    return ImageOps.invert(ImageChops.subtract(paper, im))


def _upright(im):
    """Turn a page that was photographed sideways or upside down the right way up."""
    with tempfile.NamedTemporaryFile(suffix=".png") as f:
        im.save(f, "PNG")
        f.flush()
        try:
            out = subprocess.run(["tesseract", f.name, "-", "--psm", "0"], capture_output=True, timeout=TIMEOUT)
        except FileNotFoundError:
            raise OcrFailed("Reading photos isn't set up on this server (Tesseract is missing).")
        except subprocess.TimeoutExpired:
            return im
    info = {}
    for row in out.stdout.decode("utf-8", "replace").splitlines():
        k, _, v = row.partition(":")
        info[k.strip()] = v.strip()
    try:
        turn, sure = int(info.get("Rotate", 0)), float(info.get("Orientation confidence", 0))
    except ValueError:
        return im
    return im.rotate(-turn, expand=True) if turn in (90, 180, 270) and sure >= 2 else im


def _tesseract(im, psm):
    """Every word it can find, with its box on the page and how sure it is (0-100)."""
    with tempfile.NamedTemporaryFile(suffix=".png") as f:
        im.save(f, "PNG")
        f.flush()
        try:
            out = subprocess.run(["tesseract", f.name, "-", "-l", LANG, "--psm", str(psm), "tsv"],
                                 capture_output=True, timeout=TIMEOUT)
        except FileNotFoundError:
            raise OcrFailed("Reading photos isn't set up on this server (Tesseract is missing).")
        except subprocess.TimeoutExpired:
            raise OcrFailed("That photo took too long to read. Try a closer, sharper one.")
    if out.returncode != 0:
        raise OcrFailed("Couldn't read that photo. Try again with more light and the page flat.")
    words = []
    for row in out.stdout.decode("utf-8", "replace").splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or c[0] != "5" or not c[11].strip():
            continue
        try:
            conf = float(c[10])
        except ValueError:
            conf = 0
        w, h = int(c[8]), int(c[9])
        if w > 0 and h > 0:
            words.append({"text": c[11].strip(), "x": int(c[6]), "y": int(c[7]), "w": w, "h": h, "conf": conf})
    return words


# ---------- putting the words back into lines, in the order a person would read them ----------
# Tesseract finds the words reliably, but on a photo taken at an angle it often groups them into the
# wrong lines (half a title here, two columns run together there). So only its word boxes are used.

def _chain(words):
    """Words into runs of text: neighbours on the same line with an ordinary space between them.
    A wide gap (the gutter between two columns) ends a run, so each column gets its own."""
    runs = []
    for q in sorted(words, key=lambda q: q["x"]):
        best, best_gap = None, None
        for run in runs:
            last = run[-1]
            h = max(last["h"], q["h"])
            gap = q["x"] - (last["x"] + last["w"])
            if gap < -max(h, q["w"]) or gap > 1.8 * h:   # boxes of neighbours can overlap a little
                continue
            overlap = min(last["y"] + last["h"], q["y"] + q["h"]) - max(last["y"], q["y"])
            if overlap < 0.4 * min(last["h"], q["h"]):
                continue
            if best is None or gap < best_gap:
                best, best_gap = run, gap
        if best is None:
            runs.append([q])
        else:
            best.append(q)
    return runs


def _slope(run):
    """How much a run of words climbs or falls per pixel across, or None when it's too short to tell."""
    if len(run) < 4:
        return None
    a, b = run[0], run[-1]
    across = (b["x"] + b["w"] / 2) - (a["x"] + a["w"] / 2)
    if across < 6 * a["h"]:
        return None
    return ((b["y"] + b["h"]) - (a["y"] + a["h"])) / across   # bottoms of words sit on the baseline


class _Run:
    def __init__(self, words, lean):
        self.words = words
        self.x0 = words[0]["x"]
        self.x1 = words[-1]["x"] + words[-1]["w"]
        self.h = statistics.median(q["h"] for q in words)
        own = _slope(words)
        self.slope = lean if own is None else own
        start = words[:2]
        self.y0 = statistics.mean(q["y"] + q["h"] / 2 for q in start)
        self.xs = statistics.mean(q["x"] + q["w"] / 2 for q in start)

    def y_at(self, x):
        return self.y0 + self.slope * (x - self.xs)


def _rows(words):
    """Rows: runs of words that sit side by side at the same height, top to bottom. Returns (rows, ref):
    ref is the x the rows were put in order at."""
    runs = _chain(words)
    slopes = [s for s in map(_slope, runs) if s is not None]
    lean = statistics.median(slopes) if slopes else 0.0
    runs = [_Run(r, lean) for r in runs]
    ref = statistics.median(r.x0 for r in runs)
    runs.sort(key=lambda r: r.y_at(ref))
    rows = []
    for r in runs:
        home = None
        for row in rows[-4:]:
            if all(o.x1 <= r.x0 or r.x1 <= o.x0 for o in row) and any(
                    abs(o.y_at(r.xs) - r.y0) < 0.5 * max(o.h, r.h) for o in row):
                home = row
        if home is None:
            rows.append([r])
        else:
            home.append(r)
            home.sort(key=lambda o: o.x0)
    return rows, ref


def _layout(words, width):
    """Returns (above, left, right, below): lists of word-lists. left and right are empty unless the
    page has two columns side by side."""
    rows, ref = _rows(words)
    # The gutter: a blank strip that several rows agree on.
    step = 8
    hits = [0] * (width // step + 2)
    for row in rows:
        if len(row) > 1:
            a, b = max(zip(row, row[1:]), key=lambda p: p[1].x0 - p[0].x1)
            for i in range(a.x1 // step + 1, b.x0 // step):
                hits[i] += 1
    best = max(range(len(hits)), key=lambda i: hits[i])
    flat = [[q for r in row for q in r.words] for row in rows]
    if hits[best] < 3:
        return flat, [], [], []
    lo = hi = best
    while lo > 0 and hits[lo - 1] >= hits[best] * 0.7:
        lo -= 1
    while hi < len(hits) - 1 and hits[hi + 1] >= hits[best] * 0.7:
        hi += 1
    x = (lo + hi + 1) * step // 2
    split = [i for i, row in enumerate(rows) if len(row) > 1 and any(a.x1 < x < b.x0 for a, b in zip(row, row[1:]))]
    if len(split) < 3 or not width * 0.15 < x < width * 0.85:
        return flat, [], [], []
    first, last = split[0], split[-1]
    # A column can run on past the last row that has something on both sides.
    while last + 1 < len(rows) and len(rows[last + 1]) == 1 and (rows[last + 1][0].x1 < x or rows[last + 1][0].x0 > x) \
            and rows[last + 1][0].y_at(ref) - rows[last][0].y_at(ref) < 2.2 * rows[last][0].h:
        last += 1
    zone = rows[first:last + 1]
    crossing = sum(1 for row in zone for r in row if r.x0 < x < r.x1)
    if crossing > len(zone) * 0.25:
        return flat, [], [], []
    left = [r.words for row in zone for r in row if (r.x0 + r.x1) / 2 < x]
    right = [r.words for row in zone for r in row if (r.x0 + r.x1) / 2 >= x]
    return flat[:first], left, right, flat[last + 1:]


def _layout_rows(words):
    """Every row of words across the whole page, top to bottom, without looking for columns."""
    return [[q for r in row for q in r.words] for row in _rows(words)[0]]


_PRICE = re.compile(r"\d[.,]\d{2}\b")


def _prices(words):
    return sum(1 for q in words if q["conf"] >= 25 and _PRICE.search(q["text"]))


def _good(lines):
    return sum(len(q["text"]) for ws in lines for q in ws if q["conf"] >= 25)


def _reread(im, mine, others):
    """Read one column again on its own, with everything else on the page painted over. Text that was
    garbled because two columns ran together usually comes out right the second time."""
    keep = [q for ws in mine for q in ws]
    page = im.copy()
    for q in (q for ws in others for q in ws):
        box = (q["x"] - 3, q["y"] - 3, q["x"] + q["w"] + 3, q["y"] + q["h"] + 3)
        if not any(box[0] < k["x"] + k["w"] and k["x"] < box[2] and box[1] < k["y"] + k["h"] and k["y"] < box[3]
                   for k in keep):
            page.paste(255, box)
    pad = round(1.5 * statistics.median(q["h"] for q in keep))
    crop = (max(0, min(q["x"] for q in keep) - pad), max(0, min(q["y"] for q in keep) - pad),
            min(im.size[0], max(q["x"] + q["w"] for q in keep) + pad),
            min(im.size[1], max(q["y"] + q["h"] for q in keep) + pad))
    words = _tesseract(page.crop(crop), 6)   # 6 = one block of text
    for q in words:
        q["x"] += crop[0]
        q["y"] += crop[1]
    if not words:
        return mine
    above, left, right, below = _layout(words, im.size[0])
    again = above + left + right + below
    return again if _good(again) >= _good(mine) * 0.93 else mine


def read_lines(data, columns=True):
    """All the lines of text on one photo, top to bottom; with two columns, the left one first.
    columns=False keeps each row whole, left to right (a receipt: the item and its price on one line)."""
    im = _upright(_prepare(data))
    # 3 = find the blocks of text on the page. A receipt's prices sit alone at the right edge, and block
    # finding throws them away, so a receipt is read as one block (6) and as scattered words (11), and
    # whichever made out more prices is used. The words are put back into lines below either way.
    words = _tesseract(im, 3) if columns else max(
        (_tesseract(im, 6), _tesseract(im, 11)), key=lambda ws: (_prices(ws), _good([ws])))
    if not words:
        raise OcrFailed("Couldn't find any text in that photo. Try again with more light and the page flat.")
    above, left, right, below = _layout(words, im.size[0])
    if not columns and (left or right):
        above, left, right, below = _layout_rows(words), [], [], []
    if left and right:
        left, right = (_reread(im, left, right + above + below), _reread(im, right, left + above + below))
    lines = []
    for ws in above + left + right + below:
        ws = [q for q in ws if q["conf"] >= 25]   # smudges and wild guesses
        if ws:
            lines.append(Line(ws))
    if not lines:
        raise OcrFailed("Couldn't make out the writing in that photo. Try again with more light and the page flat.")
    return lines
