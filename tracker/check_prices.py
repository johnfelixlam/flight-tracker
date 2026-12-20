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


def run_number(today: dt.date, route_idx: int, route: dict) -> int | None:
    """Counts this route's runs (0, 1, 2, ...), or None if the route skips today.

    "every_days": 2 checks a route every 2nd day; routes are staggered by index so the
    daily number of searches stays even.
    """
    every = route.get("every_days", 1)
    day = today.toordinal() + route_idx
    return day // every if day % every == 0 else None


def pick_outbound(today: dt.date, n: int, route_idx: int, route: dict) -> dt.date:
    lo, hi = search_window(route)
    span = hi - lo
    # Each run moves 37 days on (mod span); 37 is coprime with these spans, so every day gets visited.
    offset = lo + (n * 37 + route_idx * 11) % span
    day = today + dt.timedelta(days=offset)
    # "weekdays" (0 = Monday): only days the route actually flies; alternate between them run by run.
    if route.get("weekdays"):
        want = route["weekdays"][n % len(route["weekdays"])]
        step = 1 if offset + 6 <= hi else -1
        while day.weekday() != want:
            day += dt.timedelta(days=step)
    return day


def trip_length(route, n: int, route_idx: int) -> int:
    """Stay in days: "stay_options" alternate run by run, "trip_days" [lo, hi] steps through a range,
    otherwise the config default."""
    if "stay_options" in route:
        opts = route["stay_options"]
        return opts[n % len(opts)]
    if "trip_days" in route:
        lo, hi = route["trip_days"]
        return lo + (n + route_idx) % (hi - lo + 1)
    return CONFIG["trip_length_days"]


def stay_of(rec: dict) -> int:
    return (dt.date.fromisoformat(rec["return"]) - dt.date.fromisoformat(rec["outbound"])).days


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
        "stops": 1 if route.get("nonstop") else CONFIG["max_stops"] + 1,  # SerpApi: 1 = nonstop, 2 = max 1 stop
        "api_key": key,
    }
    # "budget_toggle" routes search everything; budget airlines are split off afterwards.
    if not route.get("allow_budget") and not route.get("budget_toggle") and not route.get("nonstop") and CONFIG.get("budget_airlines"):
        params["exclude_airlines"] = ",".join(CONFIG["budget_airlines"]["codes"])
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
        "depart": legs[0].get("departure_airport", {}).get("time") if legs else None,
        "flight_numbers": [l.get("flight_number") for l in legs],
    }


def bag_note(opt: dict, key: str) -> dict | None:
    """Google's data doesn't say whether a checked bag is included. "bag_extra" rules in
    config.json mark airlines/routes that usually sell bagless fares, with an estimated fee."""
    if not opt:
        return None
    airlines = {a.lower() for a in opt["airlines"]}
    for rule in CONFIG.get("bag_extra", []):
        if rule.get("routes") and key not in rule["routes"]:
            continue
        if airlines & {a.lower() for a in rule["airlines"]}:
            return {"likely_extra": True, "fee_est_return": rule["fee_return_eur"]}
    return None


def cheapest(options):
    priced = [o for o in options if isinstance(o.get("price"), (int, float))]
    return min(priced, key=lambda o: o["price"]) if priced else None


def is_budget(opt: dict) -> bool:
    names = {n.lower() for n in CONFIG.get("budget_airlines", {}).get("names", [])}
    return any(a.lower() in names for a in opt["airlines"])


def top_options(opts, n=5):
    """The n cheapest distinct itineraries (same price + same flights counted once)."""
    seen, out = set(), []
    for o in sorted((o for o in opts if isinstance(o.get("price"), (int, float))), key=lambda o: o["price"]):
        sig = (o["price"], tuple(o["flight_numbers"]))
        if sig not in seen:
            seen.add(sig)
            out.append(o)
        if len(out) == n:
            break
    return out


