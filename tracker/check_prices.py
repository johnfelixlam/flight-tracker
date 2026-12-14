#!/usr/bin/env python3
"""Daily fare check for the routes in config.json, via SerpApi's Google Flights engine.

Each run searches every route once (4 searches/day, about 120/month, inside the
SerpApi free tier). The outbound date moves through the next 4 months from day
to day, so after a few weeks the history covers the whole window.

Env:
  SERPAPI_KEY  required
  NTFY_TOPIC   optional; push alerts go to https://ntfy.sh/<topic>
  SAMPLE_FILE  optional; parse this saved SerpApi JSON instead of calling the API (testing)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import statistics
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text())
DATA_FILE = ROOT / "docs" / "data" / "prices.json"
SECRETS = ROOT / "secrets"


def secret(name: str, filename: str) -> str | None:
    """Env var first (GitHub Actions), else a one-line file in secrets/ (local Mac runs)."""
    if os.environ.get(name):
        return os.environ[name].strip()
    f = SECRETS / filename
    if f.exists():
        val = f.read_text().strip()
        if val and not val.startswith("PUT-"):
            return val
    return None
CLASS_CODES = {"economy": 1, "premium": 2, "business": 3, "first": 4}
KEEP_DAYS = 365


def search_window(route) -> tuple[int, int]:
    """Days ahead to search: the route's own "window" [min, max], else the config default."""
    return tuple(route.get("window") or (CONFIG["min_days_ahead"], CONFIG["window_days"]))


def pick_outbound(today: dt.date, route_idx: int, route: dict) -> dt.date:
    lo, hi = search_window(route)
    span = hi - lo
    # 37 is coprime with these spans, so every day in the window gets visited.
    offset = lo + (today.toordinal() * 37 + route_idx * 11) % span
    return today + dt.timedelta(days=offset)


def trip_length(route, today: dt.date, route_idx: int) -> int:
    """Fixed stay from config, or a stay that varies day to day within a route's "trip_days" range."""
    if "trip_days" not in route:
        return CONFIG["trip_length_days"]
    lo, hi = route["trip_days"]
    return lo + (today.toordinal() + route_idx) % (hi - lo + 1)


def search(route, outbound: dt.date, ret: dt.date) -> dict:
    sample = os.environ.get("SAMPLE_FILE")
    if sample:
        return json.loads(Path(sample).read_text())
    key = secret("SERPAPI_KEY", "serpapi-key.txt")
    if not key:
        sys.exit("SERPAPI_KEY is not set")
    params = {
        "engine": "google_flights",
        "departure_id": route["from"],
        "arrival_id": route["to"],
        "outbound_date": outbound.isoformat(),
        "return_date": ret.isoformat(),
        "type": 1,  # round trip
        "currency": CONFIG["currency"],
        "gl": CONFIG.get("country", "nl"),
        "hl": "en",
        "adults": CONFIG["adults"],
        "travel_class": CLASS_CODES[CONFIG["travel_class"]],
        "stops": CONFIG["max_stops"] + 1,  # SerpApi: 1 = nonstop, 2 = max 1 stop
        "api_key": key,
    }
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=90) as r:
        return json.load(r)


def summarize(option: dict) -> dict:
    legs = option.get("flights", [])
    airlines = sorted({l.get("airline", "?") for l in legs})
    return {
        "price": option.get("price"),
        "airlines": airlines,
        "stops": max(len(legs) - 1, 0),
        "via": [l.get("id") for l in option.get("layovers", [])],
        "duration_min": option.get("total_duration"),
        "depart": legs[0]["departure_airport"].get("time") if legs else None,
        "flight_numbers": [l.get("flight_number") for l in legs],
    }


def is_preferred(opt: dict) -> bool:
    pref = {a.lower() for a in CONFIG["preferred_airlines"]}
    return bool(opt["airlines"]) and all(a.lower() in pref for a in opt["airlines"])


def cheapest(options):
    priced = [o for o in options if isinstance(o.get("price"), (int, float))]
    return min(priced, key=lambda o: o["price"]) if priced else None


def build_record(route, today, outbound, ret, data) -> dict:
    raw = data.get("best_flights", []) + data.get("other_flights", [])
    opts = [summarize(o) for o in raw]
    insights = data.get("price_insights", {})
    best = cheapest(opts)
    pref = cheapest([o for o in opts if is_preferred(o)])
    direct = cheapest([o for o in opts if o["stops"] == 0])
    tracked = pref or best
    return {
        "checked": today.isoformat(),
        "outbound": outbound.isoformat(),
        "return": ret.isoformat(),
        "tracked_price": tracked["price"] if tracked else None,
        "tracked_kind": "preferred" if pref else "any",
        "cheapest": best,
        "preferred": pref,
        "direct": direct,
        "price_level": insights.get("price_level"),
        "typical_range": insights.get("typical_price_range"),
        "link": data.get("search_metadata", {}).get("google_flights_url"),
        "options_found": len(opts),
        "error": data.get("error"),
    }


