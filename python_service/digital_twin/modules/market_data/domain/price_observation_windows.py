"""Bounded source-clock price paths for factual alerts, never trade signals."""
from copy import deepcopy
from datetime import datetime, timedelta
from math import isfinite

from .market_time_series import parse_timestamp, iso_utc, market_session_date, market_timezone
from .market_hours import source_session_observation

VERSION = "price-observation-windows-v1"
STATE_KEY = "marketPriceObservations"
MAX_GAP_SECONDS = 180
WINDOWS = (3, 15, 60)
PRICE_BASIS_ACTIONS = frozenset({"split", "stock-split", "share-split", "reverse-split", "reverse-stock-split",
                                "share-consolidation", "spin-off", "demerger", "merger", "share-swap"})
VERIFIED_PRICE_CLOCK_STATES = frozenset({"provider", "exchange", "provider-timestamp", "provider-execution"})


def finite(value):
    try:
        result = float(value)
        return result if isfinite(result) else None
    except (ValueError, TypeError):
        return None


def positions(state):
    result = {}
    for group, role in (("positions", "holding"), ("watchlist", "watchlist")):
        values = state.get(group) or {}
        for item in values.values() if isinstance(values, dict) else values:
            symbol = str(item.get("symbol") or "").upper()
            if symbol and symbol != "CASH" and symbol not in result:
                result[symbol] = (item, role)
    return result


def quote_clock(value):
    try:
        stamp = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None


def basis_boundary(state, symbol, item):
    group = ((state.get("externalSignals") or {}).get("corporateActions") or {}).get(symbol) or {}
    cutoff = quote_clock(item.get("source_as_of"))
    if not cutoff:
        return ""
    dates = []
    if not isinstance(group, (dict, list)):
        return ""
    if isinstance(group, dict) and group.get("eventType"):
        group = [group]
    for row in group.values() if isinstance(group, dict) else group:
        if (not isinstance(row, dict) or row.get("eventType") not in PRICE_BASIS_ACTIONS
                or row.get("officialSource") is not True or row.get("symbol", symbol) != symbol
                or row.get("eventLifecycleState") in {"cancelled", "withdrawn"}):
            continue
        effective = quote_clock(row.get("effectiveAt"))
        date = row.get("exDate") or row.get("effectiveDate")
        if effective is None and isinstance(date, str) and len(date) == 10:
            try:
                effective = datetime.fromisoformat(date).replace(
                    tzinfo=market_timezone(item.get("market"), item.get("currency")))
            except ValueError:
                continue
        if effective and effective <= cutoff:
            dates.append(effective)
    return iso_utc(max(dates).isoformat()) if dates else ""


def quote_session(item, point):
    session = str(item.get("market_session") or "").strip().lower()
    aliases = {"pre_open": "pre", "pre-market": "pre", "after-hours": "after",
               "post_close": "closed", "closed_exception": "closed"}
    session = aliases.get(session, session)
    if session in {"regular", "pre", "after", "closed"}:
        return session
    market = str(item.get("market") or "").upper()
    if market in {"CRYPTO", "COIN"} and session in {"", "open", "continuous"}:
        return "continuous"
    if session in {"", "open"}:
        return source_session_observation(market, point["at"], point["at"]).get("sourceSession", "")
    return ""


def source_point(item, observed_at):
    now, clock = quote_clock(observed_at), quote_clock(item.get("source_as_of"))
    price = finite(item.get("current_price"))
    state = str(item.get("source_timestamp_state") or "")
    quality = str(item.get("data_quality") or "").lower()
    freshness = str(item.get("freshness_status") or "").lower()
    # A poll time or last-close reference is not a new trade observation.
    if not clock or not now or price is None or price <= 0:
        return None, "missing-source-clock-or-price"
    if state not in VERIFIED_PRICE_CLOCK_STATES:
        return None, "unverified-source-clock"
    # Mixed ancillary REST fields do not downgrade a separately proven trade.
    for stage in ("selectedPrice", "ccnl"):
        execution = (item.get("market_signal_coverage") or {}).get(stage) or {}
        if (quality == "mixed" and execution.get("dataQuality") == "actual"
                and execution.get("sourceTimestampState") == state
                and parse_timestamp(execution.get("sourceAsOf")) == clock
                and finite((execution.get("values") or {}).get("currentPrice")) == price):
            quality = "actual"
    if quality not in {"actual", "live", "real"} or freshness not in {"fresh", "live", "real-time", "realtime"}:
        return None, "reference-or-unusable-quote"
    age = (now - clock).total_seconds()
    if age < 0 or age > MAX_GAP_SECONDS:
        return None, "source-clock-outside-window"
    return {"at": iso_utc(clock.isoformat()), "price": price}, "available"


def scope_for(item, point, boundary=""):
    scope = [str(item.get("currency") or ""), str(item.get("quote_source") or ""), quote_session(item, point),
             str(item.get("price_history_adjustment") or ""),
             market_session_date(point["at"], item.get("market"), item.get("currency")), finite(item.get("previous_close"))]
    return scope + [boundary] if boundary else scope


