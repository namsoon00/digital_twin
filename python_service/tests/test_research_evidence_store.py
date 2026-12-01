import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from digital_twin.modules.news_intelligence.domain.investment_research import ResearchEvidence
from digital_twin.modules.market_data.domain.market_data import normalize_position
from digital_twin.modules.portfolio.domain.portfolio import utc_now_iso
from digital_twin.infrastructure.external_signals import ExternalSignalProvider
from digital_twin.infrastructure.mysql_research_evidence import MySQLResearchEvidenceStore, merge_derived_evidence_payload
from digital_twin.modules.news_intelligence.domain.article import article_source_revision
from mysql_fixtures import (
    TestNotificationJobStore,
    TestResearchEvidenceStore,
    mysql_execute,
    mysql_fetchall,
    mysql_fetchone,
    mysql_test_settings,
    reset_mysql_test_database,
    test_store_seed,
)


class MemoryExternalSignalCache:
    def __init__(self, payload):
        self.payload = payload
        self.replaced = None

    def load(self):
        return self.payload

    def replace(self, payload):
        self.replaced = payload


class FixedCacheKeyExternalSignalProvider(ExternalSignalProvider):
    def cache_key_for_positions(self, positions):
        return "fixed-cache-key"


class ResearchEvidenceStoreTests(unittest.TestCase):
    def test_verified_document_replaces_rejection_of_missing_source(self):
        from question_recovery_checks import check_source_references
        financial, issuer = check_source_references(self)
        store = TestResearchEvidenceStore(self.seed)
        store.upsert_many([financial, issuer])
        self.assertEqual([issuer.evidence_id], [row.evidence_id for row in store.question_documents("TEST")])
        self.assertEqual([financial.evidence_id], [row.evidence_id for row in
            store.question_documents("TEST", limit=1, preferred_ids=[financial.evidence_id])])
        self.assertEqual([], store.question_documents("ANOTHER", preferred_ids=[financial.evidence_id]))
        # DART originals are stored as disclosure, not filing. They must be
        # reserved alongside SEC/IR evidence even when newer headlines exist.
        from test_bounded_evidence_readiness import DartQuestionOriginalTests
        from digital_twin.infrastructure.official_question_research import collect_question_documents
        from digital_twin.modules.news_intelligence.domain.investment_evidence_governance import governed_evidence
        from digital_twin.modules.news_intelligence.contracts import research_document_reference
        from datetime import datetime, timezone, timedelta
        provider, target, signals, tasks = DartQuestionOriginalTests().fixture()
        originals, _ = collect_question_documents(provider, target, signals, tasks)
        accepted, _, _ = governed_evidence(originals, target, 999999, now=datetime.now(timezone.utc)+timedelta(seconds=1))
        store.upsert_many(accepted)
        documents = store.question_documents(target.symbol, preferred_ids=[r.evidence_id for r in accepted])
        self.assertEqual({r.evidence_id for r in accepted}, {r.evidence_id for r in documents})
        self.assertTrue(all(research_document_reference(r) for r in documents))
        self.assertEqual([accepted[0].evidence_id], [r.evidence_id for r in store.question_documents(
            target.symbol, limit=1, preferred_ids=[accepted[0].evidence_id])])
        previous = {"officialDocumentText": "", "documentVerified": False,
                    "evidenceQualityAuthority": "revalidation-v1", "dataState": "insufficient", "validationState": "blocked"}
        incoming = {"officialDocumentText": "Verified filing body", "documentVerified": True,
                    "documentHash": "new-source-hash", "dataState": "sufficient", "validationState": "ready"}
        self.assertEqual(incoming, merge_derived_evidence_payload(previous, incoming))
        # Metadata-only refreshes must not remove an authoritative rejection.
        self.assertEqual("blocked", merge_derived_evidence_payload(previous, {"title": "Listing"})["validationState"])
        same_source = {**incoming, "evidenceQualityAuthority": "revalidation-v1", "validationState": "blocked"}
        self.assertEqual("blocked", merge_derived_evidence_payload(same_source, incoming)["validationState"])

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.seed = test_store_seed(cls.temp.name)
        reset_mysql_test_database(cls.seed)
        TestResearchEvidenceStore(cls.seed)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        mysql_execute(self.seed, "DELETE FROM news_analysis_work_items")
        mysql_execute(self.seed, "DELETE FROM news_event_claims")
        mysql_execute(self.seed, "DELETE FROM news_event_episode_articles")
        mysql_execute(self.seed, "DELETE FROM news_event_episodes")
        mysql_execute(self.seed, "DELETE FROM news_article_enrichment_heads")
        mysql_execute(self.seed, "DELETE FROM news_article_enrichment_revisions")
        mysql_execute(self.seed, "DELETE FROM news_notification_admission_heads")
        mysql_execute(self.seed, "DELETE FROM news_notification_admissions")
        mysql_execute(self.seed, "DELETE FROM research_evidence")

    def test_replayed_source_payload_preserves_verified_enrichment(self):
        previous = {
            "articleText": "Apple reported audited revenue and guidance.",
            "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True, "bodyQualityIssues": []},
            "evidenceQualityAuthority": "revalidation-v1",
            "entityResolution": {"targetSubjectConfirmed": True, "version": "news-entity-resolution-v2"},
            "newsEligibility": {"alertEligible": True, "reasoningEligible": False},
            "qualityGate": {"passed": True, "targetSubjectConfirmed": True},
            "articleCanonicalUrl": "https://www.reuters.com/article/apple-demand",
            "publisherIdentity": "reuters",
            "sourceOrigin": "reuters",
            "sourcePublisher": "Reuters",
            "materialityState": "material",
            "dataState": "sufficient",
            "validationState": "conditional",
        }
        replayed = {
            "articleText": "Apple reported audited revenue and guidance.",
            "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
            "qualityGate": {"passed": True},
            "materialityState": "context",
            "dataState": "partial",
            "validationState": "ready",
        }

        merged = merge_derived_evidence_payload(previous, replayed)
        changed = merge_derived_evidence_payload(previous, {**replayed, "articleText": "A corrected article body."})

        self.assertTrue(merged["entityResolution"]["targetSubjectConfirmed"])
        self.assertIn("bodyQualityIssues", merged["articleFacts"])
        self.assertTrue(merged["qualityGate"]["targetSubjectConfirmed"])
        self.assertEqual("https://www.reuters.com/article/apple-demand", merged["articleCanonicalUrl"])
        self.assertEqual("reuters", merged["publisherIdentity"])
        self.assertEqual("Reuters", merged["sourcePublisher"])
        self.assertEqual("material", merged["materialityState"])
        self.assertEqual("sufficient", merged["dataState"])
        self.assertEqual("conditional", merged["validationState"])
        self.assertNotIn("entityResolution", changed)

        resolved_conflict = merge_derived_evidence_payload(
            {
                "articleText": "Apple reported audited revenue and guidance.",
                "articleFacts": {
                    "analysisConflict": True,
                    "analysisConflictSource": "기존 주가 영향",
                    "analysisConflictReasonKo": "과거 분석 충돌",
                    "dataQualityRisk": "article-ai-impact-conflict",
                },
                "analysisConflict": True,
                "analysisConflictReasonKo": "과거 분석 충돌",
            },
            {
                "articleText": "Apple reported audited revenue and guidance.",
                "articleFacts": {"analysisConflict": False},
            },
        )
        self.assertFalse(resolved_conflict["articleFacts"]["analysisConflict"])
        self.assertNotIn("analysisConflictReasonKo", resolved_conflict["articleFacts"])
        self.assertNotIn("dataQualityRisk", resolved_conflict["articleFacts"])
        self.assertNotIn("analysisConflict", resolved_conflict)

        rejected = merge_derived_evidence_payload(
            {
                **previous,
                "relationScope": "entity_mismatch",
                "validationState": "blocked",
                "excludedReason": "다른 회사가 기사 주체입니다.",
            },
            {**replayed, "relationScope": "direct", "validationState": "conditional"},
        )

        self.assertEqual("entity_mismatch", rejected["relationScope"])
        self.assertEqual("blocked", rejected["validationState"])

        metadata_only = merge_derived_evidence_payload(
            {
                "officialDocumentState": "metadata-only",
                "documentVerified": False,
                "analysisReady": False,
                "dataState": "partial",
                "validationState": "conditional",
                "disclosureDocumentQuality": {"state": "metadata-only", "documentVerified": False},
            },
            {"dataState": "partial", "validationState": "ready"},
        )

        self.assertEqual("conditional", metadata_only["validationState"])
        self.assertFalse(metadata_only["analysisReady"])

        authoritative = merge_derived_evidence_payload(
            metadata_only,
            {
                "evidenceQualityAuthority": "revalidation-v1",
                "dataState": "partial",
                "validationState": "conditional",
                "documentVerified": False,
            },
        )

        self.assertEqual("conditional", authoritative["validationState"])
        self.assertEqual("revalidation-v1", authoritative["evidenceQualityAuthority"])

    def test_replayed_provisional_analysis_cannot_downgrade_completed_enrichment(self):
        previous = {
            "articleText": "Apple reported revenue and raised guidance.",
            "sourceLanguage": "en",
            "translationStatus": "complete",
            "translatedTitleKo": "애플, 매출 발표와 가이던스 상향",
            "articleSummaryKo": "애플이 매출을 발표하고 연간 가이던스를 상향했습니다.",
            "summaryQualityState": "ready",
            "aiAnalysis": {
                "status": "ok",
                "version": "news-ai-analysis-test",
                "sourceTextHash": "same-source-hash",
            },
            "articleFacts": {
                "bodyAvailable": True,
                "eventTakeaway": "애플의 가이던스 상향이 핵심",
            },
        }
        replayed = {
            "articleText": "Apple reported revenue and raised guidance.",
            "sourceLanguage": "en",
            "translationStatus": "pending",
            "articleSummaryKo": "Apple reported revenue and raised guidance.",
            "aiAnalysis": {
                "status": "deferred",
                "version": "news-ai-analysis-test",
                "sourceTextHash": "same-source-hash",
            },
            "articleFacts": {
                "bodyAvailable": True,
                "eventTakeaway": "실적과 이익 전망 변화가 핵심",
            },
        }

        merged = merge_derived_evidence_payload(previous, replayed)
        changed = merge_derived_evidence_payload(
            previous,
            {**replayed, "articleText": "Apple withdrew its previous guidance.", "aiAnalysis": {**replayed["aiAnalysis"], "sourceTextHash": "changed"}},
        )

        self.assertEqual("ok", merged["aiAnalysis"]["status"])
        self.assertEqual("complete", merged["translationStatus"])
        self.assertEqual("애플, 매출 발표와 가이던스 상향", merged["translatedTitleKo"])
        self.assertEqual("애플의 가이던스 상향이 핵심", merged["articleFacts"]["eventTakeaway"])
        self.assertEqual("deferred", changed["aiAnalysis"]["status"])

    def test_source_validation_revokes_old_ok_and_survives_collector_replay(self):
        previous = {
            "articleText": "Apple reported revenue and raised guidance.",
            "aiAnalysis": {"status": "ok", "sourceTextHash": "same"},
            "articleSummaryQuality": {"state": "ready"},
        }
        rejected = {
            **previous,
            "aiAnalysis": {"status": "source-review", "sourceTextHash": "same", "sourceRepairAttempts": 1},
            "articleSummaryQuality": {
                "state": "blocked", "issues": ["headline-body-event-mismatch"],
                "sourceGrounding": {"version": "article-source-contract-v1", "sourceFingerprint": "same", "passed": False},
            },
        }
        revoked = merge_derived_evidence_payload(previous, rejected)
        self.assertEqual("source-review", revoked["aiAnalysis"]["status"])
        replay = {"articleText": previous["articleText"], "aiAnalysis": {"status": "local", "sourceTextHash": "same"}}
        preserved = merge_derived_evidence_payload(revoked, replay)
        self.assertEqual("blocked", preserved["articleSummaryQuality"]["state"])
        self.assertEqual(1, preserved["aiAnalysis"]["sourceRepairAttempts"])
        corrected = {**rejected, "aiAnalysis": {"status": "ok", "sourceTextHash": "same"},
                     "articleSummaryQuality": {"state": "ready", "sourceGrounding": {
                         "version": "article-source-contract-v1", "sourceFingerprint": "same", "passed": True,
                     }}}
        self.assertEqual("ready", merge_derived_evidence_payload(revoked, corrected)["articleSummaryQuality"]["state"])

        store = TestResearchEvidenceStore(self.seed)
        evidence_id = "research:005930:news:source-validation-repair"
        for payload, expected_status in ((previous, "ok"), (rejected, "source-review"),
                                         (replay, "source-review"), (corrected, "ok")):
            with self.subTest(stored_status=expected_status, incoming_status=payload["aiAnalysis"]["status"]):
                item = self.news_evidence(evidence_id)
                item.raw_payload = copy.deepcopy(payload)
                store.upsert_many([item])
                saved = store.get(evidence_id).raw_payload
                self.assertEqual(expected_status, saved["aiAnalysis"]["status"])
                if expected_status == "source-review":
                    self.assertEqual("blocked", saved["articleSummaryQuality"]["state"])
                    self.assertEqual(1, saved["aiAnalysis"]["sourceRepairAttempts"])
        self.assertEqual("ready", store.get(evidence_id).raw_payload["articleSummaryQuality"]["state"])

    @staticmethod
    def news_evidence(evidence_id: str, published_at: str = "2026-07-08T01:00:00Z") -> ResearchEvidence:
        return ResearchEvidence(
            evidence_id,
            "005930",
            "news",
            "Reuters",
            "뉴스 " + evidence_id,
            "본문 " + evidence_id,
            "https://example.test/news/" + evidence_id,
            published_at,
            "context",
            published_at=published_at,
        )

    @staticmethod
    def direct_news_evidence(
        evidence_id: str,
        source: str = "Reuters",
        url: str = "https://example.test/news/direct",
        polarity: str = "support",
        fetched_at: str = "",
    ) -> ResearchEvidence:
        payload = {
            "relationScope": "direct",
            "articleReadStatus": "body",
            "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
            "evidenceGovernance": {"investmentJudgmentEligible": True, "dataState": "sufficient"},
            "sourceTrustState": "verified",
            "materialityState": "material",
            "dataState": "sufficient",
            "validationState": "verified",
            "stockImpactPolarity": polarity,
        }
        if fetched_at:
            payload["sourceFetchedAt"] = fetched_at
        return ResearchEvidence(
            evidence_id,
            "005930",
            "news",
            source,
            "삼성전자 HBM 수요 전망",
            "본문이 확인된 HBM 수요 전망 기사입니다.",
            url,
            "2026-07-08T01:00:00Z",
            polarity,
            published_at="2026-07-08T01:00:00Z",
            raw_payload=payload,
        )

    def test_upsert_sorts_and_splits_large_evidence_writes_into_short_transactions(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = mysql_test_settings(test_store_seed(temp))
            settings["researchEvidenceWriteBatchSize"] = "2"
            store = MySQLResearchEvidenceStore(settings)
            captured = []

            saved, events = store.upsert_many_with_events(
                [
                    self.news_evidence("research:005930:news:3"),
                    self.news_evidence("research:005930:news:1"),
                    self.news_evidence("research:005930:news:4"),
                    self.news_evidence("research:005930:news:2"),
                ],
                lambda mutation: captured.append(mutation) or [],
            )

            self.assertEqual(4, saved)
            self.assertEqual([], events)
            self.assertEqual(2, len(captured))
            self.assertEqual(
                [
                    ["research:005930:news:1", "research:005930:news:2"],
                    ["research:005930:news:3", "research:005930:news:4"],
                ],
                [[item.evidence_id for item in mutation.changed_items] for mutation in captured],
            )
            self.assertEqual(
                ["research:005930:news:1", "research:005930:news:2", "research:005930:news:3", "research:005930:news:4"],
                [item.evidence_id for item in store.last_changed_items],
            )

    def test_news_analysis_work_queue_round_trips_against_mysql_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            store = MySQLResearchEvidenceStore(mysql_test_settings(test_store_seed(temp)))
            store.upsert_many([self.news_evidence("research:005930:news:queue")])

            self.assertEqual(1, store.enqueue_news_analysis_work([{
                "evidenceId": "research:005930:news:queue",
                "subjectRevision": "news-analysis:0123456789abcdef0123456789abcdef",
                "workClass": "model",
                "priority": 90,
            }]))
            claimed = store.claim_news_analysis_work("test-worker", "model", 1, lease_seconds=60)

            self.assertEqual(1, len(claimed))
            self.assertEqual("research:005930:news:queue", claimed[0]["evidenceId"])
            self.assertEqual(1, store.finish_news_analysis_work(claimed, "test-worker"))
            completed_status = store.news_analysis_work_status()
            completed = [
                row for row in completed_status["states"]
                if row["state"] == "completed" and row["workClass"] == "model"
            ]
            self.assertEqual(1, completed[0]["count"])
            self.assertEqual(0, completed_status["readyCounts"].get("model", 0))

            self.assertEqual(1, store.enqueue_news_analysis_work([{
                "evidenceId": "research:005930:news:queue",
                "subjectRevision": "news-analysis:0123456789abcdef0123456789abcdef",
                "workClass": "model",
                "priority": 90,
            }]))
            reclaimed = store.claim_news_analysis_work("test-worker-2", "model", 1, lease_seconds=60)
            self.assertEqual(1, len(reclaimed))
            self.assertEqual(2, reclaimed[0]["attemptCount"])
            self.assertEqual(0, store.news_analysis_work_status()["readyCounts"].get("model", 0))

    def test_news_analysis_queue_excludes_inactive_evidence_and_exhausted_retries(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = mysql_test_settings(test_store_seed(temp))
            settings["newsAiAnalysisMaxAttempts"] = "1"
            store = MySQLResearchEvidenceStore(settings)
            inactive_id = "research:005930:news:inactive-queue"
            exhausted_id = "research:005930:news:exhausted-queue"
            store.upsert_many([
                self.news_evidence(inactive_id),
                self.news_evidence(exhausted_id),
            ])
            store.enqueue_news_analysis_work([
                {
                    "evidenceId": inactive_id,
                    "subjectRevision": "news-analysis:inactive",
                    "workClass": "model",
                    "priority": 100,
                },
                {
                    "evidenceId": exhausted_id,
                    "subjectRevision": "news-analysis:exhausted",
                    "workClass": "model",
                    "priority": 90,
                },
            ])

            self.assertTrue(store.delete(inactive_id))
            inactive_job = store.news_analysis_work_items([inactive_id])[inactive_id]
            self.assertEqual("completed", inactive_job["workState"])
            self.assertEqual("evidence-lifecycle-retracted", inactive_job["lastError"])

            claimed = store.claim_news_analysis_work("test-worker", "model", 2, lease_seconds=60)
            self.assertEqual([exhausted_id], [job["evidenceId"] for job in claimed])
            self.assertEqual(1, store.finish_news_analysis_work(
                claimed,
                "test-worker",
                retry_minutes=1,
                error="analysis-status-fallback: provider unavailable",
            ))
            mysql_execute(
                settings,
                "UPDATE news_analysis_work_items SET not_before_at='' WHERE evidence_id=?",
                (exhausted_id,),
            )

            self.assertEqual([], store.claim_news_analysis_work("test-worker-2", "model", 2, lease_seconds=60))
            exhausted_job = store.news_analysis_work_items([exhausted_id])[exhausted_id]
            self.assertEqual("failed", exhausted_job["workState"])
            self.assertEqual("analysis-status-fallback: provider unavailable", exhausted_job["lastError"])
            self.assertEqual(0, store.news_analysis_work_status()["readyCount"])

    def test_news_analysis_queue_prefers_newer_active_evidence_at_equal_priority(self):
        with tempfile.TemporaryDirectory() as temp:
            store = MySQLResearchEvidenceStore(mysql_test_settings(test_store_seed(temp)))
            older_id = "research:005930:news:older-queue"
            newer_id = "research:005930:news:newer-queue"
            store.upsert_many([
                self.news_evidence(older_id, "2026-11-08T01:00:00Z"),
                self.news_evidence(newer_id, "2026-11-09T01:00:00Z"),
            ])
            store.enqueue_news_analysis_work([
                {"evidenceId": older_id, "subjectRevision": "older", "workClass": "model", "priority": 100},
                {"evidenceId": newer_id, "subjectRevision": "newer", "workClass": "model", "priority": 100},
            ])

            claimed = store.claim_news_analysis_work("test-worker", "model", 1, lease_seconds=60)

            self.assertEqual([newer_id], [job["evidenceId"] for job in claimed])

    def test_authoritative_news_enrichment_survives_a_collector_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            store = MySQLResearchEvidenceStore(mysql_test_settings(test_store_seed(temp)))
            original = self.direct_news_evidence("research:005930:news:enrichment")
            original.raw_payload.update({
                "articleText": "Samsung reported HBM demand and raised its annual guidance. " * 8,
                "sourceLanguage": "en",
                "translationStatus": "complete",
                "translatedTitleKo": "삼성전자, HBM 수요와 연간 전망 발표",
                "articleSummaryKo": "삼성전자가 HBM 수요와 연간 전망을 발표했습니다.",
                "summaryQualityState": "ready",
                "articleAiAnalysisVersion": "news-ai-analysis-test",
                "aiAnalysis": {
                    "status": "ok",
                    "version": "news-ai-analysis-test",
                    "sourceTextHash": "stable-source-hash",
                    "summary": {
                        "oneLineKo": "삼성전자가 HBM 수요와 연간 전망을 발표했습니다.",
                    },
                },
            })
            original.summary = "삼성전자가 HBM 수요와 연간 전망을 발표했습니다."

            self.assertEqual(1, store.upsert_many([original]))
            persisted = store.get(original.evidence_id)
            source_revision = persisted.raw_payload["articleSourceRevision"]
            enrichment_revision = persisted.raw_payload["articleEnrichmentRevision"]
            self.assertEqual(source_revision, article_source_revision(persisted))
            self.assertEqual(1, store.news_enrichment_status()["authoritativeCount"])

            replayed = copy.deepcopy(original)
            replayed.raw_payload["translationStatus"] = "pending"
            replayed.raw_payload["translatedTitleKo"] = ""
            replayed.raw_payload["aiAnalysis"] = {
                "status": "deferred",
                "version": "news-ai-analysis-test",
                "sourceTextHash": "stable-source-hash",
            }
            replayed.summary = "실적과 이익 전망 변화가 핵심"
            store.upsert_many([replayed])

            after = store.get(original.evidence_id)
            exact = store.get_news_evidence_revision(
                original.evidence_id,
                source_revision,
                enrichment_revision,
            )
            self.assertEqual("ok", after.raw_payload["aiAnalysis"]["status"])
            self.assertEqual("complete", after.raw_payload["translationStatus"])
            self.assertEqual("삼성전자가 HBM 수요와 연간 전망을 발표했습니다.", after.summary)
            self.assertIsNotNone(exact)
            self.assertEqual("ok", exact.raw_payload["aiAnalysis"]["status"])

            mysql_execute(
                test_store_seed(temp),
                "UPDATE research_evidence SET summary = ?, payload_json = ? WHERE evidence_id = ?",
                (
                    "실적과 이익 전망 변화가 핵심",
                    json.dumps({
                        **store.get(original.evidence_id).raw_payload,
                        "analysisConflict": True,
                        "analysisConflictReasonKo": "과거 분석 충돌",
                        "articleFacts": {
                            **store.get(original.evidence_id).raw_payload["articleFacts"],
                            "analysisConflict": False,
                            "analysisConflictSource": "기존 주가 영향",
                            "analysisConflictReasonKo": "과거 분석 충돌",
                            "dataQualityRisk": "article-ai-impact-conflict",
                        },
                    }, ensure_ascii=False, sort_keys=True),
                    original.evidence_id,
                ),
            )
            preview = store.repair_news_enrichment_revisions(dry_run=True)
            self.assertEqual(1, preview["summaryRestoredCount"])
            self.assertEqual(1, preview["eventTakeawayRestoredCount"])
            self.assertEqual(1, preview["analysisConflictCleanedCount"])
            self.assertEqual("실적과 이익 전망 변화가 핵심", store.get(original.evidence_id).summary)

            applied = store.repair_news_enrichment_revisions(dry_run=False)
            self.assertEqual(1, applied["summaryRestoredCount"])
            self.assertEqual(1, applied["eventTakeawayRestoredCount"])
            self.assertEqual(1, applied["analysisConflictCleanedCount"])
            self.assertEqual(original.summary, store.get(original.evidence_id).summary)
            self.assertNotIn("analysisConflict", store.get(original.evidence_id).raw_payload)
            self.assertNotIn(
                "analysisConflictReasonKo",
                store.get(original.evidence_id).raw_payload["articleFacts"],
            )
            self.assertEqual(
                "삼성전자가 HBM 수요와 연간 전망을 발표했습니다.",
                store.get(original.evidence_id).raw_payload["articleFacts"]["eventTakeaway"],
            )

    def test_news_enrichment_revisions_are_immutable_and_head_tracks_latest(self):
        store = TestResearchEvidenceStore(self.seed)
        original = self.direct_news_evidence("research:005930:news:immutable")
        original.raw_payload.update({
            "articleText": "Samsung reported HBM demand and annual guidance. " * 8,
            "sourceLanguage": "en",
            "translationStatus": "complete",
            "articleSummaryKo": "삼성전자가 HBM 수요와 연간 전망을 발표했습니다.",
            "summaryQualityState": "ready",
            "articleAiAnalysisVersion": "news-ai-analysis-test",
            "aiAnalysis": {
                "status": "ok",
                "version": "news-ai-analysis-test",
                "sourceTextHash": "immutable-source-hash",
            },
        })
        store.upsert_many([original])
        first = store.get(original.evidence_id)
        source_revision = first.raw_payload["articleSourceRevision"]
        first_revision = first.raw_payload["articleEnrichmentRevision"]

        revised = copy.deepcopy(original)
        revised.raw_payload["articleSummaryKo"] = "삼성전자가 HBM 수요 증가와 상향된 연간 전망을 발표했습니다."
        store.upsert_many([revised])
        latest = store.get(original.evidence_id)
        second_revision = latest.raw_payload["articleEnrichmentRevision"]
        rows = mysql_fetchall(
            self.seed,
            "SELECT enrichment_revision FROM news_article_enrichment_revisions "
            "WHERE evidence_id = ? ORDER BY created_at, enrichment_revision",
            (original.evidence_id,),
        )
        head = mysql_fetchone(
            self.seed,
            "SELECT enrichment_revision FROM news_article_enrichment_heads "
            "WHERE evidence_id = ? AND source_revision = ? AND analyzer_release = ?",
            (original.evidence_id, source_revision, "news-ai-analysis-test"),
        )
        historical = store.get_news_evidence_revision(
            original.evidence_id,
            source_revision,
            first_revision,
        )

        self.assertNotEqual(first_revision, second_revision)
        self.assertEqual(2, len(rows))
        self.assertEqual(second_revision, head[0])
        self.assertEqual(
            "삼성전자가 HBM 수요와 연간 전망을 발표했습니다.",
            historical.raw_payload["articleSummaryKo"],
        )

    def test_news_admission_records_observations_in_head_and_only_state_transitions_in_history(self):
        store = TestNotificationJobStore(self.seed)
        payload = {
            "accountId": "main",
            "evidenceId": "research:005930:news:admission",
            "symbol": "005930",
            "sourceRevision": "news-source:one",
            "enrichmentRevision": "news-enrichment:one",
            "policyVersion": "news-notification-admission-test",
            "decision": "suppressed",
            "reasonCode": "already-sent",
            "matchedIdentityKeys": ["event:earnings:005930:2026-q2"],
            "sourceEventId": "event:first",
        }

        first_head = store.record_news_notification_admission(payload)
        second_head = store.record_news_notification_admission({
            **payload,
            "enrichmentRevision": "news-enrichment:two",
            "sourceEventId": "event:replay",
        })
        unchanged = store.news_notification_admission_status()
        head = mysql_fetchone(
            self.seed,
            "SELECT observation_count FROM news_notification_admission_heads WHERE admission_head_id = ?",
            (first_head,),
        )

        store.record_news_notification_admission({
            **payload,
            "decision": "queued",
            "reasonCode": "material-update",
            "notificationJobId": "notification:one",
        })
        transitioned = store.news_notification_admission_status()
        first_repair = store.repair_news_notification_admissions(dry_run=False)
        second_repair = store.repair_news_notification_admissions(dry_run=False)
        repaired_head = mysql_fetchone(
            self.seed,
            "SELECT observation_count FROM news_notification_admission_heads WHERE admission_head_id = ?",
            (first_head,),
        )

        self.assertEqual(first_head, second_head)
        self.assertEqual(2, head[0])
        self.assertEqual(1, unchanged["headCount"])
        self.assertEqual(1, unchanged["transitionCount"])
        self.assertEqual(2, transitioned["transitionCount"])
        self.assertEqual(2, first_repair["transitionCount"])
        self.assertEqual(2, second_repair["transitionCount"])
        self.assertEqual(3, repaired_head[0])

    def test_earnings_event_episode_persists_articles_and_claims(self):
        store = TestResearchEvidenceStore(self.seed)
        evidence = self.direct_news_evidence(
            "research:005930:news:q2-results",
            url="https://www.reuters.com/markets/asia/samsung-q2-results",
        )
        evidence.title = "Samsung reports Q2 2026 earnings and raises guidance"
        evidence.raw_payload.update({
            "eventType": "earnings",
            "claimLedger": {
                "claims": [{
                    "claimKind": "reported-fact",
                    "statement": "Samsung reported second-quarter earnings and raised annual guidance.",
                }],
            },
        })

        store.upsert_many([evidence])
        persisted = store.get(evidence.evidence_id)
        episode_id = persisted.raw_payload["eventEpisodeId"]
        episode = mysql_fetchone(
            self.seed,
            "SELECT article_count, claim_count FROM news_event_episodes WHERE episode_id = ?",
            (episode_id,),
        )

        self.assertTrue(episode_id)
        self.assertEqual("high", persisted.raw_payload["eventFingerprint"]["identityConfidence"])
        self.assertEqual((1, 1), episode)

    def test_stale_cleanup_skips_a_row_locked_by_another_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TestResearchEvidenceStore(test_store_seed(temp))
            locked = self.news_evidence("research:005930:news:locked")
            available = self.news_evidence("research:005930:news:available")
            self.assertEqual(2, store.upsert_many([locked, available]))
            connection = store.raw_connection(autocommit=False)
            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT evidence_id FROM research_evidence WHERE evidence_id = %s FOR UPDATE",
                        (locked.evidence_id,),
                    )
                    self.assertEqual(1, store.delete_stale_news("2026-07-10T00:00:00Z", limit=2))
            finally:
                connection.rollback()
                connection.close()

            self.assertEqual("active", store.get(locked.evidence_id).lifecycle_state)
            self.assertEqual("expired", store.get(available.evidence_id).lifecycle_state)

    def test_store_keeps_audit_rows_without_requeueing_refreshes_or_syndication(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TestResearchEvidenceStore(test_store_seed(temp))
            first = self.direct_news_evidence("research:005930:news:direct")

            self.assertEqual(1, store.upsert_many([first]))
            first_revision = store.last_eligible_evidence_revisions["005930"]

            clock_refresh = self.direct_news_evidence(
                first.evidence_id,
                fetched_at="2026-07-08T01:05:00Z",
            )
            self.assertEqual(0, store.upsert_many([clock_refresh]))
            self.assertEqual({}, store.last_eligible_evidence_revisions)

            syndicated = self.direct_news_evidence(
                "research:005930:news:syndicated",
                source="Bloomberg",
                url="https://example.test/news/syndicated",
            )
            self.assertEqual(1, store.upsert_many([syndicated]))
            self.assertEqual({}, store.last_eligible_evidence_revisions)
            self.assertFalse(store.last_evidence_deltas[0]["changesInferenceEligibleSet"])
            self.assertEqual(2, len(store.latest(symbol="005930", limit=10)))

            risk_update = self.direct_news_evidence(first.evidence_id, polarity="risk")
            self.assertEqual(1, store.upsert_many([risk_update]))
            self.assertEqual(["005930"], sorted(store.last_eligible_evidence_revisions))
            self.assertNotEqual(first_revision, store.last_eligible_evidence_revisions["005930"])
            self.assertTrue(store.last_evidence_deltas[0]["changesInferenceEligibleSet"])

    def test_research_evidence_store_deletes_stale_news_only(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TestResearchEvidenceStore(test_store_seed(temp))
            old_news = ResearchEvidence(
                "research:005930:news:old",
                "005930",
                "news",
                "Naver News",
                "오래된 뉴스",
                "삭제 대상",
                "https://example.test/news/old",
                "2026-07-08T01:00:00Z",
                "context",
                1.0,
                0.5,
            )
            fresh_news = ResearchEvidence(
                "research:005930:news:fresh",
                "005930",
                "news",
                "Naver News",
                "최신 뉴스",
                "보존 대상",
                "https://example.test/news/fresh",
                "2026-07-13T01:00:00Z",
                "support",
                8.0,
                0.8,
            )
            disclosure = ResearchEvidence(
                "research:005930:dart:old",
                "005930",
                "disclosure",
                "OpenDART",
                "오래된 공시",
                "뉴스 정리 대상이 아님",
                "https://example.test/dart/old",
                "2026-07-08T01:00:00Z",
                "context",
                1.0,
                0.7,
            )

            self.assertEqual(3, store.upsert_many([old_news, fresh_news, disclosure]))

            deleted = store.delete_stale_news("2026-07-10T00:00:00Z", limit=10)
            remaining = {item.evidence_id for item in store.latest(symbol="005930", limit=10)}

            self.assertEqual(1, deleted)
            self.assertNotIn("research:005930:news:old", remaining)
            self.assertIn("research:005930:news:fresh", remaining)
            self.assertIn("research:005930:dart:old", remaining)

    def test_transaction_event_builder_receives_its_own_evidence_mutation(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TestResearchEvidenceStore(test_store_seed(temp))
            evidence = ResearchEvidence(
                "research:005930:news:atomic-event",
                "005930",
                "news",
                "Reuters",
                "원자적 근거 변경",
                "본문이 확인된 실적 전망 기사",
                "https://example.test/news/atomic-event",
                "2026-07-08T01:00:00Z",
                "support",
                published_at="2026-07-08T01:00:00Z",
                raw_payload={
                    "relationScope": "direct",
                    "articleReadStatus": "body",
                    "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
                    "evidenceGovernance": {"investmentJudgmentEligible": True, "dataState": "sufficient"},
                },
            )
            captured = []

            saved, events = store.upsert_many_with_events(
                [evidence],
                lambda mutation: captured.append(mutation) or [],
            )

            self.assertEqual(1, saved)
            self.assertEqual([], events)
            self.assertEqual(["005930"], captured[0].inference_changed_symbols)
            self.assertIn("005930", captured[0].eligible_set_revisions)
            self.assertTrue(captured[0].deltas[0].changes_inference_eligible_set)
            self.assertTrue(store.last_evidence_deltas[0]["changesInferenceEligibleSet"])

            self.assertEqual(1, store.delete_stale_news("2026-07-10T00:00:00Z", limit=10))
            archived = store.get(evidence.evidence_id)

            self.assertEqual([], store.latest(symbol="005930"))
            self.assertEqual("expired", archived.lifecycle_state)
            self.assertEqual(1, store.summary()["auditTotal"])
            self.assertEqual("expiration", store.last_evidence_deltas[0]["transition"])
            self.assertTrue(store.last_evidence_deltas[0]["changesInferenceEligibleSet"])
            self.assertEqual(["005930"], sorted(store.last_eligible_evidence_revisions))

    def test_eligible_revision_reads_past_inactive_pages_and_keeps_timestamp_ties(self):
        from unittest.mock import patch
        from digital_twin.modules.news_intelligence.domain.evidence_delta import (
            eligible_evidence_set_revision, evidence_inference_signature, inference_eligible,
        )

        store = TestResearchEvidenceStore(self.seed)
        clock = "2026-07-08T01:00:00Z"
        items = []
        for i in range(5):
            items.append(ResearchEvidence(
                f"signature-page-{i}", "005930", "news", "Reuters",
                f"실적 전망 근거 {i}", "본문이 확인된 실적 전망 기사",
                f"https://example.test/news/signature-page-{i}", clock, "support",
                published_at=clock,
                raw_payload={
                    "relationScope": "direct",
                    "articleReadStatus": "body",
                    "articleFacts": {"bodyAvailable": True, "bodyQualityPassed": True},
                    "evidenceGovernance": {"investmentJudgmentEligible": True, "dataState": "sufficient"},
                },
            ))
        store.upsert_many(items)
        mysql_execute(self.seed, "UPDATE research_evidence SET last_seen_at=%s", (clock,))
        mysql_execute(self.seed, "UPDATE research_evidence SET lifecycle_state='expired' WHERE evidence_id IN (%s,%s)",
                      (items[0].evidence_id, items[1].evidence_id))
        active = [store.get(item.evidence_id) for item in items[2:]]
        self.assertTrue(all(inference_eligible(item, "active", store.runtime_settings) for item in active))
        expected = eligible_evidence_set_revision("005930", [evidence_inference_signature(item) for item in active])
        with patch(
            "digital_twin.modules.news_intelligence.infrastructure.mysql_research_evidence.EVIDENCE_SIGNATURE_PAGE_SIZE", 2,
        ), store.transaction() as connection:
            revisions = store._eligible_set_revisions_by_symbol(connection, ["005930", "missing"])
        self.assertEqual(expected, revisions["005930"])
        self.assertEqual(eligible_evidence_set_revision("MISSING", []), revisions["MISSING"])

    def test_external_signal_provider_records_evidence_from_fresh_cache(self):
        fetched_at = utc_now_iso()
        signals = {
            "fetchedAt": fetched_at,
            "equityQuotes": {},
            "cryptoMarkets": {},
            "macro": {},
            "secFilings": {},
            "dartDisclosures": {
                "005930": {
                    "provider": "OpenDART",
                    "reportName": "주요사항보고서(자기주식처분결정)",
                    "receiptNo": "20260707000403",
                    "receiptDate": "20260707",
                }
            },
            "newsHeadlines": {
                "005930": {
                    "provider": "Naver News",
                    "items": [
                        {
                            "title": "삼성전자 반도체 업황 개선 기대",
                            "summary": "메모리 가격 회복 기대",
                            "url": "https://example.test/news/semiconductor",
                            "seenDate": "20260708T090000Z",
                            "domain": "example.test",
                        }
                    ],
                }
            },
            "statuses": [],
        }
        cache = MemoryExternalSignalCache({
            "entries": {
                "fixed-cache-key": {
                    "fetchedAt": fetched_at,
                    "signals": signals,
                }
            },
            "providerState": {},
        })
        with tempfile.TemporaryDirectory() as temp:
            store = TestResearchEvidenceStore(test_store_seed(temp))
            provider = FixedCacheKeyExternalSignalProvider(
                settings={
                    "externalApiFetchIntervalMinutes": "30",
                    "externalCoinGeckoEnabled": "0",
                },
                cache=cache,
                evidence_store=store,
            )

            result = provider.signals_for_positions([
                normalize_position({"symbol": "005930", "name": "삼성전자"})
            ])

            latest = store.latest(symbol="005930")

            self.assertEqual(signals["fetchedAt"], result["fetchedAt"])
            self.assertEqual(signals["dartDisclosures"], result["dartDisclosures"])
            self.assertEqual(signals["newsHeadlines"], result["newsHeadlines"])
            self.assertIsNone(cache.replaced)
            self.assertEqual(2, len(latest))
            self.assertEqual({"disclosure", "news"}, {item.kind for item in latest})


if __name__ == "__main__":
    unittest.main()
