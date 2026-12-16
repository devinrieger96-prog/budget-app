"""Background jobs, once every half hour:
* Bills set to "add automatically" are added on their day.
* The admin's own Pushover alerts (chosen on Manage): bills due tomorrow, categories that go over budget, and
  bills that were added automatically. Only for budgets the admin is in, so nobody else's budget is ever sent.
"""
import datetime as dt
import logging
import os
import threading
import time

import alerts
import engine
import money
from db import connect, now_iso

log = logging.getLogger("budget.worker")


def run_once():
    conn = connect()
    try:
        today = dt.date.today().isoformat()
        posted = []
        for s in conn.execute("SELECT s.*, b.created_by FROM schedules s JOIN budgets b ON b.id = s.budget_id "
                              "WHERE s.auto = 1 AND s.next_date <= ?", (today,)).fetchall():
            for _ in range(60):   # catch up if the container was off for a while
                engine.post_schedule(conn, s, s["created_by"])
                posted.append(s)
                s = conn.execute("SELECT s.*, b.created_by FROM schedules s JOIN budgets b ON b.id = s.budget_id "
                                 "WHERE s.id = ?", (s["id"],)).fetchone()
                if s is None or s["next_date"] > today:
                    break
        conn.commit()
        admin = conn.execute("SELECT * FROM users WHERE is_admin = 1 ORDER BY id LIMIT 1").fetchone()
        if not admin or not admin["alerts"]:
            return
        wants = set(admin["alerts"].split(","))
        mine = {r[0] for r in conn.execute("SELECT budget_id FROM members WHERE user_id = ?", (admin["id"],))}
        multi = len(mine) > 1
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM budgets")}
        cur = {r["id"]: r["currency"] for r in conn.execute("SELECT id, currency FROM budgets")}
        if "auto" in wants:
            for s in posted:
                if s["budget_id"] in mine:
                    alerts.send("Added %s" % s["name"], "%s was added to your budget%s." % (
                        money.fmt(s["amount"], cur[s["budget_id"]]), " " + names[s["budget_id"]] if multi else ""))
        if "bills" in wants:
            tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
            for s in conn.execute("SELECT * FROM schedules WHERE next_date = ? AND (alerted IS NULL OR alerted != ?)",
                                  (tomorrow, tomorrow)).fetchall():
                if s["budget_id"] not in mine:
                    continue
                alerts.send("%s is due tomorrow" % s["name"], "%s%s%s" % (
                    money.fmt(abs(s["amount"]), cur[s["budget_id"]]),
                    " will be added automatically" if s["auto"] else " is due",
                    " (%s)" % names[s["budget_id"]] if multi else "."))
                conn.execute("UPDATE schedules SET alerted = ? WHERE id = ?", (tomorrow, s["id"]))
        if "overspent" in wants:
            m = money.this_month()
            for b in mine:
                data = engine.compute(conn, b, m)[m]
                owed = {r[0] for r in conn.execute("SELECT category_id FROM people WHERE budget_id = ?", (b,))}
                for gr, cats in engine.categories(conn, b):
                    if gr["is_income"]:
                        continue
                    for c in cats:
                        if c["id"] in owed:   # what a partner owes you, not overspending
                            continue
                        avail = data["cats"].get(c["id"], {}).get("available", 0)
                        key = "over:%d:%s" % (c["id"], m)
                        if avail < 0 and not conn.execute("SELECT 1 FROM sent WHERE key = ?", (key,)).fetchone():
                            alerts.send("%s is over budget" % c["name"], "%s over for %s%s." % (
                                money.fmt(-avail, cur[b]), money.month_name(m, year=False),
                                " in " + names[b] if multi else ""))
                            conn.execute("INSERT INTO sent (key, at) VALUES (?,?)", (key, now_iso()))
        conn.commit()
    finally:
        conn.close()


def _loop():
    time.sleep(30)
    while True:
        try:
            run_once()
        except Exception:
            log.exception("the background job failed")
        time.sleep(1800)


def start():
    if os.environ.get("NO_WORKER"):
        return
    threading.Thread(target=_loop, name="worker", daemon=True).start()