def drop_alert(history, rec):
    """Alert when today's tracked fare is > drop_alert_percent below the 30-day average."""
    price = rec["tracked_price"]
    if price is None:
        return None
    since = (dt.date.fromisoformat(rec["checked"]) - dt.timedelta(days=30)).isoformat()
    prior = [h["tracked_price"] for h in history
             if h["checked"] >= since and h["checked"] != rec["checked"] and h["tracked_price"]
             and h.get("tracked_kind", "preferred" if h.get("preferred") else "any") == rec["tracked_kind"]]
    if len(prior) < 3:
        return None
    avg = statistics.mean(prior)
    drop = (avg - price) / avg * 100
    if drop >= CONFIG["drop_alert_percent"]:
        return {"avg": round(avg), "drop_percent": round(drop, 1), "new_low": price < min(prior)}
    return None


def notify(title: str, body: str, link: str | None):
    topic = secret("NTFY_TOPIC", "ntfy-topic.txt")
    if not topic:
        print("(no NTFY_TOPIC, alert not pushed)")
        return
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=body.encode("utf-8"), method="POST")
    req.add_header("Title", title.encode("ascii", "replace").decode())
    req.add_header("Tags", "airplane,chart_with_downwards_trend")
    if link:
        req.add_header("Click", link)
    urllib.request.urlopen(req, timeout=30)


def main():
    today = dt.date.today()
    store = json.loads(DATA_FILE.read_text()) if DATA_FILE.exists() else {"routes": {}, "alerts": []}
    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()

    for idx, route in enumerate(CONFIG["routes"]):
        # "to" may list several airports (e.g. "HND,NRT" for all of Tokyo); "key" then names the route.
        key = route.get("key") or f'{route["from"]}-{route["to"]}'
        only = os.environ.get("ONLY_ROUTE")  # e.g. ONLY_ROUTE=AMS-MUC,AMS-TYO to test some routes
        if only and key not in only.split(","):
            continue
        history = [h for h in store["routes"].get(key, []) if h["checked"] >= cutoff]
        outbound = pick_outbound(today, idx, route)
        ret = outbound + dt.timedelta(days=trip_length(route, today, idx))
        try:
            data = search(route, outbound, ret)
        except Exception as e:  # keep going with the other routes
            print(f"{key}: search failed: {e}")
            continue
        rec = build_record(route, today, outbound, ret, data)
        history = [h for h in history if h["checked"] != rec["checked"]] + [rec]
        store["routes"][key] = history
        print(f'{key} {rec["outbound"]}->{rec["return"]}: tracked {rec["tracked_price"]} '
              f'(cheapest {rec["cheapest"] and rec["cheapest"]["price"]}, {rec["options_found"]} options)')

        alert = drop_alert(history, rec)
        if alert:
            p = rec["preferred"] or rec["cheapest"]
            body = (f'{route["label"]}: EUR {rec["tracked_price"]} return '
                    f'({rec["outbound"]} to {rec["return"]}), {alert["drop_percent"]}% below the '
                    f'30-day average of EUR {alert["avg"]}. {", ".join(p["airlines"])}, '
                    f'{"direct" if p["stops"] == 0 else "1 stop via " + ", ".join(p["via"])}.')
            if alert["new_low"]:
                body += " Lowest seen so far."
            store["alerts"].append({"date": today.isoformat(), "route": key, "text": body, "link": rec["link"]})
            notify(f'Fare drop {key}: EUR {rec["tracked_price"]}', body, rec["link"])

    store["alerts"] = [a for a in store["alerts"] if a["date"] >= cutoff][-200:]
    store["updated"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    store["config"] = {k: CONFIG[k] for k in ("currency", "trip_length_days", "window_days", "min_days_ahead", "max_stops",
                                               "drop_alert_percent", "routes")}
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(store, indent=1, ensure_ascii=False))
    # Same data as a script, so the dashboard also works when opened straight from disk.
    (DATA_FILE.parent / "prices.js").write_text("window.PRICES = " + json.dumps(store, ensure_ascii=False) + ";\n")


if __name__ == "__main__":
    main()
