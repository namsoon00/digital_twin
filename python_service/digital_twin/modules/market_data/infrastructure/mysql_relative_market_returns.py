"""Bounded source history reads for paired relative returns during collection."""
from datetime import timedelta
from digital_twin.modules.market_data.domain.market_time_series import market_timezone
from digital_twin.modules.market_data.domain.market_hours import normalize_market_key

from digital_twin.infrastructure.mysql_operational_connection import MySQLOperationalConnection
from digital_twin.infrastructure.storage_values import json_value
from digital_twin.modules.instruments.contracts import instrument_profile_for_position, market_signal_profiles
from digital_twin.modules.market_data.domain.relative_market_returns import (
    clock, iso, reference_window, paired_return, paired_endpoint, prior_close_reference,
)


class MySQLRelativeMarketReturns(MySQLOperationalConnection):
    def __init__(self, settings, quote_history):
        super().__init__(settings)
        self.quote_history = quote_history

    def crypto_history(self, start, end, cutoff):
        # Revisions are the durable source of the central collector. The old
        # legacy CoinGecko price-history writer is not on that collection path.
        with self.raw_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT fetched_at,payload_json FROM external_fact_revision "
                    "FORCE INDEX(idx_external_fact_revision_subject) "
                    "WHERE subject_key='global' AND dataset_id='coingecko.market' "
                    "AND created_at >= %s AND created_at <= %s ORDER BY created_at LIMIT 128",
                    (iso(start), iso(min(end + timedelta(minutes=5), cutoff))),
                )
                rows = cursor.fetchall()
        facts = []
        for row in rows:
            payload = json_value(row["payload_json"], {})
            for item in (payload.get("cryptoMarkets") or {}).values():
                if str(item.get("provider") or "").lower() != "coingecko":
                    continue
                point_at = clock(item.get("lastUpdated"))
                fetched = clock(item.get("sourceFetchedAt") or item.get("fetchedAt"))
                capture = clock(row["fetched_at"])
                if not point_at or not fetched or not capture or not start <= point_at <= end or fetched != capture:
                    continue
                facts.append({"symbol": str(item.get("symbol") or "").upper(), "currency": "USD",
                              "dataQuality": "actual", "sourceAsOf": iso(point_at),
                              "sourceFetchedAt": iso(fetched), "currentPrice": item.get("price")})
        return facts

    def daily_reference(self, position, cutoff):
        observed = clock(position.source_as_of)
        if not observed or not position.price_change_usable:
            return {}
        session_start = observed.astimezone(market_timezone(position.market, position.currency)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        with self.raw_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT source_as_of,observed_at,current_price FROM market_time_series_observations "
                    "FORCE INDEX(PRIMARY) WHERE account_id='__market_data__' AND symbol=%s AND granularity='1d' "
                    "AND bucket_at < %s AND bucket_at >= %s AND observed_at <= %s "
                    "AND provider='toss-candles' AND data_quality='actual' ORDER BY bucket_at DESC LIMIT 1",
                    (position.symbol, iso(session_start), iso(session_start - timedelta(days=10)), iso(cutoff)),
                )
                row = cursor.fetchone()
        if not row:
            return {}
        return prior_close_reference(
            {"priceHistoryAdjustment": "provider-adjusted", "latestCandleAt": row["source_as_of"],
             "latestCandleClose": row["current_price"]},
            {"sourceAsOf": position.source_as_of, "currentPrice": position.current_price,
             "changeRate": position.change_rate}, position.market, position.currency)

    def prepare(self, account_id, positions, proxies, cutoff):
        now = clock(cutoff)
        if not now:
            return {}
        crypto = {symbol: quote for symbol, quote in proxies.items()
                  if quote.get("market") == "CRYPTO" and quote.get("judgementEvidenceUsable") is True
                  and clock(quote.get("sourceAsOf"))}
        if not crypto:
            return {}
        profiles = market_signal_profiles(self.runtime_settings)
        result, cached_revisions = {}, {}
        for position in positions:
            reference = (position.market_signal_coverage or {}).get("comparisonReference") or {}
            if (normalize_market_key(position.market) != "US" or position.currency != "USD" or position.freshness_status != "fresh"
                    or position.market_session in {"closed", "closed_exception"}):
                continue
            factors = set(instrument_profile_for_position(position, self.runtime_settings).sensitivities or {})
            related = {symbol: quote for symbol, quote in crypto.items()
                       if symbol != position.symbol and symbol in profiles and factors.intersection(profiles[symbol].sensitivities or {})}
            if not related:
                continue
            endpoints = {}
            for symbol, quote in related.items():
                proxy_at = clock(quote["sourceAsOf"])
                stock_at = clock(position.source_as_of)
                end_history = []
                if not stock_at or abs((stock_at - proxy_at).total_seconds()) > 60:
                    end_history = self.quote_history.load_paper_quote_window(
                        account_id, position.symbol, iso(proxy_at - timedelta(minutes=1)),
                        iso(min(now, proxy_at + timedelta(minutes=3))))
                if paired_endpoint(position, quote, end_history, cutoff):
                    endpoints[symbol] = (quote, end_history)
            if not endpoints:
                continue
            reference = reference or self.daily_reference(position, now)
            window = reference_window(reference, position.market, position.currency)
            if not window:
                continue
            start, end = window
            if window not in cached_revisions:
                cached_revisions[window] = self.crypto_history(start, end, now)
            history = cached_revisions[window]
            if not history:
                continue
            stock_history = self.quote_history.load_paper_quote_window(
                account_id, position.symbol, iso(start), iso(end + timedelta(minutes=3)))
            if not stock_history:
                continue
            for symbol, (quote, end_history) in endpoints.items():
                proof = paired_return(position, quote, reference, stock_history, history, end_history, cutoff)
                if proof:
                    result.setdefault(position.symbol, {})[symbol] = proof
        return result
