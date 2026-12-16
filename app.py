import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.parse
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, session,
                   url_for)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.middleware.proxy_fix import ProxyFix

import erroralerts
import pushover

import access as access_mod
import actual
import avatars
import backup
import engine
import goals
import importers
import invest
import money
import ocr
import plans
import plexauth
import receipts
import sheets
import worker
from db import DATA_DIR, connect, init_db, now_iso

APP_NAME = os.environ.get("APP_NAME", "DevinServer")
TRUST_PROXY = int(os.environ.get("TRUST_PROXY", "0") or 0)
ALLOW_FRIENDS = os.environ.get("ALLOW_FRIENDS", "true").lower() in ("1", "true", "yes")
LIMITS = {"login": (20, 15), "import": (40, 15), "receipt": (30, 15), "prices": (6, 10)}  # (max tries, minutes)
# App colour (same eight as the music app).
THEMES = {"orange": "#f26b2a", "red": "#e63946", "pink": "#e8448f", "purple": "#7c5cf0",
          "blue": "#2f7cf6", "teal": "#14b8a6", "green": "#22c55e", "yellow": "#eab308"}
COLORS = list(THEMES)
PAGE_SIZE = 150

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("budget")

app = Flask(__name__)
erroralerts.install("Budget")   # errors in the log go to the admin's phone, at most one an hour
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=TRUST_PROXY, x_proto=TRUST_PROXY, x_host=TRUST_PROXY)


def _secret_key():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, "secret_key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
        os.chmod(path, 0o600)
    with open(path) as f:
        return f.read().strip()


class _SessionInterface(SecureCookieSessionInterface):
    def get_cookie_secure(self, app):
        return bool(app.config["SESSION_COOKIE_SECURE"] or request.is_secure)