def minute_observation(point, previous=None):
    """Retain only observed extremes and their clocks, never invent minute OHLC."""
    previous = previous or point
    band = deepcopy(previous.get("minuteRange") or {
        "firstAt": previous["at"], "high": previous["price"], "highAt": previous["at"],
        "low": previous["price"], "lowAt": previous["at"], "observationCount": 1})
    if point["at"] != previous["at"]:
        band["observationCount"] += 1
    for side, compare in (("high", max), ("low", min)):
        if compare(point["price"], band[side]) != band[side]:
            band[side], band[side + "At"] = point["price"], point["at"]
    return {**point, "minuteRange": band}


def observed_range(points, start_at, end_at):
    """Exclude first-minute extremes outside the actual comparison interval."""
    observations = []
    start, end = parse_timestamp(start_at), parse_timestamp(end_at)
    for point in points:
        observations.append((point["price"], point["at"]))
        band = point.get("minuteRange") or {}
        observations.extend((band[side], band[side + "At"]) for side in ("high", "low") if side in band)
    observations = [(price, at) for price, at in observations if start <= parse_timestamp(at) <= end]
    if not observations:
        return {}
    high, low = max(observations, key=lambda row: row[0]), min(observations, key=lambda row: row[0])
    return {"basis": "collected-quotes", "high": high[0], "highAt": high[1],
            "low": low[0], "lowAt": low[1], "startAt": start_at, "endAt": end_at}


def advance_paths(current, previous):
    """Save at most 90 source minute observations per current subject (75m)."""
    if current.get("accountId") != previous.get("accountId"):
        previous = {}
    before = (previous.get("metadata") or {}).get(STATE_KEY) or {}
    result = {}
    earlier_positions = positions(previous)
    for symbol, (item, _role) in positions(current).items():
        old = deepcopy(before.get(symbol) or {})
        point, status = source_point(item, current.get("generatedAt"))
        if not point:
            result[symbol] = {**old, "version": VERSION, "status": status}
            continue
        old_rows = old.get("points") or []
        at = quote_clock(point["at"])
        prior_at = quote_clock(old_rows[-1]["at"]) if old_rows else None
        if prior_at and at <= prior_at:
            last = old_rows[-1]
            status = ("out-of-order-source" if at < prior_at else
                      "unchanged-source" if point["price"] == last["price"] else "source-revision-without-new-clock")
            result[symbol] = {**old, "status": status}
            continue
        scope = scope_for(item, point, basis_boundary(current, symbol, item))
        if not scope[0] or not scope[1] or scope[2] not in {"regular", "pre", "after", "continuous"}:
            result[symbol] = {**old, "version": VERSION, "status": "unproven-quote-basis"}
            continue
        rows = old.get("points", []) if old.get("version") == VERSION and old.get("scope") == scope else []
        # Bootstrap from one captured previous quote; never from the poll clock.
        if not rows:
            old_item = earlier_positions.get(symbol, ({}, ""))[0]
            seed, _ = source_point(old_item, previous.get("generatedAt"))
            if seed and scope_for(old_item, seed, basis_boundary(current, symbol, old_item)) == scope and quote_clock(seed["at"]) < at:
                rows = [seed]
        if rows and (parse_timestamp(point["at"]) - parse_timestamp(rows[-1]["at"])).total_seconds() > MAX_GAP_SECONDS:
            rows = []  # No short-window claim across missing observations or reopening.
        cutoff = parse_timestamp(point["at"]) - timedelta(minutes=75)
        rows = [r for r in rows if parse_timestamp(r["at"]) >= cutoff]
        if rows and rows[-1]["at"][:16] == point["at"][:16]:
            rows[-1] = minute_observation(point, rows[-1])
        else:
            rows.append(minute_observation(point))
        result[symbol] = {"version": VERSION, "status": "available", "scope": scope, "points": rows[-90:]}
    return result


def price_windows(path):
    if path.get("status") != "available":
        return []
    rows = path.get("points") or []
    if len(rows) < 2:
        return []
    last, result = rows[-1], []
    now = parse_timestamp(last["at"])
    for minutes in WINDOWS:
        # Never extrapolate an incomplete interval. Keep the real elapsed span.
        eligible = [r for r in rows[:-1]
                    if minutes * 60 <= (now - parse_timestamp(r["at"])).total_seconds() <= minutes * 60 + min(90, minutes * 30)]
        if not eligible:
            continue
        start = eligible[-1]
        points = rows[rows.index(start):]
        if any((parse_timestamp(b["at"]) - parse_timestamp(a["at"])).total_seconds() > MAX_GAP_SECONDS
               for a, b in zip(points, points[1:])):
            continue
        elapsed = (now - parse_timestamp(start["at"])).total_seconds()
        result.append({"windowMinutes": minutes, "elapsedSeconds": elapsed, "startAt": start["at"], "endAt": last["at"],
            "startPrice": start["price"], "endPrice": last["price"],
            "changePct": (last["price"] / start["price"] - 1) * 100,
            "sampleCount": len(points), "points": deepcopy(points), "maxGapSeconds": MAX_GAP_SECONDS,
            "observedRange": observed_range(points, start["at"], last["at"])})
    return result