def build_record(route, key, today, outbound, ret, data) -> dict:
    raw = data.get("best_flights", []) + data.get("other_flights", [])
    opts = [summarize(o) for o in raw]
    insights = data.get("price_insights", {})
    with_budget = None
    if route.get("budget_toggle"):
        # Keep the view including budget airlines for the dashboard switch; alerts use the one without.
        wb_top = top_options(opts)
        for o in wb_top:
            o["bag"] = bag_note(o, key)
        with_budget = {"cheapest": wb_top[0] if wb_top else None, "top": wb_top,
                       "direct": cheapest([o for o in opts if o["stops"] == 0])}
    if not route.get("allow_budget"):
        opts = [o for o in opts if not is_budget(o)]  # second filter, in case a code was missed
    top = top_options(opts)
    for o in top:
        o["bag"] = bag_note(o, key)
    best = top[0] if top else None
    direct = cheapest([o for o in opts if o["stops"] == 0])
    for o in (best, direct):
        if o:
            o["bag"] = bag_note(o, key)
    return {
        "checked": today.isoformat(),
        "outbound": outbound.isoformat(),
        "return": ret.isoformat(),
        "tracked_price": best["price"] if best else None,  # cheapest fare, any airline
        "cheapest": best,
        "top": top,
        "direct": direct,
        "price_level": insights.get("price_level"),
        "typical_range": insights.get("typical_price_range"),
        "link": data.get("search_metadata", {}).get("google_flights_url"),
        "options_found": len(opts),
        "with_budget": with_budget,
        "error": data.get("error"),
    }


def drop_alert(history, rec, by_stay=False):
    """Alert when today's tracked fare is > drop_alert_percent below the 30-day average.

    With by_stay (routes with "stay_options") a 2-week stay is only compared with other 2-week stays.
    """
    if by_stay:
        history = [h for h in history if stay_of(h) == stay_of(rec)]
    price = rec["tracked_price"]
    if price is None:
        return None
    since = (dt.date.fromisoformat(rec["checked"]) - dt.timedelta(days=30)).isoformat()
    prior = [h["tracked_price"] for h in history
             if h["checked"] >= since and h["checked"] != rec["checked"] and h["tracked_price"]]
    if len(prior) < 3:
        return None
    avg = statistics.mean(prior)
    drop = (avg - price) / avg * 100
    if drop >= CONFIG["drop_alert_percent"]:
        return {"avg": round(avg), "drop_percent": round(drop, 1), "new_low": price < min(prior)}
    return None


def notify(title: str, body: str, link: str | None, tags: str = "airplane,chart_with_downwards_trend"):
    topic = secret("NTFY_TOPIC", "ntfy-topic.txt")
    if not topic:
        print("(no NTFY_TOPIC, alert not pushed)")
        return
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=body.encode("utf-8"), method="POST")
    req.add_header("Title", title.encode("ascii", "replace").decode())
    req.add_header("Tags", tags)
    if link:
        req.add_header("Click", link)
    urllib.request.urlopen(req, timeout=30)


def serpapi_usage() -> str:
    """Searches used/left this month. Reading the account page costs no search."""
    key = secret("SERPAPI_KEY", "serpapi-key.txt")
    try:
        url = "https://serpapi.com/account.json?" + urllib.parse.urlencode({"api_key": key})
        a = json.load(urllib.request.urlopen(url, timeout=30))
        return f'SerpApi: {a["this_month_usage"]} of {a["searches_per_month"]} searches used, {a["total_searches_left"]} left.'
    except Exception as e:
        return f"SerpApi usage unavailable ({type(e).__name__})."


def status_update(store, today: dt.date) -> str:
    """Short summary: per route the best fare found in the last few days, against the 30-day low."""
    days = CONFIG.get("update_every_days", 3)
    since = (today - dt.timedelta(days=days - 1)).isoformat()
    lines = []
    for route in CONFIG["routes"]:
        key = route.get("key") or f'{route["from"]}-{route["to"]}'
        hist = [h for h in store["routes"].get(key, []) if h.get("tracked_price")]
        recent = [h for h in hist if h["checked"] >= since]
        if not recent:
            continue
        b = min(recent, key=lambda h: h["tracked_price"])
        low = min(h["tracked_price"] for h in hist)
        d = dt.date.fromisoformat(b["outbound"]).strftime("%-d %b")
        mark = " (30-day low)" if b["tracked_price"] <= low else f" (low {low})"
        lines.append(f'{key}: EUR {b["tracked_price"]} from {d}, {stay_of(b)}d{mark}')
    return "\n".join(lines + [serpapi_usage()])