app.session_interface = _SessionInterface()
app.secret_key = _secret_key()
app.config.update(
    SESSION_COOKIE_NAME="budget_app_session",   # own name: apps on one host share cookies across ports
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "").lower() in ("1", "true", "yes"),
    PERMANENT_SESSION_LIFETIME=dt.timedelta(days=90),
    MAX_CONTENT_LENGTH=200 * 1024 * 1024,   # room for an export from Actual
)


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def _close(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# ---------- security basics ----------

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def current_user():
    uid = session.get("uid")
    if not uid:
        return None
    if "user" not in g:
        g.user = db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    return g.user


def my_budgets():
    u = current_user()
    if not u:
        return []
    if "my_budgets" not in g:
        g.my_budgets = db().execute(
            "SELECT b.*, m.role, (SELECT COUNT(*) FROM members x WHERE x.budget_id = b.id) AS people FROM budgets b "
            "JOIN members m ON m.budget_id = b.id WHERE m.user_id = ? ORDER BY b.name COLLATE NOCASE", (u["id"],)).fetchall()
    return g.my_budgets


def budget():
    """The budget the person has open (the one they last picked, or their first)."""
    if "budget" not in g:
        u = current_user()
        mine = my_budgets()
        g.budget = None
        if mine:
            g.budget = next((b for b in mine if b["id"] == u["budget_id"]), mine[0])
    return g.budget


def mode():
    b = budget()
    return b["mode"] if b and b["mode"] in engine.MODES else "envelope"


def tracking():
    return mode() == "tracking"


def bid():
    return budget()["id"]


def is_owner():
    b = budget()
    return bool(b and b["role"] == "owner")


def cur():
    return budget()["currency"] if budget() else "CAD"


def limited(kind, who):
    limit, minutes = LIMITS[kind]
    t = time.time()
    n = db().execute("SELECT COUNT(*) FROM attempts WHERE who = ? AND kind = ? AND at > ?",
                     (who, kind, t - minutes * 60)).fetchone()[0]
    if n >= limit:
        return True
    db().execute("INSERT INTO attempts (who, kind, at) VALUES (?,?,?)", (who, kind, t))
    db().execute("DELETE FROM attempts WHERE at < ?", (t - 86400,))
    db().commit()
    return False


CLOSED_BETA = "This app is in closed beta. Ask Devin for an invite."
PUBLIC = ("static", "healthz", "logout", "service_worker", "manifest", "offline", "login", "login_start",
          "login_done", "theme_icon")


def _recheck_access():
    """Friends are asked about again once a day, so taking someone off the invite list signs them out."""
    u = current_user()
    if not u or u["is_admin"] or not access_mod.enabled():
        return None
    now = time.time()
    if now < session.get("access_ok_until", 0):
        return None
    try:
        ok = access_mod.allowed(u["username"], u["email"])
    except access_mod.Unreachable as e:
        log.info("access check skipped for %s: %s", u["username"], e)
        session["access_ok_until"] = now + access_mod.RETRY_SECONDS
        return None
    if ok:
        session["access_ok_until"] = now + access_mod.RECHECK_SECONDS
        return None
    session.clear()
    if request.path.startswith("/api/"):
        return jsonify(error=CLOSED_BETA), 403
    return message("Closed beta", CLOSED_BETA, 403)


@app.before_request
def _guard():
    if session.get("uid") and current_user() is None:
        session.clear()  # user row was removed
    if session.get("uid") and request.endpoint not in PUBLIC:
        denied = _recheck_access()
        if denied:
            return denied
    if request.method != "POST":
        return
    if request.path.startswith("/api/"):
        if not current_user():
            return jsonify(error="You're signed out. Reload the page and sign in again."), 401
        sent = request.headers.get("X-CSRF-Token", "")
        if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
            return jsonify(error="This page expired. Reload it and try again."), 400
        return
    sent = request.form.get("csrf", "")
    if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
        abort(400, "Form expired. Go back, reload the page and try again.")


@app.after_request
def _headers(resp):
    resp.headers.setdefault("Content-Security-Policy", (
        "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
        "form-action 'self' https://app.plex.tv; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; "
        "manifest-src 'self'; worker-src 'self'"))
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.is_secure:
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    if request.path.startswith("/static/") and request.args.get("v") and resp.status_code == 200:
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    resp.headers.setdefault("Cache-Control", "no-store")
    return resp


def message(title, text, code=200):
    return render_template("message.html", title=title, text=text), code


@app.errorhandler(404)
def _not_found(_e):
    if request.path.startswith("/api/"):
        return jsonify(error="That's gone. Someone may have removed it."), 404
    return message("Not found", "There's nothing here. Someone may have removed it.", 404)


@app.errorhandler(413)
def _too_big(_e):
    return message("That file is too big", "Files up to 200 MB can be brought in.", 413)


@app.errorhandler(429)
def _too_many(_e):
    return message("Slow down", "That's a lot of tries. Wait a few minutes and try again.", 429)


def login_required(view):
    """Signed in and with a budget open."""
    @wraps(view)
    def wrapper(*a, **kw):
        if not current_user():
            if request.path.startswith("/api/"):
                return jsonify(error="You're signed out. Reload the page and sign in again."), 401
            return redirect(url_for("login"))
        if not budget():
            if request.path.startswith("/api/"):
                return jsonify(error="Start a budget first."), 403
            return redirect(url_for("welcome"))
        return view(*a, **kw)
    return wrapper


def signed_in(view):
    @wraps(view)
    def wrapper(*a, **kw):
        if not current_user():
            return redirect(url_for("login"))
        return view(*a, **kw)
    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(*a, **kw):
        u = current_user()
        if not u:
            return redirect(url_for("login"))
        if not u["is_admin"]:
            abort(404)
        return view(*a, **kw)
    return wrapper


def back_to(default):
    """A same-site address from the form's "back" field, or default."""
    b = request.form.get("back") or request.args.get("back") or ""
    return b if b.startswith("/") and not b.startswith("//") else default


# ---------- things every page uses ----------

def fmt(cents, sign=False):
    return money.fmt(cents, cur(), sign=sign)


def accounts_list(include_closed=True):
    """The open budget's accounts with their balances, for the sidebar and pickers."""
    if "accounts" not in g:
        bals = engine.balances(db(), bid())
        rows = db().execute("SELECT * FROM accounts WHERE budget_id = ? ORDER BY closed, on_budget DESC, position, id",
                            (bid(),)).fetchall()
        g.accounts = [dict(r, balance=bals.get(r["id"], {}).get("balance", 0),
                           cleared=bals.get(r["id"], {}).get("cleared", 0)) for r in rows]
        # An investment account is worth its cash plus its shares at today's prices.
        inv = [a for a in g.accounts if a["kind"] == "investment"]
        held = invest.holdings(db(), bid(), cur(), [a["id"] for a in inv]) if inv else {}
        for a in inv:
            h = held.get(a["id"])
            a["cash"], a["holdings"] = a["balance"], (h["value"] if h else 0)
            a["balance"] += a["holdings"]
    return g.accounts if include_closed else [a for a in g.accounts if not a["closed"]]


def category_tree():
    if "cats" not in g:
        g.cats = engine.categories(db(), bid())
    return g.cats


def category_names():
    return {c["id"]: c["name"] for _, cs in category_tree() for c in cs}


def payee_names():
    return [r["name"] for r in db().execute(
        "SELECT p.name FROM payees p LEFT JOIN transactions t ON t.payee_id = p.id WHERE p.budget_id = ? "
        "AND p.transfer_account_id IS NULL GROUP BY p.id ORDER BY COUNT(t.id) DESC, p.name LIMIT 600", (bid(),))]


def payee_categories():
    """{payee name (lower case): category id} so picking a payee fills in its usual category."""
    return {r["name"].lower(): r["category_id"] for r in db().execute(
        "SELECT name, category_id FROM payees WHERE budget_id = ? AND category_id IS NOT NULL", (bid(),))}


def uncategorized():
    if "uncat" not in g:
        g.uncat = engine.uncategorized_count(db(), bid())
    return g.uncat


def due_bills():
    if "due" not in g:
        g.due = db().execute("SELECT COUNT(*) FROM schedules WHERE budget_id = ? AND auto = 0 AND next_date <= ?",
                             (bid(), dt.date.today().isoformat())).fetchone()[0]
    return g.due


def my_invites():
    u = current_user()
    if not u:
        return []
    keys = [k for k in (u["username"], u["email"]) if k]
    if not keys:
        return []
    return db().execute(
        "SELECT i.*, b.name AS budget_name, u.username AS inviter FROM invites i JOIN budgets b ON b.id = i.budget_id "
        "LEFT JOIN users u ON u.id = i.invited_by WHERE i.plex_user IN (%s) AND i.budget_id NOT IN "
        "(SELECT budget_id FROM members WHERE user_id = ?)" % ",".join("?" * len(keys)), (*keys, u["id"])).fetchall()


def who_stamp():
    """Who this page belongs to (the device forgets what it kept if someone else signs in)."""
    u = current_user()
    if not u:
        return ""
    return hashlib.sha256(("%s:%s" % (u["id"], app.secret_key)).encode()).hexdigest()[:16]


app.jinja_env.globals.update(
    csrf_token=csrf_token, app_name=APP_NAME, budget_mode=mode, tracking=tracking, modes=engine.MODES, current_user=current_user, budget=budget, my_budgets=my_budgets,
    accounts_list=accounts_list, category_tree=category_tree, uncategorized=uncategorized, due_bills=due_bills,
    my_invites=my_invites, who_stamp=who_stamp, fmt=fmt, money=money, colors=COLORS, kinds=engine.KINDS,
    kind_labels=engine.KIND_LABELS, frequencies=engine.FREQUENCIES, freq_labels=engine.FREQ_LABELS,
    is_owner=is_owner, currencies=money.CURRENCIES)

app.jinja_env.globals["support_url"] = os.environ.get("SUPPORT_URL", "https://devinserver.ca/support") + "?app=Budget"
app.jinja_env.filters["money"] = lambda c, sign=False: fmt(c, sign)
app.jinja_env.filters["input"] = money.to_input


def fmt_day(d):
    d = money.parse_date(d) if isinstance(d, str) else d
    if not d:
        return ""
    t = dt.date.today()
    if d == t:
        return "Today"
    if d == t - dt.timedelta(days=1):
        return "Yesterday"
    if d == t + dt.timedelta(days=1):
        return "Tomorrow"
    return d.strftime("%a %b %-d") + ("" if d.year == t.year else d.strftime(", %Y"))


def fmt_short(d):
    d = money.parse_date(d) if isinstance(d, str) else d
    if not d:
        return ""
    return d.strftime("%b %-d") + ("" if d.year == dt.date.today().year else d.strftime(", %Y"))


app.jinja_env.globals.update(fmt_day=fmt_day, fmt_short=fmt_short, payee_names=payee_names, payee_categories=payee_categories)


# ---------- profile pictures ----------

def avatar_url(u):
    thumb = u["thumb"] if u is not None and "thumb" in u.keys() else None
    return url_for("avatar", uid=u["id"], v=avatars.version(thumb)) if thumb else url_for("avatar", uid=u["id"])


app.jinja_env.globals["avatar_url"] = avatar_url


@app.route("/avatar/<int:uid>")
def avatar(uid):
    if not current_user():
        abort(404)
    row = db().execute("SELECT username, thumb FROM users WHERE id = ?", (uid,)).fetchone()
    if not row:
        abort(404)
    return avatars.serve(uid, row["thumb"], row["username"], "budget-app")


# ---------- sign in with Plex ----------

@app.route("/login")
def login():
    if current_user():
        return redirect(url_for("home"))
    return render_template("login.html", configured=plexauth.configured())


@app.route("/login/start", methods=["POST"])
def login_start():
    if limited("login", request.remote_addr or "?"):
        abort(429)
    try:
        pin = plexauth.create_pin()
    except plexauth.PlexAuthError as e:
        return message("Plex sign-in isn't working", str(e), 502)
    session["pin"] = {"id": pin["id"], "code": pin["code"]}
    return redirect(plexauth.auth_url(pin["code"], url_for("login_done", _external=True)))


@app.route("/login/done")
def login_done():
    pin = session.pop("pin", None)
    if not pin:
        return redirect(url_for("login"))
    try:
        token = plexauth.wait_for_token(pin["id"], pin["code"])
        if not token:
            flash("Plex sign-in wasn't finished. Try again.")
            return redirect(url_for("login"))
        account = plexauth.account(token)
        acc = plexauth.server_access(token)
    except plexauth.PlexAuthError as e:
        return message("Plex sign-in isn't working", str(e), 502)
    if not acc:
        return message("No access yet", "Your Plex account (%s) doesn't have access to %s. Accept the Plex invite "
                       "first, then sign in again." % (account["username"], APP_NAME), 403)
    if acc != "owner" and not ALLOW_FRIENDS:
        return message("Not open yet", "Budget on %s is only for the owner right now." % APP_NAME, 403)
    access_ok_until = 0
    if acc != "owner" and access_mod.enabled():
        try:
            if not access_mod.allowed(account["username"], account["email"]):
                return message("Closed beta", CLOSED_BETA, 403)
        except access_mod.Unreachable as e:
            log.warning("access check failed at sign-in for %s: %s", account["username"], e)
            return message("Try again later", "Budget can't check your invite right now. Try again in a few minutes.",
                           503)
        access_ok_until = time.time() + access_mod.RECHECK_SECONDS
    return _sign_in(account, acc == "owner", access_ok_until)


def _sign_in(account, owner, access_ok_until=0):
    conn = db()
    conn.execute(
        "INSERT INTO users (plex_id, username, thumb, email, is_admin, created_at, last_login) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(plex_id) DO UPDATE SET username=excluded.username, thumb=excluded.thumb, email=excluded.email, "
        "is_admin=excluded.is_admin, last_login=excluded.last_login",
        (account["id"], account["username"], account["thumb"], account["email"], 1 if owner else 0, now_iso(), now_iso()))
    conn.commit()
    uid = conn.execute("SELECT id FROM users WHERE plex_id = ?", (account["id"],)).fetchone()["id"]
    session.clear()
    session.permanent = True
    session["uid"] = uid
    if access_ok_until:
        session["access_ok_until"] = access_ok_until
    return redirect(url_for("home"))


if os.environ.get("DEV_LOGIN") == "1":
    @app.route("/dev-login/<name>")
    def dev_login(name):
        """Only for trying the app out locally (DEV_LOGIN=1): sign in as a made-up Plex account."""
        n = int(hashlib.sha1(name.encode()).hexdigest()[:6], 16)
        return _sign_in({"id": n, "username": name, "thumb": "", "email": name + "@example.com"}, name == "devin")
    PUBLIC = PUBLIC + ("dev_login",)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login", out=1))


# ---------- budgets: start one, share one, switch between them ----------

@app.route("/welcome", methods=["GET", "POST"])
@signed_in
def welcome():
    u = current_user()
    if request.method == "POST":
        name = engine.clean_name(request.form.get("name"), 60) or "%s's budget" % u["username"]
        currency = request.form.get("currency") if request.form.get("currency") in money.CURRENCIES else "CAD"
        new = engine.new_budget(db(), name, currency, u["id"], starter=request.form.get("starter") != "0",
                                mode=request.form.get("mode") or "envelope")
        db().execute("UPDATE users SET budget_id = ? WHERE id = ?", (new, u["id"]))
        db().commit()
        flash("%s is ready. Add your accounts to start." % name)
        return redirect(url_for("accounts"))
    if budget() and not request.args.get("new"):
        return redirect(url_for("home"))
    return render_template("welcome.html", page="welcome", invites=my_invites())


@app.route("/invites/<int:iid>", methods=["POST"])
@signed_in
def invite_answer(iid):
    u = current_user()
    inv = next((i for i in my_invites() if i["id"] == iid), None)
    if not inv:
        abort(404)
    if request.form.get("action") == "accept":
        db().execute("INSERT OR IGNORE INTO members (budget_id, user_id, role, added_at) VALUES (?,?,?,?)",
                     (inv["budget_id"], u["id"], "editor", now_iso()))
        db().execute("UPDATE users SET budget_id = ? WHERE id = ?", (inv["budget_id"], u["id"]))
        db().execute("DELETE FROM invites WHERE budget_id = ? AND plex_user IN (?, ?)",
                     (inv["budget_id"], u["username"], u["email"] or ""))
        flash("You're in %s." % inv["budget_name"])
    else:
        db().execute("DELETE FROM invites WHERE id = ?", (iid,))
    db().commit()
    return redirect(url_for("home"))


@app.route("/budgets/<int:b>/open", methods=["POST"])
@signed_in
def budget_open(b):
    if not any(x["id"] == b for x in my_budgets()):
        abort(404)
    db().execute("UPDATE users SET budget_id = ? WHERE id = ?", (b, current_user()["id"]))
    db().commit()
    return redirect(back_to(url_for("home")))


@app.route("/budgets/import-actual", methods=["POST"])
@signed_in
def import_actual():
    u = current_user()
    if limited("import", "u%d" % u["id"]):
        abort(429)
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose the file you exported from Actual.")
        return redirect(url_for("welcome", new=1))
    try:
        path = actual.open_export(f.read())
        name = engine.clean_name(request.form.get("name"), 60) or "Budget from Actual"
        currency = request.form.get("currency") if request.form.get("currency") in money.CURRENCIES else "CAD"
        new, counts = actual.bring_over(db(), path, name, currency, u["id"])
    except actual.ActualError as e:
        db().rollback()
        flash(str(e))
        return redirect(url_for("welcome", new=1))
    db().execute("UPDATE users SET budget_id = ? WHERE id = ?", (new, u["id"]))
    db().commit()
    flash("Brought over %(accounts)d accounts, %(categories)d categories, %(transactions)d transactions and "
          "%(rules)d rules from Actual." % counts)
    return redirect(url_for("home"))


# ---------- colour ----------

def _theme():
    u = current_user()
    c = (u["color"] if u else None) or "orange"
    return c if c in THEMES else "orange"


@app.context_processor
def _theme_ctx():
    t = _theme()
    return {"theme": t, "theme_icon": url_for("theme_icon", color=t), "pushover_on": pushover.configured()}


@app.url_defaults
def _versioned_urls(endpoint, values):
    """Static files and the app icon carry the file's change time in their address, so browsers and installed
    phone apps load the new file straight after the container is updated instead of a cached copy."""
    if "v" in values:
        return
    if endpoint == "static" and "filename" in values:
        path = os.path.join(app.static_folder, values["filename"])
    elif endpoint == "theme_icon" and "color" in values:
        path = os.path.join(app.static_folder, "icons", "glass", "%s.svg" % values["color"])
    else:
        return
    try:
        values["v"] = int(os.path.getmtime(path))
    except OSError:
        pass


@app.route("/icon/<color>.svg")
def theme_icon(color):
    if color not in THEMES:
        abort(404)
    with open(os.path.join(app.static_folder, "icons", "glass", color + ".svg"), encoding="utf-8") as f:
        svg = f.read()
    resp = Response(svg, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


@app.route("/api/settings/color", methods=["POST"])
@signed_in
def api_set_color():
    c = str((request.get_json(silent=True) or {}).get("color") or "")
    if c not in THEMES:
        return jsonify(error="Unknown colour."), 400
    db().execute("UPDATE users SET color = ? WHERE id = ?", (c, current_user()["id"]))
    db().commit()
    return jsonify({"ok": True, "icon": url_for("theme_icon", color=c)})


# ---------- the budget ----------

@app.route("/")
@login_required
def home():
    return redirect(url_for("budget_month", month=money.this_month()))


def month_payload(data, m):
    """What the budget page needs to redraw its numbers after a change."""
    cats, groups = {}, {}
    for gr, cs in category_tree():
        gt = {"budgeted": 0, "spent": 0, "available": 0}
        for c in cs:
            d = data["cats"].get(c["id"], {"budgeted": 0, "spent": 0, "available": 0, "carry": 0})
            goal = engine.goal_progress(c, data, m) if not gr["is_income"] else None
            cats[c["id"]] = {"budgeted": d["budgeted"], "spent": d["spent"], "available": d["available"],
                             "b": money.to_input(d["budgeted"]), "bf": fmt(d["budgeted"]), "sf": fmt(d["spent"]),
                             "af": fmt(d["available"]), "spent_pos": fmt(-d["spent"]),
                             "goal": None if goal is None else {"frac": round(goal[0], 3), "target": fmt(goal[1])}}
            for k in gt:
                gt[k] += d[k]
        groups[gr["id"]] = dict(gt, bf=fmt(gt["budgeted"]), sf=fmt(gt["spent"]), af=fmt(gt["available"]))
    return {"month": m, "to_budget": data["to_budget"], "to_budget_f": fmt(abs(data["to_budget"])),
            "budgeted_f": fmt(data["budgeted"]), "spent_f": fmt(data["spent"]), "available_f": fmt(data["available"]),
            "income_f": fmt(data["income"]), "funds_f": fmt(data["available_funds"]),
            "mode": data["mode"], "income_planned_f": fmt(data["income_planned"]),
            "saved": data.get("saved", 0), "saved_f": fmt(abs(data.get("saved", 0))),
            "planned_saving": data.get("planned_saving", 0), "planned_saving_f": fmt(data.get("planned_saving", 0)),
            "spent_pos_f": fmt(-data["spent"]), "starting_f": fmt(data.get("starting", 0)),
            "over_f": fmt(data["overspent_prev"]), "hold": data["hold"], "hold_f": fmt(data["hold"]),
            "cats": cats, "groups": groups}


@app.route("/budget/<month>")
@login_required
def budget_month(month):
    if not money.valid_month(month):
        abort(404)
    data = engine.compute(db(), bid(), month)
    d = data[month]
    payload = month_payload(d, month)
    prev = data.get(money.month_add(month, -1))
    return render_template("budget.html", page="budget", month=month, d=d, p=payload, prev=prev,
                           prev_month=money.month_add(month, -1), next_month=money.month_add(month, 1),
                           this_month=money.this_month(), payee_cats=payee_categories())


def _json_month(month):
    data = engine.compute(db(), bid(), month)
    return jsonify(month_payload(data[month], month))


@app.route("/api/budget/set", methods=["POST"])
@login_required
def api_budget_set():
    j = request.get_json(silent=True) or {}
    month, cid = str(j.get("month") or ""), j.get("category")
    if not money.valid_month(month) or not _own_category(cid, income_ok=tracking()):
        return jsonify(error="Unknown category."), 400
    amt = money.parse(j.get("amount"), 0) if str(j.get("amount") or "").strip() else 0
    if abs(amt) > 10 ** 13:
        return jsonify(error="That's too big a number."), 400
    engine.set_budgeted(db(), int(cid), month, amt)
    db().commit()
    return _json_month(month)


def _own_category(cid, income_ok=False):
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return False
    row = db().execute("SELECT g.is_income FROM categories c JOIN groups g ON g.id = c.group_id WHERE c.id = ? "
                       "AND c.budget_id = ?", (cid, bid())).fetchone()
    return bool(row) and (income_ok or not row["is_income"])


def _is_income(cid):
    r = db().execute("SELECT g.is_income FROM categories c JOIN groups g ON g.id = c.group_id WHERE c.id = ?",
                     (cid,)).fetchone()
    return bool(r and r["is_income"])


def _budgeted(cid, month):
    r = db().execute("SELECT amount FROM budgeted WHERE category_id = ? AND month = ?", (cid, month)).fetchone()
    return r["amount"] if r else 0


@app.route("/api/budget/move", methods=["POST"])
@login_required
def api_budget_move():
    """Move money between categories (or from To Budget): it comes off one's budgeted amount and onto the other's."""
    j = request.get_json(silent=True) or {}
    month = str(j.get("month") or "")
    amt = money.parse(j.get("amount"), 0)
    src, dst = j.get("from"), j.get("to")
    if not money.valid_month(month) or amt <= 0:
        return jsonify(error="Type how much to move."), 400
    if tracking() and "tb" in (src, dst):
        return jsonify(error="A tracking budget has no To Budget. Move it between two categories."), 400
    for c in (src, dst):
        if c != "tb" and not _own_category(c):
            return jsonify(error="Pick where the money comes from and goes to."), 400
    if src == dst:
        return jsonify(error="Pick two different places."), 400
    if src != "tb":
        engine.set_budgeted(db(), int(src), month, _budgeted(int(src), month) - amt)
    if dst != "tb":
        engine.set_budgeted(db(), int(dst), month, _budgeted(int(dst), month) + amt)
    db().commit()
    return _json_month(month)


@app.route("/api/category/<int:cid>/<month>")
@login_required
def api_category(cid, month):
    """Details for the category sheet: quick amounts and recent spending."""
    if not money.valid_month(month) or not _own_category(cid, income_ok=tracking()):
        abort(404)
    prev = money.month_add(month, -1)
    data = engine.compute(db(), bid(), month)
    last = data.get(prev, {"cats": {}})["cats"].get(cid, {"budgeted": 0, "spent": 0})
    cat = db().execute("SELECT * FROM categories WHERE id = ?", (cid,)).fetchone()
    target = engine.goal_target(cat, data[month], month)
    rows = db().execute(
        "SELECT t.date, t.amount, t.notes, COALESCE(p.name, '') AS payee FROM transactions t "
        "LEFT JOIN payees p ON p.id = t.payee_id WHERE t.category_id = ? AND t.date BETWEEN ? AND ? "
        "ORDER BY t.date DESC, t.id DESC LIMIT 8", (cid, month + "-01", money.month_end(month).isoformat())).fetchall()
    if _is_income(cid):
        quick = [("Expected last month", last["budgeted"]), ("Received last month", max(0, last["spent"])),
                 ("Average received (3 months)", engine.average_spent(db(), bid(), cid, month, income=True))]
    else:
        quick = [("Budgeted last month", last["budgeted"]), ("Spent last month", max(0, -last["spent"])),
                 ("Average spent (3 months)", engine.average_spent(db(), bid(), cid, month))]
    if target is not None:
        quick.append(("Goal", target))
    return jsonify({
        "quick": [{"label": lbl, "amount": money.to_input(v), "f": fmt(v)} for lbl, v in quick if v],
        "recent": [{"date": fmt_short(r["date"]), "payee": r["payee"] or r["notes"] or "No payee",
                    "amount": fmt(r["amount"])} for r in rows],
    })


@app.route("/budget/<month>/action", methods=["POST"])
@login_required
def budget_action(month):
    if not money.valid_month(month):
        abort(404)
    act = request.form.get("action")
    conn = db()
    data = engine.compute(conn, bid(), month)
    d = data[month]
    track = tracking()
    expense = [c for gr, cs in category_tree() if not gr["is_income"] for c in cs]
    income = [c for gr, cs in category_tree() if gr["is_income"] for c in cs] if track else []
    income_ids = {c["id"] for c in income}
    prev = money.month_add(month, -1)
    n = 0
    if track and act in ("hold", "release"):
        act = None
    if act == "copy":
        for c in expense + income:
            if not c["hidden"]:
                amt = _budgeted(c["id"], prev)
                if amt and not d["cats"][c["id"]]["budgeted"]:
                    engine.set_budgeted(conn, c["id"], month, amt)
                    n += 1
        flash("Copied last month's budget into %d categories." % n if n else "Nothing to copy: the categories "
              "budgeted last month already have amounts this month.")
    elif act == "average":
        for c in expense + income:
            if not c["hidden"] and not d["cats"][c["id"]]["budgeted"]:
                avg = engine.average_spent(conn, bid(), c["id"], month, income=c["id"] in income_ids)
                if avg:
                    engine.set_budgeted(conn, c["id"], month, avg)
                    n += 1
        flash("Budgeted the 3-month average in %d categories." % n if n else
              "No empty categories had spending in the last 3 months.")
    elif act == "goals":
        for c in expense:
            t = engine.goal_target(c, d, month)
            if t is not None and t > d["cats"][c["id"]]["budgeted"]:
                engine.set_budgeted(conn, c["id"], month, t)
                n += 1
        flash("Filled %d categories up to their goals." % n if n else "Every goal is already met this month.")
    elif act == "clear":
        conn.execute("DELETE FROM budgeted WHERE month = ? AND category_id IN (SELECT id FROM categories "
                     "WHERE budget_id = ?)", (month, bid()))
        flash("Cleared this month's budget.")
    elif act == "hold":
        amt = money.parse(request.form.get("amount"), 0)
        if amt <= 0:
            flash("Type how much to hold for next month.")
        else:
            conn.execute("INSERT INTO holds (budget_id, month, amount) VALUES (?,?,?) ON CONFLICT(budget_id, month) "
                         "DO UPDATE SET amount = excluded.amount", (bid(), month, amt))
            flash("Holding %s for %s." % (fmt(amt), money.month_name(money.month_add(month, 1), year=False)))
    elif act == "release":
        conn.execute("DELETE FROM holds WHERE budget_id = ? AND month = ?", (bid(), month))
        flash("The held money is back in To Budget.")
    conn.commit()
    return redirect(url_for("budget_month", month=month))


# ---------- categories ----------

@app.route("/categories")
@login_required
def categories():
    counts = {r["category_id"]: r["n"] for r in db().execute(
        "SELECT category_id, COUNT(*) AS n FROM transactions WHERE budget_id = ? AND category_id IS NOT NULL "
        "GROUP BY category_id", (bid(),))}
    return render_template("categories.html", page="categories", counts=counts)


@app.route("/categories/save", methods=["POST"])
@login_required
def category_save():
    f, conn, b = request.form, db(), bid()
    act = f.get("action")
    name = engine.clean_name(f.get("name"), 60)
    if act == "add_group":
        if name:
            pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM groups WHERE budget_id = ?", (b,)).fetchone()[0]
            conn.execute("INSERT INTO groups (budget_id, name, is_income, position) VALUES (?,?,?,?)",
                         (b, name, 1 if f.get("income") else 0, pos))
    elif act == "add":
        g_ = conn.execute("SELECT id FROM groups WHERE id = ? AND budget_id = ?", (f.get("group", type=int), b)).fetchone()
        if g_ and name:
            pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM categories WHERE group_id = ?",
                               (g_["id"],)).fetchone()[0]
            conn.execute("INSERT INTO categories (budget_id, group_id, name, position) VALUES (?,?,?,?)",
                         (b, g_["id"], name, pos))
    elif act in ("rename_group", "hide_group", "delete_group", "up_group", "down_group"):
        gid = f.get("id", type=int)
        gr = conn.execute("SELECT * FROM groups WHERE id = ? AND budget_id = ?", (gid, b)).fetchone()
        if not gr:
            abort(404)
        if act == "rename_group" and name:
            conn.execute("UPDATE groups SET name = ? WHERE id = ?", (name, gid))
        elif act == "hide_group":
            conn.execute("UPDATE groups SET hidden = 1 - hidden WHERE id = ?", (gid,))
        elif act == "delete_group":
            used = conn.execute("SELECT COUNT(*) FROM categories WHERE group_id = ?", (gid,)).fetchone()[0]
            if used:
                flash("Move or delete the categories in %s first." % gr["name"])
            else:
                conn.execute("DELETE FROM groups WHERE id = ?", (gid,))
        else:
            _reorder(conn, "groups", "budget_id = ? AND is_income = ?", (b, gr["is_income"]), gid, act.startswith("up"))
    elif act in ("edit", "delete", "up", "down"):
        cid = f.get("id", type=int)
        c = conn.execute("SELECT * FROM categories WHERE id = ? AND budget_id = ?", (cid, b)).fetchone()
        if not c:
            abort(404)
        if act == "edit":
            group = conn.execute("SELECT id FROM groups WHERE id = ? AND budget_id = ?",
                                 (f.get("group", type=int), b)).fetchone()
            goal_type = f.get("goal_type") if f.get("goal_type") in ("", "monthly", "by_date", "balance", "save") else ""
            goal_month = f.get("goal_month", "")[:7] if money.valid_month(f.get("goal_month", "")[:7]) else None
            conn.execute("UPDATE categories SET name = ?, group_id = ?, hidden = ?, carry_negative = ?, goal_type = ?, "
                         "goal_amount = ?, goal_month = ?, note = ? WHERE id = ?",
                         (name or c["name"], group["id"] if group else c["group_id"], 1 if f.get("hidden") else 0,
                          1 if f.get("carry_negative") else 0, goal_type,
                          max(0, money.parse(f.get("goal_amount"), 0)) if goal_type else 0,
                          goal_month if goal_type in ("by_date", "save") else None, (f.get("note") or "")[:300], cid))
            if goal_type != "save":   # no longer a savings goal: forget what it was for
                conn.execute("UPDATE categories SET goal_kind = '', goal_monthly = 0, goal_account = NULL WHERE id = ?",
                             (cid,))
            elif not c["goal_kind"]:
                conn.execute("UPDATE categories SET goal_kind = 'savings' WHERE id = ?", (cid,))
            flash("Saved %s." % (name or c["name"]))
        elif act == "delete":
            to = f.get("move_to", type=int)
            if to and to != cid and _own_category(to, income_ok=True):
                conn.execute("UPDATE transactions SET category_id = ? WHERE category_id = ?", (to, cid))
                conn.execute("UPDATE schedules SET category_id = ? WHERE category_id = ?", (to, cid))
                for r in conn.execute("SELECT month, amount FROM budgeted WHERE category_id = ?", (cid,)).fetchall():
                    engine.set_budgeted(conn, to, r["month"], _budgeted(to, r["month"]) + r["amount"])
            conn.execute("DELETE FROM categories WHERE id = ?", (cid,))
            flash("Deleted %s." % c["name"])
        else:
            _reorder(conn, "categories", "group_id = ?", (c["group_id"],), cid, act == "up")
    conn.commit()
    return redirect(back_to(url_for("categories")))


def _reorder(conn, table, where, args, row_id, up):
    ids = [r["id"] for r in conn.execute("SELECT id FROM %s WHERE %s ORDER BY position, id" % (table, where), args)]
    if row_id not in ids:
        return
    i = ids.index(row_id)
    j = i - 1 if up else i + 1
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
    for pos, x in enumerate(ids):
        conn.execute("UPDATE %s SET position = ? WHERE id = ?" % table, (pos, x))


# ---------- accounts ----------

@app.route("/accounts")
@login_required
def accounts():
    acc = accounts_list()
    on = sum(a["balance"] for a in acc if a["on_budget"] and not a["closed"])
    off = sum(a["balance"] for a in acc if not a["on_budget"] and not a["closed"])
    return render_template("accounts.html", page="accounts", on_total=on, off_total=off, today=dt.date.today())


@app.route("/accounts/save", methods=["POST"])
@login_required
def account_save():
    f, conn = request.form, db()
    aid = f.get("id", type=int)
    name = engine.clean_name(f.get("name"), 60)
    kind = f.get("kind") if f.get("kind") in engine.KIND_LABELS else "checking"
    on_budget = f.get("on_budget") == "1"
    if not name:
        flash("Give the account a name.")
        return redirect(back_to(url_for("accounts")))
    if aid:
        a = _account_or_404(aid)
        conn.execute("UPDATE accounts SET name = ?, kind = ?, note = ? WHERE id = ?",
                     (name, kind, (f.get("note") or "")[:300], aid))
        conn.execute("UPDATE payees SET name = ? WHERE transfer_account_id = ?", ("Transfer: %s" % name, aid))
        if f.get("action") == "close":
            bal = next((x["balance"] for x in accounts_list() if x["id"] == aid), 0)
            if bal:
                flash("Bring %s to zero first (move the money to another account), then close it." % name)
            else:
                conn.execute("UPDATE accounts SET closed = 1 WHERE id = ?", (aid,))
                flash("Closed %s. Its transactions stay in your reports." % name)
        elif f.get("action") == "reopen":
            conn.execute("UPDATE accounts SET closed = 0 WHERE id = ?", (aid,))
        elif f.get("action") == "delete":
            pair = [r[0] for r in conn.execute("SELECT transfer_id FROM transactions WHERE account_id = ? AND "
                                               "transfer_id IS NOT NULL", (aid,))]
            for t in pair:   # the other side of transfers becomes plain money in/out
                conn.execute("UPDATE transactions SET transfer_id = NULL WHERE id = ?", (t,))
            conn.execute("DELETE FROM transactions WHERE account_id = ?", (aid,))
            conn.execute("DELETE FROM accounts WHERE id = ?", (aid,))
            conn.commit()
            flash("Deleted %s and its transactions." % a["name"])
            return redirect(url_for("accounts"))
        conn.commit()
        return redirect(url_for("account", aid=aid))
    balance = money.parse(f.get("balance"), 0)
    if kind in ("credit", "loan") and balance > 0 and f.get("owing") == "1":
        balance = -balance
    date = money.parse_date(f.get("date"), dt.date.today())
    new = engine.new_account(conn, bid(), name, kind, on_budget, balance, date.isoformat(), current_user()["id"])
    conn.commit()
    flash("Added %s." % name)
    return redirect(url_for("account", aid=new))


def _account_or_404(aid):
    a = db().execute("SELECT * FROM accounts WHERE id = ? AND budget_id = ?", (aid, bid())).fetchone()
    if not a:
        abort(404)
    return a


@app.route("/accounts/<int:aid>/reconcile", methods=["POST"])
@login_required
def account_reconcile(aid):
    """The bank says the balance is X: lock in the cleared transactions, and add an adjustment for any difference."""
    a = _account_or_404(aid)
    conn = db()
    bank = money.parse(request.form.get("balance"))
    if bank is None:
        flash("Type the balance your bank shows.")
        return redirect(url_for("account", aid=aid))
    cleared = engine.balances(conn, bid()).get(aid, {}).get("cleared", 0)
    diff = bank - cleared
    if diff and request.form.get("adjust") == "1":
        engine.add_tx(conn, bid(), current_user()["id"], aid, dt.date.today().isoformat(), diff,
                      engine.payee_id(conn, bid(), "Reconciliation adjustment"), None,
                      "Brought in line with the bank", cleared=1, learn=False)
        diff = 0
    if diff:
        flash("Cleared transactions add up to %s, but the bank says %s. That's %s apart. Tick off what's cleared, "
              "or reconcile again with an adjustment." % (fmt(cleared), fmt(bank), fmt(abs(diff))))
    else:
        conn.execute("UPDATE transactions SET reconciled = 1 WHERE account_id = ? AND cleared = 1", (aid,))
        conn.execute("UPDATE accounts SET reconciled_at = ? WHERE id = ?", (now_iso(), aid))
        flash("%s is reconciled at %s." % (a["name"], fmt(bank)))
    conn.commit()
    return redirect(url_for("account", aid=aid))


# ---------- investments ----------

def _num(text):
    """A share count or a price as typed: "1,234.5678" -> 1234.5678. None if it isn't a number."""
    s = str(text or "").strip().replace(",", "").replace("$", "").replace(" ", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return v if v == v and abs(v) < 1e12 else None


def _perf_chart(account_ids, key):
    pts = invest.performance(db(), bid(), cur(), account_ids, key)
    rows = [{"label": fmt_short(p["date"]), "value": p["value"], "cost": p["cost"], "f": fmt(p["value"]),
             "fc": fmt(p["cost"]), "fg": fmt(p["value"] - p["cost"], True)} for p in pts]
    change = (pts[-1]["value"] - pts[0]["value"]) - (pts[-1]["cost"] - pts[0]["cost"]) if len(pts) > 1 else 0
    return {"symbol": money.symbol(cur()), "perf": rows}, change


def _trades_view(account_ids):
    rows = []
    syms = {r["symbol"]: r for r in db().execute("SELECT symbol, name, currency FROM securities")}
    for t in reversed(invest.load_trades(db(), bid(), account_ids)):
        sec = syms.get(t["symbol"])
        t["name"] = sec["name"] if sec else ""
        t["currency"] = (sec["currency"] if sec else "") or cur()
        t["total"] = int(round((abs(t["shares"]) * t["price"] + (t["fees"] if t["shares"] > 0 else -t["fees"])) * t["rate"] * 100))
        rows.append(t)
    return rows


def _investment_page(a):
    key = request.args.get("range") if request.args.get("range") in dict(invest.RANGES) else "1y"
    held = invest.holdings(db(), bid(), cur(), [a["id"]]).get(a["id"]) or {"rows": [], "value": 0, "cost": 0, "day": 0, "realized": 0}
    chart, change = _perf_chart([a["id"]], key)
    return {"held": held, "chart": json.dumps(chart), "has_chart": len(chart["perf"]) > 1, "range": key,
            "ranges": invest.RANGES, "change": change, "trades": _trades_view([a["id"]]),
            "accounts": [a], "edit": request.args.get("trade", type=int)}


@app.route("/investments")
@login_required
def investments():
    key = request.args.get("range") if request.args.get("range") in dict(invest.RANGES) else "1y"
    accts = [a for a in accounts_list() if a["kind"] == "investment" and not a["closed"]]
    ids = [a["id"] for a in accts]
    held = invest.holdings(db(), bid(), cur(), ids) if ids else {}
    total = {"value": sum(h["value"] for h in held.values()), "cost": sum(h["cost"] for h in held.values()),
             "day": sum(h["day"] for h in held.values())}
    chart, change = _perf_chart(ids, key) if ids else ({"perf": []}, 0)
    return render_template("investments.html", page="investments", inv_accts=accts, held=held, total=total,
                           chart=json.dumps(chart), has_chart=len(chart["perf"]) > 1, range=key, ranges=invest.RANGES,
                           change=change, cash=sum(a["cash"] for a in accts), trades=_trades_view(ids)[:50],
                           today=dt.date.today())


@app.route("/investments/trade", methods=["POST"])
@login_required
def trade_save():
    f, conn, b = request.form, db(), bid()
    tid = f.get("id", type=int)
    old = None
    if tid:
        old = conn.execute("SELECT * FROM trades WHERE id = ? AND budget_id = ?", (tid, b)).fetchone()
        if not old:
            abort(404)
    aid = f.get("account_id", type=int) or (old["account_id"] if old else None)
    a = _account_or_404(aid)
    back = back_to(url_for("account", aid=aid))
    if f.get("action") == "delete" and old:
        if old["tx_id"]:
            engine.delete_tx(conn, b, old["tx_id"])
        conn.execute("DELETE FROM trades WHERE id = ?", (tid,))
        conn.commit()
        flash("Deleted the %s trade." % old["symbol"])
        return redirect(back)
    if a["kind"] != "investment":
        flash("Shares can only go in an investment account.")
        return redirect(back)
    symbol = invest.clean_symbol(f.get("symbol"))
    shares, price, fees = _num(f.get("shares")), _num(f.get("price")), _num(f.get("fees")) or 0.0
    day = money.parse_date(f.get("date"), dt.date.today())
    if day > dt.date.today():
        day = dt.date.today()
    if not symbol or not shares or shares <= 0 or price is None or price < 0 or fees < 0:
        flash("Fill in the symbol, how many shares and the price per share.")
        return redirect(back)
    sell = f.get("side") == "sell"
    invest.ensure(conn, symbol, day.isoformat(), cur())
    if sell:   # can't sell more than is held that day
        P = invest.Prices(conn, b, {symbol}, cur())
        others = [t for t in invest.load_trades(conn, b, [aid]) if t["id"] != tid]
        have = invest.positions(others, P, day.isoformat()).get((aid, symbol), {}).get("shares", 0) / \
            P.split_factor(symbol, day.isoformat())
        if shares > have + 1e-6:
            flash("%s only had %s shares of %s on %s." % (a["name"], ("%.4f" % have).rstrip("0").rstrip("."),
                                                        symbol, fmt_short(day.isoformat())))
            return redirect(back)
    sec = conn.execute("SELECT currency FROM securities WHERE symbol = ?", (symbol,)).fetchone()
    rate = invest.rate_for(conn, sec["currency"] if sec else "", cur(), day.isoformat())
    signed = -shares if sell else shares
    notes = (f.get("notes") or "").strip()[:200]
    if old:
        conn.execute("UPDATE trades SET account_id = ?, symbol = ?, date = ?, shares = ?, price = ?, fees = ?, rate = ?, "
                     "notes = ? WHERE id = ?", (aid, symbol, day.isoformat(), signed, price, fees, rate, notes, tid))
        if old["tx_id"]:
            engine.delete_tx(conn, b, old["tx_id"])
            conn.execute("UPDATE trades SET tx_id = NULL WHERE id = ?", (tid,))
    else:
        tid = conn.execute("INSERT INTO trades (budget_id, account_id, symbol, date, shares, price, fees, rate, notes, "
                           "created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (b, aid, symbol, day.isoformat(), signed, price, fees, rate, notes, current_user()["id"],
                            now_iso())).lastrowid
    if f.get("use_cash") == "1":
        total = shares * price + (-fees if sell else fees)
        cents = int(round(total * rate * 100))
        t = {"shares": signed, "price": price}
        sym_cur = sec["currency"] if sec and sec["currency"] else cur()
        note = invest.describe(t, money.symbol(sym_cur) if sym_cur == cur() else sym_cur + " ")
        if notes:
            note += " · " + notes
        tx = engine.add_tx(conn, b, current_user()["id"], aid, day.isoformat(), cents if sell else -cents,
                           engine.payee_id(conn, b, symbol), None, note, cleared=1, learn=False)
        conn.execute("UPDATE trades SET tx_id = ? WHERE id = ?", (tx, tid))
    conn.commit()
    s = conn.execute("SELECT error, name FROM securities WHERE symbol = ?", (symbol,)).fetchone()
    if s is None or s["error"]:
        flash("Saved. %s wasn't found on Yahoo Finance, so it's valued at what you paid. Check the symbol "
              "(Canadian ones end in .TO, like XEQT.TO), or type its price in on the holding." % symbol)
    else:
        flash("%s %s %s." % ("Sold" if sell else "Bought", ("%f" % shares).rstrip("0").rstrip("."), s["name"] or symbol))
    return redirect(back)


@app.route("/investments/price", methods=["POST"])
@login_required
def manual_price():
    """Type in a price for something the market doesn't know (or put it back on market prices)."""
    f, conn = request.form, db()
    symbol = invest.clean_symbol(f.get("symbol"))
    back = back_to(url_for("investments"))
    if not conn.execute("SELECT 1 FROM trades WHERE budget_id = ? AND symbol = ?", (bid(), symbol)).fetchone():
        abort(404)
    if f.get("action") == "market":
        conn.execute("DELETE FROM manual_prices WHERE budget_id = ? AND symbol = ?", (bid(), symbol))
        conn.commit()
        flash("%s follows market prices again." % symbol)
        return redirect(back)
    price = _num(f.get("price"))
    if price is None or price < 0:
        flash("Type the price of one share.")
        return redirect(back)
    day = money.parse_date(f.get("date"), dt.date.today())
    conn.execute("INSERT OR REPLACE INTO manual_prices (budget_id, symbol, date, price) VALUES (?,?,?,?)",
                 (bid(), symbol, day.isoformat(), price))
    conn.commit()
    flash("%s is now %s a share." % (symbol, "{:,.2f}".format(price)))
    return redirect(back)


@app.route("/investments/refresh", methods=["POST"])
@login_required
def prices_refresh():
    conn = db()
    if limited("prices", str(current_user()["id"])):
        flash("Prices were just checked. Try again in a few minutes.")
        return redirect(back_to(url_for("investments")))
    want = invest.needed(conn)
    mine = {r[0] for r in conn.execute("SELECT DISTINCT symbol FROM trades WHERE budget_id = ?", (bid(),))}
    failed = []
    for sym, start in want.items():
        if sym in mine or sym.endswith("=X"):
            try:
                invest.refresh(conn, sym, start)
            except Exception:
                failed.append(sym)
            conn.commit()
    flash("Couldn't reach Yahoo Finance just now. Prices will update on their own." if failed else "Prices are up to date.")
    return redirect(back_to(url_for("investments")))


@app.route("/api/invest/search")
@login_required
def api_invest_search():
    try:
        return jsonify(results=invest.search(request.args.get("q", "")[:60]))
    except Exception:
        return jsonify(results=[])


@app.route("/api/invest/quote")
@login_required
def api_invest_quote():
    symbol = invest.clean_symbol(request.args.get("symbol"))
    day = money.parse_date(request.args.get("date"), dt.date.today())
    if not symbol:
        return jsonify(found=False)
    try:
        q = invest.quote_on(db(), symbol, min(day, dt.date.today()).isoformat())
    except Exception:
        return jsonify(found=False, error="Couldn't reach Yahoo Finance.")
    if not q:
        return jsonify(found=False)
    return jsonify(found=True, **q)


# ---------- transactions ----------

def _tx_query(where, args, limit):
    rows = db().execute(
        "SELECT t.*, a.name AS account_name, a.on_budget, p.name AS payee_name, p.transfer_account_id, "
        "c.name AS category_name, o.account_id AS other_account FROM transactions t "
        "JOIN accounts a ON a.id = t.account_id LEFT JOIN payees p ON p.id = t.payee_id "
        "LEFT JOIN categories c ON c.id = t.category_id LEFT JOIN transactions o ON o.id = t.transfer_id "
        "WHERE t.budget_id = ? AND t.parent_id IS NULL AND %s ORDER BY t.date DESC, t.id DESC LIMIT ?" % where,
        (bid(), *args, limit + 1)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    parents = [r["id"] for r in rows if r["is_parent"]]
    kids = {}
    if parents:
        for k in db().execute("SELECT t.*, c.name AS category_name FROM transactions t LEFT JOIN categories c ON "
                              "c.id = t.category_id WHERE t.parent_id IN (%s) ORDER BY t.id" % ",".join("?" * len(parents)),
                              parents):
            kids.setdefault(k["parent_id"], []).append(k)
    names = {a["id"]: a["name"] for a in accounts_list()}
    out = []
    for r in rows:
        d = dict(r)
        d["splits"] = kids.get(r["id"], [])
        if r["transfer_id"]:
            d["kind"] = "transfer"
            other = r["other_account"] or r["transfer_account_id"]
            d["from_id"], d["to_id"] = (r["account_id"], other) if r["amount"] < 0 else (other, r["account_id"])
            d["display_payee"] = ("To " if r["amount"] < 0 else "From ") + names.get(other, "another account")
        else:
            d["kind"] = "in" if r["amount"] > 0 else "out"
            d["display_payee"] = r["payee_name"] or r["imported_payee"] or ""
        if d["splits"]:
            d["display_category"] = "Split (%d)" % len(d["splits"])
        elif r["category_id"]:
            d["display_category"] = r["category_name"]
        elif r["transfer_id"] and not d.get("category_name"):
            d["display_category"] = "Transfer"
        else:
            d["display_category"] = ""
        d["needs_category"] = bool(r["on_budget"]) and not r["is_parent"] and not r["category_id"] and not (
            r["transfer_id"] and any(a["id"] == r["other_account"] and a["on_budget"] for a in accounts_list()))
        d["json"] = json.dumps({
            "id": r["id"], "kind": d["kind"], "account_id": d.get("from_id") or r["account_id"],
            "to_account": d.get("to_id"), "date": r["date"], "payee": d["display_payee"] if d["kind"] != "transfer" else "",
            "category_id": r["category_id"], "amount": money.to_input(abs(r["amount"])), "notes": r["notes"],
            "cleared": r["cleared"], "reconciled": r["reconciled"], "imported": r["imported_payee"] or "",
            "splits": [{"category_id": k["category_id"], "amount": money.to_input(abs(k["amount"])),
                        "notes": k["notes"]} for k in d["splits"]]})
        out.append(d)
    return out, more


def _filters():
    """Search and filter from the address: ?q=&category=&month=&uncategorized=1"""
    where, args, words = ["1"], [], []
    q = (request.args.get("q") or "").strip()
    if q:
        like = "%" + q.replace("%", "") + "%"
        amt = money.parse(q)
        where.append("(p.name LIKE ? OR t.notes LIKE ? OR t.imported_payee LIKE ? OR c.name LIKE ? OR "
                     "EXISTS (SELECT 1 FROM transactions k JOIN categories kc ON kc.id = k.category_id WHERE "
                     "k.parent_id = t.id AND kc.name LIKE ?)" + (" OR ABS(t.amount) = ?" if amt else "") + ")")
        args += [like] * 5 + ([abs(amt)] if amt else [])
        words.append('"%s"' % q)
    cat = request.args.get("category", type=int)
    if cat:
        where.append("(t.category_id = ? OR EXISTS (SELECT 1 FROM transactions k WHERE k.parent_id = t.id AND "
                     "k.category_id = ?))")
        args += [cat, cat]
        words.append(category_names().get(cat, "category"))
    month = request.args.get("month", "")
    if money.valid_month(month):
        where.append("t.date BETWEEN ? AND ?")
        args += [month + "-01", money.month_end(month).isoformat()]
        words.append(money.month_name(month))
    if request.args.get("uncategorized"):
        where.append("(" + engine.UNCATEGORIZED_SQL + " OR (t.is_parent = 1 AND EXISTS (SELECT 1 FROM transactions k "
                     "WHERE k.parent_id = t.id AND k.category_id IS NULL)))")
        words.append("needs a category")
    if request.args.get("uncleared"):
        where.append("t.cleared = 0")
        words.append("not cleared")
    return " AND ".join(where), args, words


@app.route("/transactions")
@login_required
def transactions():
    where, args, words = _filters()
    limit = min(request.args.get("limit", PAGE_SIZE, type=int), 5000)
    rows, more = _tx_query(where, args, limit)
    return render_template("transactions.html", page="transactions", rows=rows, more=more, limit=limit,
                           account=None, filters=words, payees=payee_names(), payee_cats=payee_categories())


@app.route("/accounts/<int:aid>")
@login_required
def account(aid):
    a = next((x for x in accounts_list() if x["id"] == aid), None)
    if not a:
        abort(404)
    where, args, words = _filters()
    limit = min(request.args.get("limit", PAGE_SIZE, type=int), 5000)
    rows, more = _tx_query("t.account_id = ? AND " + where, [aid] + args, limit)
    if not words:   # running balance down the list (an investment account's cash, without its shares)
        run = a.get("cash", a["balance"])
        for r in rows:
            r["running"] = run
            run -= r["amount"]
    inv = _investment_page(a) if a["kind"] == "investment" else None
    return render_template("transactions.html", page="account", rows=rows, more=more, limit=limit, account=a,
                           filters=words, payees=payee_names(), payee_cats=payee_categories(), inv=inv)


def _splits_from_form(f, sign):
    cats, amts, notes = f.getlist("split_category"), f.getlist("split_amount"), f.getlist("split_notes")
    out = []
    for i, a in enumerate(amts):
        v = money.parse(a)
        if not v:
            continue
        c = cats[i] if i < len(cats) else ""
        out.append({"amount": sign * abs(v), "category_id": int(c) if c and _own_category(c, True) else None,
                    "notes": (notes[i] if i < len(notes) else "")[:300]})
    return out


@app.route("/transactions/save", methods=["POST"])
@login_required
def tx_save():
    f, conn, b, u = request.form, db(), bid(), current_user()
    back = back_to(url_for("transactions"))
    if f.get("action") == "delete":
        engine.delete_tx(conn, b, f.get("id", type=int))
        conn.commit()
        flash("Deleted the transaction.")
        return redirect(back)
    acct_ids = {a["id"]: a for a in accounts_list()}
    aid = f.get("account_id", type=int)
    if aid not in acct_ids:
        flash("Pick an account.")
        return redirect(back)
    amount = money.parse(f.get("amount"))
    kind = f.get("kind") if f.get("kind") in ("out", "in", "transfer") else "out"
    date = money.parse_date(f.get("date"), dt.date.today()).isoformat()
    notes = (f.get("notes") or "").strip()[:500]
    cleared = 1 if f.get("cleared") else 0
    sign = 1 if kind == "in" else -1
    splits = _splits_from_form(f, sign) if kind != "transfer" else []
    if splits and amount is None:
        amount = sum(abs(s["amount"]) for s in splits)
    if not amount:
        flash("Type an amount.")
        return redirect(back)
    if splits and sum(s["amount"] for s in splits) != sign * abs(amount):
        left = sign * abs(amount) - sum(s["amount"] for s in splits)
        splits.append({"amount": left, "category_id": None, "notes": ""})
    old = None
    tid = f.get("id", type=int)
    if tid:
        old = conn.execute("SELECT * FROM transactions WHERE id = ? AND budget_id = ?", (tid, b)).fetchone()
        if not old:
            abort(404)
        engine.delete_tx(conn, b, tid)
    if kind == "transfer":
        to = f.get("to_account", type=int)
        if to not in acct_ids or to == aid:
            conn.rollback()
            flash("Pick the account the money goes to.")
            return redirect(back)
        cat = f.get("category_id", type=int)
        new = engine.add_transfer(conn, b, u["id"], aid, to, date, abs(amount), notes, cleared,
                                  cat if cat and _own_category(cat, True) else None)
    else:
        cat = f.get("category_id", type=int)
        cat = cat if cat and _own_category(cat, True) and acct_ids[aid]["on_budget"] else None
        pid = engine.payee_id(conn, b, f.get("payee"))
        if len(splits) == 1:
            cat, splits = splits[0]["category_id"], []
        new = engine.add_tx(conn, b, u["id"], aid, date, sign * abs(amount), pid, cat, notes, cleared,
                            splits=splits or None)
    if old is not None:
        conn.execute("UPDATE transactions SET imported_id = ?, imported_payee = ?, reconciled = ?, created_by = ?, "
                     "created_at = ? WHERE id = ?", (old["imported_id"], old["imported_payee"],
                                                      old["reconciled"] and cleared, old["created_by"],
                                                      old["created_at"], new))
    conn.commit()
    if not tid:
        flash("Added %s%s." % (fmt(abs(amount)), " to " + (f.get("payee") or "") if f.get("payee") and kind == "out" else ""))
    return redirect(back)


RECEIPT_MAX = 16 * 1024 * 1024


@app.route("/api/receipt", methods=["POST"])
@login_required
def api_receipt():
    """A photo of a receipt read into the Add a transaction sheet: payee, date, total and (from the payee's
    usual category or a rule) a category. The photo is read on this server and isn't kept."""
    if limited("receipt", "u%d" % current_user()["id"]):
        return jsonify(error="That's a lot of receipts at once. Wait a few minutes and try again."), 429
    f = request.files.get("photo")
    if not f:
        return jsonify(error="Take or choose a photo of the receipt first."), 400
    data = f.read(RECEIPT_MAX + 1)
    if len(data) > RECEIPT_MAX:
        return jsonify(error="That photo is too big. Photos can be up to 16 MB."), 400
    try:
        lines = [ln.text for ln in ocr.read_lines(data, columns=False)]
    except ocr.OcrFailed as e:
        return jsonify(error=str(e).replace("the page flat", "the receipt flat")), 400
    got = receipts.read(lines, payee_names(), dt.date.today())
    tx = {"payee": got["payee"], "imported_payee": got["raw_payee"], "notes": "",
          "amount": -(got["total"] or 0), "account_id": request.form.get("account_id", type=int),
          "category_id": None}
    if got["payee"] or got["raw_payee"]:
        engine.apply_rules(db(), bid(), tx)
    cat = tx["category_id"] or payee_categories().get((tx["payee"] or "").lower())
    return jsonify(payee=tx["payee"] or "", date=got["date"].isoformat() if got["date"] else "",
                   amount=money.to_input(got["total"]) if got["total"] else "",
                   category_id=cat if cat and _own_category(cat, True) else None,
                   lines=lines[:200])


@app.route("/api/accounts/order", methods=["POST"])
@login_required
def api_accounts_order():
    """New order for one section of the Accounts page: {"ids": [...]} top to bottom."""
    ids = (request.get_json(silent=True) or {}).get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 500:
        return jsonify(error="Nothing to reorder."), 400
    try:
        ids = [int(x) for x in ids]
    except (TypeError, ValueError):
        return jsonify(error="Nothing to reorder."), 400
    mine = {r["id"] for r in db().execute("SELECT id FROM accounts WHERE budget_id = ?", (bid(),))}
    if len(set(ids)) != len(ids) or not set(ids) <= mine:
        return jsonify(error="Unknown account."), 400
    for pos, aid in enumerate(ids):
        db().execute("UPDATE accounts SET position = ? WHERE id = ?", (pos, aid))
    db().commit()
    return jsonify(ok=True)


@app.route("/api/transactions/<int:tid>/cleared", methods=["POST"])
@login_required
def api_tx_cleared(tid):
    row = db().execute("SELECT cleared, reconciled FROM transactions WHERE id = ? AND budget_id = ?", (tid, bid())).fetchone()
    if not row:
        abort(404)
    if row["reconciled"]:
        return jsonify(error="That one's reconciled. Edit it to change it."), 400
    new = 0 if row["cleared"] else 1
    db().execute("UPDATE transactions SET cleared = ? WHERE id = ? OR parent_id = ?", (new, tid, tid))
    db().commit()
    return jsonify(cleared=new)


@app.route("/transactions/bulk", methods=["POST"])
@login_required
def tx_bulk():
    """Several ticked transactions at once: give them a category, mark them cleared, or delete them."""
    ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()][:2000]
    act, conn, b = request.form.get("action"), db(), bid()
    back = back_to(url_for("transactions"))
    if not ids:
        return redirect(back)
    marks = ",".join("?" * len(ids))
    if act == "category":
        cat = request.form.get("category_id", type=int)
        if cat and _own_category(cat, True):
            conn.execute("UPDATE transactions SET category_id = ? WHERE budget_id = ? AND is_parent = 0 AND id IN (%s) "
                         "AND account_id IN (SELECT id FROM accounts WHERE on_budget = 1)" % marks, (cat, b, *ids))
            flash("Put %d transactions in %s." % (len(ids), category_names().get(cat)))
    elif act == "cleared":
        conn.execute("UPDATE transactions SET cleared = 1 WHERE budget_id = ? AND (id IN (%s) OR parent_id IN (%s))"
                     % (marks, marks), (b, *ids, *ids))
        flash("Marked %d transactions cleared." % len(ids))
    elif act == "delete":
        for t in ids:
            engine.delete_tx(conn, b, t)
        flash("Deleted %d transactions." % len(ids))
    elif act == "share":
        p = _partner(request.args.get("partner_id", type=int))
        if p:
            n = sum(1 for t in ids if plans.share_tx(conn, b, t, p))
            flash("Split %d transaction%s with %s (%d%% each)." % (n, "" if n == 1 else "s", p["name"], p["share"])
                  if n else "Nothing to split: transfers, splits and ones already shared are left as they are.")
    conn.commit()
    return redirect(back)


@app.route("/transactions/export.csv")
@login_required
def tx_export():
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Account", "Payee", "Category", "Notes", "Amount", "Cleared"])
    names = {a["id"]: a["name"] for a in accounts_list()}
    cats = category_names()
    for r in db().execute("SELECT t.*, p.name AS payee FROM transactions t LEFT JOIN payees p ON p.id = t.payee_id "
                          "WHERE t.budget_id = ? AND t.is_parent = 0 ORDER BY t.date, t.id", (bid(),)):
        w.writerow([r["date"], names.get(r["account_id"], ""), r["payee"] or "", cats.get(r["category_id"], ""),
                    r["notes"], money.fmt(r["amount"], plain=True).replace(",", ""), "yes" if r["cleared"] else ""])
    resp = Response(buf.getvalue(), mimetype="text/csv")
    safe = "".join(c for c in budget()["name"] if c.isalnum() or c in " -_").strip() or "budget"
    resp.headers["Content-Disposition"] = "attachment; filename=\"%s transactions %s.csv\"" % (safe, dt.date.today())
    return resp


# ---------- importing bank files ----------

IMPORT_DIR = os.path.join(DATA_DIR, "imports")


def _import_path(token):
    if not token or not token.isalnum():
        abort(404)
    return os.path.join(IMPORT_DIR, "%d-%s.json" % (current_user()["id"], token))


@app.route("/accounts/<int:aid>/import", methods=["GET", "POST"])
@login_required
def account_import(aid):
    a = _account_or_404(aid)
    if request.method == "GET" and not request.args.get("t"):
        return render_template("import.html", page="account", account=a, step="upload")
    if request.method == "POST" and request.files.get("file"):
        if limited("import", "u%d" % current_user()["id"]):
            abort(429)
        f = request.files["file"]
        text = importers.decode(f.read())
        kind = importers.kind_of(f.filename, text)
        try:
            if kind == "csv":
                rows = importers.csv_rows(text)
                state = {"kind": "csv", "rows": rows[:20000], "map": importers.guess_mapping(rows), "name": f.filename}
            else:
                parsed = importers.ofx_parse(text) if kind == "ofx" else importers.qif_parse(text)
                state = {"kind": kind, "parsed": [dict(r, date=r["date"].isoformat()) for r in parsed], "name": f.filename}
        except importers.ImportError_ as e:
            flash(str(e))
            return redirect(url_for("account_import", aid=aid))
        os.makedirs(IMPORT_DIR, exist_ok=True)
        for old in os.listdir(IMPORT_DIR):   # leftovers from more than a day ago
            p = os.path.join(IMPORT_DIR, old)
            if os.path.getmtime(p) < time.time() - 86400:
                os.remove(p)
        token = secrets.token_hex(8)
        with open(_import_path(token), "w") as fh:
            json.dump(state, fh)
        return redirect(url_for("account_import", aid=aid, t=token))
    token = request.values.get("t", "")
    path = _import_path(token)
    if not os.path.exists(path):
        flash("That import has expired. Choose the file again.")
        return redirect(url_for("account_import", aid=aid))
    with open(path) as fh:
        state = json.load(fh)
    if state["kind"] == "csv":
        m = state["map"]
        if request.values.get("remap"):
            for k in ("date", "payee", "notes", "amount", "outflow", "inflow"):
                v = request.values.get(k, "")
                m[k] = int(v) if v.lstrip("-").isdigit() and int(v) >= 0 else None
            if m["amount"] is not None:
                m["outflow"] = m["inflow"] = None
            m["header"] = request.values.get("header") == "1"
            m["flip"] = request.values.get("flip") == "1"
            if request.values.get("date_format") in dict(importers.DATE_FORMATS):
                m["date_format"] = request.values["date_format"]
            state["map"] = m
            with open(path, "w") as fh:
                json.dump(state, fh)
        rows, skipped = importers.csv_parse(state["rows"], m)
    else:
        rows = [dict(r, date=money.parse_date(r["date"])) for r in state["parsed"]]
        skipped = 0
    importers.match(db(), aid, rows)
    if request.method == "POST" and request.form.get("go"):
        added, matched = importers.save(db(), bid(), current_user()["id"], aid, rows)
        db().commit()
        os.remove(path)
        dupes = sum(1 for r in rows if r["dupe"]) - matched
        bits = ["Added %d transaction%s" % (added, "" if added == 1 else "s")]
        if matched:
            bits.append("matched %d you'd already entered" % matched)
        if dupes:
            bits.append("skipped %d already here" % dupes)
        flash(", ".join(bits) + ".")
        return redirect(url_for("account", aid=aid))
    header = state["rows"][0] if state["kind"] == "csv" else []
    width = max((len(r) for r in state["rows"][:50]), default=0) if state["kind"] == "csv" else 0
    return render_template("import.html", page="account", account=a, step="preview", state=state, rows=rows,
                           skipped=skipped, token=token, header=header, width=width,
                           date_formats=importers.DATE_FORMATS, new_count=sum(1 for r in rows if not r["dupe"]))


# ---------- importing a budget spreadsheet ----------

def _sheet_state(token):
    path = _import_path(token)
    if not os.path.exists(path):
        return path, None
    with open(path) as fh:
        state = json.load(fh)
    return path, state if state.get("kind") == "sheet" else None


@app.route("/import-spreadsheet", methods=["GET", "POST"])
@login_required
def sheet_import():
    if request.method == "GET" and not request.args.get("t"):
        return render_template("sheet_import.html", page="more", step="upload")
    if request.method == "POST" and request.files.get("file"):
        if limited("import", "u%d" % current_user()["id"]):
            abort(429)
        f = request.files["file"]
        try:
            book = sheets.read(f.filename, f.read())
            tables = sheets.find_tables(book, f.filename or "")
        except (sheets.SheetError, importers.ImportError_) as e:
            flash(str(e))
            return redirect(url_for("sheet_import"))
        if not tables:
            flash("Nothing in that file looked like a budget or a list of transactions. A transactions sheet needs a "
                  "Date and an Amount column; a budget needs categories down the side and months (or a Budget "
                  "column) across the top.")
            return redirect(url_for("sheet_import"))
        # Keep only the sheets the tables are on.
        keep = sorted({t["sheet"] for t in tables})
        remap = {old: new for new, old in enumerate(keep)}
        for t in tables:
            t["sheet"] = remap[t["sheet"]]
        accts = db().execute("SELECT id FROM accounts WHERE budget_id = ? AND closed = 0 AND on_budget = 1 "
                             "ORDER BY position, id LIMIT 1", (bid(),)).fetchone()
        state = {"kind": "sheet", "name": (f.filename or "spreadsheet")[:80], "sheets": [book[i] for i in keep],
                 "tables": tables, "opts": {"account": str(accts["id"]) if accts else "new",
                                            "new_account": "From spreadsheet", "overwrite": False,
                                            "account_col": True}}
        os.makedirs(IMPORT_DIR, exist_ok=True)
        for old in os.listdir(IMPORT_DIR):
            p = os.path.join(IMPORT_DIR, old)
            if os.path.getmtime(p) < time.time() - 86400:
                os.remove(p)
        token = secrets.token_hex(8)
        with open(_import_path(token), "w") as fh:
            json.dump(state, fh)
        return redirect(url_for("sheet_import", t=token))
    token = request.values.get("t", "")
    path, state = _sheet_state(token)
    if not state:
        flash("That import has expired. Choose the file again.")
        return redirect(url_for("sheet_import"))
    v = request.values
    if v.get("remap"):
        o = state["opts"]
        o["account"] = v.get("account", o["account"])
        o["new_account"] = engine.clean_name(v.get("new_account"), 60) or "From spreadsheet"
        o["overwrite"] = v.get("overwrite") == "1"
        o["account_col"] = v.get("account_col") == "1"
        for t in state["tables"]:
            p = t["id"] + "_"
            use = v.get(p + "use")
            allowed = ("tx", "skip") if t["type"] == "tx" else ("budget", "spent", "skip")
            if use in allowed:
                t["use"] = use
            if t["type"] == "tx":
                if v.get(p + "sign") in dict(sheets.SIGNS):
                    t["sign"] = v[p + "sign"]
                for k in ("date", "payee", "category", "notes", "amount", "outflow", "inflow", "account"):
                    if (p + k) in v:
                        x = v.get(p + k, "")
                        t["cols"][k] = int(x) if x.isdigit() and int(x) < sheets.MAX_COLS else None
                if t["cols"]["amount"] is not None:
                    t["cols"]["outflow"] = t["cols"]["inflow"] = None
                if v.get(p + "date_format") in dict(importers.DATE_FORMATS):
                    t["date_format"] = v[p + "date_format"]
            elif t["type"] == "months":
                y = v.get(p + "year", "")
                if y.isdigit() and 1950 <= int(y) <= 2100:
                    t["year"] = int(y)
            else:
                if money.valid_month(v.get(p + "month", "")):
                    t["month"] = v[p + "month"]
                t["with_actual"] = v.get(p + "actual") == "1"
        with open(path, "w") as fh:
            json.dump(state, fh)
    p = sheets.plan(db(), bid(), state)
    if request.method == "POST" and request.form.get("go"):
        counts = sheets.save(db(), bid(), current_user()["id"], p)
        db().commit()
        os.remove(path)
        bits = []
        for key, one, many in (("transactions", "transaction", "transactions"),
                               ("budgeted", "budget amount", "budget amounts"),
                               ("categories", "new category", "new categories"),
                               ("accounts", "new account", "new accounts")):
            if counts[key]:
                bits.append("%d %s" % (counts[key], one if counts[key] == 1 else many))
        msg = ("Added " + ", ".join(bits)) if bits else "Nothing new to add"
        if counts["matched"]:
            msg += ", and matched %d you'd already entered" % counts["matched"]
        flash(msg + " from %s." % state["name"])
        if p["budget_months"]:
            return redirect(url_for("budget_month", month=p["budget_months"][-1]))
        return redirect(url_for("transactions"))
    accounts = db().execute("SELECT id, name FROM accounts WHERE budget_id = ? AND closed = 0 ORDER BY position, id",
                            (bid(),)).fetchall()
    return render_template("sheet_import.html", page="more", step="review", state=state, plan=p, token=token,
                           accounts=accounts, uses=sheets.USES, signs=sheets.SIGNS, text=sheets.text,
                           date_formats=importers.DATE_FORMATS, month_name=money.month_name,
                           this_year=dt.date.today().year)


# ---------- rules ----------

def _rule_from_form(f):
    conds, acts = [], []
    for field, op, value in zip(f.getlist("c_field"), f.getlist("c_op"), f.getlist("c_value")):
        if field in dict(engine.FIELDS) and value.strip():
            conds.append({"field": field, "op": op, "value": value.strip()[:200]})
    for field, value in zip(f.getlist("a_field"), f.getlist("a_value")):
        if field == "category" and value and _own_category(value, True):
            acts.append({"field": "category", "value": value})
        elif field in ("payee", "notes") and value.strip():
            acts.append({"field": field, "value": value.strip()[:200]})
        elif field == "cleared":
            acts.append({"field": "cleared", "value": "1"})
    return conds, acts


@app.route("/rules")
@login_required
def rules():
    rows = db().execute("SELECT * FROM rules WHERE budget_id = ? ORDER BY position, id", (bid(),)).fetchall()
    cats = category_names()
    names = {a["id"]: a["name"] for a in accounts_list()}
    described = [(r, *engine.describe_rule(r, cats, names)) for r in rows]
    edit = None
    if request.args.get("edit"):
        edit = next((r for r in rows if r["id"] == request.args.get("edit", type=int)), None)
    prefill = None
    if request.args.get("payee") and not edit:
        prefill = {"conditions": [{"field": "payee", "op": "contains", "value": request.args["payee"]}],
                   "actions": [{"field": "category", "value": request.args.get("category", "")}]}
    return render_template("rules.html", page="rules", rules=described, edit=edit, prefill=prefill,
                           fields=engine.FIELDS, text_ops=engine.TEXT_OPS, amount_ops=engine.AMOUNT_OPS,
                           actions=engine.ACTIONS, json=json)


@app.route("/rules/save", methods=["POST"])
@login_required
def rule_save():
    f, conn, b = request.form, db(), bid()
    rid = f.get("id", type=int)
    if rid and not conn.execute("SELECT 1 FROM rules WHERE id = ? AND budget_id = ?", (rid, b)).fetchone():
        abort(404)
    act = f.get("action", "save")
    if act == "delete":
        conn.execute("DELETE FROM rules WHERE id = ?", (rid,))
        flash("Deleted the rule.")
    elif act == "toggle":
        conn.execute("UPDATE rules SET enabled = 1 - enabled WHERE id = ?", (rid,))
    elif act in ("up", "down"):
        _reorder(conn, "rules", "budget_id = ?", (b,), rid, act == "up")
    else:
        conds, acts = _rule_from_form(f)
        if not conds or not acts:
            flash("A rule needs at least one 'if' and one 'then'.")
            return redirect(url_for("rules", edit=rid) if rid else url_for("rules"))
        match = "any" if f.get("match") == "any" else "all"
        if rid:
            conn.execute("UPDATE rules SET match = ?, conditions = ?, actions = ? WHERE id = ?",
                         (match, json.dumps(conds), json.dumps(acts), rid))
        else:
            pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM rules WHERE budget_id = ?", (b,)).fetchone()[0]
            rid = conn.execute("INSERT INTO rules (budget_id, position, match, conditions, actions, created_at) "
                               "VALUES (?,?,?,?,?,?)", (b, pos, match, json.dumps(conds), json.dumps(acts),
                                                        now_iso())).lastrowid
        if f.get("apply"):
            n = _apply_rule_to_existing(conn, rid)
            flash("Saved the rule and changed %d existing transaction%s." % (n, "" if n == 1 else "s"))
        else:
            flash("Saved the rule. It's used for new and imported transactions.")
    conn.commit()
    return redirect(url_for("rules"))


def _apply_rule_to_existing(conn, rid):
    rule = conn.execute("SELECT * FROM rules WHERE id = ?", (rid,)).fetchone()
    n = 0
    for t in conn.execute("SELECT t.*, p.name AS payee, a.on_budget FROM transactions t JOIN accounts a ON "
                          "a.id = t.account_id LEFT JOIN payees p ON p.id = t.payee_id WHERE t.budget_id = ? AND "
                          "t.transfer_id IS NULL AND t.parent_id IS NULL AND t.reconciled = 0", (rule["budget_id"],)).fetchall():
        tx = {"payee": t["payee"] or "", "imported_payee": t["imported_payee"] or "", "notes": t["notes"],
              "amount": t["amount"], "account_id": t["account_id"], "category_id": t["category_id"],
              "cleared": t["cleared"]}
        before = dict(tx)
        if not engine.apply_rules(conn, rule["budget_id"], tx, [rule]) or tx == before:
            continue
        pid = engine.payee_id(conn, rule["budget_id"], tx["payee"]) if tx["payee"] != before["payee"] else t["payee_id"]
        conn.execute("UPDATE transactions SET category_id = ?, payee_id = ?, notes = ?, cleared = ? WHERE id = ?",
                     (None if t["is_parent"] or not t["on_budget"] else tx["category_id"], pid, tx["notes"],
                      tx["cleared"], t["id"]))
        n += 1
    return n


# ---------- bills and paycheques ----------

@app.route("/bills")
@login_required
def bills():
    rows = db().execute(
        "SELECT s.*, a.name AS account_name, p.name AS payee_name, p.transfer_account_id, c.name AS category_name, "
        "pp.name AS share_name, pp.share AS share_pct FROM schedules s JOIN accounts a ON a.id = s.account_id "
        "LEFT JOIN payees p ON p.id = s.payee_id LEFT JOIN categories c ON c.id = s.category_id "
        "LEFT JOIN people pp ON pp.id = s.share_id WHERE s.budget_id = ? ORDER BY s.next_date, s.name",
        (bid(),)).fetchall()
    today = dt.date.today()
    month_out = sum(r["amount"] for r in rows if r["amount"] < 0 and r["frequency"] == "monthly")
    edit = next((r for r in rows if r["id"] == request.args.get("edit", type=int)), None)
    return render_template("bills.html", page="bills", rows=rows, today=today.isoformat(),
                           soon=(today + dt.timedelta(days=7)).isoformat(), month_out=month_out, edit=edit,
                           payees=payee_names())


@app.route("/bills/save", methods=["POST"])
@login_required
def bill_save():
    f, conn, b, u = request.form, db(), bid(), current_user()
    sid = f.get("id", type=int)
    s = None
    if sid:
        s = conn.execute("SELECT * FROM schedules WHERE id = ? AND budget_id = ?", (sid, b)).fetchone()
        if not s:
            abort(404)
    act = f.get("action", "save")
    if act == "delete":
        conn.execute("DELETE FROM schedules WHERE id = ?", (sid,))
        flash("Deleted %s." % s["name"])
    elif act == "post":
        engine.post_schedule(conn, s, u["id"], on=dt.date.today().isoformat() if f.get("today") else None)
        flash("Added %s." % s["name"])
    elif act == "skip":
        engine.advance_schedule(conn, s)
        flash("Skipped this %s." % s["name"])
    else:
        accts = {a["id"]: a for a in accounts_list(include_closed=False)}
        aid = f.get("account_id", type=int)
        amt = money.parse(f.get("amount"))
        name = engine.clean_name(f.get("name"), 60) or engine.clean_name(f.get("payee"), 60)
        nd = money.parse_date(f.get("next_date"))
        if aid not in accts or not amt or not name or not nd:
            flash("A bill needs a name, an account, an amount and a date.")
            return redirect(url_for("bills"))
        amt = abs(amt) if f.get("kind") == "in" else -abs(amt)
        freq = f.get("frequency") if f.get("frequency") in engine.FREQ_LABELS else "monthly"
        cat = f.get("category_id", type=int)
        cat = cat if cat and _own_category(cat, True) else None
        pid = engine.payee_id(conn, b, f.get("payee") or name)
        to = f.get("to_account", type=int)
        if f.get("kind") == "transfer" and to in accts and to != aid:
            pid = engine.transfer_payee(conn, b, to)
            amt = -abs(amt)
        share = f.get("share_id", type=int)
        share = share if share and _partner(share) and f.get("kind") != "transfer" else None
        vals = (name, aid, pid, cat, amt, freq, nd.isoformat(), 1 if f.get("auto") else 0, (f.get("notes") or "")[:300],
                share)
        if s:
            conn.execute("UPDATE schedules SET name = ?, account_id = ?, payee_id = ?, category_id = ?, amount = ?, "
                         "frequency = ?, next_date = ?, auto = ?, notes = ?, share_id = ?, alerted = NULL WHERE id = ?",
                         vals + (sid,))
        else:
            conn.execute("INSERT INTO schedules (name, account_id, payee_id, category_id, amount, frequency, next_date, "
                         "auto, notes, share_id, budget_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         vals + (b, now_iso()))
        flash("Saved %s." % name)
    conn.commit()
    return redirect(back_to(url_for("bills")))


# ---------- payees ----------

@app.route("/payees")
@login_required
def payees():
    rows = db().execute(
        "SELECT p.*, c.name AS category_name, COUNT(t.id) AS n, MAX(t.date) AS last FROM payees p "
        "LEFT JOIN transactions t ON t.payee_id = p.id AND t.parent_id IS NULL LEFT JOIN categories c ON c.id = p.category_id "
        "WHERE p.budget_id = ? AND p.transfer_account_id IS NULL GROUP BY p.id ORDER BY p.name COLLATE NOCASE",
        (bid(),)).fetchall()
    return render_template("payees.html", page="payees", rows=rows)


@app.route("/payees/save", methods=["POST"])
@login_required
def payee_save():
    f, conn, b = request.form, db(), bid()
    p = conn.execute("SELECT * FROM payees WHERE id = ? AND budget_id = ? AND transfer_account_id IS NULL",
                     (f.get("id", type=int), b)).fetchone()
    if not p:
        abort(404)
    if f.get("action") == "delete":
        conn.execute("DELETE FROM payees WHERE id = ?", (p["id"],))
        flash("Deleted %s. Its transactions are kept with no payee." % p["name"])
    else:
        name = engine.clean_name(f.get("name"), 120) or p["name"]
        cat = f.get("category_id", type=int)
        cat = cat if cat and _own_category(cat, True) else None
        other = conn.execute("SELECT id FROM payees WHERE budget_id = ? AND name = ? AND id != ?", (b, name, p["id"])).fetchone()
        if other:   # renaming onto an existing payee merges the two
            conn.execute("UPDATE transactions SET payee_id = ? WHERE payee_id = ?", (other["id"], p["id"]))
            conn.execute("UPDATE schedules SET payee_id = ? WHERE payee_id = ?", (other["id"], p["id"]))
            conn.execute("UPDATE payees SET category_id = COALESCE(?, category_id) WHERE id = ?", (cat, other["id"]))
            conn.execute("DELETE FROM payees WHERE id = ?", (p["id"],))
            flash("Merged %s into %s." % (p["name"], name))
        else:
            conn.execute("UPDATE payees SET name = ?, category_id = ? WHERE id = ?", (name, cat, p["id"]))
            flash("Saved %s." % name)
    conn.commit()
    return redirect(url_for("payees"))


# ---------- reports ----------

RANGES = [("this", "This month"), ("last", "Last month"), ("3", "Last 3 months"), ("6", "Last 6 months"), ("ytd", "This year"),
          ("12", "Last 12 months"), ("lastyear", "Last year")]


def _range(key):
    m = money.this_month()
    if key == "last":
        return money.month_add(m, -1), money.month_add(m, -1)
    if key == "3":
        return money.month_add(m, -2), m
    if key == "6":
        return money.month_add(m, -5), m
    if key == "ytd":
        return m[:4] + "-01", m
    if key == "12":
        return money.month_add(m, -11), m
    if key == "lastyear":
        y = str(int(m[:4]) - 1)
        return y + "-01", y + "-12"
    return m, m


@app.route("/reports")
@login_required
def reports():
    key = request.args.get("range") if request.args.get("range") in dict(RANGES) else "this"
    start, end = _range(key)
    conn, b = db(), bid()
    lo, hi = start + "-01", money.month_end(end).isoformat()
    # Spending by category (on-budget accounts, expense categories)
    spend_rows = conn.execute(
        "SELECT c.id, c.name, g.name AS grp, SUM(t.amount) AS s FROM transactions t JOIN accounts a ON a.id = t.account_id "
        "JOIN categories c ON c.id = t.category_id JOIN groups g ON g.id = c.group_id WHERE t.budget_id = ? "
        "AND a.on_budget = 1 AND t.is_parent = 0 AND g.is_income = 0 AND t.date BETWEEN ? AND ? "
        "AND c.id NOT IN (SELECT category_id FROM people WHERE budget_id = t.budget_id) GROUP BY c.id "
        "ORDER BY s", (b, lo, hi)).fetchall()
    spending = [{"id": r["id"], "name": r["name"], "group": r["grp"], "amount": -r["s"]} for r in spend_rows if r["s"] < 0]
    total_spent = sum(s["amount"] for s in spending)
    # Income and spending by month, last 12 months (or the range if longer)
    m_end = money.this_month() if key in ("this", "last", "3", "6", "ytd", "12") else end
    m_start = min(start, money.month_add(m_end, -11))
    flow = {m: {"income": 0, "spent": 0} for m in money.month_range(m_start, m_end)}
    for r in conn.execute(
            "SELECT substr(t.date, 1, 7) AS m, g.is_income, SUM(t.amount) AS s FROM transactions t "
            "JOIN accounts a ON a.id = t.account_id JOIN categories c ON c.id = t.category_id JOIN groups g "
            "ON g.id = c.group_id WHERE t.budget_id = ? AND a.on_budget = 1 AND t.is_parent = 0 AND t.date BETWEEN ? AND ? "
            "AND c.name != 'Starting balances' COLLATE NOCASE AND c.id NOT IN (SELECT category_id FROM people WHERE "
            "budget_id = t.budget_id) GROUP BY 1, 2", (b, m_start + "-01", money.month_end(m_end).isoformat())):
        if r["m"] in flow:
            flow[r["m"]]["income" if r["is_income"] else "spent"] += r["s"] if r["is_income"] else -r["s"]
    flow_list = [{"month": m, "label": money.month_name(m, short=True, year=False), "income": v["income"],
                  "spent": v["spent"], "net": v["income"] - v["spent"]} for m, v in flow.items()]
    # Net worth at the end of each month
    nw = []
    base = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE budget_id = ? AND parent_id IS NULL "
                        "AND date < ?", (b, m_start + "-01")).fetchone()[0]
    by_month = {r["m"]: r["s"] for r in conn.execute(
        "SELECT substr(date, 1, 7) AS m, SUM(amount) AS s FROM transactions WHERE budget_id = ? AND parent_id IS NULL "
        "AND date >= ? GROUP BY 1", (b, m_start + "-01"))}
    run = base
    months = money.month_range(m_start, m_end)
    today_s = dt.date.today().isoformat()
    ends = {m: min(money.month_end(m).isoformat(), today_s) for m in months}
    shares = invest.values_on(conn, b, cur(), sorted(set(ends.values())))   # investments at market
    for m in months:
        run += by_month.get(m, 0)
        nw.append({"month": m, "label": money.month_name(m, short=True, year=False),
                   "value": run + sum(shares.get(ends[m], {}).values())})
    income_total = sum(f_["income"] for f_ in flow_list if start <= f_["month"] <= end)
    spent_total = sum(f_["spent"] for f_ in flow_list if start <= f_["month"] <= end)
    # Where the money came from and went (the Sankey): income categories -> income -> groups -> categories
    inc_rows = conn.execute(
        "SELECT c.id, c.name, SUM(t.amount) AS s FROM transactions t JOIN accounts a ON a.id = t.account_id "
        "JOIN categories c ON c.id = t.category_id JOIN groups g ON g.id = c.group_id WHERE t.budget_id = ? "
        "AND a.on_budget = 1 AND t.is_parent = 0 AND g.is_income = 1 AND c.name != 'Starting balances' COLLATE NOCASE "
        "AND t.date BETWEEN ? AND ? GROUP BY c.id ORDER BY s DESC", (b, lo, hi)).fetchall()
    month = start if start == end else ""
    sankey = {"income": [{"label": r["name"], "value": r["s"], "f": fmt(r["s"]),
                          "href": url_for("transactions", category=r["id"], month=month)}
                         for r in inc_rows if r["s"] > 0],
              "spending": [{"label": s["name"], "group": s["group"], "value": s["amount"], "f": fmt(s["amount"]),
                            "href": url_for("transactions", category=s["id"], month=month)} for s in spending]}
    sankey_in = sum(x["value"] for x in sankey["income"])
    sankey.update(fin=fmt(sankey_in), fout=fmt(total_spent), fdiff=fmt(abs(sankey_in - total_spent)))
    chart = {"currency": cur(), "symbol": money.symbol(cur()), "sankey": sankey,
             "spending": [{"label": s["name"], "value": s["amount"], "f": fmt(s["amount"]),
                           "href": url_for("transactions", category=s["id"], month=start if start == end else "")}
                          for s in spending],
             "flow": [dict(x, fi=fmt(x["income"]), fs=fmt(x["spent"]), fn=fmt(x["net"], True)) for x in flow_list],
             "networth": [dict(x, f=fmt(x["value"])) for x in nw]}
    return render_template("reports.html", page="reports", ranges=RANGES, key=key, start=start, end=end,
                           spending=spending, total_spent=total_spent, flow=flow_list, networth=nw,
                           income_total=income_total, spent_total=spent_total, sankey=sankey, chart=json.dumps(chart).replace("<", "\\u003c"))


# ---------- splitting costs with a partner ----------

def partners():
    """The people this budget shares costs with (for the transaction sheet and the sidebar)."""
    if "partners" not in g:
        g.partners = plans.people(db(), bid())
    return g.partners


def partner_categories():
    return {p["category_id"]: p["name"] for p in partners()}


def _partner(pid):
    return next((p for p in partners() if p["id"] == pid), None)


def partner_json():
    return {str(p["id"]): {"name": p["name"], "share": p["share"], "category_id": p["category_id"]} for p in partners()}


app.jinja_env.globals.update(partners=partners, partner_categories=partner_categories, partner_json=partner_json)


@app.route("/partner")
@login_required
def partner_page():
    ps = partners()
    p = _partner(request.args.get("id", type=int)) or (ps[0] if ps else None)
    ledger = plans.person_ledger(db(), p) if p else []
    # Categories someone may already use for this (the "Neil's half" way), to link instead of starting fresh.
    linked = {x["category_id"] for x in ps}
    candidates = [c for gr, cs in category_tree() if not gr["is_income"] for c in cs if c["id"] not in linked]
    guess = next((c["id"] for c in candidates if re.search(r"half|share|owes|iou|split|partner", c["name"], re.I)), None)
    return render_template("partner.html", page="partner", person=p, ledger=ledger, candidates=candidates,
                           guess=guess, today=dt.date.today().isoformat(), adding=request.args.get("add"))


@app.route("/partner/save", methods=["POST"])
@login_required
def partner_save():
    f, conn, b, u = request.form, db(), bid(), current_user()
    act = f.get("action", "save")
    p = _partner(f.get("id", type=int))
    if act == "add":
        name = engine.clean_name(f.get("name"), 40)
        share = f.get("share", 50, type=int)
        if not name:
            flash("Type their name.")
            return redirect(url_for("partner_page", add=1))
        cat = f.get("category_id", type=int) if f.get("how") == "link" else None
        if cat and (not _own_category(cat) or _is_income(cat) or cat in partner_categories()):
            cat = None
        since = money.parse_date(f.get("since")) if cat and f.get("since") else None
        pid = plans.add_person(conn, b, name, share, cat, since.isoformat() if since else None)
        conn.commit()
        flash("Linked %s to %s. Its history is now their running balance." % (category_names().get(cat), name) if cat
              else "Added %s. Use Split with partner when you add a transaction." % name)
        return redirect(url_for("partner_page", id=pid))
    if not p:
        abort(404)
    if act == "save":
        name = engine.clean_name(f.get("name"), 40) or p["name"]
        since = money.parse_date(f.get("since"))
        conn.execute("UPDATE people SET name = ?, share = ?, since = ? WHERE id = ?",
                     (name, max(1, min(99, f.get("share", p["share"], type=int))), since.isoformat() if since else None,
                      p["id"]))
        flash("Saved.")
    elif act == "delete":
        conn.execute("DELETE FROM people WHERE id = ?", (p["id"],))
        flash("%s is no longer a partner. Their category and its transactions are still there." % p["name"])
        conn.commit()
        return redirect(url_for("partner_page"))
    elif act == "settle":
        amt = money.parse(f.get("amount"))
        aid = f.get("account_id", type=int)
        accts = {a["id"]: a for a in accounts_list(include_closed=False)}
        if not amt or aid not in accts:
            flash("Pick the account and type the amount.")
            return redirect(url_for("partner_page", id=p["id"]))
        sign = -1 if f.get("direction") == "paid_them" else 1
        date = money.parse_date(f.get("date"), dt.date.today()).isoformat()
        engine.add_tx(conn, b, u["id"], aid, date, sign * abs(amt), engine.payee_id(conn, b, p["name"]),
                      p["category_id"], "Settled up", cleared=0, learn=False)
        flash("Recorded %s %s %s." % (fmt(abs(amt)), "from" if sign > 0 else "to", p["name"]))
    conn.commit()
    return redirect(url_for("partner_page", id=p["id"]))


# ---------- the next 60 days ----------

@app.route("/forecast")
@login_required
def forecast():
    accts = accounts_list()
    found = request.args.get("found", "1") != "0"
    fc = plans.forecast(db(), bid(), accts, with_found=found)
    level = budget()["low_balance"]
    below = next((p for p in fc["points"] if p["balance"] < level), None)
    chart = {"symbol": money.symbol(cur()), "level": level,
             "forecast": [{"label": fmt_short(p["date"]), "value": p["balance"], "f": fmt(p["balance"])}
                          for p in fc["points"]]}
    return render_template("forecast.html", page="forecast", fc=fc, level=level, below=below, found=found,
                           chart=json.dumps(chart), days=plans.FORECAST_DAYS)


@app.route("/forecast/save", methods=["POST"])
@login_required
def forecast_save():
    f = request.form
    level = money.parse(f.get("low_balance"), 0)
    mine = {a["id"] for a in accounts_list()}
    ids = [int(x) for x in f.getlist("accounts") if x.isdigit() and int(x) in mine]
    db().execute("UPDATE budgets SET low_balance = ?, forecast_accounts = ? WHERE id = ?",
                 (level, ",".join(map(str, ids)), bid()))
    db().commit()
    flash("Saved.")
    return redirect(url_for("forecast"))


def low_balance():
    if "lowbal" not in g:
        g.lowbal = plans.low_balance_warning(db(), bid(), accounts_list())
    return g.lowbal


app.jinja_env.globals["low_balance"] = low_balance


# ---------- repeating charges ----------

@app.route("/subscriptions")
@login_required
def subscriptions():
    show = request.args.get("show")
    subs = plans.subscriptions(db(), bid(), include_dismissed=show == "hidden")
    if show == "hidden":
        subs = [s for s in subs if s["dismissed"]]
    active = [s for s in subs if not s["stopped"]]
    return render_template("subscriptions.html", page="subscriptions", subs=subs, active=active, show=show,
                           yearly=sum(s["yearly"] for s in active), monthly=sum(s["monthly"] for s in active),
                           raised=[s for s in active if s["change"] and s["change"]["up"]])


@app.route("/subscriptions/save", methods=["POST"])
@login_required
def subscription_save():
    f, conn, b = request.form, db(), bid()
    key = (f.get("key") or "")[:60]
    if f.get("action") == "hide" and key:
        conn.execute("INSERT OR IGNORE INTO sub_dismissed (budget_id, key) VALUES (?,?)", (b, key))
        flash("Hidden. It won't show here or in the forecast.")
    elif f.get("action") == "unhide" and key:
        conn.execute("DELETE FROM sub_dismissed WHERE budget_id = ? AND key = ?", (b, key))
        flash("It's back on the list.")
    conn.commit()
    return redirect(back_to(url_for("subscriptions")))


# ---------- paying off debt ----------

@app.route("/debt")
@login_required
def debt():
    accts = accounts_list()
    all_debts = plans.debts(accts)
    off = {int(x) for x in request.args.get("skip", "").split(",") if x.isdigit()}
    if "skip" not in request.args:   # mortgages and other tracking-only loans have their own page
        off = {d["id"] for d in all_debts if d["kind"] == "loan" and not next(a for a in accts if a["id"] == d["id"])["on_budget"]}
    use = [d for d in all_debts if d["id"] not in off]
    extra = budget()["debt_extra"]
    if request.args.get("extra") is not None:
        extra = max(0, money.parse(request.args.get("extra"), 0))
    plans_ = {m: plans.payoff(use, extra, m) for m in ("snowball", "avalanche", "minimums")} if use else {}
    loans = [a for a in accts if a["kind"] == "loan" and not a["closed"] and a["balance"] < 0]
    names = {d["id"]: d["name"] for d in all_debts}
    chart = {"symbol": money.symbol(cur()), "series": {
        m: [{"label": plans.month_after(dt.date.today(), i + 1), "value": v} for i, v in enumerate(p["timeline"][:360])]
        for m, p in plans_.items() if not p["never"]}}
    toggles = {d["id"]: ",".join(str(x) for x in sorted(off ^ {d["id"]})) for d in all_debts}
    return render_template("debt.html", page="debt", debts=all_debts, use=use, off=off, toggles=toggles, extra=extra, plans=plans_,
                           names=names, loans=loans, today=dt.date.today(), month_after=plans.month_after,
                           chart=json.dumps(chart))


@app.route("/debt/save", methods=["POST"])
@login_required
def debt_save():
    f, conn, b = request.form, db(), bid()
    mine = {a["id"] for a in accounts_list()}
    for aid in [int(x) for x in f.getlist("id") if x.isdigit()]:
        if aid not in mine:
            continue
        apr = f.get("apr_%d" % aid, "").replace("%", "").strip()
        try:
            apr_v = max(0, min(10000, int(round(float(apr) * 100)))) if apr else 0
        except ValueError:
            apr_v = 0
        pay = abs(money.parse(f.get("min_%d" % aid), 0))
        freq = f.get("freq_%d" % aid)
        if freq in plans.PAY_FREQS:   # the mortgage page: the amount of each payment on that schedule
            conn.execute("UPDATE accounts SET pay_freq = ? WHERE id = ?", (freq, aid))
        comp = f.get("comp_%d" % aid)
        if comp in plans.COMPOUNDING:
            conn.execute("UPDATE accounts SET compounding = ? WHERE id = ?", (comp, aid))
        else:   # the debt page asks for a monthly amount
            have = conn.execute("SELECT pay_freq FROM accounts WHERE id = ?", (aid,)).fetchone()["pay_freq"]
            pay = plans.payment_for(pay, have)
        conn.execute("UPDATE accounts SET apr = ?, min_payment = ? WHERE id = ?", (apr_v, pay, aid))
    if f.get("extra") is not None:
        conn.execute("UPDATE budgets SET debt_extra = ? WHERE id = ?", (abs(money.parse(f.get("extra"), 0)), b))
    conn.commit()
    flash("Saved.")
    return redirect(back_to(url_for("debt")))


@app.route("/mortgage")
@login_required
def mortgage():
    loans = sorted([a for a in accounts_list() if a["kind"] == "loan" and not a["closed"] and a["balance"] < 0],
                   key=lambda a: ("mortgage" not in a["name"].lower(), a["on_budget"], a["position"]))
    a = next((x for x in loans if x["id"] == request.args.get("id", type=int)), loans[0] if loans else None)
    if a and a["renewal_date"] and a["renewal_date"] <= dt.date.today().isoformat():
        # The term has renewed: the new rate is the rate now.
        new_apr = a["renewal_apr"] or a["apr"]
        db().execute("UPDATE accounts SET apr = ?, renewal_date = NULL, renewal_apr = 0 WHERE id = ?", (new_apr, a["id"]))
        db().commit()
        flash("%s renewed on %s at %.2f%%. Check the payment under Rate and payment, then add the next renewal date."
              % (a["name"], fmt_short(a["renewal_date"]), new_apr / 100))
        a = dict(a, apr=new_apr, renewal_date=None, renewal_apr=0)
    m = plans.mortgage(db(), a) if a else None
    extra = max(0, money.parse(request.args.get("extra"), 0) or 0)
    lump = max(0, money.parse(request.args.get("lump"), 0) or 0)
    whatif = plans.amortize(m["owed"], m["apr"], m["regular"], extra, lump, periods=m["periods"],
                            renewal=m["renewal_for"](m["freq"]), comp=m["comp"]) if m and m["regular"] and (extra or lump) else None
    today = dt.date.today()
    chart = None
    if m and m["now"] and not m["now"]["never"]:
        series = {"now": m["now"]["balances"]}
        if m["without"] and not m["without"]["never"]:
            series["without"] = m["without"]["balances"]
        if whatif and not whatif["never"]:
            series["whatif"] = whatif["balances"]
        n = max(len(v) for v in series.values())
        chart = {"symbol": money.symbol(cur()), "start": m["owed"], "labels": [
            money.month_name(plans.month_after(today, i + 1), short=True) for i in range(n)], "series": series}
    entries = plans.loan_history_entries(db(), a["id"]) if a else []
    return render_template("mortgage.html", entries=entries, pay_freqs=plans.PAY_FREQS, compoundings=plans.COMPOUNDING, page="debt", loans=loans, a=a, m=m, extra=extra, lump=lump,
                           whatif=whatif, today=today, month_after=plans.month_after, chart=json.dumps(chart))


def _pct(text):
    """"4.79" or "4.79%" -> 479 (hundredths of a percent), or None."""
    t = (text or "").replace("%", "").strip()
    try:
        return max(0, min(10000, int(round(float(t) * 100)))) if t else None
    except ValueError:
        return None


@app.route("/mortgage/save", methods=["POST"])
@login_required
def mortgage_save():
    """The mortgage's details (start, original amount, amortization, renewal) and its payment history."""
    f, conn, b = request.form, db(), bid()
    a = next((x for x in accounts_list() if x["id"] == f.get("id", type=int) and x["kind"] == "loan"), None)
    if not a:
        abort(404)
    back = url_for("mortgage", id=a["id"])
    act = f.get("action")
    if act == "details":
        start = money.parse_date(f.get("loan_start"))
        renew = money.parse_date(f.get("renewal_date"))
        years = f.get("amort_years", 0, type=int)
        conn.execute("UPDATE accounts SET loan_start = ?, loan_original = ?, amort_years = ?, renewal_date = ?, "
                     "renewal_apr = ?, loan_start_apr = ?, loan_owed_from = ? WHERE id = ?",
                     (start.isoformat() if start else None, abs(money.parse(f.get("loan_original"), 0)),
                      max(0, min(50, years)), renew.isoformat() if renew else None,
                      _pct(f.get("renewal_apr")) or 0, _pct(f.get("loan_start_apr")) or 0,
                      "account" if f.get("owed_from") == "account" else "details", a["id"]))
        flash("Saved.")
    elif act == "change":
        amt = abs(money.parse(f.get("amount"), 0))
        d = money.parse_date(f.get("date"))
        if not amt or not d or d > dt.date.today():
            flash("Type the new payment and the date it changed (not in the future).")
            return redirect(back + "#history")
        conn.execute("INSERT INTO loan_history (budget_id, account_id, date, amount, kind, apr, note, created_at) "
                     "VALUES (?,?,?,?,'change',?,'',?)", (b, a["id"], d.isoformat(), amt, _pct(f.get("apr")) or 0,
                                                         now_iso()))
        flash("Payment changed to %s on %s." % (fmt(amt), fmt_short(d.isoformat())))
    elif act == "match":
        m = plans.mortgage(conn, a)
        if m["estimate"] is not None and m["estimate"] != m["account_owed"]:
            engine.add_tx(conn, b, current_user()["id"], a["id"], dt.date.today().isoformat(),
                          m["account_owed"] - m["estimate"],
                          engine.payee_id(conn, b, "Reconciliation adjustment"), None,
                          "Matched to the mortgage tracker's estimate", cleared=1, learn=False)
            flash("%s now shows %s owing." % (a["name"], fmt(m["estimate"])))
    elif act == "history":
        amt = abs(money.parse(f.get("amount"), 0))
        start = money.parse_date(f.get("date"))
        kind = "lump" if f.get("kind") == "lump" else "regular"
        end = money.parse_date(f.get("end")) if kind == "regular" and f.get("end") else None
        freq = f.get("freq") if f.get("freq") in plans.PAY_FREQS else None
        if not amt or not start or start > dt.date.today() or (end and end < start):
            flash("Type the amount and a date in the past (and an end date after the first one).")
            return redirect(back + "#history")
        end = min(end, dt.date.today()) if end else None
        n = plans.add_loan_history(conn, b, a["id"], start, end, amt, freq if end else None, kind,
                                   (f.get("note") or "").strip()[:120])
        flash("Added %s." % ("a lump sum of %s" % fmt(amt) if kind == "lump" else
                             "%d payments of %s" % (n, fmt(amt)) if n > 1 else "a payment of %s" % fmt(amt)))
    elif act == "unhistory":
        hid = f.get("hid", type=int)
        row = conn.execute("SELECT batch FROM loan_history WHERE id = ? AND account_id = ?", (hid, a["id"])).fetchone()
        if row:
            if row["batch"]:
                conn.execute("DELETE FROM loan_history WHERE batch = ? AND account_id = ?", (row["batch"], a["id"]))
            else:
                conn.execute("DELETE FROM loan_history WHERE id = ?", (hid,))
            flash("Removed.")
    conn.commit()
    return redirect(back + ("#history" if act in ("history", "unhistory", "change") else ""))


# ---------- savings goals ----------

@app.route("/goals")
@login_required
def goals_page():
    m = money.this_month()
    conn = db()
    data = engine.compute(conn, bid(), m)[m]
    gl = goals.goal_list(conn, bid(), data, m, accounts_list())
    skip = [x["id"] for x in gl] + [r["category_id"] for r in conn.execute(
        "SELECT category_id FROM people WHERE budget_id = ?", (bid(),))]
    spend = goals.monthly_spending(conn, bid(), m, skip)
    goal_ids = {x["id"] for x in gl}
    # Categories that could become a goal: the starter "Emergency fund" and "Travel" ones, say.
    adoptable = [c for gr, cs in category_tree() if not gr["is_income"] for c in cs if c["id"] not in goal_ids]
    savings = [a for a in accounts_list(include_closed=False) if a["kind"] in ("savings", "investment", "checking", "cash")]
    edit = next((x for x in gl if x["id"] == request.args.get("edit", type=int)), None)
    return render_template("goals.html", page="goals", goals=gl, totals=goals.totals(gl), spend=spend, month=m,
                           adoptable=adoptable, savings=savings, kinds=goals.KINDS, kind_labels=goals.KIND_LABELS,
                           kind_icons=goals.KIND_ICONS, edit=edit, new_kind=request.args.get("new"))


@app.route("/goals/save", methods=["POST"])
@login_required
def goals_save():
    f, conn, b = request.form, db(), bid()
    act = f.get("action")
    cid = f.get("id", type=int)
    if cid and not _own_category(cid):
        abort(404)
    if act == "stop" and cid:
        goals.stop_goal(conn, b, cid)
        conn.commit()
        flash("It's not a goal any more. The category and its money are still on the budget.")
        return redirect(url_for("goals_page"))
    name = engine.clean_name(f.get("name"), 60)
    target = abs(money.parse(f.get("target"), 0) or 0)
    if not name or target <= 0:
        flash("Give the goal a name and an amount to save.")
        return redirect(url_for("goals_page", new=f.get("kind") or "savings"))
    by = (f.get("by_month") or "")[:7]
    by = by if money.valid_month(by) else None
    monthly = abs(money.parse(f.get("monthly"), 0) or 0)
    acct = f.get("account", type=int)
    if acct and acct not in {a["id"] for a in accounts_list()}:
        acct = None
    use = f.get("category", type=int)
    adopt = bool(not cid and use and _own_category(use))
    new = not cid
    cid = goals.save_goal(conn, b, name, f.get("kind"), target, by, monthly, acct, use if adopt else cid, adopt=adopt)
    conn.commit()
    flash(("Added %s. It's on the budget under Goals: budget to it each month to fill it up." if new else
           "Saved %s.") % name)
    return redirect(url_for("goals_page"))


# ---------- settings and sharing ----------

@app.route("/settings")
@signed_in
def settings():
    if not budget():
        return redirect(url_for("welcome"))
    people = db().execute("SELECT u.*, m.role FROM members m JOIN users u ON u.id = m.user_id WHERE m.budget_id = ? "
                          "ORDER BY m.role DESC, u.username COLLATE NOCASE", (bid(),)).fetchall()
    pending = db().execute("SELECT * FROM invites WHERE budget_id = ? ORDER BY created_at", (bid(),)).fetchall()
    return render_template("settings.html", page="settings", people=people, pending=pending)


@app.route("/settings/save", methods=["POST"])
@login_required
def settings_save():
    f, conn, b, u = request.form, db(), bid(), current_user()
    act = f.get("action")
    if act == "budget" and is_owner():
        name = engine.clean_name(f.get("name"), 60) or budget()["name"]
        currency = f.get("currency") if f.get("currency") in money.CURRENCIES else budget()["currency"]
        conn.execute("UPDATE budgets SET name = ?, currency = ? WHERE id = ?", (name, currency, b))
        flash("Saved.")
    elif act == "mode" and is_owner():
        new = f.get("mode")
        if new in engine.MODES and new != mode():
            conn.execute("UPDATE budgets SET mode = ? WHERE id = ?", (new, b))
            flash("%s is now %s. Everything you've budgeted is kept, so you can switch back any time." % (
                budget()["name"], "a tracking budget" if new == "tracking" else "an envelope budget"))
    elif act == "invite" and is_owner():
        who = (f.get("who") or "").strip()[:120]
        if who:
            exists = conn.execute("SELECT u.id FROM users u JOIN members m ON m.user_id = u.id AND m.budget_id = ? "
                                  "WHERE u.username = ? COLLATE NOCASE OR u.email = ? COLLATE NOCASE",
                                  (b, who, who)).fetchone()
            if exists:
                flash("%s already has this budget." % who)
            else:
                conn.execute("INSERT OR IGNORE INTO invites (budget_id, plex_user, invited_by, created_at) VALUES (?,?,?,?)",
                             (b, who, u["id"], now_iso()))
                flash("Shared with %s. They'll see it the next time they open Budget." % who)
    elif act == "uninvite" and is_owner():
        conn.execute("DELETE FROM invites WHERE id = ? AND budget_id = ?", (f.get("id", type=int), b))
    elif act == "remove" and is_owner():
        uid = f.get("user", type=int)
        if uid != u["id"]:
            conn.execute("DELETE FROM members WHERE budget_id = ? AND user_id = ? AND role != 'owner'", (b, uid))
            flash("They no longer have this budget.")
    elif act == "leave" and not is_owner():
        conn.execute("DELETE FROM members WHERE budget_id = ? AND user_id = ?", (b, u["id"]))
        conn.execute("UPDATE users SET budget_id = NULL WHERE id = ?", (u["id"],))
        flash("You left %s." % budget()["name"])
    elif act == "delete" and is_owner():
        if (f.get("confirm") or "").strip().lower() != budget()["name"].strip().lower():
            flash("Type the budget's name to delete it.")
        else:
            conn.execute("DELETE FROM budgets WHERE id = ?", (b,))
            conn.execute("UPDATE users SET budget_id = NULL WHERE budget_id = ?", (b,))
            flash("Deleted %s." % budget()["name"])
            conn.commit()
            return redirect(url_for("home"))
    conn.commit()
    return redirect(url_for("settings") + ("#sharing" if act in ("invite", "uninvite", "remove") else ""))


# ---------- deleting your own account ----------

def _sole_budgets(conn, uid):
    """Budgets this person has that nobody else does (they go with the account)."""
    return [r["budget_id"] for r in conn.execute(
        "SELECT budget_id FROM members WHERE user_id = ? AND budget_id NOT IN "
        "(SELECT budget_id FROM members WHERE user_id != ?)", (uid, uid))]


def delete_account(u):
    """Delete someone's account and their data. Budgets only they have are deleted with every account,
    transaction, category, rule and bill in them. Budgets shared with others stay for them (if the person owned
    one, the longest-standing other member becomes its owner) and their name comes off what they entered.
    Invites to them and half-finished bank imports go too."""
    conn, uid = db(), u["id"]
    for b in _sole_budgets(conn, uid):
        conn.execute("DELETE FROM budgets WHERE id = ?", (b,))  # accounts, transactions... ON DELETE CASCADE
    owned = [r["budget_id"] for r in conn.execute("SELECT budget_id FROM members WHERE user_id = ? AND role = 'owner'",
                                                     (uid,))]
    conn.execute("DELETE FROM invites WHERE plex_user IN (?, ?)", (u["username"], u["email"] or u["username"]))
    conn.execute("DELETE FROM users WHERE id = ?", (uid,))  # members rows go too; created_by and invited_by empty
    for b in owned:
        if not conn.execute("SELECT 1 FROM members WHERE budget_id = ? AND role = 'owner'", (b,)).fetchone():
            conn.execute("UPDATE members SET role = 'owner' WHERE budget_id = ? AND user_id = (SELECT user_id FROM "
                         "members WHERE budget_id = ? ORDER BY added_at, user_id LIMIT 1)", (b, b))
    conn.commit()
    try:
        for name in os.listdir(IMPORT_DIR):
            if name.startswith("%d-" % uid):
                os.remove(os.path.join(IMPORT_DIR, name))
    except OSError:
        pass
    avatars.forget(uid)


def _tell_owner_deleted(username, email, app_label):
    """In the background: take them off the invite app's list for this app, and send the owner a Pushover note."""
    def run():
        revoked = access_mod.revoke(username, email)
        if not pushover.configured():
            return
        text = "%s deleted their %s account and everything they kept in it." % (username, app_label)
        if revoked is True:
            text += " They're off the %s access list, so coming back needs a new invite." % app_label
        elif revoked is False:
            text += " Couldn't take them off the %s access list in the invite app. Remove them there." % app_label
        try:
            pushover.send("Account deleted: %s" % username, text)
        except pushover.PushoverError as e:
            log.warning("account deleted notice failed: %s", e)
    threading.Thread(target=run, daemon=True).start()


@app.route("/account/delete", methods=["GET", "POST"])
@signed_in
def account_delete():
    u = current_user()
    if u["is_admin"]:
        return message("This is the owner's account", "The server owner's account runs Budget, so it can't be "
                       "deleted here.", 400)
    conn = db()
    sole = set(_sole_budgets(conn, u["id"]))
    mine = conn.execute("SELECT b.id, b.name, (SELECT COUNT(*) FROM members x WHERE x.budget_id = b.id) AS people "
                        "FROM budgets b JOIN members m ON m.budget_id = b.id AND m.user_id = ? "
                        "ORDER BY b.name COLLATE NOCASE", (u["id"],)).fetchall()
    if request.method == "GET":
        return render_template("delete_account.html", page="settings", gone=[b for b in mine if b["id"] in sole],
                               kept=[b for b in mine if b["id"] not in sole])
    if request.form.get("confirm", "").strip().lower() != "delete":
        flash("Type DELETE to confirm.")
        return redirect(url_for("account_delete"))
    username, email = u["username"], u["email"]
    delete_account(u)
    session.clear()
    _tell_owner_deleted(username, email, "Budget")
    body, code = message("Your account is deleted", "Your Budget account and your budgets are gone. Your Plex account and "
                         "the other apps on %s aren't affected." % APP_NAME)
    # Also clear what this browser kept offline (downloads, saved pages, the service worker).
    return body, code, {"Clear-Site-Data": '"cache", "storage"'}


@app.route("/more")
@login_required
def more():
    return render_template("more.html", page="more")


# ---------- admin ----------

@app.route("/admin")
@admin_required
def admin():
    people = db().execute(
        "SELECT u.*, (SELECT COUNT(*) FROM members m WHERE m.user_id = u.id) AS budgets FROM users u "
        "ORDER BY u.last_login DESC").fetchall()
    counts = db().execute("SELECT (SELECT COUNT(*) FROM budgets) AS budgets, (SELECT COUNT(*) FROM transactions) AS tx, "
                          "(SELECT COUNT(*) FROM budgets WHERE id IN (SELECT budget_id FROM members GROUP BY budget_id "
                          "HAVING COUNT(*) > 1)) AS shared").fetchone()
    b = backup.last()
    ago = dt.datetime.fromtimestamp(b["at"]).strftime("%b %-d at %-I:%M %p") if b.get("at") else None
    alerts = set((current_user()["alerts"] or "").split(","))
    return render_template("admin.html", page="admin", people=people, counts=counts, allow_friends=ALLOW_FRIENDS,
                           beta=access_mod.enabled(), backup=b, backup_ago=ago, alerts=alerts)


@app.route("/admin/backup", methods=["POST"])
@admin_required
def admin_backup():
    try:
        path = backup.run()
        flash("Backed up to %s." % path)
    except Exception as e:
        flash("Backup failed: %s" % e)
    return redirect(url_for("admin") + "#backups")


@app.route("/admin/test-alert", methods=["POST"])
@admin_required
def test_alert():
    """The admin's "Send a test notification" button: one Pushover message to the phone set up on the container."""
    if not pushover.configured():
        flash("Phone notifications aren't set up. Set PUSHOVER_USER_KEY and PUSHOVER_APP_TOKEN on the container.")
    else:
        try:
            pushover.send("%s: test notification" % APP_NAME, "Notifications from the budget app will arrive like this one.")
            flash("Test notification sent. It should reach your phone in a few seconds.")
        except pushover.PushoverError as e:
            flash(str(e))
    return redirect(url_for("admin") + "#notifications")


@app.route("/admin/alerts", methods=["POST"])
@admin_required
def admin_alerts():
    chosen = [k for k in ("bills", "overspent", "auto") if request.form.get(k)]
    db().execute("UPDATE users SET alerts = ? WHERE id = ?", (",".join(chosen), current_user()["id"]))
    db().commit()
    flash("Saved your alerts.")
    return redirect(url_for("admin") + "#notifications")


# ---------- the server dashboard's App health tile ----------
# DASHBOARD_KEY is the key shared with the unraid-dashboard container (empty = turned off). Counts only: nobody's
# own things are sent.
DASHBOARD_KEY = os.environ.get("DASHBOARD_KEY", "").strip()


def _backup_stat(path):
    """The last database backup: amber when it failed or is over two days old."""
    b = backup.last()
    if not b["at"]:
        return {"label": "Backup", "value": "None yet", "tone": "", "path": path}
    age = time.time() - b["at"]
    when = "%d min ago" % max(1, age // 60) if age < 3600 else "%d h ago" % (age // 3600) if age < 172800 else \
        "%d days ago" % (age // 86400)
    return {"label": "Backup failed" if b["error"] else "Backup", "value": when,
            "tone": "warn" if b["error"] or age > 2 * 86400 else "", "path": path}


@app.route("/api/dashboard/health")
def api_dashboard_health():
    sent = request.headers.get("Authorization", "")
    if not (DASHBOARD_KEY and hmac.compare_digest(sent.encode(), ("Bearer " + DASHBOARD_KEY).encode())):
        return jsonify({"error": "Wrong or missing DASHBOARD_KEY"}), 403
    stats = [{"label": "Budgets", "value": db().execute("SELECT COUNT(*) FROM budgets").fetchone()[0], "tone": "",
              "path": "/admin"},
             {"label": "People", "value": db().execute("SELECT COUNT(*) FROM users").fetchone()[0], "tone": "",
              "path": "/admin"}]
    stats.append(_backup_stat("/admin"))
    return jsonify({"stats": stats})


@app.route("/healthz")
def healthz():
    return "ok"


# ---------- installable app (phone and desktop) ----------

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
PRECACHE = ["style.css", "app.js", "charts.js", "invest.js", "install.js", "install.css", "icon-192.png"]


def _asset_version():
    h = hashlib.sha256()
    for root, _, files in sorted(os.walk(STATIC_DIR)):
        for name in sorted(files):
            with open(os.path.join(root, name), "rb") as f:
                h.update(name.encode() + f.read())
    return h.hexdigest()[:12]


ASSET_VERSION = _asset_version()


def asset(filename):
    return url_for("static", filename=filename)


app.jinja_env.globals.update(asset=asset, asset_version=ASSET_VERSION)


@app.route("/manifest.webmanifest")
def manifest():
    t = _theme()
    icon = lambda n: asset("icons/glass/%s-%s.png" % (t, n))  # noqa: E731
    resp = jsonify({
        "name": "%s Budget" % APP_NAME, "short_name": "Budget", "id": "/",
        "description": "Your budget, accounts and spending",
        "start_url": "/", "scope": "/", "display": "standalone", "orientation": "any",
        "background_color": "#0f1115", "theme_color": "#0f1115",
        "icons": [
            {"src": icon("192"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": icon("512"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": icon("maskable"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "shortcuts": [
            {"name": "Add a transaction", "url": "/transactions?add=1", "icons": [{"src": icon("192"), "sizes": "192x192"}]},
            {"name": "Budget", "url": "/", "icons": [{"src": icon("192"), "sizes": "192x192"}]},
            {"name": "Reports", "url": "/reports", "icons": [{"src": icon("192"), "sizes": "192x192"}]},
        ],
    })
    resp.mimetype = "application/manifest+json"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/sw.js")
def service_worker():
    with open(os.path.join(STATIC_DIR, "sw.js")) as f:
        body = f.read()
    body = body.replace("__VERSION__", ASSET_VERSION).replace(
        "__PRECACHE__", json.dumps([asset(n) for n in PRECACHE] + [url_for("offline")]))
    resp = Response(body, mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/offline")
def offline():
    resp = Response(render_template("offline.html"))
    resp.headers["Cache-Control"] = "no-cache"
    return resp


init_db()
_c = connect()
invest.init(_c)
_c.close()
backup.start()
worker.start()
invest.start()
