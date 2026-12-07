import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from digital_twin.modules.market_data.domain.external_signal_quality import attach_external_signal_quality, crypto_signal_freshness, evaluate_external_signal_quality
from digital_twin.modules.market_data.domain.event_types import MARKET_DATA_COLLECTED
from digital_twin.modules.reasoning.domain.event_types import ONTOLOGY_REASONING_REQUESTED
from digital_twin.modules.reasoning.domain.ontology_contracts import OntologyEntity, PortfolioOntology
from digital_twin.modules.reasoning.domain.ontology_external_abox import add_external_signal_concepts, external_quality_data_state, external_observation_profile
from digital_twin.modules.reasoning.domain.ontology_inference_materializer import observation_metadata
from digital_twin.modules.reasoning.domain.ontology_relation_facts import _external_quality_facts
from digital_twin.modules.portfolio.domain.portfolio import Position
from digital_twin.modules.market_data.application.market_data_collection_service import MarketDataCollectionRunner
from digital_twin.infrastructure.external_signal_utils import ExternalApiGuard, ExternalRateLimited
from digital_twin.infrastructure.external_signals import ExternalSignalProvider
from digital_twin.infrastructure.news_sources import NewsSourceGateway, default_text_fetcher, provider_empty_status
from digital_twin.infrastructure.admin_preview import configured_runtime_flags, public_runtime_settings
from digital_twin.infrastructure.settings import TEXT_SETTING_KEYS
from digital_twin.infrastructure.event_bus import EventBus


