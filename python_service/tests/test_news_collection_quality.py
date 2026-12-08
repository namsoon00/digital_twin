import io
import subprocess
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from digital_twin.modules.news_intelligence.application.news_ai_analysis_service import NewsAiAnalysisService
from digital_twin.modules.news_intelligence.application.news_analysis_enrichment_service import NewsAnalysisEnrichmentRunner
from digital_twin.modules.news_intelligence.application.news_collection_service import NewsCollectionRunner, parse_news_timestamp
from digital_twin.modules.news_intelligence.application.news_digest_service import NewsDigestEnqueuer
from digital_twin.modules.accounts.contracts import AccountConfig
from digital_twin.shared_kernel.events import DomainEvent
from digital_twin.platform.domain.data_pipeline_health import evaluate_news_collection_health
from digital_twin.modules.news_intelligence.domain.investment_research import NewsCollectionTarget, ResearchEvidence
from digital_twin.modules.news_intelligence.domain.investment_evidence_governance import article_claim_sentences
from digital_twin.modules.news_intelligence.domain.materiality import evidence_materiality
from digital_twin.modules.news_intelligence.domain.news_ai_analysis import NEWS_AI_ANALYSIS_VERSION, article_text_parts, local_news_ai_analysis, news_source_contract, apply_news_ai_analysis
from digital_twin.modules.news_intelligence.domain.news_analysis import article_analysis_facts, article_quality_gate
from digital_twin.modules.news_intelligence.domain.news_collection_quality import assess_news_collection_admission
from digital_twin.modules.decisions.domain.prompt_evidence_admission import assess_prompt_evidence
from digital_twin.modules.notifications.domain.sent_article_filter import (
    article_identity_keys,
    article_weak_identity_keys,
    collect_article_identity_keys_from_context,
)
from digital_twin.infrastructure.external_signal_utils import ExternalCircuitOpen
from digital_twin.infrastructure import news_sources
from digital_twin.infrastructure.news_sources import NewsSourceGateway, article_metadata_from_html, extract_article_text, news_article_identity_token
from digital_twin.modules.news_intelligence.domain.provenance import resolve_source_provenance
from digital_twin.modules.news_intelligence.domain.article_quality import inspect_article_body
from digital_twin.modules.news_intelligence.domain.eligibility import review_classification
from digital_twin.modules.news_intelligence.application.normalize_sources import normalize_evidence_sources


