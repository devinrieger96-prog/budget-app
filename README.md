# Budget (envelope budgeting and expense tracking)

A self-hosted budget for DevinServer that works the way envelope (zero-based) budgeting does:
every dollar you have gets a job, and each month you plan what goes where. Made for computers
and phones.

- People **sign in with Plex**. Anyone your Plex server is shared with can get in
  (`ALLOW_FRIENDS=false` keeps it to you). The server owner's account is the admin.
- **Closed beta (optional):** with `ACCESS_API_URL` and `ACCESS_API_KEY` set, a friend can sign in
  only if the invite app says they're allowed to use Budget (`GET ?app=budget&user=…&email=…`,
  answering `{"allowed": true|false}`). People already signed in are checked again every day.
  The owner is never checked.
- **Private budgets.** Each budget belongs to the person who made it. Nobody else sees it, the
  admin included, unless the owner shares it from *Settings* by Plex username or email (they're
  asked the next time they open Budget). Someone can have more than one budget and switch
  between them.
- **Delete my account** (*Settings*, or the welcome page): after typing DELETE, a friend's account goes,
  with every budget only they have (accounts, transactions, categories, rules, bills). Budgets shared with
  others stay for them; if the person owned one, the longest-standing other member becomes its owner. With
  the access list on, they also come off Budget's list in the invite app (`DELETE ?app=budget&…`), so coming
  back needs a new invite; other apps and Plex aren't touched. You get a Pushover note if it's set up. The
  owner's account can't be deleted.
- **Budget.** A month at a time: categories in groups, with Budgeted, Spent and Available.
  *To Budget* shows money that doesn't have a job yet. Type an amount (simple sums like
  `120+45` work), move money between categories, hold money for next month, copy last month,
  budget your 3-month average, or fill up to goals. Leftover money rolls over; overspending
  comes out of next month's To Budget (or rolls over as a negative per category, if you choose).
- **Two ways to budget**, switchable any time in *Settings* (or picked when starting a budget):
  *envelope budgeting* (above), or a *tracking budget*, where you plan what you expect to earn and
  spend each month and see how it went. A tracking budget has no To Budget and nothing rolls over;
  the card shows what you saved. What you've budgeted is kept for both, so switching back loses
  nothing. Actual Budget exports that use its tracking budget come over as one.
- **Goals.** A monthly amount, an amount by a date, or a balance to keep. The budget shows how
  close each category is.
- **Accounts.** Chequing, savings, credit cards, cash, loans, investments and more. On-budget
  accounts feed the budget; off-budget ones (investments, mortgage) only count toward net worth.
  Reconcile against your statement, close old accounts.