class RuntimeResilienceTests(unittest.TestCase):
    def _assert_crypto_threshold_event_keeps_coingecko_freshness_contract(self):
        now = datetime.now(timezone.utc)
        fetched_at = now.isoformat().replace("+00:00", "Z")
        source_as_of = (now - timedelta(minutes=12)).isoformat().replace("+00:00", "Z")
        graph = PortfolioOntology(
            "main",
            entities=[OntologyEntity(
                "portfolio:main",
                "Portfolio",
                "portfolio",
                {"ontologyBox": "ABox"},
            )],
        )
        signals = {
            "cryptoMarkets": {
                "ethereum": {
                    "symbol": "ETH",
                    "name": "Ethereum",
                    "price": 4_500,
                    "change24h": 1.2,
                    "change7d": 5.4,
                    "lastUpdated": source_as_of,
                    "fetchedAt": fetched_at,
                    "provider": "CoinGecko",
                },
            },
            "cryptoFetchedAt": fetched_at,
            "cryptoSourceAsOf": source_as_of,
            "cryptoFreshness": {
                "status": "fresh",
                "ageMinutes": 0,
                "maxAgeMinutes": 25,
                "fetchedAt": fetched_at,
                "sourceAsOf": source_as_of,
            },
        }

        add_external_signal_concepts(
            graph,
            "portfolio:main",
            signals,
            {"settings": {"dataFreshnessExternalCryptoMaxAgeMinutes": "25"}},
        )

        event = next(
            item
            for item in graph.entities
            if item.kind == "market-event"
            and item.properties.get("eventType") == "crypto-market-7d-up-watch"
        )
        self.assertEqual("crypto", event.properties["observationDomain"])
        self.assertEqual("fresh", event.properties["freshnessStatus"])
        self.assertEqual(25, event.properties["maxAgeMinutes"])
        self.assertEqual(fetched_at, event.properties["sourceFetchedAt"])

        evidence = observation_metadata(event.properties, event.properties["state"])
        self.assertEqual("fresh", evidence["freshnessStatus"])
        self.assertTrue(evidence["judgementEvidenceUsable"])

        item = signals["cryptoMarkets"]["ethereum"]
        cases = [
            ({"lastUpdated": ""}, "unknown"),
            ({"lastUpdated": "invalid"}, "unknown"),
            ({"lastUpdated": (now - timedelta(minutes=26)).isoformat()}, "stale"),
            ({"lastUpdated": (now + timedelta(minutes=1)).isoformat()}, "future"),
            ({"fetchedAt": (now - timedelta(minutes=1)).isoformat()}, "unknown"),
            ({"fetchedAt": ""}, "unknown"),
            ({"provider": "Other provider"}, "unknown"),
            ({"freshnessStatus": "partial"}, "partial"),
        ]
        for changes, expected in cases:
            with self.subTest(changes=changes):
                profile = external_observation_profile(signals, {**item, **changes}, "crypto", 25)
                self.assertEqual(expected, profile["freshnessStatus"])
                self.assertFalse(observation_metadata(profile, "watch")["judgementEvidenceUsable"])
        for status in ("stale", "partial", "unavailable"):
            limited = {**signals, "cryptoFreshness": {**signals["cryptoFreshness"], "status": status}}
            self.assertEqual(status, external_observation_profile(limited, item, "crypto", 25)["freshnessStatus"])
        self.assertEqual("unknown", external_observation_profile(signals, item, "macro")["freshnessStatus"])

    def test_market_data_event_waits_for_the_verified_monitor_snapshot_before_reasoning(self):
        events = EventBus()
        runner = MarketDataCollectionRunner(None, None, None, {}, None, event_publisher=events)

        published = runner.publish_collected_event({
            "savedCount": 1,
            "changedCount": 1,
            "symbols": ["000660"],
            "investmentReasoningScheduling": "verified-monitor-snapshot-barrier",
            "reasoningDispatch": "next-verified-monitor-snapshot",
        })

        self.assertTrue(published)
        self.assertEqual([MARKET_DATA_COLLECTED], [event.name for event in events.published])
        self.assertNotIn(ONTOLOGY_REASONING_REQUESTED, [event.name for event in events.published])

    def test_cache_only_reasoning_path_reuses_stale_external_signals_without_fetching(self):
        class MemoryCache:
            def __init__(self):
                self.payload = {}

            def load(self):
                return self.payload

            def replace(self, payload):
                self.payload = payload

        cache = MemoryCache()
        position = Position(symbol="AAPL", name="Apple", market="US", currency="USD")
        provider = ExternalSignalProvider(
            settings={"_externalSignalsCacheOnly": "1", "externalApiFetchIntervalMinutes": "10"},
            cache=cache,
        )
        cache_key = provider.cache_key_for_positions([position])
        cached_signals = {
            "fetchedAt": "2026-07-20T00:00:00Z",
            "equityQuotes": {"AAPL": {"price": 100}},
            "cryptoMarkets": {},
            "macro": {},
            "fxRates": {},
            "secFilings": {},
            "dartDisclosures": {},
            "newsHeadlines": {},
            "companyOverviews": {},
            "earningsReports": {},
            "yfinanceData": {},
            "researchEvidence": {},
            "statuses": [],
        }
        cache.replace(provider.next_cache_payload({}, cache_key, cached_signals))

        with patch.object(provider, "fetch_signals", side_effect=AssertionError("cache-only must not fetch")):
            result = provider.signals_for_positions([position])

        self.assertEqual("2026-07-20T00:00:00Z", result["fetchedAt"])
        self.assertEqual(100, result["equityQuotes"]["AAPL"]["price"])
        status = next(row for row in result["statuses"] if row["source"] == "External signal cache")
        self.assertTrue(status["cacheOnly"])
        self.assertTrue(status["deferred"])
        self.assertFalse(status["dataUsable"])

    def test_cache_only_reasoning_path_reports_missing_cache_without_fetching(self):
        class MemoryCache:
            @staticmethod
            def load():
                return {}

        position = Position(symbol="AAPL", name="Apple", market="US", currency="USD")
        provider = ExternalSignalProvider(
            settings={"_externalSignalsCacheOnly": "1"},
            cache=MemoryCache(),
        )

        with patch.object(provider, "fetch_signals", side_effect=AssertionError("cache-only must not fetch")):
            result = provider.signals_for_positions([position])

        status = next(row for row in result["statuses"] if row["source"] == "External signal cache")
        self.assertTrue(status["cacheOnly"])
        self.assertTrue(status["deferred"])
        self.assertFalse(status["dataUsable"])

    def test_realtime_evidence_keeps_stored_documents_without_ranking_research_cases(self):
        position = Position(symbol="AAPL", name="Apple", market="US", currency="USD")
        evidence = Mock(evidence_id="stored-document", kind="filing")
        evidence.to_dict.return_value = {"evidenceId": "stored-document"}
        store = Mock()
        store.latest.return_value = []
        store.question_documents.return_value = [evidence]
        provider = ExternalSignalProvider(settings={"_skipQuestionSourceRanking": "1"}, evidence_store=store, cache=object())
        signals = {}

        provider.attach_stored_research_evidence([position], signals)

        store.connect.assert_not_called()
        store.question_documents.assert_called_once_with(symbol="AAPL", limit=8, preferred_ids=[])
        self.assertEqual({"AAPL": [{"evidenceId": "stored-document"}]}, signals["researchEvidence"])

    def test_cached_external_snapshot_refreshes_only_coingecko_when_due(self):
        class MemoryCache:
            def __init__(self):
                self.payload = {}

            def load(self):
                return self.payload

            def replace(self, payload):
                self.payload = payload

        class EvidenceStore:
            def latest(self, **_kwargs):
                return []

        now = datetime.now(timezone.utc)
        now_text = now.isoformat().replace("+00:00", "Z")
        stale_crypto_text = (now.replace(second=0, microsecond=0) - timedelta(minutes=11)).isoformat().replace("+00:00", "Z")
        cache = MemoryCache()
        crypto_cache = MemoryCache()
        position = Position(symbol="AAPL", name="Apple", market="US", currency="USD")
        provider = ExternalSignalProvider(
            settings={
                "externalApiFetchIntervalMinutes": "30",
                "externalSignalCacheMaxAgeMinutes": "30",
                "externalCoinGeckoEnabled": "1",
                "externalCoinGeckoFetchIntervalMinutes": "10",
                "externalAlphaEnabled": "0",
                "externalFredEnabled": "0",
                "externalDartEnabled": "0",
                "externalSecEnabled": "0",
                "externalNewsEnabled": "0",
                "externalFxRateEnabled": "0",
                "externalYFinanceEnabled": "0",
                "externalApiRateLimitSeconds": "0",
                "externalApiRetryAttempts": "1",
            },
            cache=cache,
            crypto_cache=crypto_cache,
            evidence_store=EvidenceStore(),
            fetch_json=lambda *_args, **_kwargs: [{
                "id": "bitcoin",
                "symbol": "btc",
                "name": "Bitcoin",
                "current_price": 65000,
                "price_change_percentage_24h": -3.2,
                "price_change_percentage_7d_in_currency": -4.5,
                "last_updated": now_text,
            }],
            sleep=lambda _seconds: None,
        )
        cache_key = provider.cache_key_for_positions([position])
        cached_signals = {
            "fetchedAt": now_text,
            "cryptoFetchedAt": stale_crypto_text,
            "cryptoLastAttemptAt": stale_crypto_text,
            "equityQuotes": {},
            "cryptoMarkets": {"bitcoin": {"symbol": "BTC", "price": 60000, "fetchedAt": stale_crypto_text}},
            "macro": {},
            "fxRates": {},
            "secFilings": {},
            "dartDisclosures": {},
            "newsHeadlines": {},
            "companyOverviews": {},
            "earningsReports": {},
            "yfinanceData": {},
            "researchEvidence": {},
            "statuses": [{"source": "CoinGecko", "ok": False, "message": "old failure"}],
        }
        cache.replace(provider.next_cache_payload({}, cache_key, cached_signals, cache_scope="account-snapshot", subject_count=1))

        refreshed = provider.signals_for_positions([position], cache_scope="account-snapshot")
        stored = cache.load()["entries"][cache_key]["signals"]

        self.assertEqual(now_text, refreshed["fetchedAt"])
        self.assertEqual(65000, refreshed["cryptoMarkets"]["bitcoin"]["price"])
        self.assertEqual("fresh", refreshed["cryptoFreshness"]["status"])
        self.assertTrue(stored["cryptoFetchedAt"])
        self.assertEqual(65000, crypto_cache.load()["markets"]["bitcoin"]["price"])
        self.assertFalse(any(not item.get("ok") for item in stored["statuses"] if item.get("source") == "CoinGecko"))

    def test_cache_only_reasoning_recovers_crypto_from_an_unrelated_aggregate_key(self):
        class MemoryCache:
            def __init__(self, payload=None):
                self.payload = payload or {}

            def load(self):
                return self.payload

            def replace(self, payload):
                self.payload = payload

        class EvidenceStore:
            @staticmethod
            def latest(**_kwargs):
                return []

        now_text = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        aggregate = MemoryCache({
            "schemaVersion": 1,
            "entries": {
                "different-portfolio-key": {
                    "fetchedAt": now_text,
                    "cacheScope": "account-snapshot",
                    "signals": {
                        "fetchedAt": now_text,
                        "cryptoFetchedAt": now_text,
                        "cryptoLastAttemptAt": now_text,
                        "cryptoMarkets": {
                            "bitcoin": {
                                "provider": "CoinGecko",
                                "symbol": "BTC",
                                "price": 63811,
                                "lastUpdated": now_text,
                                "fetchedAt": now_text,
                            },
                        },
                        "statuses": [{"source": "CoinGecko", "ok": True, "dataUsable": True}],
                    },
                },
            },
        })
        dedicated = MemoryCache()
        provider = ExternalSignalProvider(
            settings={
                "_externalSignalsCacheOnly": "1",
                "externalCoinGeckoEnabled": "1",
                "dataFreshnessExternalCryptoMaxAgeMinutes": "25",
            },
            cache=aggregate,
            crypto_cache=dedicated,
            evidence_store=EvidenceStore(),
        )
        position = Position(symbol="AAPL", name="Apple", market="US", currency="USD")

        with patch.object(provider, "fetch_signals", side_effect=AssertionError("cache-only must not fetch")):
            result = provider.signals_for_positions([position], cache_scope="account-snapshot")

        self.assertEqual(63811, result["cryptoMarkets"]["bitcoin"]["price"])
        self.assertEqual("fresh", result["cryptoFreshness"]["status"])
        self.assertEqual("aggregate-migrated", result["cryptoFreshness"]["cacheState"])
        self.assertEqual(63811, dedicated.load()["markets"]["bitcoin"]["price"])
        self._assert_crypto_threshold_event_keeps_coingecko_freshness_contract()

    def test_fresh_dedicated_crypto_cache_prevents_duplicate_vendor_fetch(self):
        class MemoryCache:
            def __init__(self, payload=None):
                self.payload = payload or {}

            def load(self):
                return self.payload

            def replace(self, payload):
                self.payload = payload

        class EvidenceStore:
            @staticmethod
            def latest(**_kwargs):
                return []

            @staticmethod
            def upsert_many(_items):
                return None

        now_text = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        dedicated = MemoryCache({
            "schemaVersion": 1,
            "provider": "CoinGecko",
            "dataset": "coins/markets",
            "markets": {
                "bitcoin": {
                    "provider": "CoinGecko",
                    "symbol": "BTC",
                    "price": 64000,
                    "lastUpdated": now_text,
                    "fetchedAt": now_text,
                },
            },
            "fetchedAt": now_text,
            "lastAttemptAt": now_text,
            "sourceAsOf": now_text,
            "statusRows": [{"source": "CoinGecko", "ok": True, "dataUsable": True}],
        })
        aggregate = MemoryCache()
        settings = {
            "externalCoinGeckoEnabled": "1",
            "externalCoinGeckoFetchIntervalMinutes": "10",
            "externalAlphaEnabled": "0",
            "externalFredEnabled": "0",
            "externalDartEnabled": "0",
            "externalSecEnabled": "0",
            "externalNewsEnabled": "0",
            "externalFxRateEnabled": "0",
            "externalYFinanceEnabled": "0",
        }
        provider = ExternalSignalProvider(
            settings=settings,
            cache=aggregate,
            crypto_cache=dedicated,
            evidence_store=EvidenceStore(),
            fetch_json=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("fresh crypto must not refetch")),
        )

        result = provider.signals_for_positions([
            Position(symbol="AAPL", name="Apple", market="US", currency="USD"),
        ])

        self.assertEqual(64000, result["cryptoMarkets"]["bitcoin"]["price"])
        self.assertEqual("fresh", result["cryptoFreshness"]["status"])
        self.assertEqual("dedicated", result["cryptoFreshness"]["cacheState"])
        self.assertEqual(1, len(aggregate.load()["entries"]))

    def test_coingecko_failure_persists_attempt_and_preserves_last_good_market(self):
        class MemoryCache:
            def __init__(self, payload=None):
                self.payload = payload or {}

            def load(self):
                return self.payload

            def replace(self, payload):
                self.payload = payload

        class EvidenceStore:
            @staticmethod
            def latest(**_kwargs):
                return []

            @staticmethod
            def upsert_many(_items):
                return None

        stale_text = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat().replace("+00:00", "Z")
        dedicated = MemoryCache({
            "schemaVersion": 1,
            "provider": "CoinGecko",
            "dataset": "coins/markets",
            "markets": {
                "bitcoin": {
                    "provider": "CoinGecko",
                    "symbol": "BTC",
                    "price": 63000,
                    "lastUpdated": stale_text,
                    "fetchedAt": stale_text,
                },
            },
            "fetchedAt": stale_text,
            "lastAttemptAt": stale_text,
            "sourceAsOf": stale_text,
            "statusRows": [{"source": "CoinGecko", "ok": True, "dataUsable": True}],
        })
        provider = ExternalSignalProvider(
            settings={
                "externalCoinGeckoEnabled": "1",
                "externalCoinGeckoFetchIntervalMinutes": "10",
                "dataFreshnessExternalCryptoMaxAgeMinutes": "25",
                "externalApiRetryAttempts": "1",
                "externalApiRateLimitSeconds": "0",
                "externalAlphaEnabled": "0",
                "externalFredEnabled": "0",
                "externalDartEnabled": "0",
                "externalSecEnabled": "0",
                "externalNewsEnabled": "0",
                "externalFxRateEnabled": "0",
                "externalYFinanceEnabled": "0",
            },
            cache=MemoryCache(),
            crypto_cache=dedicated,
            evidence_store=EvidenceStore(),
            fetch_json=lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("simulated provider outage")),
            sleep=lambda _seconds: None,
        )

        result = provider.signals_for_positions([
            Position(symbol="AAPL", name="Apple", market="US", currency="USD"),
        ])
        stored = dedicated.load()

        self.assertEqual(63000, result["cryptoMarkets"]["bitcoin"]["price"])
        self.assertEqual("partial", result["cryptoFreshness"]["status"])
        self.assertNotEqual(stale_text, stored["lastAttemptAt"])
        self.assertEqual(63000, stored["markets"]["bitcoin"]["price"])
        self.assertFalse(stored["statusRows"][-1]["ok"])

    def test_market_data_external_refresh_is_summarized_without_exposing_payload(self):
        calls = []

        def refresh(positions):
            calls.extend(position.symbol for position in positions)
            return {
                "fetchedAt": "2026-07-27T00:00:00Z",
                "statuses": [
                    {"source": "provider-a", "ok": True},
                    {"source": "provider-b", "ok": False},
                    {"source": "provider-c", "ok": True, "deferred": True},
                ],
                "privatePayload": {"large": "not included"},
            }

        runner = MarketDataCollectionRunner(
            None,
            None,
            None,
            {},
            None,
            external_signal_refresher=refresh,
        )
        result = runner.refresh_external_signal_cache([
            Position(symbol="AAPL", name="Apple", market="NASDAQ", currency="USD"),
            Position(symbol="", name="", market="", currency=""),
        ])

        self.assertEqual(["AAPL"], calls)
        self.assertEqual("ok", result["status"])
        self.assertEqual(1, result["symbolCount"])
        self.assertEqual(3, result["providerStatusCount"])
        self.assertEqual(1, result["providerFailureCount"])
        self.assertEqual(1, result["providerDeferredCount"])
        self.assertNotIn("privatePayload", result)

    def test_alpha_daily_budget_defers_without_making_an_external_request(self):
        now = datetime(2026, 7, 23, 7, 0, tzinfo=timezone.utc)
        state = {
            "alpha-vantage:provider": {
                "dailyRequestDate": "2026-07-23",
                "dailyRequestCount": 20,
            }
        }
        guard = ExternalApiGuard(state, now=lambda: now)
        called = []

        with self.assertRaises(ExternalRateLimited):
            guard.call(
                "alpha-vantage:GLOBAL_QUOTE:AAPL",
                "Alpha Vantage GLOBAL_QUOTE:AAPL",
                lambda: called.append(True),
                attempts=1,
                rate_limit_seconds=0,
                failure_threshold=2,
                cooldown_minutes=30,
                shared_rate_limit_key="alpha-vantage:provider",
                shared_daily_request_budget=20,
                shared_quota_cooldown_minutes=1440,
            )

        self.assertEqual([], called)
        self.assertEqual("daily-budget", state["alpha-vantage:provider"]["quotaState"])

    def test_rate_limited_source_is_deferred_not_reported_as_connection_failure(self):
        provider = ExternalSignalProvider(settings={})
        signals = {
            "equityQuotes": {},
            "cryptoMarkets": {"bitcoin": {"price": 1}},
            "macro": {"series": {"DGS10": {"value": 4.5}}},
            "secFilings": {},
            "dartDisclosures": {},
            "newsHeadlines": {},
            "yfinanceData": {},
            "statuses": [],
        }
        provider.status_for_error(signals, "Alpha Vantage", "AAPL ", ExternalRateLimited("provider quota cooldown"))

        status = signals["statuses"][0]
        quality = evaluate_external_signal_quality(signals, settings={"alphaVantageApiKey": "configured"})
        alpha = next(row for row in quality["sourceCoverage"] if row["source"] == "Alpha Vantage")

        self.assertTrue(status["ok"])
        self.assertTrue(status["deferred"])
        self.assertFalse(status["dataUsable"])
        self.assertFalse(alpha["ok"])
        self.assertTrue(alpha["deferred"])
        self.assertEqual(0, quality["errorCount"])

    def test_sec_document_fetch_is_deferred_without_contact_email(self):
        document_calls = []

        def fetch_json(url, _headers=None):
            if "submissions" in url:
                return {
                    "name": "Strategy",
                    "filings": {"recent": {
                        "form": ["10-Q"],
                        "filingDate": ["2026-07-22"],
                        "reportDate": ["2026-06-30"],
                        "accessionNumber": ["0001050446-26-000001"],
                        "primaryDocument": ["report.htm"],
                    }},
                }
            if "companyfacts" in url:
                return {"entityName": "Strategy", "facts": {"us-gaap": {}}}
            raise AssertionError("unexpected SEC endpoint: " + url)

        provider = ExternalSignalProvider(
            settings={
                "externalSecEnabled": "1",
                "externalSecDocumentTextEnabled": "1",
                "externalSecMaxSymbols": "1",
                "externalApiRetryAttempts": "1",
                "externalApiRateLimitSeconds": "0",
            },
            fetch_json=fetch_json,
            fetch_text=lambda url, _headers=None: document_calls.append(url) or "<p>filing body</p>",
        )
        signals = {"secFilings": {}, "statuses": []}

        provider.add_sec_edgar(
            signals,
            [Position(symbol="MSTR", name="Strategy", market="US", currency="USD")],
        )

        filing = signals["secFilings"]["MSTR"]["latestFiling"]
        status = next(item for item in signals["statuses"] if item.get("configurationKey") == "externalSecContactEmail")
        self.assertEqual([], document_calls)
        self.assertEqual("deferred-contact", filing["documentTextQuality"])
        self.assertTrue(status["dataUsable"])
        self.assertTrue(status["deferred"])
        self.assertFalse(status["documentTextDataUsable"])

    def test_google_rss_resolution_budget_is_reported_without_a_false_body_failure(self):
        gateway = NewsSourceGateway(
            settings={"newsCollectionGoogleOriginalUrlMaxPerTarget": "0", "newsCollectionGoogleOriginalUrlMaxPerRun": "0"},
            fetch_text=lambda *_args, **_kwargs: "",
        )
        gateway.reset_provider_diagnostics()

        resolved = gateway.resolve_google_news_article_url("https://news.google.com/rss/articles/example?oc=5")

        self.assertEqual("", resolved)
        self.assertEqual(1, gateway._current_provider_diagnostics["googleOriginalUrlBudgetRejectedCount"])
        self.assertEqual(
            "article-original-url-budget-exhausted",
            provider_empty_status({**gateway._current_provider_diagnostics, "candidateCount": 1}),
        )


if __name__ == "__main__":
    unittest.main()
