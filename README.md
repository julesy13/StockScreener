# Stock Screener

A personal stock screener and markets dashboard built on free Yahoo Finance data (via [yfinance](https://github.com/ranaroussi/yfinance)). It comes in two parts:

- **Dashboard** (`app.py`): a Dash web app with charts, filters, news, analyst data and lessons. It runs in your browser and works on your phone over the same Wi-Fi.
- **Command-line screener** (`screener.py`): prints a colored table of your watchlist in the terminal and exports it to `results.csv`.

White cards over a cream-to-navy gradient that scrolls more slowly than the page. Hover any stock for its 6-month chart, compare up to three companies side by side, and watch cards spread out as you move between pages.

![Demo: hovering the market map, toggling the 6-month chart with Alt, switching to Sectors and comparing three energy stocks](docs/demo.gif)

## Setup

Requires Python 3.10+.

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

## Running the dashboard

```powershell
.\.venv\Scripts\python.exe app.py
```

Open **http://localhost:8050**. The terminal also prints a `http://<your-ip>:8050` address for other devices on your network. Stop it with `Ctrl+C`.

On startup the app warms its caches in the background (analyst data, analyst headlines and this week's picks), so the first load of those tabs can take 30–60 seconds.

### Tabs

| Tab | What it shows |
|---|---|
| **Markets** | Index and sector-ETF performance, today's movers (US stocks over $2B), and a compare chart |
| **What Changed** | News since the last session, week or month: stocks that started or stopped matching your saved screens, big moves, rating and price target changes, and earnings in the next 14 days |
| **Map** | A FinViz-style heatmap of the S&P 500 (or your watchlist): boxes sized by market cap, grouped by sector and industry, colored green/red by % change over 1H, 1D, 1W, 2W, 1M, 3M, 6M or 1Y. Hover a stock for its 6-month chart (press `Alt` to turn the chart off or on); click it to open its Deep Dive; click a sector or industry header to zoom |
| **Top News** | The biggest market stories of the last 24 or 48 hours, grouped across outlets and ranked by how widely they're covered, with a market pulse, topic filter and most-mentioned stocks |
| **Themes** | Thematic baskets (built around the AI-infrastructure watchlist) compared with the S&P 500 |
| **Screener** | Your watchlist with fundamentals, a market map sized by market cap, and charts. Pick cards to compare them (see below) |
| **Filter** | Filter all US stocks by sector, fundamentals and performance, save the filters as a named screen, then tick results to chart and compare them |
| **Sectors** | Fundamentals and performance by sector |
| **News** | Recent headlines for your tickers |
| **Analysts** | Ratings, price targets and recent analyst actions |
| **Deep Dive** | "This week's 10" picks, each with business summary, drivers, financial trends, leadership and SEC filings |
| **Learn** | Short investing lessons with live examples from your watchlist, plus quizzes and progress tracking |

### Getting around

- **Hover any stock card or Map tile** for a card with its last 6 months of prices, 6-month high and low, and how far it is below that high.
- **Compare**: on the Screener, Filter, Sectors, News, Analysts and Themes tabs, click a card to open its snapshot and price chart. Click a second or third card and the snapshot becomes a side-by-side table (valuation, growth and margins, balance sheet and risk, 52-week range, analysts, next earnings) with the best value in each row highlighted. The charts compare everything you've picked against the S&P 500.
- **Search any ticker** from the box in the top bar (press `/` or `Ctrl+K`) to open its Deep Dive.
- **Links work**: the address follows the open tab, e.g. `http://localhost:8050/#map` or `#deep-dive/NVDA`, so refresh keeps your place, Back/Forward move between tabs and you can bookmark a company.
- **Keyboard**: `[` and `]` switch tabs, `Enter` runs a screen from any filter or ticker box, `Enter`/`Space` opens a focused card, `?` lists the shortcuts.
- Companies that report in another currency (TSM, SK Hynix…) are converted to US dollars at today's rate and marked in Deep Dive.
- Animations and the slow-scrolling background turn off when your system is set to reduce motion.

### Screenshots

**Markets**: indices, rates, commodities and crypto, sector performance and today's movers

![Markets tab](docs/screenshots/markets.png)

**Map**: the S&P 500 by sector and industry, with the 6-month chart that appears when you hover a stock

![Map tab](docs/screenshots/map.png)

**Top News**: the day's biggest stories, each with its sources, the stocks involved and how they moved

![Top News tab](docs/screenshots/top-news.png)

**Screener**: watchlist cards with price, analyst rating and price target, here comparing three companies side by side

![Screener tab](docs/screenshots/screener.png)

**Analysts**: the most-covered stocks, with upgrades, downgrades and recent actions

![Analysts tab](docs/screenshots/analysts.png)

**Deep Dive**: this week's 10 picks and a full company profile

![Deep Dive tab](docs/screenshots/deep-dive.png)

**Learn**: a lesson applied to your watchlist, with a lesson library and progress tracking

![Learn tab](docs/screenshots/learn.png)

## Running the command-line screener

```powershell
.\.venv\Scripts\python.exe screener.py
```

Options:

| Flag | Effect |
|---|---|
| `--sort {1D,1W,1M,3M,6M,1Y}` | Sort by % change over that period (default `1M`) |
| `--asc` / `--desc` | Sort direction (default descending) |
| `--filter` | Apply the filters in `config.json` |
| `--tickers AAPL MSFT ...` | Screen these tickers instead of `tickers.txt` for this run |
| `--wide` | Show every column; by default less important columns are hidden to fit the terminal |

Example: `.\.venv\Scripts\python.exe screener.py --sort 1Y --filter`

Columns: price, % change (1D–1Y), market cap, P/E, forward P/E, PEG, EPS, revenue growth, profit margin, 52-week high/low and position in that range, average and current volume. A ⚠ marks a ticker whose latest price is more than one trading day old.

## Configuration

- **`tickers.txt`**: your default watchlist, one ticker per line (or several, separated by spaces or commas; `#` starts a comment). The dashboard uses it too and stars these tickers.
- **`config.json`**: filters for `screener.py --filter`. Set a value to `null` to turn that filter off.

  ```json
  {
    "min_market_cap": 10000000000,
    "max_market_cap": null,
    "max_pe": 40,
    "min_revenue_growth": 10,
    "min_avg_volume": 1000000
  }
  ```

  `min_revenue_growth` is in percent; market cap is in dollars.

## Generated files

These are created as the app runs and are not committed (see `.gitignore`):

- `results.csv`: the last command-line screener output
- `analyst_cache.json`: cached analyst data
- `weekly_picks.json`: the picks for each week
- `watchlists.json`: watchlists saved from the dashboard
- `screens.json`: screens saved from the Filter tab
- `history.db`: daily history for the What Changed tab (SQLite, kept for 400 days)

### How the daily history works

While the dashboard is open, it saves the stocks you follow (`tickers.txt` and your saved watchlists) and the matches of each saved screen. It saves when a trading session starts, every 2 hours during the session, and once after the close. Sessions when the app is closed are not saved; the page then compares with the nearest saved session and shows its date. If you change a saved screen, its comparison starts again.

Some filters (margins, revenue growth, EV/EBITDA, free cash flow, debt, 1M–6M change) need extra requests to Yahoo. For these, the Filter tab checks up to the 1,500 largest companies that pass your other filters, and tells you when it left some out.

## Project layout

```
app.py         Dash dashboard
screener.py    Command-line screener
filters.py     Filter logic for config.json
lessons.py     Content for the Learn tab
screens.py     Saved screens
history.py     Daily history (SQLite) and comparisons
tests/         Tests on made-up data; no network needed
assets/        Stylesheet and browser-side scripts:
                 ux.js          search, keyboard shortcuts, progress bar
                 scene.js       gradient background and its slow scroll
                 hovercharts.js 6-month hover charts (and the Map's Alt toggle)
                 finvizmap.js   Map headers and tile text
                 motion.js      page, card and comparison animations
docs/          README screenshots and demo GIF
```

## Tests

```powershell
.\.venv\Scripts\pip install pytest
.\.venv\Scripts\python.exe -m pytest tests
```

`python tests/fake_yahoo.py` starts the dashboard on made-up data, for UI work without a connection.

## Disclaimer

For personal research and learning only, not investment advice. Data comes from Yahoo Finance and may be delayed, incomplete or wrong.