def main():
    today = dt.date.today()
    store = json.loads(DATA_FILE.read_text()) if DATA_FILE.exists() else {"routes": {}, "alerts": []}
    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()

    # Older records tracked the SkyTeam fare when there was one; track the cheapest fare everywhere.
    for hist in store["routes"].values():
        for h in hist:
            if h.get("cheapest") and h["cheapest"].get("price"):
                h["tracked_price"] = h["cheapest"]["price"]
            h.pop("tracked_kind", None)
            h.pop("preferred", None)

    for idx, route in enumerate(CONFIG["routes"]):
        # "to" may list several airports (e.g. "HND,NRT" for all of Tokyo); "key" then names the route.
        key = route.get("key") or f'{route["from"]}-{route["to"]}'
        only = os.environ.get("ONLY_ROUTE")  # e.g. ONLY_ROUTE=AMS-MUC,AMS-TYO to test some routes
        if only and key not in only.split(","):
            continue
        n = run_number(today, idx, route)
        if n is None and not only:
            print(f"{key}: not scheduled today (every {route['every_days']} days)")
            continue
        n = n if n is not None else today.toordinal()
        history = [h for h in store["routes"].get(key, []) if h["checked"] >= cutoff]
        outbound = pick_outbound(today, n, idx, route)
        ret = outbound + dt.timedelta(days=trip_length(route, n, idx))
        try:
            data = search(route, outbound, ret)
        except Exception as e:  # keep going with the other routes
            print(f"{key}: search failed: {e}")
            continue
        rec = build_record(route, key, today, outbound, ret, data)
        history = [h for h in history if h["checked"] != rec["checked"]] + [rec]
        store["routes"][key] = history
        print(f'{key} {rec["outbound"]}->{rec["return"]}: tracked {rec["tracked_price"]} '
              f'(cheapest {rec["cheapest"] and rec["cheapest"]["price"]}, {rec["options_found"]} options)')

        alert = drop_alert(history, rec, by_stay="stay_options" in route)
        if alert:
            p = rec["cheapest"]
            body = (f'{route["label"]}: EUR {rec["tracked_price"]} return '
                    f'({rec["outbound"]} to {rec["return"]}, {stay_of(rec)} days), {alert["drop_percent"]}% below the '
                    f'30-day average of EUR {alert["avg"]}. {", ".join(p["airlines"])}, '
                    f'{"direct" if p["stops"] == 0 else "1 stop via " + ", ".join(p["via"])}.')
            if alert["new_low"]:
                body += " Lowest seen so far."
            if p.get("bag"):
                body += f' Checked bag probably extra (about EUR {p["bag"]["fee_est_return"]} return).'
            store["alerts"].append({"date": today.isoformat(), "route": key, "text": body, "link": rec["link"]})
            notify(f'Fare drop {key}: EUR {rec["tracked_price"]}', body, rec["link"])

    store["alerts"] = [a for a in store["alerts"] if a["date"] >= cutoff][-200:]
    store["updated"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    store["config"] = {k: CONFIG[k] for k in ("currency", "trip_length_days", "window_days", "min_days_ahead", "max_stops",
                                               "drop_alert_percent", "routes")}
    # Every few days (and only on the full scheduled run): one push with the best fares and search usage.
    every = CONFIG.get("update_every_days", 3)
    if os.environ.get("SEND_UPDATE") or (every and not os.environ.get("ONLY_ROUTE") and today.toordinal() % every == 0):
        body = status_update(store, today)
        print("Update:\n" + body)
        if not os.environ.get("DRY_RUN"):
            notify(f"Fares, last {every} days", body, "https://johnfelixlam.github.io/flight-tracker/", "airplane,bar_chart")

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(store, indent=1, ensure_ascii=False))
    # Same data as a script, so the dashboard also works when opened straight from disk.
    (DATA_FILE.parent / "prices.js").write_text("window.PRICES = " + json.dumps(store, ensure_ascii=False) + ";\n")


if __name__ == "__main__":
    main()
