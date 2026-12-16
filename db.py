import datetime as dt
import os
import sqlite3

DATA_DIR = os.environ.get("DATA_DIR", "/config")
DB_PATH = os.path.join(DATA_DIR, "budget.db")


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def utcnow():
    return dt.datetime.utcnow().replace(microsecond=0)


def now_iso():
    return utcnow().isoformat()


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = connect()
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plex_id INTEGER NOT NULL UNIQUE,
            username TEXT NOT NULL,
            thumb TEXT,
            email TEXT,
            is_admin INTEGER NOT NULL DEFAULT 0,
            color TEXT NOT NULL DEFAULT 'orange',
            budget_id INTEGER,                    -- the budget they last opened
            alerts TEXT NOT NULL DEFAULT '',      -- admin only: comma separated Pushover alerts (bills, overspent)
            created_at TEXT NOT NULL,
            last_login TEXT
        );
        -- A budget is private to the person who made it, until they share it with someone.
        CREATE TABLE IF NOT EXISTS budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'CAD',
            mode TEXT NOT NULL DEFAULT 'envelope', -- envelope (every dollar a job, rolls over) | tracking (plan vs actual)
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS members (
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            role TEXT NOT NULL DEFAULT 'editor',  -- owner | editor
            added_at TEXT NOT NULL,
            PRIMARY KEY (budget_id, user_id)
        );
        -- Shared with someone by Plex username or email before they've signed in. They get it when they accept.
        CREATE TABLE IF NOT EXISTS invites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            plex_user TEXT NOT NULL COLLATE NOCASE,
            invited_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            UNIQUE (budget_id, plex_user)
        );
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'checking',   -- checking | savings | credit | cash | investment | loan | other
            on_budget INTEGER NOT NULL DEFAULT 1,
            closed INTEGER NOT NULL DEFAULT 0,
            position INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            reconciled_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            is_income INTEGER NOT NULL DEFAULT 0,
            hidden INTEGER NOT NULL DEFAULT 0,
            position INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            hidden INTEGER NOT NULL DEFAULT 0,
            position INTEGER NOT NULL DEFAULT 0,
            carry_negative INTEGER NOT NULL DEFAULT 0, -- overspending stays in the category instead of coming off To Budget
            goal_type TEXT NOT NULL DEFAULT '',        -- '' | monthly | by_date | balance
            goal_amount INTEGER NOT NULL DEFAULT 0,    -- cents
            goal_month TEXT,                           -- YYYY-MM for by_date
            note TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS payees (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            name TEXT NOT NULL COLLATE NOCASE,
            transfer_account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
            category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,  -- learned: the category last used
            UNIQUE (budget_id, name)
        );
        -- Amounts are whole cents: negative is money out, positive is money in.
        -- A split is a parent row (is_parent = 1, no category) with child rows (parent_id) that carry the categories.
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            date TEXT NOT NULL,                    -- YYYY-MM-DD
            amount INTEGER NOT NULL,
            payee_id INTEGER REFERENCES payees(id) ON DELETE SET NULL,
            category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
            notes TEXT NOT NULL DEFAULT '',
            cleared INTEGER NOT NULL DEFAULT 0,
            reconciled INTEGER NOT NULL DEFAULT 0,
            transfer_id INTEGER,                   -- the other side of a transfer
            parent_id INTEGER REFERENCES transactions(id) ON DELETE CASCADE,
            is_parent INTEGER NOT NULL DEFAULT 0,
            imported_id TEXT,                      -- the bank's id (OFX FITID) so an import never adds it twice
            imported_payee TEXT,                   -- the description as the bank wrote it
            schedule_id INTEGER,
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS tx_account ON transactions (account_id, date);
        CREATE INDEX IF NOT EXISTS tx_budget ON transactions (budget_id, date);
        CREATE INDEX IF NOT EXISTS tx_category ON transactions (category_id, date);
        CREATE INDEX IF NOT EXISTS tx_parent ON transactions (parent_id);
        CREATE INDEX IF NOT EXISTS tx_imported ON transactions (account_id, imported_id);
        -- What was budgeted for a category in a month.
        CREATE TABLE IF NOT EXISTS budgeted (
            category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
            month TEXT NOT NULL,                   -- YYYY-MM
            amount INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (category_id, month)
        );
        -- Money set aside from To Budget for the next month.
        CREATE TABLE IF NOT EXISTS holds (
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            month TEXT NOT NULL,
            amount INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (budget_id, month)
        );
        -- "If the payee contains COSTCO, set the category to Groceries."
        CREATE TABLE IF NOT EXISTS rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            position INTEGER NOT NULL DEFAULT 0,
            match TEXT NOT NULL DEFAULT 'all',     -- all | any
            conditions TEXT NOT NULL,              -- JSON [{field, op, value}]
            actions TEXT NOT NULL,                 -- JSON [{field, value}]
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        -- Bills and paycheques that come round again.
        CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            payee_id INTEGER REFERENCES payees(id) ON DELETE SET NULL,
            category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
            amount INTEGER NOT NULL,
            frequency TEXT NOT NULL DEFAULT 'monthly',  -- weekly | biweekly | monthly | quarterly | yearly | once
            next_date TEXT NOT NULL,
            auto INTEGER NOT NULL DEFAULT 0,       -- add it on the day without asking
            notes TEXT NOT NULL DEFAULT '',
            alerted TEXT,                          -- the due date the admin was last told about
            created_at TEXT NOT NULL
        );
        -- Someone you share costs with (a partner, a roommate). Their share of a cost goes to their own category,
        -- and their payments back go there too, so the category's running total is what they owe you.
        CREATE TABLE IF NOT EXISTS people (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
            share INTEGER NOT NULL DEFAULT 50,     -- their usual share of a cost, percent
            since TEXT,                            -- count the balance from this date (YYYY-MM-DD), or from the start
            created_at TEXT NOT NULL,
            UNIQUE (category_id)
        );
        -- Repeating charges someone said aren't a subscription.
        CREATE TABLE IF NOT EXISTS sub_dismissed (
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            key TEXT NOT NULL,
            PRIMARY KEY (budget_id, key)
        );
        -- Mortgage payments from before the budget (typed in, or a run of regular payments added at once). Only
        -- the mortgage tracker reads them: the account's balance already includes them, so they don't change it.
        CREATE TABLE IF NOT EXISTS loan_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            budget_id INTEGER NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            date TEXT NOT NULL,
            amount INTEGER NOT NULL,               -- cents paid
            kind TEXT NOT NULL DEFAULT 'regular',  -- regular | lump | change
            batch TEXT,                            -- payments added together as one run
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS loan_history_acct ON loan_history (account_id, date);
        CREATE TABLE IF NOT EXISTS attempts (
            who TEXT NOT NULL,
            kind TEXT NOT NULL,
            at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS attempts_idx ON attempts (who, kind, at);
        CREATE TABLE IF NOT EXISTS sent (
            key TEXT PRIMARY KEY,                  -- alerts already sent (overspent:<cat>:<month>)
            at TEXT NOT NULL
        );
        """
    )
    # Columns added after the first release.
    if "mode" not in {r[1] for r in conn.execute("PRAGMA table_info(budgets)")}:
        conn.execute("ALTER TABLE budgets ADD COLUMN mode TEXT NOT NULL DEFAULT 'envelope'")
    if "low_balance" not in {r[1] for r in conn.execute("PRAGMA table_info(budgets)")}:
        # Forecast: warn when the chequing balance is heading below this (cents), and which accounts count (ids).
        conn.execute("ALTER TABLE budgets ADD COLUMN low_balance INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE budgets ADD COLUMN forecast_accounts TEXT NOT NULL DEFAULT ''")
        conn.execute("ALTER TABLE budgets ADD COLUMN debt_extra INTEGER NOT NULL DEFAULT 0")  # paid on top of minimums
    if "pay_freq" not in {r[1] for r in conn.execute("PRAGMA table_info(accounts)")}:
        # A mortgage's payment schedule: monthly | biweekly | accelerated (bi-weekly, half the monthly payment).
        conn.execute("ALTER TABLE accounts ADD COLUMN pay_freq TEXT NOT NULL DEFAULT 'monthly'")
    if "loan_original" not in {r[1] for r in conn.execute("PRAGMA table_info(accounts)")}:
        # A mortgage's original amount (cents) and the date it started, to show how much is paid down.
        conn.execute("ALTER TABLE accounts ADD COLUMN loan_original INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE accounts ADD COLUMN loan_start TEXT")
        conn.execute("ALTER TABLE accounts ADD COLUMN amort_years INTEGER NOT NULL DEFAULT 0")  # e.g. 25
        # The end of the current term: the rate that takes over then (hundredths of a percent, 0 = same rate).
        conn.execute("ALTER TABLE accounts ADD COLUMN renewal_date TEXT")
        conn.execute("ALTER TABLE accounts ADD COLUMN renewal_apr INTEGER NOT NULL DEFAULT 0")
    if "apr" not in {r[1] for r in conn.execute("PRAGMA table_info(loan_history)")}:
        # A payment change (kind 'change': amount is the new payment) can carry the new rate too, 0 = not given.
        conn.execute("ALTER TABLE loan_history ADD COLUMN apr INTEGER NOT NULL DEFAULT 0")
    if "loan_start_apr" not in {r[1] for r in conn.execute("PRAGMA table_info(accounts)")}:
        # The rate a mortgage started at (0 = same as now), and whether what's owed is worked out from the loan's
        # details ('details') or taken from the account balance ('account').
        conn.execute("ALTER TABLE accounts ADD COLUMN loan_start_apr INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE accounts ADD COLUMN loan_owed_from TEXT NOT NULL DEFAULT 'details'")
    if "compounding" not in {r[1] for r in conn.execute("PRAGMA table_info(accounts)")}:
        # How often a loan's interest compounds: semiannual | monthly, '' = by the budget's currency.
        conn.execute("ALTER TABLE accounts ADD COLUMN compounding TEXT NOT NULL DEFAULT ''")
    if "share_id" not in {r[1] for r in conn.execute("PRAGMA table_info(schedules)")}:
        # A bill split with a partner: their share goes to their category when it's added.
        conn.execute("ALTER TABLE schedules ADD COLUMN share_id INTEGER REFERENCES people(id) ON DELETE SET NULL")
    acols = {r[1] for r in conn.execute("PRAGMA table_info(accounts)")}
    if "apr" not in acols:
        # Debt payoff: the interest rate (hundredths of a percent, 1999 = 19.99%) and the minimum monthly payment.
        conn.execute("ALTER TABLE accounts ADD COLUMN apr INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE accounts ADD COLUMN min_payment INTEGER NOT NULL DEFAULT 0")
    ccols = {r[1] for r in conn.execute("PRAGMA table_info(categories)")}
    if "goal_kind" not in ccols:
        # Savings goals (goal_type 'save'): what it's for, the amount to put in each month, and an account whose
        # balance counts as what's saved.
        conn.execute("ALTER TABLE categories ADD COLUMN goal_kind TEXT NOT NULL DEFAULT ''")
        conn.execute("ALTER TABLE categories ADD COLUMN goal_monthly INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE categories ADD COLUMN goal_account INTEGER REFERENCES accounts(id) ON DELETE SET NULL")
    conn.commit()
    conn.close()