class NewsCollectionQualityTests(unittest.TestCase):
    def test_parallel_news_requests_share_the_remaining_collection_budget(self):
        gateway = NewsSourceGateway({
            "newsCollectionBoundedParallelEnabled": "1",
            "newsCollectionInternationalProviders": "google_rss_us,yahoo_finance,yahoo_search",
        })
        target = NewsCollectionTarget("AAPL", "Apple", "US", "USD", "technology")
        gateway.primary_minimum_items = lambda: 1
        with patch.object(gateway, "fetch_provider", return_value=[]) as fetch:
            _, statuses = gateway.collect_for_target(target, time_budget_seconds=0.0)
        fetch.assert_not_called()
        self.assertEqual(3, len(statuses))
        self.assertEqual({"time-budget-exhausted"}, {row["status"] for row in statuses})
        self.assertTrue(all(row["providerSuppressed"] for row in statuses))

    def test_parallel_feed_uses_its_remaining_time_for_network_io(self):
        gateway = NewsSourceGateway({
            "newsCollectionBoundedParallelEnabled": "1",
            "newsCollectionInternationalProviders": "google_rss_us,yahoo_finance",
        })
        target = NewsCollectionTarget("AAPL", "Apple", "US", "USD", "technology")
        with patch.object(news_sources, "default_text_fetcher", return_value="<rss><channel/></rss>") as fetch:
            _, statuses = gateway.collect_for_target(target, time_budget_seconds=2.0)
        self.assertEqual(2, fetch.call_count)
        self.assertTrue(all(0.0 < call.kwargs["timeout"] <= 2.0 for call in fetch.call_args_list))
        self.assertTrue(all(row.get("parallelBatch") for row in statuses))

    def test_news_response_cap_applies_without_curl(self):
        for limit in (3, 4):
            with self.subTest(limit=limit), patch.object(news_sources, "NEWS_RESPONSE_LIMIT_BYTES", limit):
                response = io.BytesIO(b"data")
                response.headers = SimpleNamespace(get_content_charset=lambda: "utf-8")
                with patch.object(news_sources, "curl_fetch_bytes", return_value=None), patch.object(
                    news_sources.urllib.request, "urlopen", return_value=response
                ):
                    if limit == 3:
                        with self.assertRaises(news_sources.NewsResponseTooLarge):
                            news_sources.default_text_fetcher("https://example.com/news")
                    else:
                        self.assertEqual("data", news_sources.default_text_fetcher("https://example.com/news"))

    def test_stalled_article_parse_is_terminated_in_a_provider_thread(self):
        gateway = NewsSourceGateway(fetch_text=lambda *_args: "<article>Example</article>")
        real_run = subprocess.run
        outcomes = []

        def run_stalled(_command, **options):
            self.assertEqual(0.2, options["timeout"])
            return real_run([sys.executable, "-c", "import time; time.sleep(30)"], **options)

        def collect_page():
            gateway.reset_provider_diagnostics()
            content = gateway.article_content_for_url("https://example.com/slow-page")
            outcomes.append((content, gateway.current_provider_diagnostics()["pageParseTimeoutCount"]))

        with patch.object(news_sources, "ARTICLE_PARSE_TIMEOUT_SECONDS", 0.2), patch.object(
            news_sources.subprocess, "run", side_effect=run_stalled
        ):
            thread = threading.Thread(target=collect_page, daemon=True)
            thread.start()
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(1, len(outcomes))
        self.assertEqual("", outcomes[0][0]["text"])
        self.assertEqual(1, outcomes[0][1])
        content = gateway.parse_news_page('<meta name="publisher" content="Working News">', "https://example.com")
        self.assertEqual("Working News", content["publisher"])

    def test_article_parse_budget_deferral_does_not_cache_a_failed_body(self):
        html = '<article><p>The company reported new results and published a detailed financial outlook.</p></article>'
        gateway = NewsSourceGateway(fetch_text=lambda *_args: html)
        gateway.reset_provider_diagnostics()
        url = "https://example.com/story"
        with patch.object(news_sources, "NEWS_PAGE_PARSE_BUDGET_SECONDS", 0):
            self.assertEqual("", gateway.article_content_for_url(url)["text"])
        self.assertEqual(1, gateway.current_provider_diagnostics()["pageParseDeferredCount"])
        self.assertIn("published a detailed financial outlook", gateway.article_content_for_url(url)["text"])

    def test_article_metadata_reads_reordered_attributes_and_decodes_entities(self):
        markup = (
            '<meta content="테스트 &amp; 뉴스" property="og:site_name" />'
            '<link href="/story?id=7&amp;edition=us" rel="alternate CANONICAL">'
        )
        self.assertEqual(
            {"canonicalUrl": "https://news.example/story?id=7&edition=us", "publisher": "테스트 & 뉴스"},
            article_metadata_from_html(markup, "https://news.example/feed"),
        )

    def test_article_metadata_uses_json_ld_when_tag_is_missing_required_attribute(self):
        markup = (
            '<link href="/print" rel="alternate"><link rel="canonical">'
            '<meta content="Article summary" name="description"><meta name="publisher">'
            '<script type="application/ld+json">'
            '{"@type":"NewsArticle","publisher":{"name":"Example News"},"mainEntityOfPage":{"@id":"/story"}}'
            '</script>'
        )
        self.assertEqual(
            {"canonicalUrl": "https://news.example/story", "publisher": "Example News"},
            article_metadata_from_html(markup, "https://news.example/feed"),
        )

    def test_newsview_span_body_excludes_surrounding_headlines(self):
        paragraphs = [
            "테스트전자는 신규 공장의 생산 일정을 발표하고 내년부터 제품을 공급한다고 설명했다.",
            "매출 전망은 120억원으로 제시했지만 원자재 가격 상승으로 수익성이 낮아질 수 있다고 덧붙였다.",
            "회사는 분기 실적 발표에서 투자 지출과 부문별 손익을 공개할 계획이라고 밝혔다.",
        ]
        markup = (
            '<h1>본문 밖 제목과 별도 기사 목록은 원문 근거로 사용할 수 없는 영역입니다.</h1>'
            '<div id="newsView" class="edit-txt"><figure><figcaption>과거 사진 설명입니다.</figcaption></figure>'
            '<span>' + '<br /><br />'.join(paragraphs) + '</span></div>'
            '<p>[ⓒ 테스트신문, 무단 전재 및 재배포 금지]</p>'
            '<li>다른회사는 새로운 전기차 공장을 짓고 대규모 투자를 준비하고 있다는 별도 기사</li>'
        )
        self.assertEqual(" ".join(paragraphs), extract_article_text(markup))

    def test_publisher_footer_stops_dom_and_structured_body_before_related_titles(self):
        body = "테스트전자는 실적 전망을 발표했다. 비용 증가 가능성과 추가 투자 계획도 함께 설명했다."
        footer = "[ⓒ 테스트신문, 무단 전재 및 재배포 금지]"
        tail = "다른회사의 신규 공장 착공과 전기차 출시 소식을 다루는 별도 기사의 제목"
        for markup in (
            '<p>' + body + '</p><p>' + footer + '</p><li>' + tail + '</li>',
            '<article><p>' + body + footer + tail + '</p></article>',
            '<script type="application/ld+json">' + news_sources.json.dumps(
                {"@type": "NewsArticle", "articleBody": body + footer + tail}
            ) + '</script>',
        ):
            with self.subTest(markup=markup[:40]):
                self.assertEqual(body, extract_article_text(markup))
                self.assertFalse(inspect_article_body(extract_article_text(markup)).passed)

    def test_stored_flattened_publisher_footer_is_rejected_without_rejecting_copyright_reporting(self):
        body = "테스트전자는 매출 증가를 발표했다. "
        contaminated = body + "[ⓒ 테스트신문, 무단 전재 및 재배포 금지] " + (
            "다른회사 신제품 출시와 신규 공장 투자에 관한 별도 제목 " * 8
        )
        quality = inspect_article_body(contaminated)
        self.assertFalse(quality.passed)
        self.assertIn("publisher-footer", quality.issues)
        self.assertTrue(inspect_article_body(
            "회사는 저작권 보호 사업을 확대한다고 밝혔다. 무단 전재를 방지하는 기술을 개발 중이다. "
            "새로운 서비스는 출판사와 작가가 사용하고 있으며 연간 이용료는 고객 규모에 따라 달라진다.",
            minimum_chars=80,
        ).passed)

    def test_source_repair_worker_respects_cooldown_then_publishes_corrected_analysis(self):
        evidence = self.evidence({
            "name": "Apple", "relationScope": "direct", "articleReadStatus": "body",
            "articleText": "Apple raised annual services revenue guidance after subscription sales improved. "
                           "Apple expects the new revenue guidance to include growth in subscriptions. "
                           "Apple will release audited revenue figures with the next quarterly results.",
            "articleFacts": {"bodyAvailable": True},
        })
        evidence.title = "Apple raises annual services revenue guidance"
        stored = [evidence]
        calls = []

        def analyze(_target, item):
            calls.append(item.evidence_id)
            ids = news_source_contract(item)["primaryEventCandidateIds"]
            return {
                "status": "ok", "readScope": "body", "sourceLanguage": "en",
                "translatedTitleKo": "애플, 연간 서비스 매출 전망 상향", "translationStatus": "complete",
                "summary": {"oneLineKo": "애플은 구독 판매 개선에 따라 연간 서비스 매출 전망을 상향했다.",
                            "briefKo": "애플은 구독 판매가 개선되면서 연간 서비스 매출 전망을 상향했다고 밝혔다."},
                "sourceGrounding": {"headlineStatus": "confirmed", "primaryEventSourceIds": ids,
                                    "summarySourceIds": ["wrong-article"] if len(calls) == 1 else ids},
            }

        def save(items):
            stored[:] = items
            return len(items)

        runner = NewsAnalysisEnrichmentRunner(
            SimpleNamespace(latest=lambda **_kwargs: stored, upsert_many=save),
            NewsAiAnalysisService(analyzer=SimpleNamespace(analyze=analyze)),
            {"newsAiAnalysisRetryMinutes": "30"},
        )
        runner.item_is_fresh = lambda _item: True
        runner.timeout_seconds = lambda: 0
        self.assertEqual(1, runner.run_once()["processedCount"])
        self.assertEqual("source-review", stored[0].raw_payload["aiAnalysis"]["status"])
        self.assertEqual(0, runner.run_once()["processedCount"])
        stored[0].raw_payload["aiAnalysis"]["lastExternalAttemptAt"] = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()
        self.assertEqual(1, runner.run_once()["processedCount"])
        self.assertEqual(2, len(calls))
        self.assertEqual("ready", stored[0].raw_payload["summaryQualityState"])
        self.assertEqual("ok", stored[0].raw_payload["aiAnalysis"]["status"])

    def test_exhausted_source_repair_waits_for_changed_source(self):
        evidence = self.evidence({"articleText": "Apple raised annual services revenue guidance.", "articleFacts": {"bodyAvailable": True}})
        for _ in range(3):
            evidence = apply_news_ai_analysis(evidence, {"status": "ok"})
        runner = NewsAnalysisEnrichmentRunner(None, object(), {
            "newsAiAnalysisWorkerBatchSize": "1",
            "newsAiAnalysisWorkerMaxBatchSize": "3",
            "newsAiAnalysisBacklogScaleThreshold": "6",
        })
        runner.item_is_fresh = lambda _item: True
        self.assertEqual(1, runner.effective_model_batch_size(5))
        self.assertEqual(3, runner.effective_model_batch_size(6))
        self.assertEqual(2, runner.effective_model_batch_size(99, requested_limit=2))
        self.assertEqual(7, runner.model_backlog_count(1, {"readyCounts": {"model": 7, "local": 20}}))
        status = runner._status_for_candidates([], {"readyCounts": {"model": 7}})
        self.assertEqual(7, status["modelBacklogCount"])
        self.assertEqual(3, status["effectiveBatchSize"])
        self.assertEqual("source-invalid", evidence.raw_payload["aiAnalysis"]["status"])
        self.assertFalse(runner.should_retry(evidence))
        evidence.raw_payload["articleText"] += " Apple also published a revised subscription outlook."
        self.assertTrue(runner.should_retry(evidence))

    def test_durable_analysis_queue_stops_with_a_specific_reason_at_attempt_limit(self):
        item = self.evidence({
            "relationScope": "direct",
            "articleReadStatus": "body",
            "articleText": "Apple changed annual services guidance after subscription demand improved. " * 8,
            "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
            "aiAnalysis": {"status": "deferred"},
        })
        item.published_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        item.observed_at = item.published_at
        revision = NewsAnalysisEnrichmentRunner.work_revision(item, "model")

        class EvidenceStore:
            def __init__(self):
                self.claimed = False
                self.finished = []

            def latest(self, **_kwargs):
                return [item]

            def enqueue_news_analysis_work(self, _jobs):
                return 1

            def claim_news_analysis_work(self, _worker, work_class, _limit, _lease):
                if work_class != "model" or self.claimed:
                    return []
                self.claimed = True
                return [{
                    "evidenceId": item.evidence_id,
                    "subjectRevision": revision,
                    "workClass": "model",
                    "attemptCount": 2,
                }]

            def finish_news_analysis_work(self, jobs, _worker, **kwargs):
                self.finished.append((list(jobs), dict(kwargs)))
                return len(list(jobs))

            def news_analysis_work_status(self):
                return {"readyCounts": {"model": 1}}

            def reconcile_news_analysis_work(self):
                return {"inactiveCompletedCount": 0, "attemptBudgetFailedCount": 0}

            def get(self, _evidence_id):
                return item

            def upsert_many(self, _items):
                return 1

        class AnalysisService:
            @staticmethod
            def analyze_evidence(_target, evidence, external_timeout_seconds=0):
                evidence.raw_payload = dict(evidence.raw_payload or {})
                evidence.raw_payload["aiAnalysis"] = {
                    "status": "fallback",
                    "reasoningLimitations": ["외부 분석 공급자가 응답하지 않았습니다."],
                }
                return evidence

        store = EvidenceStore()
        result = NewsAnalysisEnrichmentRunner(
            store,
            AnalysisService(),
            {"newsAiAnalysisMaxAttempts": "2"},
        ).run_once()

        self.assertEqual(1, result["queueFailedCount"])
        failed = [kwargs for _jobs, kwargs in store.finished if kwargs.get("terminal_state") == "failed"]
        self.assertEqual(1, len(failed))
        self.assertIn("analysis-status-fallback", failed[0]["error"])
        self.assertIn("응답하지 않았습니다", failed[0]["error"])

    def test_terminal_failed_revision_is_not_pending_until_the_source_changes(self):
        item = self.evidence({
            "relationScope": "direct",
            "articleReadStatus": "body",
            "articleText": "Apple changed annual services guidance after subscription demand improved. " * 8,
            "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
            "aiAnalysis": {"status": "fallback"},
        })
        revision = NewsAnalysisEnrichmentRunner.work_revision(item, "model")

        class EvidenceStore:
            def latest(self, **_kwargs):
                return [item]

            def news_analysis_work_items(self, _evidence_ids):
                return {item.evidence_id: {
                    "evidenceId": item.evidence_id,
                    "subjectRevision": revision,
                    "workClass": "model",
                    "workState": "failed",
                }}

        runner = NewsAnalysisEnrichmentRunner(EvidenceStore(), object(), {})
        runner.item_is_fresh = lambda _item: True

        self.assertEqual([], runner.candidates())
        self.assertEqual(1, runner._last_candidate_scan["terminalFailedCount"])
        self.assertEqual(0, runner._last_candidate_scan["actionableCount"])

        item.raw_payload["articleText"] += " Apple then published a corrected outlook."

        self.assertEqual([item.evidence_id], [row.evidence_id for row in runner.candidates()])
        self.assertEqual(0, runner._last_candidate_scan["terminalFailedCount"])
        self.assertEqual(1, runner._last_candidate_scan["actionableCount"])

    def test_recovered_disclosure_cannot_reenter_digest_from_legacy_event(self):
        enqueuer = NewsDigestEnqueuer(None, None, None)
        event = DomainEvent("research_evidence.collected", "NVDA", payload={"alertEligibleItems": [{
            "kind": "filing", "symbol": "NVDA", "title": "4", "payload": {"officialDocumentCollectionSource": "document-recovery"},
        }]})
        self.assertEqual(0, enqueuer.handle(event))
        self.assertEqual("historical-document-recovery", enqueuer.last_audit["reason"])

    def test_form4_message_distinguishes_receipt_without_invented_publication_clock(self):
        enqueuer = NewsDigestEnqueuer(None, None, None)
        item = {"kind": "filing", "symbol": "NVDA", "title": "4", "source": "SEC EDGAR", "publishedAt": "2026-09-11",
                "payload": {"accessionNumber": "0000000001-26-000005"}}
        text = enqueuer.message_text(AccountConfig.from_dict({"id": "test", "label": "test"}, {}), [item],
                                    DomainEvent("research_evidence.collected", "NVDA", payload={}, occurred_at="2026-09-14T00:00:00Z"))
        self.assertIn("Form 4 · 내부자 보유·거래 보고", text)
        self.assertIn("접수번호: 0000000001-26-000005", text)
        self.assertIn("2026-09-11 · 발표 시각 미제공", text)
        self.assertNotIn("09/11 09:00", text)
        self.assertNotIn("새 기사", text)

    def target(self):
        return NewsCollectionTarget("AAPL", "Apple", "NASDAQ", "USD", "Technology")

    def test_yahoo_search_uses_exchange_symbol_for_korean_stock(self):
        urls = []

        def fetch_json(url, _headers=None):
            urls.append(url)
            return {"news": []}

        gateway = NewsSourceGateway({}, fetch_json=fetch_json)

        evidence = gateway.fetch_yahoo_finance_search(
            NewsCollectionTarget("028260", "삼성물산", "KOSPI", "KRW", "복합기업"),
        )

        self.assertEqual([], evidence)
        self.assertEqual(1, len(urls))
        self.assertIn("q=028260.KS", urls[0])

    def test_news_digest_freshness_is_enforced_independently(self):
        enqueuer = NewsDigestEnqueuer(
            None,
            None,
            None,
            settings={"dataFreshnessEnabled": "0", "dataFreshnessNewsDigestMaxAgeMinutes": "240"},
        )
        item = {
            "kind": "news",
            "source": "Reuters",
            "publishedAt": "2026-08-28T00:00:00Z",
            "observedAt": "2026-08-28T00:05:00Z",
        }

        self.assertTrue(enqueuer.item_is_fresh_for_notification(item, datetime(2026, 8, 28, 3, 59, tzinfo=timezone.utc)))
        self.assertFalse(enqueuer.item_is_fresh_for_notification(item, datetime(2026, 8, 28, 4, 1, tzinfo=timezone.utc)))

    def test_news_digest_requires_current_completed_analysis(self):
        enqueuer = NewsDigestEnqueuer(None, None, None)
        item = {
            "kind": "news",
            "payload": {
                "articleAiAnalysisVersion": NEWS_AI_ANALYSIS_VERSION,
                "articleSummaryQuality": {"state": "ready"},
                "aiAnalysis": {
                    "version": NEWS_AI_ANALYSIS_VERSION,
                    "status": "ok",
                    "sourceTextHash": "source-hash",
                },
            },
        }

        self.assertTrue(enqueuer.item_analysis_is_current(item))
        item["_newsAiAnalysisCurrent"] = False
        self.assertFalse(enqueuer.item_analysis_is_current(item))
        state, reasons = review_classification({
            "articleFacts": {
                "bodyQualityIssues": [],
                "decisionInlineReasonKo": "제목과 본문이 서로 달라 인라인 알림으로 사용할 수 없다.",
            },
            "aiAnalysis": {
                "needsReview": True,
                "decisionInlineEligible": False,
                "reasoningLimitations": ["제목과 본문 간 사건 불일치"],
                "contrastSignals": [
                    "제목은 교육환경 개선이지만 본문은 자회사 나스닥 상장 추진을 다룸",
                ],
            },
        })
        self.assertEqual("content-invalid", state)
        self.assertIn("ai-detected-content-mismatch", reasons)

    def test_reference_prompt_does_not_require_direct_decision_inline_permission(self):
        payload = {
            "kind": "news",
            "publishedAt": "2026-08-28T00:00:00Z",
            "validationState": "ready",
            "dataState": "sufficient",
            "articleAiAnalysisVersion": NEWS_AI_ANALYSIS_VERSION,
            "articleSummaryQuality": {"state": "ready"},
            "evidenceGovernance": {"investmentJudgmentEligible": True},
            "newsEligibility": {"reasoningEligible": True, "alertEligible": True, "displayEligible": True},
            "aiAnalysis": {
                "version": NEWS_AI_ANALYSIS_VERSION,
                "status": "ok",
                "sourceTextHash": "source-hash",
                "decisionInlineEligible": False,
            },
        }

        admission = assess_prompt_evidence(payload, now="2026-08-28T01:00:00Z", directly_linked=True)

        self.assertTrue(admission.reference_eligible)
        self.assertTrue(admission.prompt_eligible)
        self.assertFalse(admission.decision_eligible)
        self.assertEqual("reference", admission.usage)

    def test_verified_article_quality_allows_reference_without_claim_corroboration(self):
        payload = {
            "kind": "news",
            "publishedAt": "2026-08-28T00:00:00Z",
            "validationState": "ready",
            "dataState": "sufficient",
            "articleAiAnalysisVersion": NEWS_AI_ANALYSIS_VERSION,
            "articleSummaryQuality": {"state": "ready"},
            "evidenceGovernance": {"investmentJudgmentEligible": False},
            "newsEligibility": {"reasoningEligible": False, "alertEligible": True, "displayEligible": True},
            "aiAnalysis": {
                "version": NEWS_AI_ANALYSIS_VERSION,
                "status": "ok",
                "sourceTextHash": "source-hash",
                "decisionInlineEligible": False,
            },
        }

        admission = assess_prompt_evidence(payload, now="2026-08-28T01:00:00Z", directly_linked=True)

        self.assertTrue(admission.reference_eligible)
        self.assertTrue(admission.prompt_eligible)
        self.assertFalse(admission.decision_eligible)
        self.assertIn("news-reference-only-unverified", admission.reason_codes)

    def test_claim_extraction_drops_unrelated_article_tail(self):
        target = NewsCollectionTarget("000660", "SK하이닉스", "KOSPI", "KRW", "반도체")
        evidence = ResearchEvidence(
            "research:000660:news:claim-filter",
            "000660",
            "news",
            "YTN",
            "SK하이닉스가 차세대 메모리 투자를 확대한다",
            "",
            "https://example.test/skhynix",
            "2026-09-10T00:00:00Z",
            "support",
            published_at="2026-09-10T00:00:00Z",
            raw_payload={
                "articleText": (
                    "SK하이닉스는 차세대 메모리 생산 투자를 확대한다고 밝혔습니다. "
                    "SK하이닉스의 신규 생산라인은 내년 가동될 예정입니다. "
                    "트럼프 대통령은 이란 정책에 관한 별도 성명을 발표했습니다."
                ),
            },
        )

        claims = article_claim_sentences(evidence, target)

        self.assertEqual(2, len(claims))
        self.assertTrue(all("SK하이닉스" in claim for claim in claims))
        self.assertTrue(all("트럼프" not in claim for claim in claims))

    def test_body_at_storage_cap_is_not_treated_as_complete(self):
        quality = inspect_article_body("A" * 5000)

        self.assertFalse(quality.passed)
        self.assertIn("body-truncated-at-cap", quality.issues)
        contaminated = inspect_article_body(
            "Google 검색에서 한국경제 기사를 더 자주 볼 수 있습니다. AI 채용이 늘고 있다... "
            "[단독] LG전자 자회사 베어로보틱스, 나스닥 상장 도전... "
            "LG전자 로봇 관절 액추에이터 공급 추진... 집 뒷마당에서 잭팟... "
            "강남 아파트 집주인이 돌변한 이유...",
            minimum_chars=120,
            target_terms=["LG전자"],
        )
        self.assertFalse(contaminated.passed)
        self.assertIn("publisher-navigation", contaminated.issues)
        self.assertIn("headline-list-contamination", contaminated.issues)
        item = self.evidence({
            "relationScope": "direct",
            "articleText": "Apple changed its annual revenue guidance. " * 8,
            "aiAnalysis": {"status": "deferred"},
        })
        current = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        item.published_at = current
        item.observed_at = current

        class EvidenceStore:
            def latest(self, **_kwargs):
                return [item]

            def news_analysis_work_status(self):
                return {"durable": True, "states": []}

            def news_analysis_work_items(self, _evidence_ids):
                return {}

        result = NewsAnalysisEnrichmentRunner(
            EvidenceStore(),
            analysis_service=object(),
            settings={},
            storage_guard=lambda: {
                "nonEssentialWritesAllowed": False,
                "mysqlCapacityStage": "core-only",
            },
        ).run_once()
        self.assertEqual("blocked-capacity", result["status"])
        self.assertEqual(1, result["pendingCount"])
        self.assertEqual(1, result["queueIntegrity"]["missingWorkCount"])
        self.assertTrue(result["actionRequired"])

    def evidence(self, payload=None):
        return ResearchEvidence(
            "research:AAPL:news:quality-test",
            "AAPL",
            "news",
            "Reuters",
            "Apple reports a services update",
            "Apple services update",
            "https://example.test/apple-services",
            "2026-07-24T00:00:00Z",
            "context",
            published_at="2026-07-24T00:00:00Z",
            raw_payload=payload or {
                "relationScope": "direct",
                "articleReadStatus": "body",
                "articleText": "Apple reported that services revenue improved with a clearer outlook for the next quarter. " * 8,
                "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
            },
        )

    def test_generic_takeaway_is_diagnostic_and_cannot_suppress_another_article(self):
        generic_takeaway = "실적과 이익 전망 변화가 핵심"
        first = {
            "kind": "news",
            "evidenceId": "research:AAPL:news:first",
            "title": "Apple raises annual services revenue guidance",
            "url": "https://example.test/apple-guidance",
            "articleFacts": {"eventTakeaway": generic_takeaway},
        }
        second = {
            "kind": "news",
            "evidenceId": "research:TSLA:news:second",
            "title": "Tesla reports quarterly vehicle deliveries",
            "url": "https://example.test/tesla-deliveries",
            "articleFacts": {"eventTakeaway": generic_takeaway},
        }

        self.assertFalse(article_identity_keys(first).intersection(article_identity_keys(second)))
        self.assertTrue(article_weak_identity_keys(first).intersection(article_weak_identity_keys(second)))

    def test_exact_url_still_suppresses_a_syndicated_duplicate(self):
        first = {
            "kind": "news",
            "evidenceId": "research:AAPL:news:first",
            "title": "Apple raises annual services revenue guidance",
            "url": "https://example.test/apple-guidance?utm_source=feed",
        }
        second = {
            "kind": "news",
            "evidenceId": "research:AAPL:news:second",
            "title": "Apple lifts its annual services outlook",
            "url": "https://example.test/apple-guidance",
        }

        self.assertTrue(article_identity_keys(first).intersection(article_identity_keys(second)))

    def test_official_identity_uses_accession_not_common_form_or_legacy_cluster(self):
        first = {"kind": "filing", "symbol": "NVDA", "title": "4", "publishedAt": "2026-09-14",
                 "storyClusterId": "story:legacy-title-cluster", "payload": {"accessionNumber": "0000000001-26-000001"}}
        second = {**first, "payload": {"accessionNumber": "0000000001-26-000002"}}
        self.assertFalse(article_identity_keys(first).intersection(article_identity_keys(second)))
        duplicate = {"kind": "filing", "symbol": "NVDA", "title": "Amended rendering",
                     "url": "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/xslF345X06/report.xml"}
        self.assertTrue(article_identity_keys(first).intersection(article_identity_keys(duplicate)))
        dart = {"kind": "disclosure", "symbol": "005930", "title": "Disclosure", "payload": {"receiptNo": "20260914000001"}}
        dart_copy = {"kind": "disclosure", "symbol": "005930", "title": "Other rendering", "url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260914000001"}
        self.assertTrue(article_identity_keys(dart).intersection(article_identity_keys(dart_copy)))
        self.assertFalse(article_identity_keys({"kind": "filing", "symbol": "NVDA", "title": "4"}))

    def test_canonical_publisher_does_not_inherit_yahoo_search_identity(self):
        provenance = resolve_source_provenance(
            {"articlePublisher": "Yahoo Finance"},
            source="Stocktwits",
            provider="Yahoo Finance Search",
            url="https://stocktwits.com/news-articles/markets/equity/nvidia-update/example",
            published_at="2026-08-27T09:00:00Z",
            summary="Nvidia announced a material corporate update with transaction terms.",
        )

        self.assertEqual("Stocktwits", provenance.identity.publisher)
        self.assertEqual("stocktwits.com", provenance.identity.publisher_domain)
        self.assertEqual("limited", provenance.identity.source_trust_state)
        self.assertEqual("Yahoo Finance Search", provenance.identity.distribution_channel)
        self.assertTrue(provenance.provenance_complete)

    def test_registered_canonical_host_overrides_mismatched_feed_publisher(self):
        provenance = resolve_source_provenance(
            {},
            source="Yahoo Finance",
            provider="Yahoo Finance Search",
            url="https://marketbeat.com/stocks/NASDAQ/NVDA/earnings/",
            published_at="2026-08-27T09:00:00Z",
            summary="Nvidia published quarterly results and guidance.",
        )

        self.assertEqual("MarketBeat", provenance.identity.publisher)
        self.assertEqual("marketbeat.com", provenance.identity.publisher_domain)
        self.assertIn("declared-publisher-domain-mismatch", provenance.reason_codes)
        self.assertTrue(provenance.provenance_complete)

    def test_declared_editorial_publisher_is_separate_from_distribution_host(self):
        provenance = resolve_source_provenance(
            {},
            source="Reuters",
            provider="Yahoo Finance RSS",
            url="https://finance.yahoo.com/news/nvidia-update-120000001.html",
            published_at="2026-08-27T09:00:00Z",
            summary="Nvidia announced a material corporate update with transaction terms.",
        ).to_dict()

        self.assertEqual("Yahoo Finance", provenance["originalPublisher"]["name"])
        self.assertEqual("Reuters", provenance["attributedPublisher"])
        self.assertEqual("Yahoo Finance RSS", provenance["distributionChannel"])
        self.assertIn("declared-publisher-domain-mismatch", provenance["reasonCodes"])

    def test_exact_headline_duplicates_choose_the_higher_quality_representative(self):
        title = "Apple launches a new enterprise AI service"
        weak = self.evidence({
            "articleText": "Apple launches a new enterprise AI service. " * 8,
            "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": False},
            "articleSummaryQuality": {"state": "needs-review"},
        })
        weak.evidence_id = "research:AAPL:news:weak"
        weak.title = title
        weak.url = "https://example.test/weak"
        strong = self.evidence({
            "articleText": "Apple launches a new enterprise AI service for corporate customers. " * 8,
            "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
            "articleSummaryQuality": {"state": "ready"},
            "aiAnalysis": {"status": "ok"},
        })
        strong.evidence_id = "research:AAPL:news:strong"
        strong.title = title
        strong.url = "https://example.test/strong"

        normalized = normalize_evidence_sources([weak, strong])
        by_id = {item.evidence_id: item.raw_payload for item in normalized}

        self.assertEqual("original", by_id[strong.evidence_id]["evidenceRelationship"])
        self.assertEqual("syndicated-copy", by_id[weak.evidence_id]["evidenceRelationship"])
        self.assertEqual(strong.evidence_id, by_id[weak.evidence_id]["syndicationRootEvidenceId"])

    def test_same_symbol_earnings_articles_share_a_bounded_event_identity(self):
        first = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "earnings",
            "publishedAt": "2026-08-26T21:00:00Z",
            "evidenceId": "research:NVDA:news:first",
            "title": "Nvidia Q2 2026 earnings beat expectations",
            "url": "https://example.test/nvidia-earnings",
        }
        follow_up = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "earnings",
            "publishedAt": "2026-08-27T09:00:00Z",
            "evidenceId": "research:NVDA:news:follow-up",
            "title": "Wall Street reviews Nvidia Q2 2026 revenue outlook",
            "url": "https://example.test/nvidia-outlook",
        }
        unrelated = {
            **follow_up,
            "symbol": "AMD",
            "evidenceId": "research:AMD:news:earnings",
            "url": "https://example.test/amd-earnings",
        }

        self.assertTrue(article_identity_keys(first).intersection(article_identity_keys(follow_up)))
        self.assertFalse(article_identity_keys(first).intersection(article_identity_keys(unrelated)))

    def test_earnings_event_identity_does_not_span_an_unbounded_date_range(self):
        first = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "earnings",
            "publishedAt": "2026-08-20T21:00:00Z",
            "evidenceId": "research:NVDA:news:first",
            "title": "Nvidia quarterly earnings beat expectations",
            "url": "https://example.test/nvidia-earnings",
        }
        later = {
            **first,
            "publishedAt": "2026-08-24T09:00:00Z",
            "evidenceId": "research:NVDA:news:later",
            "title": "Nvidia updates its quarterly earnings outlook",
            "url": "https://example.test/nvidia-later",
        }

        self.assertFalse(article_identity_keys(first).intersection(article_identity_keys(later)))

    def test_acquisition_headline_cannot_inherit_an_earnings_episode_identity(self):
        earnings = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "earnings",
            "publishedAt": "2026-08-27T09:00:00Z",
            "evidenceId": "research:NVDA:news:earnings",
            "title": "Nvidia reports Q2 2026 earnings and revenue growth",
            "url": "https://example.test/nvidia-earnings",
        }
        acquisition = {
            "kind": "news",
            "symbol": "NVDA",
            # This reproduces the stale classifier value found in production.
            "eventType": "earnings",
            "publishedAt": "2026-08-27T10:00:00Z",
            "evidenceId": "research:NVDA:news:hugging-face",
            "title": "Nvidia Is Buying Hugging Face for $12.9 Billion",
            "url": "https://example.test/nvidia-hugging-face",
        }

        self.assertFalse(article_identity_keys(earnings).intersection(article_identity_keys(acquisition)))

    def test_guidance_from_same_release_shares_the_earnings_episode(self):
        earnings = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "earnings",
            "publishedAt": "2026-08-27T09:00:00Z",
            "evidenceId": "research:NVDA:news:earnings",
            "title": "Nvidia reports Q2 2026 earnings and revenue growth",
            "url": "https://example.test/nvidia-earnings",
        }
        guidance = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "guidance",
            "publishedAt": "2026-08-27T10:00:00Z",
            "evidenceId": "research:NVDA:news:guidance",
            "title": "Nvidia Q2 2026 revenue forecast rises after quarterly results",
            "url": "https://example.test/nvidia-guidance",
        }

        self.assertTrue(article_identity_keys(earnings).intersection(article_identity_keys(guidance)))

    def test_earnings_without_a_reporting_period_do_not_share_an_episode(self):
        first = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "earnings",
            "publishedAt": "2026-08-27T09:00:00Z",
            "evidenceId": "research:NVDA:news:earnings-no-period",
            "title": "Nvidia quarterly earnings beat expectations",
            "url": "https://example.test/nvidia-earnings-no-period",
        }
        market_commentary = {
            **first,
            "publishedAt": "2026-08-27T10:00:00Z",
            "evidenceId": "research:NVDA:news:commentary-no-period",
            "title": "Wall Street discusses Nvidia revenue outlook",
            "url": "https://example.test/nvidia-commentary-no-period",
        }

        self.assertFalse(article_identity_keys(first).intersection(article_identity_keys(market_commentary)))

    def test_period_bounded_earnings_cannot_merge_with_unbounded_followup_by_tokens(self):
        bounded = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "earnings",
            "publishedAt": "2026-08-27T09:00:00Z",
            "evidenceId": "research:NVDA:news:q2-results",
            "title": "Nvidia Q2 2026 earnings revenue and profit beat estimates",
            "url": "https://example.test/nvidia-q2-results",
        }
        unbounded = {
            **bounded,
            "publishedAt": "2026-08-27T10:00:00Z",
            "evidenceId": "research:NVDA:news:general-results",
            "title": "Nvidia earnings revenue and profit beat analyst estimates",
            "url": "https://example.test/nvidia-general-results",
        }

        self.assertFalse(article_identity_keys(bounded).intersection(article_identity_keys(unbounded)))

    def test_earnings_preview_does_not_suppress_the_actual_release(self):
        preview = {
            "kind": "news",
            "symbol": "NVDA",
            "eventType": "earnings",
            "publishedAt": "2026-08-26T09:00:00Z",
            "evidenceId": "research:NVDA:news:preview",
            "title": "What to expect ahead of Nvidia Q2 2026 earnings",
            "url": "https://example.test/nvidia-preview",
        }
        release = {
            **preview,
            "publishedAt": "2026-08-27T09:00:00Z",
            "evidenceId": "research:NVDA:news:release",
            "title": "Nvidia reports Q2 2026 earnings and raises guidance",
            "url": "https://example.test/nvidia-release",
        }

        self.assertFalse(article_identity_keys(preview).intersection(article_identity_keys(release)))

    def test_legacy_weak_precomputed_keys_are_ignored_when_rebuilding_delivery_history(self):
        context = {
            "newsDigest": {
                "eventKind": "news",
                "primaryEvidenceId": "research:AAPL:news:first",
                "primaryUrl": "https://example.test/apple-guidance",
                "primaryTitle": "Apple raises annual services revenue guidance",
                "articleKeys": [
                    "takeaway:757b07881d88148b00bb",
                    "title:0123456789abcdef0123",
                    "url:abcdef0123456789abcd",
                ],
            }
        }

        keys = collect_article_identity_keys_from_context(context)

        self.assertNotIn("takeaway:757b07881d88148b00bb", keys)
        self.assertNotIn("title:0123456789abcdef0123", keys)
        self.assertIn("url:abcdef0123456789abcd", keys)

    def test_analysis_work_revision_depends_on_source_not_provisional_ai_state(self):
        initial = self.evidence({
            "relationScope": "direct",
            "articleText": "Apple raised annual services revenue guidance. " * 8,
            "aiAnalysis": {"status": "deferred"},
        })
        replayed = self.evidence({
            "relationScope": "direct",
            "articleText": "Apple raised annual services revenue guidance. " * 8,
            "aiAnalysis": {"status": "local", "lastExternalAttemptAt": "2026-08-28T00:00:00Z"},
        })

        self.assertEqual(
            NewsAnalysisEnrichmentRunner.work_revision(initial, "model"),
            NewsAnalysisEnrichmentRunner.work_revision(replayed, "model"),
        )

    def test_digest_replay_rejects_a_different_current_source_revision(self):
        current = self.evidence({
            "articleSourceRevision": "news-source:current",
            "articleText": "Apple published corrected annual guidance. " * 8,
        })
        repository = SimpleNamespace(get=lambda _evidence_id: current)
        enqueuer = NewsDigestEnqueuer(None, None, None, evidence_repository=repository)

        hydrated = enqueuer.hydrate_canonical_items([{
            "kind": "news",
            "evidenceId": current.evidence_id,
            "articleSourceRevision": "news-source:previous",
        }])

        self.assertEqual([], hydrated)

    def test_digest_replay_requires_an_exact_enrichment_snapshot_when_revision_bound(self):
        current = self.evidence({
            "articleSourceRevision": "news-source:current",
            "articleEnrichmentRevision": "news-enrichment:current",
            "articleText": "Apple published corrected annual guidance. " * 8,
        })
        repository = SimpleNamespace(get=lambda _evidence_id: current)
        enqueuer = NewsDigestEnqueuer(None, None, None, evidence_repository=repository)

        hydrated = enqueuer.hydrate_canonical_items([{
            "kind": "news",
            "evidenceId": current.evidence_id,
            "articleSourceRevision": "news-source:current",
            "articleEnrichmentRevision": "news-enrichment:previous",
        }])

        self.assertEqual([], hydrated)

    def test_article_body_cache_reuses_content_without_spending_run_budget(self):
        calls = []
        html = "<html><body><article><p>Apple reported improved services revenue and a detailed outlook.</p></article></body></html>"
        gateway = NewsSourceGateway(
            {"newsCollectionArticleBodyMaxPerRun": "1"},
            fetch_text=lambda url, _headers=None: calls.append(url) or html,
        )

        first = gateway.article_content_for_url("https://example.test/story?utm_source=rss")
        second = gateway.article_content_for_url("https://example.test/story")

        self.assertEqual(first, second)
        self.assertEqual(1, len(calls))
        self.assertEqual(1, gateway._article_body_fetches_used)

    def test_compact_gdelt_timestamp_is_normalized_and_rejected_when_stale(self):
        parsed = parse_news_timestamp("20260719T091519")
        stale = self.evidence()
        stale.published_at = "20260719T091519"
        stale.observed_at = "20260719T091519"
        runner = NewsCollectionRunner(
            account_repository=SimpleNamespace(load=lambda: []),
            monitor_store=SimpleNamespace(previous={}),
            symbol_store=SimpleNamespace(),
            evidence_store=SimpleNamespace(),
            gateway=SimpleNamespace(providers=lambda: []),
            settings={"newsEvidenceMaxAgeMinutes": "4320"},
        )

        fresh, rejected = runner.fresh_news_items([stale])

        self.assertEqual("2026-07-19T09:15:19+00:00", parsed.isoformat())
        self.assertEqual([], fresh)
        self.assertEqual([stale], rejected)

    def test_feed_only_related_product_from_unknown_source_is_rejected(self):
        target = NewsCollectionTarget("MSTR", "Strategy", "NASDAQ", "USD", "Digital Assets")
        gateway = NewsSourceGateway({
            "newsCollectionArticleBodyMaxPerTarget": "0",
            "newsCollectionArticleBodyMaxPerRun": "0",
        })
        gateway.reset_provider_diagnostics()

        evidence = gateway.news_evidence_from_article(
            target,
            "GDELT",
            "unknown-finance-blog.test",
            "MSTY Covered-Call ETF Hits Record Monthly Distribution",
            "The ETF owns MSTR-linked exposure and reacts to Strategy share volatility.",
            "https://unknown-finance-blog.test/msty-distribution",
            "2026-08-04T05:00:00Z",
        )

        self.assertIsNone(evidence)
        self.assertEqual(1, gateway._current_provider_diagnostics["feedOnlyQualityRejectedCount"])

    def test_google_feed_ranks_direct_material_story_before_resolution_budget(self):
        xml = """<rss><channel>
        <item><title>Technology ETFs rise as AI stocks gain</title><link>https://news.google.com/rss/articles/context</link><pubDate>Tue, 04 Aug 2026 05:00:00 GMT</pubDate><source>Unknown Blog</source><description>Technology market update</description></item>
        <item><title>Apple reports third-quarter revenue and raises guidance</title><link>https://news.google.com/rss/articles/direct</link><pubDate>Tue, 04 Aug 2026 05:10:00 GMT</pubDate><source>Reuters</source><description>Apple reported revenue and raised guidance.</description></item>
        </channel></rss>"""
        resolved = []
        gateway = NewsSourceGateway(
            {
                "newsCollectionGoogleOriginalUrlMaxPerTarget": "1",
                "newsCollectionGoogleOriginalUrlMaxPerRun": "1",
                "newsCollectionArticleBodyMinimumChars": "80",
                "newsCollectionLookbackMinutes": "1440",
            },
            fetch_text=lambda _url, _headers=None: xml,
            now_provider=lambda: datetime(2026, 8, 4, 5, 20, tzinfo=timezone.utc),
        )

        def resolve(url):
            resolved.append(url)
            gateway._google_original_url_fetches_for_target += 1
            gateway._google_original_url_fetches_used += 1
            return "https://reuters.example.test/apple-results"

        gateway.resolve_google_news_article_url = resolve
        gateway.article_content_for_url = lambda url: {
            "text": "Apple reported third-quarter revenue and raised its full-year guidance after services growth. " * 8,
            "canonicalUrl": url,
            "publisher": "Reuters",
        }
        gateway.reset_provider_diagnostics()

        evidence = gateway.fetch_google_news_rss(self.target(), "US")

        self.assertEqual(["Apple reports third-quarter revenue and raises guidance"], [item.title for item in evidence])
        self.assertEqual(["https://news.google.com/rss/articles/direct"], resolved)
        self.assertEqual(1, gateway._current_provider_diagnostics["googleOriginalUrlDeferredCandidateCount"])
        self.assertEqual(0, gateway._current_provider_diagnostics["googleOriginalUrlBudgetRejectedCount"])

    def test_duplicate_cleanup_keeps_the_stable_canonical_identity(self):
        canonical_url = "https://example.test/apple-results"
        stable_id = "research:AAPL:news:" + news_article_identity_token("Google News US", "ignored", canonical_url)
        stable = self.evidence()
        stable.evidence_id = stable_id
        stable.url = canonical_url
        legacy = self.evidence()
        legacy.evidence_id = "research:AAPL:news:legacy-title-key"
        legacy.url = canonical_url + "?utm_source=rss"

        class Store:
            def __init__(self):
                self.deleted = []

            def latest(self, **_kwargs):
                return [legacy, stable]

            def delete(self, evidence_id):
                self.deleted.append(evidence_id)
                return True

        store = Store()
        runner = NewsCollectionRunner(
            account_repository=SimpleNamespace(load=lambda: []),
            monitor_store=SimpleNamespace(previous={}),
            symbol_store=SimpleNamespace(),
            evidence_store=store,
            gateway=SimpleNamespace(providers=lambda: []),
            settings={"newsEvidenceCleanupEnabled": "1"},
        )

        result = runner.delete_duplicate_news()

        self.assertEqual(1, result["deleted"])
        self.assertEqual([legacy.evidence_id], store.deleted)

    def test_runner_starts_a_fresh_budget_window_for_long_lived_collaborators(self):
        gateway = SimpleNamespace(begin_calls=0, providers=lambda: [])
        analyzer = SimpleNamespace(begin_calls=0)

        def begin_gateway():
            gateway.begin_calls += 1
            return {"articleBodyFetchesUsed": 0}

        def begin_analyzer():
            analyzer.begin_calls += 1
            return {"externalAnalysisUsed": 0}

        gateway.begin_run = begin_gateway
        analyzer.begin_run = begin_analyzer
        runner = NewsCollectionRunner(
            account_repository=SimpleNamespace(load=lambda: []),
            monitor_store=SimpleNamespace(previous={}),
            symbol_store=SimpleNamespace(),
            evidence_store=SimpleNamespace(),
            gateway=gateway,
            article_analysis_service=analyzer,
            settings={"newsEvidenceCleanupEnabled": "0"},
        )

        result = runner.run_once(force=True)

        self.assertEqual("noTargets", result["status"])
        self.assertEqual(1, gateway.begin_calls)
        self.assertEqual(1, analyzer.begin_calls)

    def test_json_ld_body_and_reporter_text_are_preserved(self):
        article_body = (
            "Apple announced a services update with expanded subscription features and revised operating targets. "
            "홍길동 기자는 회사가 다음 분기 매출과 마진 전망을 함께 제시했다고 전했다. "
            "The company said that customer retention and recurring revenue remain central to its outlook. "
            "Investors will review the next earnings release for confirmation of the stated targets."
        ) * 5
        html = (
            "<html><head><script type=\"application/ld+json\">"
            '{"@context":"https://schema.org","@type":"NewsArticle","articleBody":"'
            + article_body.replace('"', '\\"')
            + '"}</script></head><body><p>Navigation item</p></body></html>'
        )

        extracted = extract_article_text(html)

        self.assertIn("홍길동 기자", extracted)
        self.assertIn("customer retention", extracted)
        self.assertGreaterEqual(len(extracted), 1200)

    def test_full_article_text_is_used_and_short_body_is_blocked_from_materiality(self):
        full_body = "Apple described services revenue, customer retention, operating margins, and its outlook for the coming quarter. " * 24
        evidence = self.evidence({
            "relationScope": "direct",
            "articleReadStatus": "body",
            "articleText": full_body,
            "articleTextPreview": full_body[:700],
            "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
        })

        _title, body, _summary, read_scope = article_text_parts(evidence)
        self.assertEqual(full_body.strip(), body)
        self.assertEqual("body", read_scope)

        facts = article_analysis_facts(
            self.target(),
            "Apple update",
            "Apple issued a very short update.",
            "",
            {"relationScope": "direct", "articleReadStatus": "body"},
            body_minimum_chars=280,
        )
        gate = article_quality_gate(facts)
        short_evidence = self.evidence({
            "relationScope": "direct",
            "articleReadStatus": "body",
            "bodyQualityPassed": gate["passed"],
            "articleFacts": facts,
            "qualityGate": gate,
        })

        assessment = evidence_materiality(short_evidence, {"materialityGateEnabled": "1"})
        self.assertFalse(gate["passed"])
        self.assertFalse(assessment.passed)
        self.assertEqual("blocked", assessment.review_level)

    def test_health_is_degraded_when_url_budget_blocks_most_candidates(self):
        health = evaluate_news_collection_health({
            "status": "ok",
            "targetCount": 1,
            "fetchedCount": 1,
            "savedCount": 1,
            "statuses": [{
                "source": "google_rss_kr",
                "ok": True,
                "candidateCount": 13,
                "acceptedCount": 1,
                "googleOriginalUrlBudgetRejectedCount": 12,
            }],
        })

        self.assertEqual("degraded", health.state)
        self.assertEqual("article-original-url-budget-exhausted", health.reason_code)
        dimensions = health.to_dict()["dimensions"]
        self.assertEqual("healthy", dimensions["providerAvailability"]["state"])
        self.assertEqual("full", dimensions["sourceCoverage"]["state"])
        self.assertEqual("admitted", dimensions["evidenceAdmission"]["state"])
        self.assertEqual(1, dimensions["evidenceAdmission"]["admittedCount"])

    def test_health_is_degraded_when_circuit_breakers_reduce_provider_coverage(self):
        health = evaluate_news_collection_health({
            "status": "ok",
            "targetCount": 1,
            "fetchedCount": 1,
            "savedCount": 1,
            "statuses": [
                {"source": "google_rss_kr", "ok": True, "count": 1},
                {
                    "source": "yahoo_finance",
                    "providerSuppressed": True,
                    "circuitOpen": True,
                    "message": "circuit open",
                },
                {
                    "source": "gdelt",
                    "providerSuppressed": True,
                    "circuitOpen": True,
                    "message": "circuit open",
                },
            ],
        })

        self.assertEqual("degraded", health.state)
        dimensions = health.to_dict()["dimensions"]
        self.assertEqual("healthy", dimensions["providerAvailability"]["state"])
        self.assertEqual("reduced", dimensions["sourceCoverage"]["state"])
        self.assertEqual("provider-coverage-degraded", health.reason_code)

    def test_collection_admission_keeps_only_direct_material_body_from_trusted_source(self):
        material = ResearchEvidence(
            "research:AAPL:news:material",
            "AAPL",
            "news",
            "Reuters",
            "Apple reports earnings and raises guidance",
            "Apple reported higher revenue and raised its full-year guidance.",
            "https://reuters.example.test/apple-earnings",
            "2026-08-10T00:00:00Z",
            "support",
            published_at="2026-08-10T00:00:00Z",
            raw_payload={
                "relationScope": "direct",
                "eventType": "earnings",
                "articleReadStatus": "body",
                "articleText": "Apple reported higher revenue and raised its full-year guidance. " * 8,
                "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
                "bodyQualityPassed": True,
                "qualityGate": {"passed": True},
            },
        )
        routine = ResearchEvidence(
            "research:AAPL:news:routine",
            "AAPL",
            "news",
            "Reuters",
            "Apple adds a seasonal color to an accessory",
            "Apple added a seasonal color to one accessory.",
            "https://reuters.example.test/apple-accessory",
            "2026-08-10T00:00:00Z",
            "context",
            published_at="2026-08-10T00:00:00Z",
            raw_payload={
                "relationScope": "direct",
                "eventType": "product",
                "articleReadStatus": "body",
                "articleText": "Apple added a seasonal color to one accessory without changing pricing or guidance. " * 8,
                "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
                "bodyQualityPassed": True,
                "qualityGate": {"passed": True},
            },
        )

        policy = {"newsCollectionQualityGateEnabled": "1"}
        accepted = assess_news_collection_admission(material, policy)
        rejected = assess_news_collection_admission(routine, policy)

        self.assertTrue(accepted.passed)
        self.assertFalse(rejected.passed)
        self.assertIn("materiality-below-policy", rejected.reason_codes)

    def test_direct_adr_listing_is_material_for_collection(self):
        listing = ResearchEvidence(
            "research:000660:news:adr-listing",
            "000660",
            "news",
            "Reuters",
            "SK Hynix evaluates a US ADR listing",
            "SK Hynix is evaluating an ADR listing in the United States.",
            "https://reuters.example.test/sk-hynix-adr",
            "2026-08-10T00:00:00Z",
            "context",
            published_at="2026-08-10T00:00:00Z",
            raw_payload={
                "relationScope": "direct",
                "eventType": "listing",
                "articleReadStatus": "body",
                "articleText": "SK Hynix is evaluating an ADR listing in the United States. " * 8,
                "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
                "bodyQualityPassed": True,
                "qualityGate": {"passed": True},
            },
        )

        result = assess_news_collection_admission(listing, {"newsCollectionQualityGateEnabled": "1"})

        self.assertEqual("material", listing.materiality_state)
        self.assertTrue(result.passed)

    def test_runner_does_not_persist_articles_rejected_by_collection_quality(self):
        observed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        def article(evidence_id, event_type, polarity):
            return ResearchEvidence(
                evidence_id,
                "AAPL",
                "news",
                "Reuters",
                "Apple " + ("reports earnings" if event_type == "earnings" else "adds an accessory color"),
                "Apple published a company update.",
                "https://www.reuters.com/" + evidence_id.rsplit(":", 1)[-1],
                observed_at,
                polarity,
                published_at=observed_at,
                raw_payload={
                    "relationScope": "direct",
                    "eventType": event_type,
                    "articleReadStatus": "body",
                    "articleText": "Apple published a detailed company update with management context. " * 8,
                    "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
                    "bodyQualityPassed": True,
                    "qualityGate": {"passed": True},
                },
            )

        important = article("research:AAPL:news:important", "earnings", "support")
        routine = article("research:AAPL:news:routine", "product", "context")

        class Store:
            def __init__(self):
                self.persisted = []
                self.last_changed_items = []
                self.last_changed_symbols = []

            def latest(self, **_kwargs):
                return []

            def upsert_many(self, rows):
                self.persisted = list(rows)
                self.last_changed_items = list(rows)
                self.last_changed_symbols = ["AAPL"] if rows else []
                return len(self.persisted)

        class Gateway:
            def begin_run(self):
                return {}

            def collect_for_target(self, _target):
                return [important, routine], [{"source": "test", "ok": True}]

            def providers(self):
                return ["test"]

        store = Store()
        runner = NewsCollectionRunner(
            account_repository=SimpleNamespace(load=lambda: []),
            monitor_store=SimpleNamespace(previous={}),
            symbol_store=SimpleNamespace(),
            evidence_store=store,
            gateway=Gateway(),
            settings={
                "newsEvidenceCleanupEnabled": "0",
                "newsCollectionQualityGateEnabled": "1",
                "newsCollectionMinimumRelevanceState": "direct",
                "newsCollectionMinimumMaterialityState": "material",
                "newsCollectionMinimumSourceTrustState": "standard",
                "newsCollectionRequireArticleBody": "1",
            },
        )
        runner.target_plan = lambda: {
            "targets": [self.target()],
            "candidateCount": 1,
            "selectedCount": 1,
            "maxSymbols": 1,
            "rotationSlot": 0,
            "rotationStartIndex": 0,
            "nextRotationAt": observed_at,
            "selectedSymbols": ["AAPL"],
            "omittedSymbolCount": 0,
        }

        result = runner.run_once(force=True)

        self.assertEqual(2, result["fetchedCount"])
        self.assertEqual(1, result["admittedCount"])
        self.assertEqual(1, result["qualityRejectedCount"])
        self.assertEqual([important.evidence_id], [item.evidence_id for item in store.persisted])
        self.assertEqual("retain", store.persisted[0].raw_payload["collectionAdmission"]["decision"])


if __name__ == "__main__":
    unittest.main()