- **Investments.** In an investment account, add each stock, ETF or fund you buy or sell (symbol search,
  and the day's closing price filled in). The account is then worth its cash plus its shares at today's
  price, and that flows into the sidebar, Accounts and net worth. Prices come from Yahoo Finance (no key)
  every 15 minutes (`PRICE_REFRESH_MINUTES`), splits are followed, and shares in another currency are
  converted at the day's rate. Each account and the *Investments* page show holdings (shares, average cost,
  today's change, gain) and a performance chart (worth against money put in, 1M to All). A buy can come out
  of the account's cash and a sale can go back in; something Yahoo doesn't know (a GIC) can have its price
  typed in.
- **Transactions.** Add from anywhere with the *+* button. Splits across categories, transfers
  between accounts, cleared ticks, search and filters, bulk edit and delete, and CSV export.
  Payees remember their last category.
- **Scan a receipt.** In *Add a transaction*, tap *Scan a receipt* and take (or choose) a photo. The store,
  date and total are read off it and filled in, along with the store's usual category or whatever your
  rules say, ready to check and save. The photo is read on the server with Tesseract (the same reader as
  Pantry's recipe photos), never sent anywhere else, and isn't kept.
- **Imports.** Upload a CSV, OFX/QFX or QIF file from your bank. Columns are guessed and can be
  changed, duplicates and transactions you already typed in are matched, and rules run on
  everything that comes in.
- **Import a budget spreadsheet.** More, Import a budget spreadsheet: upload an Excel workbook (`.xlsx`,
  e.g. downloaded from Google Sheets) or a CSV. It finds transaction lists (Date and Amount columns,
  side-by-side Expenses and Income tables too), monthly budgets (categories down the side, months across
  the top) and one-month budgets (a Budget/Planned column, maybe Actual; one tab per month works). You
  review everything first; categories, groups and accounts it names are matched or added, past budget
  amounts are filled in, and importing the same file twice adds nothing.
- **Bring your Actual Budget over.** On the welcome page, upload an Actual export (`.zip`) and
  its accounts, categories, payees, transactions, budgets and simple rules are copied in.
- **Rules.** "If the payee contains Costco, set category to Groceries", with conditions on payee,
  notes, amount or account and actions that set the payee, category or notes.
- **Bills.** Repeating transactions (weekly to yearly). Post them when they come out, skip one,
  or let them post themselves on the day.
- **Split with partner.** For costs you share (rent, utilities, groceries). Add your partner once with their
  usual share (50% by default). When adding a transaction, **Split with partner** puts their part on their tab;
  the ordinary **Split** across categories still works as before. Bills can be split too, and transactions
  you've already imported can be ticked and split all at once. Their tab lives in its own category (it carries
  its negative balance from month to month, so it isn't counted as overspending), and *Settle up* records
  their payment back. Coming from Actual or YNAB with a "Neil's half" category? Link that category when you
  add them and its history becomes their running tab.
- **Forecast.** Your chequing balance day by day for the next 60 days, from bills, paycheques and repeating
  charges Budget found. Set a warning level; if the balance is heading below it, the Budget page says so.
- **Subscriptions.** Charges that repeat weekly to yearly at a steady price, with what they cost a year,
  price increases, and a button to make one a bill. Hide anything that isn't a subscription.
- **Savings goals.** Save up for an emergency fund (with 3 and 6 months of your spending suggested), a vacation,
  a set amount in savings or something to buy. Each goal is a line on the budget under Goals: budget what to put
  in each month (or set a date and it works out the amount), and see what's saved, what's left, and when you'll
  get there. A goal can count a savings account's balance instead.
- **Debt payoff.** Your cards and loans with their interest rates and minimums, and an extra amount a month:
  smallest balance first vs highest interest first vs minimums only, with debt-free dates and interest.
- **Mortgage.** For a loan account: the regular payment and the extra you've paid (from the transfers into
  it), the payoff date, what the extra payments have saved so far, and a what-if for paying more. Payments
  can be monthly, bi-weekly or accelerated bi-weekly, with the three compared side by side. Add the start
  date, original amount and amortization to see how much is paid down and whether you're ahead of schedule,
  and the renewal date with the new rate to see the payment and payoff after renewal. Payments from before
  Budget (a run of regular payments at once, or lump sums) can be typed in as history; they're only used by
  the tracker and don't change the balance.
- **Reports.** A Sankey diagram of where the money went (income sources into spending groups and categories,
  plus what was saved or taken from savings), spending by category, income and spending by month, and net worth
  over time. Pick this month, last month, the last 3, 6 or 12 months, this year or last year.
- **App colour** in Settings (the same eight as the Music app).
- **Installs like an app** on phones and computers (Chrome/Edge: *Install app*; iPhone: Share →
  *Add to Home Screen*). Phones get a bottom tab bar and bottom-sheet dialogs; computers get a
  sidebar with your accounts.

Data (SQLite, session key, uploaded imports): `/config`.

## Settings

See `unraid-template.xml`. Required: `PLEX_TOKEN` and `PLEX_URL`. "Today" and the month follow
the container's `TZ`, which Unraid sets from its own time zone.

## Phone alerts for the admin (Pushover)

Set `PUSHOVER_USER_KEY` and `PUSHOVER_APP_TOKEN` on the container (the same two names in every
app). The admin can then turn on alerts in *Manage* for their own budgets: bills due tomorrow,
categories that are overspent, and bills that posted themselves. An error in the app's log is
also sent (at most once every `ERROR_ALERT_MINUTES`, 60; `ERROR_ALERTS=false` switches it off).
Manage has a Send Test button.

## Backups

The database is copied to `/config/backups` once a day and the last 14 copies are kept
(`BACKUP_KEEP`, `BACKUP=false` turns it off; `BACKUP_DIR` moves them). The admin page shows the
last one and has a Back Up Now button. To restore one, stop the container, copy it over
`/config/budget.db` and start it again.

## Run locally

    python3 -m venv venv && venv/bin/pip install -r requirements.txt
    DATA_DIR=./data PLEX_TOKEN=... venv/bin/gunicorn -b 127.0.0.1:8100 app:app

`DEV_LOGIN=1` adds `/dev-login/<name>` for trying it without Plex. Never set it on the server.

## Docker

Every push to `main` builds `ghcr.io/devinrieger96-prog/budget-app:latest` with GitHub Actions
(and again every Monday for security updates). On Unraid, add the container from
`unraid-template.xml` (port 8100).

The look follows the shared DevinServer style guide (`STYLE.md` in music-app).

## Server dashboard

Set `DASHBOARD_KEY` to the same key as the [server dashboard](https://github.com/devinrieger96-prog/unraid-dashboard) and its **App health** tile shows how many budgets and people there are and the last backup. `GET /api/dashboard/health` (with `Authorization: Bearer <key>`) answers with counts only.
