# Paper Trading Bot (fake money)

A learning bot that watches **silver, silver miners, Brent oil, National Bank of Greece,
Motor Oil Hellas and Jumbo** (plus gold and crude futures for information), reads your
chosen news feeds every hour, and trades **pretend money** with simple, explainable rules.

It never connects to a broker and cannot spend real money.

## What it does each hour
1. Gets the latest prices (Yahoo Finance, free).
2. Reads every news feed in `config.yaml` and scores each headline with your keyword lists.
3. For each asset: **holds it** while the price is above its 50-day average *and* rising over
   20 days; otherwise sits in cash. Bad-news bursts stop it buying (the "news brake").
4. Charges realistic fees, saves everything, and updates the dashboard page.
5. Checks headlines from 24 hours earlier: did the price move the way the headline suggested?
   That builds the **news source scorecard**.

On its first run it also replays the **past 12 months** of prices (the backtest) so you
can see how the rules would have done, compared with just buying and holding.

## Setting it up on a Chromebook (about 15 minutes, all in the browser)

1. **Create a free account** at github.com.
2. **Make a repository**: click **+** (top right) → *New repository*. Name it `paper-bot`,
   choose **Public** (needed for the free dashboard page), tick *Add a README file*, click *Create*.
3. **Upload the files**: unzip the download in your Files app. In the repository, click
   *Add file → Upload files* and drag in everything from the unzipped folder **except** the
   `.github` folder (Chromebooks hide it). Click *Commit changes*.
4. **Add the hourly timer** (this is the `.github` part, done by copy-paste):
   *Add file → Create new file*. For the name, type exactly
   `.github/workflows/hourly.yml` and paste in the contents of `hourly.yml` from the zip
   (open it with the Text app). Commit. Do the same for `.github/workflows/backtest.yml`.
5. **Allow it to save results**: *Settings → Actions → General → Workflow permissions* →
   choose **Read and write permissions** → *Save*.
6. **Run it once now**: *Actions* tab → *Hourly paper trading run* → *Run workflow*.
   It takes 1–3 minutes. After that it runs by itself every hour.
7. **Turn on the dashboard**: *Settings → Pages* → Source: *Deploy from a branch* →
   Branch: `main`, folder: `/docs` → *Save*. A minute later your page is at
   `https://YOUR-USERNAME.github.io/paper-bot/` - bookmark it on your phone.

## Changing what it watches or reads
Everything lives in **`config.yaml`**. Open it on GitHub, click the pencil icon, edit, and
*Commit changes*. The next hourly run picks it up.
- **Add or remove a news feed**: copy or delete a block under `feeds:`. Any RSS feed works,
  and any Google News search works too (change the words after `q=`).
  `site:kitco.com` limits a search to one outlet.
- **Change how much a source counts**: `trust:` (0 = log only, 1 = normal, 2 = double).
- **Add or remove an asset**: copy or delete a block under `assets:`. The ticker is the code
  Yahoo Finance shows (Greek shares end in `.AT`).
- **Make it more or less cautious**: the `strategy:` and `risk:` numbers.
After big changes, re-run the past-year replay: *Actions → Re-run past-year replay → Run workflow*.

## The data it collects (for testing feeds, and for a real version later)
- **state/prices/** - every asset's price every hour, one CSV file per month (opens in Google Sheets).
- **state/archive/** - every headline ever collected, with its source, score and the price at the time,
  one file per month. Nothing is ever deleted.
- **News vs price** (dashboard section) - re-scores the whole history with your *current* keywords and
  trust settings and measures each feed 1 hour, 4 hours, 1 day and 3 days later. Change config.yaml
  and the next run re-measures everything. Give it a few weeks: under 20 checked headlines a row is
  greyed out as too early to trust.

## Stopping and the automatic stop
- **The bot decides when to sell by itself**: when an asset's trend turns down, when there's a burst of
  bad headlines, and with the **auto-stop**. If the whole fake portfolio falls 15% below its best,
  it sells everything and rests for 7 days, then starts again fresh. Change `circuit_breaker_pct`
  and `cooldown_days` in `config.yaml`.
- **Off switch**: set `paused: true` in `config.yaml`. It keeps watching prices and news (so the
  scorecard keeps learning) but makes no trades. Set it back to `false` to resume.
- **Stop it completely**: *Actions → Hourly paper trading run → ⋯ → Disable workflow*.

## Volatility test (separate fake pot)
A second way of trading silver, run beside the main bot with its own fake €1,000: buy when the
price has been calm, sell when it turns wild. It's a simplified take on Francis Hunt's
(The Market Sniper) argument against moving averages. The dashboard shows it live, plus a
10-year replay against the main bot's 50-day rule and simply holding. Settings are in the
`voltest:` section of `config.yaml`; set `enabled: false` to switch it off.

## Start again from scratch
Delete the `state` folder in the repository (open it, ⋯ menu → *Delete directory*), then
run the workflow once.

## Honest limits
- Prices from Yahoo can be ~15 minutes delayed; hourly checks don't need more.
- The keyword scoring is deliberately simple so you can see *why* it scored a headline.
- The backtest has no news (old headlines aren't available free) and one year is a small
  sample. Judge it on months of live paper results, against the benchmarks.

## Real trades log (real money)
`real_trades.csv` is a hand-kept record of the **real** Revolut X trades, separate from the
fake-money bot. The Friday weekly report compares it with the grid test.
To add a trade: open the file on GitHub, click the pencil, add one line per filled order
(copy the details from the Revolut X "order filled" email), and *Commit changes*.
A buy with no matching sell yet counts as an open position.
