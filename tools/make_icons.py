"""Makes the app icons in static/icons/glass: the dark glass style of the other apps (a dark glyph cut from a
coloured tile), one per app colour, with an envelope and a coin (envelope budgeting). Run from the repo folder:
    python3 tools/make_icons.py      (needs Node with Playwright for the PNGs)"""
import os

THEMES = {"orange": "#f26b2a", "red": "#e63946", "pink": "#e8448f", "purple": "#7c5cf0",
          "blue": "#2f7cf6", "teal": "#14b8a6", "green": "#22c55e", "yellow": "#eab308"}

# White = the glyph, black = holes in it. 512 x 512.
GLYPH = ('<g transform="translate(-9 -39)">'
         '<rect x="60" y="150" width="330" height="236" rx="40" fill="GLYPH"/>'
         '<path d="M86 178 225 282 364 178" fill="none" stroke="TILE" stroke-width="26" stroke-linecap="round" stroke-linejoin="round"/>'
         '<circle cx="372" cy="342" r="98" fill="TILE"/>'
         '<circle cx="372" cy="342" r="76" fill="GLYPH"/>'
         '<path d="M398 314c-6-12-16-17-29-17-16 0-27 8-27 20 0 28 58 15 58 44 0 13-12 22-30 22-15 0-26-6-32-18M372 282v14M372 388v14" '
         'fill="none" stroke="TILE" stroke-width="16" stroke-linecap="round"/></g>')


def mix(h, o, t):
    a = [int(h[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(o[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join("%02x" % round(x + (y - x) * t) for x, y in zip(a, b))


def icon(col, rx=118, scale=0.9):
    hi, lo = mix(col, "#ffffff", .2), mix(col, "#000000", .14)
    raw = GLYPH.replace("GLYPH", "#fff").replace("TILE", "#000")
    m = '<g transform="translate(256 256) scale(%s) translate(-256 -256)">%s</g>' % (scale, raw)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><defs>'
            '<linearGradient id="t" x1="1" y1="0" x2="0" y2="1"><stop offset="0" stop-color="%(hi)s"/><stop offset="1" stop-color="%(lo)s"/></linearGradient>'
            '<linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#363a45"/><stop offset=".55" stop-color="#1a1c23"/><stop offset="1" stop-color="#0e0f13"/></linearGradient>'
            '<linearGradient id="c" x1="0" y1="0" x2="0" y2="1"><stop offset=".5" stop-color="%(col)s" stop-opacity="0"/><stop offset="1" stop-color="%(col)s" stop-opacity=".35"/></linearGradient>'
            '<linearGradient id="r" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".42"/><stop offset="1" stop-color="#fff" stop-opacity=".04"/></linearGradient>'
            '<mask id="m">%(m)s</mask>'
            '<mask id="e">%(m)s<g transform="translate(0 6)">%(m0)s</g></mask>'
            '<filter id="d" x="-30%%" y="-30%%" width="160%%" height="160%%"><feGaussianBlur stdDeviation="10"/></filter></defs>'
            '<rect width="512" height="512" rx="%(rx)s" fill="url(#t)"/>'
            '<g filter="url(#d)" opacity=".45"><rect width="512" height="512" fill="%(shadow)s" mask="url(#m)" transform="translate(0 14)"/></g>'
            '<g mask="url(#m)"><rect width="512" height="512" fill="url(#g)"/><rect width="512" height="512" fill="url(#c)"/>'
            '<path d="M0 0 H512 V200 Q256 290 0 250 Z" fill="url(#r)"/></g>'
            '<rect width="512" height="512" fill="#fff" opacity=".55" mask="url(#e)"/></svg>') % dict(
        hi=hi, lo=lo, col=col, m=m, m0=m.replace("#fff", "#000"), rx=rx, shadow=mix(col, "#000000", .7))


def main():
    out = os.path.join("static", "icons", "glass")
    os.makedirs(out, exist_ok=True)
    jobs = []
    for name, col in THEMES.items():
        with open(os.path.join(out, name + ".svg"), "w") as f:
            f.write(icon(col))
        jobs += [(icon(col), 192, os.path.join(out, name + "-192.png")),
                 (icon(col), 512, os.path.join(out, name + "-512.png")),
                 (icon(col, rx=0), 180, os.path.join(out, name + "-apple.png")),
                 (icon(col, rx=0, scale=0.72), 512, os.path.join(out, name + "-maskable.png"))]
    orange = THEMES["orange"]
    with open(os.path.join("static", "icon.svg"), "w") as f:
        f.write(icon(orange))
    jobs += [(icon(orange), 256, os.path.join("static", "icon.png")),
             (icon(orange), 192, os.path.join("static", "icon-192.png"))]
    # Chromium draws the PNGs (it handles the masks and blur exactly as browsers show the SVG).
    import json
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump([{"svg": svg, "size": size, "path": os.path.abspath(path)} for svg, size, path in jobs], f)
    subprocess.run(["node", os.path.join(os.path.dirname(__file__), "render_pngs.js"), f.name], check=True)
    os.remove(f.name)

if __name__ == "__main__":
    main()
