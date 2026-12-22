"""Price witnesses for a stock/continuous-market comparison.

Verify the historical stock price basis against its adjusted previous close,
then use actual stock and crypto observations near that close and at the end.
No rolling vendor return is used to reconstruct a price.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from math import isfinite

from .market_time_series import market_session_date, market_timezone

BASIS = "paired-prior-close-v1"
MAX_SKEW_SECONDS = 60
MAX_END_AGE_SECONDS = 600
REFERENCE_WINDOW_MINUTES = 30


def clock(value):
    try:
        stamp = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except ValueError:
        return None


def price(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result > 0 else None
    except (InvalidOperation, ValueError):
        return None


def iso(stamp):
    return stamp.isoformat().replace("+00:00", "Z")


def session_date(value, market, currency):
    text = str(value or "")
    if len(text) == 10:
        try:
            return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
        except ValueError:
            return ""
    return market_session_date(text, market, currency) if clock(text) else ""


def prior_close_reference(indicators, quote, market, currency):
    """Bind the live vendor daily rate to its actual adjusted prior candle."""
    if indicators.get("priceHistoryAdjustment") != "provider-adjusted" or not clock(quote.get("sourceAsOf")):
        return {}
    current_day = session_date(quote.get("sourceAsOf"), market, currency)
    candle_day = session_date(indicators.get("latestCandleAt"), market, currency)
    if not current_day:
        return {}
    if not candle_day:
        cached = (indicators.get("marketSignalCoverage") or {}).get("comparisonReference") or {}
        if cached.get("quoteSessionDate") != current_day or not cached.get("sessionDate"):
            return {}
        anchor, day, close_price = cached.get("candleAt"), cached["sessionDate"], price(cached.get("price"))
    elif candle_day > current_day:
        return {}
    else:
        previous = candle_day == current_day
        anchor = indicators.get("previousCandleAt" if previous else "latestCandleAt")
        day = session_date(anchor, market, currency)
        close_price = price(indicators.get("previousCandleClose" if previous else "latestCandleClose"))
    current = price(quote.get("currentPrice"))
    if not day or day >= current_day or close_price is None or current is None:
        return {}
    if quote.get("changeRate") is not None:
        try:
            rate = Decimal(str(quote["changeRate"]))
        except (ValueError, InvalidOperation):
            return {}
        if not rate.is_finite() or abs((current / close_price - 1) * 100 - rate) > Decimal("0.02"):
            return {}
    return {"sessionDate": day, "quoteSessionDate": current_day, "price": float(close_price), "candleAt": str(anchor),
            "basis": "provider-adjusted-prior-session-candle"}


def reference_window(reference, market, currency):
    """Search near the regular close, then require the recorded close price.

    The calendar time is a search bound only. Actual source clocks define
    the return period, including on shortened trading days.
    """
    try:
        day = datetime.strptime(reference["sessionDate"], "%Y-%m-%d")
    except (KeyError, ValueError, TypeError):
        return None
    zone = market_timezone(market, currency)
    hour, minute = (16, 0) if zone.key == "America/New_York" else (15, 30)
    close = day.replace(hour=hour, minute=minute, tzinfo=zone).astimezone(timezone.utc)
    return close - timedelta(minutes=REFERENCE_WINDOW_MINUTES), close + timedelta(minutes=REFERENCE_WINDOW_MINUTES)


def _point(row, symbol, cutoff):
    observed = clock(row.get("sourceAsOf"))
    captured = clock(row.get("sourceFetchedAt") or row.get("generatedAt"))
    actual = price(row.get("currentPrice"))
    if (row.get("symbol") != symbol or row.get("currency") != "USD"
            or row.get("dataQuality") != "actual" or not observed or not captured
            or not observed <= captured <= cutoff or actual is None):
        return None
    return observed, captured, actual


def _stock_points(rows, symbol, cutoff):
    for row in rows:
        if row.get("observationGranularity") != "3m" or row.get("marketSession") not in {"pre", "regular", "after"}:
            continue
        point = _point(row, symbol, cutoff)
        if point and (point[1] - point[0]).total_seconds() <= 180:
            yield point


def _closest_pair(stocks, proxies):
    pairs = [(stock, proxy) for stock in stocks for proxy in proxies
             if abs((stock[0] - proxy[0]).total_seconds()) <= MAX_SKEW_SECONDS]
    return max(pairs, key=lambda pair: (min(pair[0][0], pair[1][0]),
               -abs((pair[0][0] - pair[1][0]).total_seconds())), default=None)


def paired_endpoint(position, proxy, end_history, cutoff):
    now = clock(cutoff)
    if not now or position.currency != "USD" or proxy.get("currency") != "USD":
        return None
    stock_symbol, proxy_symbol = position.symbol, proxy.get("symbol")
    proxy_end = _point(proxy, proxy_symbol, now)
    if (not proxy_end or (now - proxy_end[0]).total_seconds() > MAX_END_AGE_SECONDS
            or proxy.get("judgementEvidenceUsable") is not True):
        return None
    stock_end = _point({"symbol": stock_symbol, "currency": position.currency,
                        "dataQuality": position.data_quality, "currentPrice": position.current_price,
                        "sourceAsOf": position.source_as_of, "sourceFetchedAt": position.source_fetched_at},
                       stock_symbol, now)
    candidates = list(_stock_points(end_history, stock_symbol, now))
    if stock_end and position.freshness_status == "fresh" and position.market_session not in {"closed", "closed_exception"}:
        candidates.append(stock_end)
    return _closest_pair([point for point in candidates if (now - point[0]).total_seconds() <= MAX_END_AGE_SECONDS],
                         [proxy_end])


def paired_return(position, proxy, reference, stock_history, crypto_history, end_history, cutoff):
    """Choose four witnessed prices; preserve their actual timestamps."""
    ends = paired_endpoint(position, proxy, end_history, cutoff)
    cutoff = clock(cutoff)
    baseline = price(reference.get("price"))
    if not ends or baseline is None or not reference.get("sessionDate"):
        return {}
    stock_symbol, proxy_symbol = position.symbol, proxy.get("symbol")
    window = reference_window(reference, position.market, position.currency)
    if not window:
        return {}
    prior_stocks = [point for point in _stock_points(stock_history, stock_symbol, cutoff)
                    if window[0] <= point[0] <= window[1]
                    and session_date(iso(point[0]), position.market, position.currency) == reference["sessionDate"]]
    close_at = window[0] + (window[1] - window[0]) / 2
    close_witness = min((point for point in prior_stocks if point[2] == baseline),
                        key=lambda point: abs((point[0] - close_at).total_seconds()), default=None)
    if not close_witness:
        return {}
    starts = _closest_pair(prior_stocks,
        [point for row in crypto_history
         if (point := _point(row, proxy_symbol, cutoff))],
    )
    if not starts or max(starts[0][0], starts[1][0]) >= min(ends[0][0], ends[1][0]):
        return {}
    proof = {"comparisonBasis": BASIS, "comparisonWindow": "session-change",
             "symbol": stock_symbol, "proxySymbol": proxy_symbol, "currency": "USD",
             "referenceSessionDate": reference["sessionDate"], "referenceCandleAt": reference["candleAt"],
             "referencePrice": float(baseline), "comparisonCutoffAt": iso(cutoff),
             "stockCloseWitnessAt": iso(close_witness[0]), "stockCloseWitnessCapturedAt": iso(close_witness[1]),
             "stockCloseWitnessPrice": float(close_witness[2])}
    for key, point in zip(("stockStart", "proxyStart", "stockEnd", "proxyEnd"), (*starts, *ends)):
        proof[key + "At"] = iso(point[0])
        proof[key + "CapturedAt"] = iso(point[1])
        proof[key + "Price"] = float(point[2])
    return proof


def verified_returns(proof, *, symbol=None, proxy_symbol=None, cutoff=None):
    """Recheck the frozen provenance and compute the exact comparable returns."""
    if (not isinstance(proof, dict) or proof.get("comparisonBasis") != BASIS
            or proof.get("comparisonWindow") != "session-change" or proof.get("currency") != "USD"
            or (symbol and proof.get("symbol") != symbol) or (proxy_symbol and proof.get("proxySymbol") != proxy_symbol)):
        return None
    captured_cutoff = clock(proof.get("comparisonCutoffAt"))
    now = clock(cutoff) if cutoff else captured_cutoff
    if not now or not captured_cutoff or captured_cutoff > now:
        return None
    points = []
    for key in ("stockStart", "proxyStart", "stockEnd", "proxyEnd"):
        observed, captured, value = clock(proof.get(key + "At")), clock(proof.get(key + "CapturedAt")), price(proof.get(key + "Price"))
        if not observed or not captured or not observed <= captured <= captured_cutoff or value is None:
            return None
        if key.startswith("stock") and (captured - observed).total_seconds() > 180:
            return None
        points.append((observed, value))
    stock_start, proxy_start, stock_end, proxy_end = points
    close_witness, close_capture = clock(proof.get("stockCloseWitnessAt")), clock(proof.get("stockCloseWitnessCapturedAt"))
    window = reference_window({"sessionDate": proof.get("referenceSessionDate")}, "US", "USD")
    if (not close_witness or not close_capture or not close_witness <= close_capture <= captured_cutoff
            or (close_capture - close_witness).total_seconds() > 180
            or not window or not window[0] <= stock_start[0] <= window[1]
            or not window[0] <= close_witness <= window[1]
            or session_date(proof.get("referenceCandleAt"), "US", "USD") != proof.get("referenceSessionDate")
            or session_date(proof.get("stockEndAt"), "US", "USD") <= proof.get("referenceSessionDate")
            or price(proof.get("stockCloseWitnessPrice")) != price(proof.get("referencePrice"))
            or price(proof.get("referencePrice")) is None
            or abs((stock_start[0] - close_witness).total_seconds()) > 2 * REFERENCE_WINDOW_MINUTES * 60
            or abs((stock_start[0] - proxy_start[0]).total_seconds()) > MAX_SKEW_SECONDS
            or abs((stock_end[0] - proxy_end[0]).total_seconds()) > MAX_SKEW_SECONDS
            or max(stock_start[0], proxy_start[0]) >= min(stock_end[0], proxy_end[0])
            or (now - min(stock_end[0], proxy_end[0])).total_seconds() > MAX_END_AGE_SECONDS):
        return None
    stock = (stock_end[1] / stock_start[1] - 1) * 100
    proxy = (proxy_end[1] / proxy_start[1] - 1) * 100
    values = float(stock), float(proxy), float(stock - proxy)
    return values if all(isfinite(value) for value in values) else None


PROOF_FIELDS = ("comparisonBasis", "comparisonWindow", "symbol", "proxySymbol", "currency",
                "referenceSessionDate", "referenceCandleAt", "referencePrice", "comparisonCutoffAt",
                "stockCloseWitnessAt", "stockCloseWitnessCapturedAt", "stockCloseWitnessPrice",
                *(prefix + suffix for prefix in ("stockStart", "proxyStart", "stockEnd", "proxyEnd")
                  for suffix in ("At", "CapturedAt", "Price")))
