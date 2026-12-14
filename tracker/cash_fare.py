#!/usr/bin/env python3
"""Look up one cash fare, to value a Flying Blue award against it (used by the weekly promo check).

Usage:
  python3 tracker/cash_fare.py ORIGIN DEST CABIN OUTBOUND STAY_DAYS
  e.g. python3 tracker/cash_fare.py AMS SIN business 2027-03-10 14

Prints JSON: cheapest round-trip price in EUR (any airline, max 1 stop), airlines, Google Flights link.
Uses 1 SerpApi search. The key comes from SERPAPI_KEY or secrets/serpapi-key.txt.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_prices import CLASS_CODES, CONFIG, cheapest, secret, summarize  # noqa: E402


def main():
    if len(sys.argv) != 6:
        sys.exit(__doc__)
    origin, dest, cabin, outbound, stay = sys.argv[1:]
    out = dt.date.fromisoformat(outbound)
    ret = out + dt.timedelta(days=int(stay))
    key = secret("SERPAPI_KEY", "serpapi-key.txt")
    if not key:
        sys.exit("No SerpApi key (secrets/serpapi-key.txt)")
    params = {
        "engine": "google_flights", "departure_id": origin.upper(), "arrival_id": dest.upper(),
        "outbound_date": out.isoformat(), "return_date": ret.isoformat(), "type": 1,
        "currency": "EUR", "gl": CONFIG.get("country", "nl"), "hl": "en", "adults": 1,
        "travel_class": CLASS_CODES[cabin.lower()], "stops": 2, "api_key": key,
    }
    with urllib.request.urlopen("https://serpapi.com/search.json?" + urllib.parse.urlencode(params), timeout=90) as r:
        data = json.load(r)
    best = cheapest([summarize(o) for o in data.get("best_flights", []) + data.get("other_flights", [])])
    print(json.dumps({
        "route": f"{origin.upper()}-{dest.upper()}", "cabin": cabin.lower(),
        "outbound": out.isoformat(), "return": ret.isoformat(),
        "price_eur": best and best["price"], "airlines": best and best["airlines"],
        "stops": best and best["stops"], "typical_range": data.get("price_insights", {}).get("typical_price_range"),
        "link": data.get("search_metadata", {}).get("google_flights_url"), "error": data.get("error"),
    }))


if __name__ == "__main__":
    main()
