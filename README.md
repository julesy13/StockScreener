# Stock Screener

A personal stock screener and markets dashboard built on free Yahoo Finance data (via [yfinance](https://github.com/ranaroussi/yfinance)). It comes in two parts:

- **Dashboard** (`app.py`): a Dash web app with charts, filters, news, analyst data and lessons. It runs in your browser and works on your phone over the same Wi-Fi.
- **Command-line screener** (`screener.py`): prints a colored table of your watchlist in the terminal and exports it to `results.csv`.

![Markets tab](docs/screenshots/markets.png)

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
| **Map** | A FinViz-style heatmap of the S&P 500 (or your watchlist): boxes sized by market cap, grouped by sector and industry, colored green/red by % change over 1H, 1D, 1W, 2W, 1M, 3M, 6M or 1Y. Hover for details and industry peers; click a stock to open its Deep Dive |
| **Top News** | The biggest market stories of the last 24 or 48 hours, grouped across outlets and ranked by how widely they're covered, with a market pulse, topic filter and most-mentioned stocks |
| **Themes** | Thematic baskets (built around the AI-infrastructure watchlist) compared with the S&P 500 |
| **Screener** | Your watchlist with fundamentals, a market map sized by market cap, and charts |
| **Filter** | Filter a wider universe by fundamentals, then tick results to chart and compare them |
| **Sectors** | Fundamentals and performance by sector |
| **News** | Recent headlines for your tickers |
| **Analysts** | Ratings, price targets and recent analyst actions |
| **Deep Dive** | "This week's 10" picks, each with business summary, drivers, financial trends, leadership and SEC filings |
| **Learn** | Short investing lessons with live examples from your watchlist, plus quizzes and progress tracking |

### Getting around

- **Search any ticker** from the box in the top bar (press `/` or `Ctrl+K`) to open its Deep Dive.
- **Links work**: the address follows the open tab, e.g. `http://localhost:8050/#map` or `#deep-dive/NVDA`, so refresh keeps your place, Back/Forward move between tabs and you can bookmark a company.
- **Keyboard**: `[` and `]` switch tabs, `Enter` runs a screen from any filter or ticker box, `Enter`/`Space` opens a focused card, `?` lists the shortcuts.
- Companies that report in another currency (TSM, SK Hynix…) are converted to US dollars at today's rate and marked in Deep Dive.

### Screenshots

**Top News**: the day's biggest stories, each with its sources, the stocks involved and how they moved

![Top News tab](docs/screenshots/top-news.png)

**Screener**: watchlist cards with price, analyst rating and price target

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

## Project layout

```
app.py         Dash dashboard
screener.py    Command-line screener
filters.py     Filter logic for config.json
lessons.py     Content for the Learn tab
assets/        Dashboard stylesheet and small browser-side helpers (ux.js)
docs/          README screenshots
```

## Disclaimer

For personal research and learning only, not investment advice. Data comes from Yahoo Finance and may be delayed, incomplete or wrong.
