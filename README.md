# Flight fare tracker

Daily check of return economy fares (max 1 stop) for
AMS/MUC → Bangkok, Munich → Ho Chi Minh City, Bangkok/Amsterdam → Tokyo and AMS ⇄ MUC, cheapest fare on any airline, using SerpApi's Google Flights engine. Runs on GitHub Actions, shows a
dashboard on GitHub Pages, and pushes alerts to your phone with ntfy when a fare is more than 10%
below the route's 30-day average.

## Files
- `config.json`: routes, preferred airlines, trip length, alert threshold. Edit this to change what's tracked.
- `tracker/check_prices.py`: the daily check (AMS-BKK daily, alternating 2- and 4-week stays; other routes every 2nd day; about 105 SerpApi searches a month).
- `.github/workflows/daily.yml`: runs the check every day at 05:15 UTC, plus a manual "Run workflow" button.
- `docs/index.html`: the dashboard. `docs/data/prices.json` is created by the first run.

## Setup (one time, about 10 minutes)
1. **ntfy (phone alerts):** install the free *ntfy* app (iOS/Android) and subscribe to a topic with a
   long random name, e.g. `fares-7f3k9q2x`. Anyone who knows the name can read it, so keep it random.
2. **GitHub repo:** create a free account at github.com, then a **new public repository** (e.g. `flight-tracker`).
   GitHub Pages is free only for public repos. The repo holds fares and code, but never your key.
   Upload all files from this folder (drag and drop on "Add file → Upload files"), including the
   `.github` folder. On a Mac, press Cmd+Shift+. in Finder to show hidden folders.
3. **Secrets:** repo → Settings → Secrets and variables → Actions → New repository secret:
   - `SERPAPI_KEY`: your key from serpapi.com → Dashboard → "Your Private API Key"
   - `NTFY_TOPIC`: the topic name from step 1
4. **Dashboard:** Settings → Pages → Source "Deploy from a branch", branch `main`, folder `/docs`.
5. **First run:** Actions tab → "Daily fare check" → Run workflow. When it's green, open
   `https://<your-username>.github.io/flight-tracker/`.

Upload only the `flight-tracker` folder's contents. The `promo-checker` folder next to it stays on
your Mac: it's used by the weekly Claude award-promo check and holds your ntfy topic.

Alerts need at least 3 earlier checks on a route, so the first push can come after about 4 days.
