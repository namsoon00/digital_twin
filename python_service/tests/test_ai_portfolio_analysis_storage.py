"""Real MySQL boundaries: one request, lease fencing and atomic stage handoff."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import os
import unittest
from unittest.mock import Mock, patch

from test_ai_portfolio_analysis import source, response
from digital_twin.modules.ai_orchestration.application.portfolio_analysis import PortfolioAnalysisWorker
from digital_twin.modules.ai_orchestration.application.portfolio_reports import PortfolioReportService
from digital_twin.modules.ai_orchestration.infrastructure.mysql_control import MySQLAIControlStore
from digital_twin.modules.ai_orchestration.infrastructure.mysql_portfolio_analysis import MySQLPortfolioAnalysisStore
from digital_twin.modules.ai_orchestration.domain.portfolio_analysis import task


@unittest.skipUnless(os.environ.get("MYSQL_DATABASE") == "orbit_alpha_test", "isolated MySQL required")
class PortfolioAnalysisStorageTests(unittest.TestCase):
    def setUp(self):
        from mysql_fixtures import mysql_test_settings
        self.settings = {**mysql_test_settings(), "aiControlBudgetEnabled": "false"}
        self.control = MySQLAIControlStore(self.settings)
        self.runs = MySQLPortfolioAnalysisStore(self.settings, initialize=True)
        self.control.portfolio_report_writer = self.runs.complete
        self.control.portfolio_report_failure = self.runs.failed
        self.clean()

    def clean(self):
        with self.control.transaction() as db:
            for table in ("ai_control_input_calls", "ai_control_inputs", "ai_control_tasks", "ai_control_budget", "ai_control_execution_state"):
                db.execute("DELETE FROM " + table)
            db.execute("DELETE FROM ai_portfolio_analyses WHERE account_id='analysis-test'")
            db.execute("DELETE FROM ai_portfolio_reports WHERE account_id='analysis-test'")

    def tearDown(self): self.clean()

    def create(self):
        return self.runs.create("analysis-test", "analysis-storage-001", source(), False)

    def worker(self, model):
        return PortfolioAnalysisWorker(self.runs, self.control, lambda scope: None,
            lambda: [{"accountId": "analysis-test", **s} for s in source()["subjects"]], model,
            lambda report: None, lambda: [{"accountId": "analysis-test"}])

    def test_retained_statement_is_joined_by_accession_after_a_nonperiodic_filing(self):
        from digital_twin.infrastructure.portfolio_statement_documents import PortfolioStatementDocuments, STATEMENT_DOCUMENT_VERSION
        from digital_twin.modules.news_intelligence.domain.company_report_evidence import build_company_report_evidence
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_batch import statement_excerpt
        accession = "9999999999-26-000001"
        stamp = "2026-11-02T05:00:00+00:00"
        fact = dict(sourceMetric="RevenueFromContractWithCustomerExcludingAssessedTax", value=314,
                    periodStart="2026-07-01", periodEnd="2026-09-30", scope="consolidated",
                    currency="USD", unit="USD", accountingStandard="US-GAAP")
        filing = dict(accessionNumber=accession, form="10-Q", reportDate="2026-09-30", acceptedAt=stamp)
        stored = {"secFilings": {"STMT": {"latestFiling": {**filing, "documentTextStatus": "document-verified",
                                                            "verifiedStatementMetrics": [fact]}}}}
        with self.control.transaction() as db:
            db.execute("INSERT INTO external_fact_revision (revision_id,dataset_id,subject_key,provider_id,source_revision,"
                       "payload_hash,fetched_at,payload_json,quality_json,created_at) VALUES "
                       "('statement-storage-test','sec.document','STMT','sec-edgar',%s,%s,%s,%s,%s,%s)",
                       (accession + ":hash", "a" * 64, stamp, json.dumps(stored),
                        json.dumps({"documentTextVersion": STATEMENT_DOCUMENT_VERSION}), stamp))
        try:
            reader = PortfolioStatementDocuments({**self.settings, "_skipOperationalSchemaBootstrap": "1",
                                                   "_skipOperationalHistoryRetention": "1"})
            from digital_twin.infrastructure.external_api.mysql_stores import MySQLExternalDataStore
            store = MySQLExternalDataStore(reader.runtime_settings)
            store.seed_fact("sec.submissions", "STMT", "sec-edgar", "statement-submissions-test", stamp, stamp, 60,
                            {"secFilings": {"STMT": {"latestFiling": {"form": "4"}, "reportFilings": [filing]}}})
            signals, retained = reader.capture("STMT", {})
            self.assertEqual([], reader.read("OTHER", [filing]))
            evidence = build_company_report_evidence("STMT", signals, include_statement_policy=True, retained_documents=retained)
            selected = statement_excerpt({"evidence": evidence}, "STMT", "2026-11-03T00:00:00Z")["metrics"]
            self.assertEqual([(314, "confirmed", "statement-storage-test")], [
                (row["value"], row["statementState"], row["documentRevision"]) for row in selected])
            self.assertEqual([], statement_excerpt({"evidence": evidence}, "STMT", "2026-11-01T00:00:00Z")["metrics"])
        finally:
            with self.control.transaction() as db:
                db.execute("DELETE FROM external_fact_revision WHERE revision_id='statement-storage-test'")
                db.execute("DELETE FROM external_fact_current WHERE dataset_id='sec.submissions' AND subject_key='STMT'")

    def test_timeout_retry_gets_attempt_owned_input_without_erasing_failure(self):
        self.create(); job = self.control.claim(); seen = []
        def model(env, input_id):
            call = self.control.begin_call("independent-observation", env["promptHash"], task_id=job["taskId"], input_id=input_id)
            seen.append((input_id, call))
            self.control.finish_call(call, "ai-execution:timeout" if len(seen) == 1 else "")
            if len(seen) == 1: raise TimeoutError("injected timeout")
            return response(env, input_id)
        worker = self.worker(model)
        with self.assertRaises(TimeoutError): worker(job)
        self.control.fail(job, "ai-execution:timeout")
        with self.control.transaction() as db:
            db.execute("UPDATE ai_control_tasks SET available_at='2000-01-01T00:00:00Z' WHERE task_id=%s", (job["taskId"],))
        job = self.control.claim(); self.assertEqual(2, job["attempts"])
        result, children = worker(job)
        self.assertNotEqual(seen[0][0], seen[1][0])
        self.assertTrue(self.control.complete(job, result, children))
        with self.control.connect() as db:
            rows = db.execute("SELECT status FROM ai_control_calls WHERE call_id IN (%s,%s) ORDER BY status", (seen[0][1], seen[1][1])).fetchall()
        self.assertEqual(["completed", "failed"], [r["status"] for r in rows])

    def test_explicit_resume_preserves_progress_and_failure_without_duplicate_work(self):
        run = self.create(); worker = self.worker(response)
        job = self.control.claim(); result, children = worker(job)
        self.control.complete(job, result, children)
        job = self.control.claim(); self.control.fail(job, "injected", terminal=True)
        failed = self.runs.get(run["accountId"], run["analysisId"])
        with self.assertRaises(LookupError): self.runs.resume("other", run["analysisId"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            resumed = list(pool.map(lambda _: self.runs.resume(run["accountId"], run["analysisId"]), range(2)))
        self.assertEqual(resumed[0]["taskId"], resumed[1]["taskId"])
        self.assertNotEqual(job["taskId"], resumed[0]["taskId"])
        self.assertEqual(failed["execution"], resumed[0]["execution"])
        self.assertEqual(failed["step"], resumed[0]["step"])
        with self.control.connect() as db:
            self.assertEqual("failed", db.execute("SELECT status FROM ai_control_tasks WHERE task_id=%s", (job["taskId"],)).fetchone()["status"])
        next_job = self.control.claim(); self.assertEqual(resumed[0]["taskId"], next_job["taskId"])
        result, children = worker(next_job); self.assertTrue(self.control.complete(next_job, result, children))

    def test_concurrent_requests_share_one_active_run_and_get_is_scoped(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            runs = list(pool.map(lambda i: self.runs.create("analysis-test", "analysis-storage-00" + str(i), source(), False), range(2)))
        self.assertEqual(runs[0]["analysisId"], runs[1]["analysisId"])
        self.assertIsNone(self.runs.get("other", runs[0]["analysisId"]))
        with self.control.connect() as db:
            self.assertEqual(1, db.execute("SELECT COUNT(*) n FROM ai_control_tasks WHERE capability='portfolio-report'").fetchone()["n"])

    def test_daily_focus_work_and_report_admission_share_transaction(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_research_focus import candidates
        data = source()
        subject = data["subjects"][0]
        account, symbol, world = "analysis-test", subject["symbol"], subject["worldId"]
        case = dict(accountId=account, symbol=symbol, worldId=world, caseId="original",
                    question="영업현금이 다음 분기에도 유입됐습니까?", capability="research", status="open",
                    questionContract=dict(target="영업현금", period="비교 분기", answerCriterion="분기 공시"))
        subject["focusCandidates"] = candidates([case], [], account, symbol, world)
        request = "portfolio-daily-2026-11-10"
        self.runs.focus_work = Mock(side_effect=ValueError("rollback"))
        with self.assertRaisesRegex(ValueError, "rollback"):
            self.runs.create(account, request, data, True)
        self.assertFalse(self.runs.has_request(account, request))
        self.runs.focus_work = Mock(return_value="not-due")
        first = self.runs.create(account, request, data, True)
        second = self.runs.create(account, request, data, True)
        self.runs.focus_work.assert_called_once()
        self.assertEqual("original", first["researchFocus"]["caseId"])
        self.assertEqual(first["researchFocus"], second["researchFocus"])
        self.assertNotIn("focusCandidates", second["source"]["subjects"][0])

    def test_daily_report_uses_korea_clock_and_requests_delivery_once(self):
        clock = ["2026-11-10T00:04:59Z"]
        sources = Mock()
        sources.accounts.return_value = [{"accountId": "analysis-test"}]
        sources.capture.return_value = source()
        publisher = Mock()
        service = PortfolioReportService(self.runs.reports, sources, publisher,
                                         now=lambda: clock[0], analyses=self.runs)
        self.assertIsNone(service.schedule_daily("analysis-test"))
        sources.capture.assert_not_called()
        clock[0] = "2026-11-10T00:05:00Z"
        self.assertEqual({"status": "account-unavailable"}, service.schedule_daily("foreign"))
        self.assertEqual({"status": "pending", "reportDayKst": "2026-11-10"},
                         service.schedule_daily("analysis-test"))
        self.assertIsNone(service.schedule_daily("analysis-test"))
        sources.capture.assert_called_once_with("analysis-test", clock[0], full=True, daily=True)
        clock[0] = "2026-11-11T00:05:00Z"
        self.assertEqual({"status": "waiting-for-active-analysis"}, service.schedule_daily("analysis-test"))

        worker = self.worker(response)
        worker.publisher = publisher
        while job := self.control.claim():
            result, children = worker(job)
            self.assertTrue(self.control.complete(job, result, children))
        report = self.runs.reports.by_request("analysis-test", "portfolio-daily-2026-11-10")
        self.assertIn("qualityReview", report)
        publisher.assert_called_once_with(report)
        self.assertEqual({"status": "pending", "reportDayKst": "2026-11-11"},
                         service.schedule_daily("analysis-test"))
        self.assertIsNone(service.schedule_daily("analysis-test"))

    def test_daily_account_report_yields_to_existing_and_new_research_work(self):
        self.control.runtime_settings.update(aiPortfolioDailyReportAccountId="analysis-test",
                                             aiControlBudgetEnabled="true", aiControlDailyTaskBudget=7)
        run = self.runs.create("analysis-test", "portfolio-daily-2026-11-10", source(), True)
        observation = {"taskId": "background-observation", "accountId": "analysis-test", "symbol": "S0",
                       "worldId": "w", "capability": "observe"}
        with self.control.transaction() as db:
            self.control.insert(db, observation)
        worker = self.worker(response)
        worker.publisher = Mock()
        first = self.control.claim()
        self.assertEqual(observation["taskId"], first["taskId"])
        self.assertTrue(self.control.complete(first, {"status": "unchanged"}, []))
        for step in range(5):
            job = self.control.claim()
            self.assertEqual(run["analysisId"], job["analysisId"])
            self.assertEqual(step, job["step"])
            result, children = worker(job)
            self.assertTrue(self.control.complete(job, result, children))
            if step == 0:
                with self.control.transaction() as db:
                    self.control.insert(db, {**observation, "taskId": "source-plan", "capability": "research-plan"})
                research = self.control.claim()
                self.assertEqual("source-plan", research["taskId"])
                self.assertTrue(self.control.complete(research, {"status": "research-plan-obsolete"}, []))
        worker.publisher.assert_called_once()
        with self.control.connect() as db:
            row = db.execute("SELECT status,attempts FROM ai_control_tasks WHERE task_id=%s", (observation["taskId"],)).fetchone()
            self.assertEqual({"status": "completed", "attempts": 1}, row)

    def test_report_model_cannot_spend_slots_and_tokens_reserved_for_due_questions(self):
        from datetime import datetime, timezone
        from digital_twin.modules.ai_orchestration.domain.budget import AIControlBudgetWait

        self.create()
        # Claim the report before a question arrives, to check the hard gate at call time.
        job = self.control.claim()
        self.control.runtime_settings.update(aiControlBudgetEnabled="true", aiControlDailyTaskBudget=24,
            aiControlDailyCallBudget=12, aiTokenBudgetEnabled="true", aiDailyTokenBudget=600_000,
            aiTokenBudgetPolicy="paced-completion-v1")
        now = datetime(2026, 12, 15, 10, tzinfo=timezone.utc)
        with self.control.transaction() as db:
            self.control.insert(db, {"taskId": "question-ready", "accountId": "analysis-test", "symbol": "S0",
                "worldId": "w", "capability": "observe", "availableAt": "2000-01-01T00:00:00Z"})
            self.control._locked_execution_state(db, "token-usage:2026-12-15", now)
            self.control._save_execution_state(db, "token-usage:2026-12-15",
                {"workloads": {"independent-observation": {"input_tokens": 128_725}}}, now)
            db.execute("INSERT INTO ai_control_budget(day_key,used_count) VALUES ('calls:2026-12-15',6)")
            view = self.control.token_usage(db, now)
            self.assertEqual(500_000, view["allocation"]["releasedTokens"])
            self.assertTrue(self.control.question_work_pending(db, now, view["resetAt"]))

        seen = []
        def model(env, input_id):
            seen.append((env, input_id))
            with patch("digital_twin.modules.ai_orchestration.infrastructure.mysql_control.stamp",
                       return_value="2026-12-15T10:00:00Z"):
                self.control.begin_call("independent-observation", env["promptHash"], job["taskId"], input_id)

        with self.assertRaises(AIControlBudgetWait) as blocked:
            self.worker(model)(job)
        self.assertEqual("ai-report-question-token-reserve-budget-exhausted", blocked.exception.code)
        env, input_id = seen[0]
        with self.control.transaction() as db:
            row = db.execute("SELECT used_count FROM ai_control_budget WHERE day_key='calls:2026-12-15'").fetchone()
            self.assertEqual(6, row["used_count"])
            db.execute("UPDATE ai_control_budget SET used_count=9 WHERE day_key='calls:2026-12-15'")
            self.control._save_execution_state(db, "token-usage:2026-12-15", {}, now)
        with patch("digital_twin.modules.ai_orchestration.infrastructure.mysql_control.stamp",
                   return_value="2026-12-15T10:00:00Z"), self.assertRaises(AIControlBudgetWait) as blocked:
            self.control.begin_call("independent-observation", env["promptHash"], job["taskId"], input_id)
        self.assertEqual("ai-report-question-call-reserve-budget-exhausted", blocked.exception.code)
        with self.control.transaction() as db:
            db.execute("UPDATE ai_control_tasks SET available_at='2099' WHERE task_id='question-ready'")
        with patch("digital_twin.modules.ai_orchestration.infrastructure.mysql_control.stamp", return_value="2026-12-15T10:00:00Z"):
            call = self.control.begin_call("independent-observation", env["promptHash"], job["taskId"], input_id)
        self.control.finish_call(call, metrics={"usage": {"input_tokens": 1200, "output_tokens": 100}})

    def test_expired_worker_cannot_checkpoint_and_terminal_failure_releases_request(self):
        run = self.create(); job = self.control.claim()
        with self.control.transaction() as db:
            db.execute("UPDATE ai_control_tasks SET lease_token='replacement' WHERE task_id=%s", (job["taskId"],))
        with self.assertRaisesRegex(RuntimeError, "lease-lost"):
            self.runs.checkpoint(job, run)
        self.assertFalse(self.control.complete(job, {}, []))
        job["leaseToken"] = "replacement"
        self.control.fail(job, "injected-terminal-failure", terminal=True)
        self.assertEqual("failed", self.runs.get(run["accountId"], run["analysisId"])["status"])
        self.assertIsNone(self.runs.existing(run["accountId"]))
        latest = self.runs.status(self.runs.latest(run["accountId"]))
        self.assertEqual("injected-terminal-failure", latest["waitReason"])
        self.assertEqual(source()["snapshotAt"], latest["snapshotAt"])
        self.assertIsNone(self.runs.latest("foreign-account"))

    def test_progress_children_final_report_are_atomic_and_resume_uses_same_response(self):
        run = self.create()
        calls = []
        def model(env, input_id):
            calls.append(input_id); return response(env, input_id)
        worker = PortfolioAnalysisWorker(self.runs, self.control, lambda scope: None,
            lambda: [{"accountId": "analysis-test", **s} for s in source()["subjects"]], model, lambda report: None,
            lambda: [{"accountId": "analysis-test"}])
        first = True
        while True:
            job = self.control.claim()
            self.assertIsNotNone(job)
            result, children = worker(job)
            if first:
                call_count = len(calls)
                from digital_twin.modules.ai_orchestration.domain.validation_diagnostic import task_failure
                with patch.object(self.control, "portfolio_report_writer", side_effect=ValueError("private payload")):
                    with self.assertRaises(ValueError) as failed:
                        self.control.complete(job, result, children)
                diagnostic = task_failure("portfolio-report", failed.exception)[1]
                self.assertEqual("completion-portfolio-report", diagnostic["reasonCode"])
                self.assertNotIn("private payload", repr(diagnostic))
                with patch.object(self.control, "insert", side_effect=RuntimeError("injected enqueue failure")):
                    with self.assertRaises(RuntimeError): self.control.complete(job, result, children)
                result, children = worker(job)
                self.assertEqual(call_count, len(calls))
                first = False
            if not children:
                staged = self.runs.get("analysis-test", run["analysisId"])["report"]
                self.assertIsNone(self.runs.reports.get("analysis-test", staged["reportId"]))
                with patch.object(self.control, "activity", side_effect=RuntimeError("after report write")):
                    with self.assertRaisesRegex(RuntimeError, "after report write"):
                        self.control.complete(job, result, children)
                self.assertIsNone(self.runs.reports.get("analysis-test", staged["reportId"]))
            self.assertTrue(self.control.complete(job, result, children))
            if not children: break
        saved = self.runs.get("analysis-test", run["analysisId"])
        report = self.runs.reports.get("analysis-test", saved["reportId"])
        self.assertEqual(4, report["coverage"]["subjects"])
        self.assertEqual(len(calls), len(report["execution"]))
        self.assertEqual(4, len(calls))
        self.assertEqual(["S0", "S1"], [row["symbol"] for row in report["qualityReview"]["holdings"]])
        self.assertIsNone(report["qualityReview"]["priorReportCreatedAt"])
        self.assertFalse(self.control.complete(job, result, children))
        with patch("digital_twin.modules.ai_orchestration.infrastructure.mysql_portfolio_reports.review_new_report") as review:
            with self.runs.reports.transaction() as db:
                self.assertEqual(report, self.runs.reports.save_analysis_with_connection(db, staged))
            review.assert_not_called()
        self.assertIsNone(self.runs.reports.get("other", saved["reportId"]))
        self.assertIsNone(self.runs.existing("analysis-test"))
