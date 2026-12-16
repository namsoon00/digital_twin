"""Whole-universe analysis and no duplicate paid step after a persisted reply."""
from copy import deepcopy
from types import SimpleNamespace
import hashlib
import io
import unittest
import zipfile
from unittest.mock import Mock

from digital_twin.modules.ai_orchestration.domain import portfolio_analysis as c
from digital_twin.modules.ai_orchestration.application.portfolio_analysis import PortfolioAnalysisWorker
from digital_twin.modules.ai_orchestration.domain.portfolio_report_document import render_document
from digital_twin.modules.notifications.application.ai_report_message import report_summary
from digital_twin.modules.notifications.infrastructure.notification.transport import TelegramNotifier, NotificationResult
from digital_twin.infrastructure.web.routes.portfolio_reports import portfolio_report_response


def source(count=4):
    return {"snapshotAt": "2026-11-02T00:00:00Z", "subjects": [{"symbol": "S" + str(i), "name": "기업 " + str(i), "scope": "holding" if i < 2 else "watchlist",
        "worldId": "w", "position": {"currency": "KRW", "quantity": 10, "current_price": 100}, "coverage": {}, "answers": [], "openQuestions": []} for i in range(count)]}


def response(envelope, input_id):
    phase, data = envelope["phase"], envelope["data"]
    if phase == "read": return {"sourceIds": [], "reason": "제공된 계좌 사실 외에는 자료가 없습니다."}
    if phase == "review": return {"approved": [s + "." + d for s in data["draft"] for d in data["draft"][s]], "issues": []}
    if phase == "synthesis":
        return {key: {d: {"text": "보유 구조는 확인했지만 사업과 공통 외부 요인은 아직 확인할 수 없습니다.", "status": "unknown", "refs": [],
                         "missing": ["실적 및 외부 요인 근거"]} for d in c.GLOBAL_DIMENSIONS}
                for key in c.synthesis_keys(envelope["protocolVersion"])}
    result = {}
    for subject in data["subjects"]:
        key = next(k for k, r in data["selectedSources"].items()
                   if r["symbol"] == subject["symbol"] and r["kind"] == "position")
        result[subject["symbol"]] = {d: {"text": "사업 판단을 뒷받침할 공시가 아직 없습니다.", "status": "unknown", "refs": [], "missing": ["기업 공시"]} for d in c.DIMENSIONS}
        result[subject["symbol"]]["portfolio"] = {"text": "계좌 자료에서 보유 수량을 확인했습니다.", "status": "partial", "refs": [{"sourceId": key, "field": "quantity"}], "missing": ["최신 가치 근거"]}
    if envelope["protocolVersion"] == c.CITED_VERSION:
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_evidence import citation_catalog
        ids = {(ref["sourceId"], ref["field"]): key for key, ref in citation_catalog(data)[1].items()}
        for claims in result.values():
            for claim in claims.values():
                claim["refs"] = [ids[(ref["sourceId"], ref["field"])] for ref in claim["refs"]]
    return result


def run_fixture(count=4):
    return {"version": c.VERSION, "analysisId": "a" * 64, "accountId": "analysis-test", "requestId": "analysis-test-request", "worldId": "w",
        "source": source(count), "createdAt": "2026-11-02T00:00:01Z", "status": "pending", "phase": "read", "batchIndex": 0,
        "readRound": 0, "step": 0, "completedStep": -1, "results": [], "execution": [], "sendWhenReady": False}


def fake_worker(count=4, version=c.VERSION):
    state = run_fixture(count)
    state.update(version=version, phase="write" if version in c.COMPACT_VERSIONS else "read")
    first = c.task(state, 0); state["taskId"] = first["taskId"]
    runs = SimpleNamespace(state=state)
    runs.get = lambda *_: deepcopy(runs.state)
    runs.checkpoint = lambda job, run: setattr(runs, "state", deepcopy(run))
    control = SimpleNamespace(save_execution_input=lambda job, env: c.digest(env), execution_wait=lambda: None)
    model = Mock(side_effect=response)
    worker = PortfolioAnalysisWorker(runs, control, lambda scope: None,
        lambda: [{"accountId": "analysis-test", **s} for s in state["source"]["subjects"]], model, Mock(), lambda: [{"accountId": "analysis-test"}])
    return worker, runs, model, first


def completed_fixture(count=4, version=c.VERSION):
    worker, runs, model, job = fake_worker(count, version)
    while True:
        result, children = worker(job)
        if not children: return runs.state["report"]
        job = children[0]; runs.state["taskId"] = job["taskId"]


class PortfolioAnalysisTests(unittest.TestCase):
    def test_statement_bundle_leaves_room_for_focused_answer_and_quote(self):
        from digital_twin.modules.ai_orchestration.domain import portfolio_report_batch as batch

        company, _, _ = self.statement_v2_fixture()
        statements = batch.statement_excerpt(company, "S0", "2026-12-01T00:00:00Z")
        statements["metrics"] *= 12
        records = [
            c.source_record("S0", "position", "holding", {"quantity": 5}),
            c.source_record("S0", "reviewed-research", "focus",
                            {"answer": "검토를 마친 원문 답변", "sources": ["a" * 3000]}, "2026-11-01"),
            c.source_record("S0", "reviewed-research", "other", {"answer": "다른 질문에 대한 답변"}, "2026-11-02"),
            c.source_record("S0", "graph:stock", "quote", {"currentPrice": 100, "sourceAsOf": "2026-11-28"}),
            c.source_record("S0", "company-report:statements", "company", statements),
        ]
        selected, counts = batch.select({r["sourceId"]: r for r in records}, ["S0"], prioritize=True,
                                        focus={"symbol": "S0", "caseId": "focus"},
                                        financial_policy=c.STATEMENT_PERIOD_POLICY)
        self.assertEqual({"holding", "focus", "quote", "company"}, {r["originalId"] for r in selected.values()})
        self.assertEqual({"S0": 4}, counts)
        excerpt = selected[records[-1]["sourceId"]]["data"]
        self.assertTrue(excerpt["metrics"])
        self.assertGreater(excerpt["omittedExcerptMetrics"], 0)
        self.assertLessEqual(sum(len(c.encoded(r).encode()) + 100 for r in selected.values()), batch.SUBJECT_BYTES)

    def statement_v2_fixture(self):
        period = {"periodStart": "2026-07-01", "periodEnd": "2026-09-30", "scope": "consolidated",
                  "currency": "USD", "unit": "USD", "accountingStandard": "US-GAAP"}
        filing = {"documentId": "0000000001-26-000001", "kind": "SEC 공시", "form": "10-Q",
                  "publishedAt": "2026-11-01T09:00:00Z", "observedAt": "2026-11-01T10:00:00Z",
                  "sourceRevision": "original-hash", "bodyVerified": True}
        rows = [{**period, "key": key, "label": label, "value": value, "durationBasis": "quarterly",
                 "sourceMetric": key, "sourceDocumentId": filing["documentId"], "provider": "SEC EDGAR"}
                for key, label, value in (("revenue", "매출액", 100), ("operatingIncome", "영업이익", 30))]
        filing["verifiedStatementMetrics"] = rows
        company = {"reportId": "company", "sourceCutoffAt": "2026-11-02T00:00:00Z",
                   "evidence": {"statementCandidates": [{"metrics": rows}], "statementDocuments": [filing]}}
        return company, rows, filing

    def test_statement_v2_authority_identity_time_and_budget(self):
        from digital_twin.modules.ai_orchestration.domain import portfolio_report_batch as b
        company, metrics, filing = self.statement_v2_fixture()
        vendor = {**metrics[0], "provider": "yfinance", "sourceDocumentId": "", "value": 999,
                  "periodStart": "2026-08-01", "periodEnd": "2026-10-31"}
        separate = {**metrics[0], "scope": "separate", "value": 80}
        ytd = {**metrics[0], "durationBasis": "year-to-date", "periodStart": "2026-01-01", "value": 220}
        company["evidence"]["statementCandidates"].append({"metrics": [vendor, separate, ytd]})
        for item in (separate, ytd):
            filing["verifiedStatementMetrics"] = [*filing["verifiedStatementMetrics"], item]
        selected = b.statement_excerpt(company, "S0", "2026-12-01T00:00:00Z")
        self.assertNotIn(999, [row["value"] for row in selected["metrics"]])
        self.assertEqual(4, len({row["statementMetricId"] for row in selected["metrics"]}))
        self.assertEqual([30.0], [row["value"] for row in selected["calculations"]])
        self.assertEqual([], b.statement_excerpt(company, "S0", "2026-10-01T00:00:00Z")["calculations"])
        record = c.source_record("S0", "company-report:statements", "test", selected)
        bounded = b._bounded_statements(record, 450)["data"]
        self.assertEqual([], bounded["metrics"])
        self.assertEqual(4, bounded["omittedExcerptMetrics"])
        self.assertEqual([], bounded["calculations"])

        preview = {**filing, "documentId": "0000000001-26-009999", "form": "8-K", "items": "2.02",
                   "publishedAt": "2026-11-18T00:00:00Z", "observedAt": "2026-11-18T01:00:00Z"}
        provisional = {**vendor, "provider": "SEC EDGAR", "sourceDocumentId": preview["documentId"]}
        unmatched = {**provisional, "sourceDocumentId": filing["documentId"], "periodStart": "",
                     "periodEnd": "2026-10-31"}
        company["evidence"]["statementDocuments"].append(preview)
        company["evidence"]["statementCandidates"] = [{"metrics": [*metrics, vendor, provisional]}]
        result = b.statement_excerpt(company, "S0", "2026-12-01T00:00:00Z")
        self.assertNotIn(999, [row["value"] for row in result["metrics"]])
        company["evidence"]["statementCandidates"] = [{"metrics": [vendor, provisional]}]
        row = b.statement_excerpt(company, "S0", "2026-12-01T00:00:00Z")["metrics"][0]
        self.assertEqual(("official-preliminary", "unconfirmed"), (row["sourceClass"], row["statementState"]))
        company["evidence"]["statementCandidates"] = [{"metrics": [*metrics, unmatched]}]
        result = b.statement_excerpt(company, "S0", "2026-12-01T00:00:00Z")
        row = next(row for row in result["metrics"] if row["key"] == "revenue")
        self.assertEqual(("2026-10-31", "unconfirmed"), (row["periodEnd"], row["statementState"]))
        self.assertEqual([], result["calculations"])

    def test_statement_v2_correction_conflict_and_no_old_value_revival(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_batch import statement_excerpt
        company, metrics, filing = self.statement_v2_fixture()
        amended = {**filing, "documentId": "0000000001-26-000002", "form": "10-Q/A", "correctionState": "amendment",
                   "reportDate": "2026-09-30", "publishedAt": "2026-11-05T01:00:00Z",
                   "observedAt": "2026-11-05T03:00:00Z", "sourceRevision": "amended-hash"}
        new_metric = {**metrics[0], "sourceDocumentId": amended["documentId"], "value": 120}
        amended["verifiedStatementMetrics"] = [new_metric]
        company["evidence"]["statementDocuments"].append(amended)
        candidates = company["evidence"]["statementCandidates"]
        candidates.append({"metrics": [new_metric]})

        def revenue(cutoff):
            return next(row for row in statement_excerpt(company, "S0", cutoff)["metrics"] if row["key"] == "revenue")

        self.assertEqual(100, revenue("2026-11-04T03:00:00Z")["value"])
        self.assertEqual("unconfirmed", revenue("2026-11-06T00:00:00Z")["statementState"])
        amended["correctsSourceDocumentId"] = filing["documentId"]
        self.assertEqual((120, "confirmed"), tuple(revenue("2026-11-06T00:00:00Z")[key] for key in ("value", "statementState")))
        candidates.pop()
        self.assertIn("replacement-not-confirmed", revenue("2026-11-06T00:00:00Z")["selectionIssues"])

    def test_statement_v2_original_parsers_and_point_in_time(self):
        from digital_twin.infrastructure.external_api.opendart_xbrl import parse_opendart_xbrl_archive
        from digital_twin.infrastructure.sec_statement_facts import sec_statement_facts
        from digital_twin.modules.news_intelligence.domain.company_report_evidence import build_company_report_evidence
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_batch import statement_excerpt
        raw = """<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
          xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:ifrs="http://xbrl.ifrs.org/taxonomy/2025-03-27/ifrs-full">
          <xbrli:context id="a"><xbrli:entity><xbrli:segment>
          <xbrldi:explicitMember dimension="ReportingScopeAxis">dart:ConsolidatedMember</xbrldi:explicitMember>
          </xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>2026-01-01</xbrli:startDate>
          <xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period></xbrli:context>
          <xbrli:unit id="won"><xbrli:measure>iso4217:KRW</xbrli:measure></xbrli:unit>
          <ifrs:Revenue contextRef="a" unitRef="won">220</ifrs:Revenue></xbrli:xbrl>"""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("statement.xbrl", raw)
        document = parse_opendart_xbrl_archive(buffer.getvalue(), receipt_no="20260814000001",
                                               symbol="000660", report_code="11012")
        self.assertEqual(1, len(document["statementFacts"]))
        reference = {"datasetId": "opendart.xbrl_facts", "revisionId": "immutable", "subjectKey": "000660",
                     "revisionPersistence": "retained", "providerRevision": "20260814000001:" + document["archiveHash"],
                     "fetchedAt": "2026-08-14T06:01:00Z"}
        signals = {"dartXbrlFacts": {"000660": document}, "externalDataLineage": {"fact": reference}}
        company = {"evidence": build_company_report_evidence("000660", signals, include_statement_policy=True)}
        self.assertEqual([], statement_excerpt(company, "000660", "2026-08-14T09:00:00Z")["metrics"])
        row = statement_excerpt(company, "000660", "2026-08-15T00:00:00Z")["metrics"][0]
        self.assertEqual(("confirmed", "year-to-date", "consolidated", "KRW", 220),
                         tuple(row[key] for key in ("statementState", "durationBasis", "scope", "unit", "value")))
        company["evidence"]["statementOriginals"][0]["sourceReferences"] = []
        self.assertEqual("unconfirmed", statement_excerpt(company, "000660", "2026-08-15T00:00:00Z")["metrics"][0]["statementState"])
        inline = """<h2>Consolidated Statements</h2><xbrli:context id="a">
          <xbrli:identifier>0000000001</xbrli:identifier>
          <xbrli:startDate>2026-01-01</xbrli:startDate><xbrli:endDate>2026-03-31</xbrli:endDate>
          </xbrli:context><xbrli:unit id="u"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
          <ix:nonfraction name="us-gaap:OperatingIncomeLoss" contextref="a" unitref="u" scale="3">1,025</ix:nonfraction>
          <ix:nonfraction name="us-gaap:OperatingIncomeLoss" contextref="a" unitref="u" scale="3">10,25</ix:nonfraction>"""
        self.assertEqual([1025000], [fact["value"] for fact in sec_statement_facts(inline, "1")])
        self.assertEqual([], sec_statement_facts(inline, "2"))

    def test_statement_v2_runs_write_review_synthesis_and_final_validation(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_evidence import citation_catalog
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_quality import review_new_report

        company, _, _ = self.statement_v2_fixture()
        worker, runs, model, job = fake_worker(1, c.CITED_VERSION)
        runs.state["financialPeriodPolicy"] = c.STATEMENT_PERIOD_POLICY
        runs.state["source"]["subjects"][0]["companyReport"] = company

        def reply(envelope, input_id):
            c.validate_input(envelope)
            phase, data = envelope["phase"], envelope["data"]
            self.assertEqual(c.STATEMENT_PERIOD_POLICY, data["financialPeriodPolicy"])
            result = response(envelope, input_id)
            if phase == "write":
                refs = citation_catalog(data)[1]
                metric = next(key for key, ref in refs.items() if ref["field"] == "metrics.0.value")
                calculation = next(key for key, ref in refs.items() if ref["field"] == "calculations.0.value")
                result["S0"]["business"] = {"text": "영업이익률을 확인했습니다.", "status": "supported",
                                             "refs": [calculation], "missing": []}
                result["S0"]["value"] = {"text": "매출이 증가했습니다.", "status": "supported", "refs": [metric], "missing": []}
            if phase == "review" and "S0" in data["draft"]:
                self.assertEqual("unknown", data["draft"]["S0"]["value"]["status"])
                cited = [field for source in data["citedSources"].values() for field in source["fields"].values()]
                self.assertTrue(any(field["context"].get("operation") == "operatingMargin" for field in cited))
            if phase == "synthesis":
                ref = next(key for key, ref in citation_catalog(data)[1].items() if ref["field"] == "claims.business.text")
                result["portfolio"]["overview"] = {"text": "영업이익률을 확인했습니다.", "status": "supported",
                                                    "refs": [int(ref[1:])], "missing": []}
            return result

        model.side_effect = reply
        while True:
            _, children = worker(job)
            if not children:
                break
            job = children[0]
            runs.state["taskId"] = job["taskId"]
        report = runs.state["report"]
        self.assertTrue(review_new_report(report)["holdings"][0]["datedBusinessEvidence"])
        self.assertEqual("supported", report["overall"]["overview"]["status"])
        self.assertIn("단일 분기 · 연결 · USD · 단위 USD", render_document(report))
        self.assertIn("단일 분기 · 연결 · USD · 단위 USD", report_summary(report)["body"])
        self.assertIn("인용 실적 기간 ·", report_summary(report)["body"])
        self.assertIn("공시 발표 ·", render_document(report))
        for record in report["subjects"][0]["sources"].values():
            if record["kind"] == "company-report:statements":
                record["data"]["calculations"][0]["value"] = 90
        with self.assertRaisesRegex(ValueError, "calculation"):
            review_new_report(report)

    def test_recent_financials_use_statement_period_and_traceable_metrics_within_budget(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_batch import recent_financial_record

        def statement(name, period, captured, metrics):
            return c.source_record("S0", "company-report:recentFinancials", name,
                                   {"period": period, "metrics": metrics}, captured)

        metric = {"key": "operatingCashFlow", "value": 83, "official": True, "sourceDocumentId": "Q3",
                  "durationBasis": "year-to-date", "comparison": {"basis": "year-over-year", "previousValue": 20}}
        vendor = statement("aggregate", "2026-06-30", "2026-12-07", [{"key": "revenue", "value": 8}])
        filing = statement("filing", "2026-09-30", "2026-11-02",
                           [{"key": "revenue", "value": 12, "sourceReferences": ["x" * 1400]}, metric])
        original = deepcopy(filing)
        chosen = recent_financial_record([vendor, filing], 850)
        self.assertEqual("filing", chosen["originalId"])
        self.assertEqual([metric], chosen["data"]["metrics"])
        self.assertEqual(1, chosen["data"]["omittedExcerptMetrics"])
        self.assertEqual(original, filing)
        vendor["data"]["period"] = "2026-09-30"
        self.assertEqual(chosen, recent_financial_record([filing, vendor], 850))
        vendor["data"]["period"] = "2026-10-31"
        self.assertEqual(vendor, recent_financial_record([filing, vendor], 850))
        self.assertIsNone(recent_financial_record([filing, vendor], 60))

    def test_attributable_operating_adjustment_and_cutoff_reach_only_new_cited_batches(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_batch import financial_excerpt, review_data
        from digital_twin.modules.reasoning.domain.observation_checkpoint import CheckpointNotReady

        adjustment = {"key": "cryptoAssetUnrealizedGainLossOperating", "value": -3, "official": True,
                      "sourceDocumentId": "filing", "durationBasis": "quarterly"}
        entry = {"period": "2026-09-30", "metrics": [adjustment]}
        self.assertFalse(financial_excerpt(entry)["metrics"])
        self.assertEqual([adjustment], financial_excerpt(entry, include_operating_adjustments=True)["metrics"])
        untraced = {"metrics": [{**adjustment, "sourceDocumentId": ""}]}
        self.assertFalse(financial_excerpt(untraced, include_operating_adjustments=True)["metrics"])
        worker, runs, _, _ = fake_worker(1, c.CITED_VERSION)
        worker.evidence = Mock(side_effect=CheckpointNotReady("checkpoint-expired"))
        state = runs.state
        state["source"]["subjects"][0]["companyReport"] = {"reportId": "filing", "sourceCutoffAt": "2026-11-01",
            "evidence": {"recentFinancials": [entry, {**entry, "period": "2026-12-31"}]}}
        state["batch"] = worker._prepare(state)
        self.assertEqual(["checkpoint-expired"], state["batch"]["metadata"]["S0"]["checkpointConditions"])
        data = worker._data(state)
        selected = [r["data"] for r in data["selectedSources"].values() if r["kind"] == "company-report:recentFinancials"]
        self.assertEqual([entry], selected)
        for phase, packet in (("write", data), ("review", review_data(data, {}, prioritize=True))):
            self.assertIn("단일 분기 손익", c.prompt(phase, packet, c.CITED_VERSION))
            legacy = {k: v for k, v in packet.items() if k != "financialPeriodPolicy"}
            self.assertNotIn("단일 분기 손익", c.prompt(phase, legacy, c.CITED_VERSION))

    def test_synthesis_publishes_independently_approved_scoped_claim_without_extra_call(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_evidence import citation_catalog

        worker, runs, model, job = fake_worker(1, c.CITED_VERSION)
        def model_reply(envelope, input_id):
            c.validate_input(envelope)
            proposal = response(envelope, input_id)
            if envelope["promptVersion"] == c.NUMBERED_SYNTHESIS_VERSION + "-synthesis":
                evidence_id = next(key for key, ref in citation_catalog(envelope["data"])[1].items()
                                   if ref["field"] == "position.quantity")
                checked = {"text": "계좌 스냅샷에서 이 기업의 보유 수량을 확인했습니다.", "status": "partial",
                           "refs": [int(evidence_id[1:])], "missing": ["사업 위험에 미치는 영향"]}
                proposal["scoped"]["portfolio"] = checked
                proposal["scoped"]["overview"] = checked
                proposal["portfolio"]["portfolio"] = {**checked, "text": "수량으로 공통 위험까지 확인했습니다."}
            if envelope["promptVersion"] == c.NUMBERED_SYNTHESIS_VERSION + "-review":
                return {"approved": ["scoped.portfolio"],
                        "issues": [{"key": "portfolio.portfolio", "reason": "공통 위험을 확인할 수 없습니다."}]}
            return proposal
        model.side_effect = model_reply
        while True:
            _, children = worker(job)
            if not children:
                break
            job = children[0]
            runs.state["taskId"] = job["taskId"]
        report = runs.state["report"]
        self.assertEqual(4, model.call_count)
        self.assertEqual({"synthesis": 0, "scoped": 1, "withheld": 3}, report["synthesisCoverage"])
        self.assertEqual("cited-subset", report["overall"]["portfolio"]["scope"])
        self.assertEqual("unknown", report["overall"]["overview"]["status"])
        body = report_summary(report)["body"]
        self.assertIn("범위 한정 1 · 보류 3", body)
        self.assertIn("보유 구조와 위험 · 확인된 범위", body)
        self.assertIn("<small>확인된 범위</small>", render_document(report))

    def test_numbered_synthesis_rejects_internal_ids_and_highlights_keep_original_limits(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_evidence import company_highlights
        report = completed_fixture(2, c.CITED_VERSION)
        subj = report["subjects"][0]
        fact = c.source_record(subj["symbol"], "company-report:recentFinancials", "source",
                               {"metrics": [{"key":"operatingCashFlow", "value": 12}]}, report["createdAt"])
        subj["sources"][fact["sourceId"]] = fact
        claim = {"status": "partial", "reviewStatus": "approved", "text": "영업현금 유입을 확인했습니다.",
                 "missing": ["투자 지출 비교"], "refs": [{"sourceId": fact["sourceId"], "field": "metrics.0.value"}]}
        subj["claims"]["business"] = claim
        report["companyHighlights"] = company_highlights(report["subjects"])
        self.assertEqual([{"symbol": subj["symbol"], "dimension": "business"}], report["companyHighlights"])
        report["contentHash"] = c.digest({k:v for k,v in report.items() if k != "contentHash"})
        body = report_summary(report)["body"]
        self.assertIn(claim["text"], body)
        self.assertIn("남은 확인 · 투자 지출 비교", body)
        claim["reviewStatus"] = "not-approved"
        self.assertEqual([], company_highlights(report["subjects"]))

        run = run_fixture(1)
        run.update(results=[subj], version=c.CITED_VERSION, synthesisVersion=c.NUMBERED_SYNTHESIS_VERSION)
        data = c.synthesis_data(run)
        old = c.freeze(c.task(run, 0), "synthesis", data, c.SCOPED_SYNTHESIS_VERSION)
        c.validate_input(old)
        new = c.freeze(c.task(run, 0), "synthesis", data, c.NUMBERED_SYNTHESIS_VERSION)
        c.validate_input(new)
        spec = new["outputSchema"]["properties"]["portfolio"]["properties"]["overview"]["properties"]["refs"]["items"]
        self.assertEqual("integer", spec["type"])
        draft = response(new, "input")
        draft["portfolio"]["overview"] = {**draft["portfolio"]["overview"], "text":"보유 수량이 기록됐습니다.",
                                           "status":"partial"}
        for invalid in (fact["sourceId"], True, 0, spec["maximum"] + 1):
            draft["portfolio"]["overview"]["refs"] = [invalid]
            normalized = c.admit_draft(draft, data, synthesis=True, version=c.NUMBERED_SYNTHESIS_VERSION)
            self.assertEqual("unknown", normalized["portfolio"]["overview"]["status"])

    def test_synthesis_keeps_original_metric_context_and_recovers_issued_citations(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_batch import review_data
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_evidence import citation_catalog

        run = run_fixture(1)
        run.update(version=c.CITED_VERSION, synthesisVersion=c.SYNTHESIS_VERSION)
        subject = completed_fixture(1)["subjects"][0]
        period = "2026-09-30"
        filing = c.source_record("S0", "company-report:recentFinancials", "filing", {"period": period,
            "metrics": [{"key": "operatingCashFlow", "label": "영업현금흐름", "value": 50,
                         "currency": "KRW", "unit": "백만원", "sourceDocumentId": "filing"}]},
            "2026-11-01T00:00:00Z")
        key = filing["sourceId"]
        subject["sources"][key] = filing
        subject["claims"]["business"] = {"text": "영업활동에서 현금이 유입됐습니다.", "status": "partial",
            "reviewStatus": "approved", "missing": ["지속 가능성의 근거"], "refs": [{"sourceId": key, "field": "metrics.0.value"}]}
        run["results"] = [subject]
        data = c.synthesis_data(run)
        ids = citation_catalog(data)[1]
        evidence_id = next(key for key, ref in ids.items() if ref["field"] == "claims.business.text")
        claim = {"text": f"영업활동에서 현금이 유입됐습니다. ({evidence_id})", "status": "partial",
                 "refs": [evidence_id], "missing": ["지속 가능성의 근거"]}
        raw = {"portfolio": {name: {**claim} for name in c.GLOBAL_DIMENSIONS}}
        draft = c.admit_draft(raw, data, synthesis=True, version=c.SYNTHESIS_VERSION)
        self.assertEqual("영업활동에서 현금이 유입됐습니다.", draft["portfolio"]["overview"]["text"])
        frozen = review_data(data, draft, prioritize=True)
        cited = frozen["citedSources"][ids[evidence_id]["sourceId"]]["fields"]["claims.business.text"]["context"]
        self.assertEqual("영업현금흐름", cited["evidence"][0]["label"])
        self.assertEqual({"period": period, "currency": "KRW", "unit": "백만원", "sourceDocumentId": "filing"},
                         cited["evidence"][0]["context"])
        self.assertEqual("unknown", c.admit_draft(raw, data, synthesis=True, version=c.CITED_VERSION)["portfolio"]["overview"]["status"])
        position_id = next(key for key, ref in ids.items() if ref["field"] == "position.quantity")
        raw["portfolio"]["overview"]["text"] = f"영업현금이 유입됐습니다. ({position_id})"
        recovered = c.admit_draft(raw, data, synthesis=True, version=c.SYNTHESIS_VERSION)["portfolio"]["overview"]
        self.assertEqual([ids[evidence_id], ids[position_id]], recovered["refs"])
        for invalid in (f"영업현금이 999억원입니다. ({evidence_id})", "영업현금이 유입됐습니다. (F99999)"):
            raw["portfolio"]["overview"]["text"] = invalid
            self.assertEqual("unknown", c.admit_draft(raw, data, synthesis=True, version=c.SYNTHESIS_VERSION)["portfolio"]["overview"]["status"])

    def test_quality_review_requires_scoped_dated_evidence_and_reviewed_impact(self):
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_quality import review_new_report

        current = completed_fixture(1)
        subject = current["subjects"][0]
        prior = deepcopy(current)
        prior["createdAt"] = "2026-11-02T01:00:00Z"
        current["createdAt"] = "2026-11-03T01:00:00Z"
        filing = c.source_record("S0", "company-report:recentFinancials", "filing", {
            "metrics": [{"value": 125, "period": "2026-09-30", "currency": "KRW", "sourceDocumentId": "filing"}]
        }, "2026-11-02T03:00:00Z")
        answer = c.source_record("S0", "reviewed-research", "answer", {
            "judgmentImpact": {"effect": "maintained", "reason": "공시로 현금흐름을 확인함"}
        }, "2026-11-02T03:00:00Z")
        position = c.source_record("S0", "position", "position", {"account_weight_pct": 30}, "2026-11-02T03:00:00Z")
        subject["position"]["account_weight_pct"] = 30
        for dimension, source, field in (("business", filing, "metrics.0.value"),
                                         ("research", answer, "judgmentImpact.reason"),
                                         ("portfolio", position, "account_weight_pct")):
            source_id = source["sourceId"]
            subject["sources"][source_id] = source
            subject["claims"][dimension] = {"text": "확인된 설명", "status": "supported", "reviewStatus": "approved",
                                             "refs": [{"sourceId": source_id, "field": field}], "missing": []}
        prior["subjects"][0]["claims"]["research"] = {**subject["claims"]["research"], "text": "이전 설명"}
        result = review_new_report(current, prior)["holdings"][0]
        self.assertEqual("changed-text", result["comparison"])
        self.assertTrue(result["datedBusinessEvidence"])
        self.assertFalse(result["datedValuationEvidence"])
        self.assertTrue(result["reviewedResearchImpact"])
        self.assertTrue(result["newReviewedAnswerCited"])
        self.assertTrue(result["weightBacked"])
        self.assertEqual("missing", result["nextCheck"])
        filing["data"]["metrics"][0].pop("currency")
        answer["symbol"] = "OTHER"
        prior["accountId"] = "foreign"
        result = review_new_report(current, prior)["holdings"][0]
        self.assertFalse(result["datedBusinessEvidence"])
        self.assertFalse(result["reviewedResearchImpact"])
        self.assertEqual("no-prior-review", result["comparison"])

    def test_every_subject_and_dimension_survives_missing_graph_with_auditable_refs(self):
        report = completed_fixture()
        self.assertEqual(4, report["coverage"]["subjects"])
        self.assertEqual(4, report["coverage"]["withGaps"])
        self.assertEqual({"S0", "S1", "S2", "S3"}, {s["symbol"] for s in report["subjects"]})
        for subject in report["subjects"]:
            self.assertEqual(set(c.DIMENSIONS), set(subject["claims"]))
            ref = subject["claims"]["portfolio"]["refs"][0]
            self.assertEqual(10, c.field(subject["sources"][ref["sourceId"]]["data"], ref["field"]))
        self.assertIn("기업 3", render_document(report))
        artifact = report_summary(report)
        self.assertEqual(hashlib.sha256(artifact["document"]["html"].encode()).hexdigest(), artifact["document"]["sha256"])
        self.assertIn("전체 4종목", artifact["body"])
        worker, runs, model, job = fake_worker(13, c.BATCHED_VERSION)
        def wrapped_response(envelope, input_id):
            result = response(envelope, input_id)
            if envelope["phase"] == "write":
                for claims in result.values():
                    claims["portfolio"]["refs"][0]["field"] = "data.quantity"
            return result
        model.side_effect = wrapped_response
        while True:
            _, children = worker(job)
            if runs.state["phase"] == "review" and runs.state["batch"]["subjects"][0]["symbol"] == "S0":
                # A restart may encounter the saved raw reply and a draft
                # created before support for schema wrapper paths.
                runs.state["batch"]["draft"] = {symbol: {dim: c.missing_claim("이전 검증에서 보류")
                    for dim in c.DIMENSIONS} for symbol in runs.state["batch"]["draft"]}
            if not children:
                break
            job = children[0]
            runs.state["taskId"] = job["taskId"]
        self.assertEqual(["write", "review", "write", "review", "synthesis", "review"],
            [call.args[0]["phase"] for call in model.call_args_list])
        self.assertEqual(13, runs.state["report"]["coverage"]["subjects"])
        for call in model.call_args_list:
            env = call.args[0]
            c.validate_input(env)
            if env["phase"] == "review":
                self.assertNotIn("selectedSources", env["data"])
                if len(env["data"]["draft"]) > 1:
                    self.assertTrue(all(r["fields"]["quantity"]["value"] == 10 for r in env["data"]["citedSources"].values()))
        cited_report = completed_fixture(13, c.CITED_VERSION)
        self.assertEqual(6, len(cited_report["execution"]))
        self.assertEqual(c.NUMBERED_SYNTHESIS_VERSION, cited_report["synthesisVersion"])
        self.assertEqual([c.NUMBERED_SYNTHESIS_VERSION + "-synthesis", c.NUMBERED_SYNTHESIS_VERSION + "-review"],
                         [row["promptVersion"] for row in cited_report["execution"][-2:]])
        self.assertEqual(13, cited_report["coverage"]["subjects"])
        html = render_document(cited_report)
        self.assertLess(html.index("보유 종목부터 확인"), html.index("전체 종합"))
        self.assertIn("다시 확인할 조건", report_summary(cited_report)["body"])
        deferred_report = deepcopy(cited_report)
        deferred_report["overall"]["market"] = c.missing_claim("추가 시장 근거가 필요합니다.")
        deferred_report["overall"]["priorities"] = c.missing_claim("추가 확인 기준 검토를 보류했습니다.")
        deferred_report["contentHash"] = c.digest({key: value for key, value in deferred_report.items() if key != "contentHash"})
        body = report_summary(deferred_report)["body"]
        self.assertIn("계좌 자료 기준", body)
        self.assertIn("종합 판단 보류 · 전체 판단 / 시장·산업 / 보유 구조와 위험 / 다음 확인", body)
        self.assertNotIn("추가 시장 근거가 필요합니다.", body)
        legacy = deepcopy(report)
        legacy.pop("synthesisVersion", None)
        legacy["overall"] = {k: c.missing_claim("검증할 근거 부족") for k in legacy["overall"]}
        legacy["contentHash"] = c.digest({k: v for k, v in legacy.items() if k != "contentHash"})
        body = report_summary(legacy)["body"]
        self.assertEqual(1, body.count("종합 판단 보류"))
        self.assertNotIn("미확인: 검증할 근거 부족", body)

    def test_cached_response_and_completed_transition_are_not_called_again(self):
        worker, runs, model, job = fake_worker(1)
        worker(job)
        self.assertEqual(1, model.call_count)
        worker(job)  # Crash after progress commit, before central task completion.
        self.assertEqual(1, model.call_count)
        state = run_fixture(1); state["taskId"] = job["taskId"]
        batch = worker._prepare(state); state["batch"] = batch
        env = c.freeze(job, "read", {**worker._data(state), "availableSources": c.catalog(batch["records"])})
        state["work"] = {"envelope": env, "inputId": "cached-input", "response": {"sourceIds": [], "reason": "읽기 완료"}, "respondedAt": "2026-11-02T00:00:01Z"}
        runs.state = state
        worker(job)
        self.assertEqual(1, model.call_count)

    def test_bad_scope_unread_citation_and_frozen_prompt_mutation_are_rejected(self):
        worker, runs, model, job = fake_worker(1)
        state = runs.state; state["batch"] = worker._prepare(state)
        data = worker._data(state)
        env = c.freeze(job, "write", data)
        draft = response(env, "input")
        c.validate_draft(draft, data)
        draft["S0"]["portfolio"]["refs"][0]["sourceId"] = "not-read"
        with self.assertRaises(ValueError): c.validate_draft(draft, data)
        draft = response(env, "input"); draft["OTHER"] = draft.pop("S0")
        with self.assertRaises(ValueError): c.validate_draft(draft, data)
        numeric = response(env, "input"); numeric["S0"]["portfolio"]["text"] = "수익률이 99%입니다."
        with self.assertRaises(ValueError): c.validate_draft(numeric, data)
        admitted = c.admit_draft(numeric, data)
        self.assertEqual("unknown", admitted["S0"]["portfolio"]["status"])
        env["data"]["subjects"][0]["symbol"] = "FOREIGN"
        with self.assertRaises(Exception): c.validate_input(env)
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_batch import select
        macro = {"sourceWorldId": "market:shared:global", "value": 4.25}
        records = [c.source_record(symbol, "graph:macro-print", "macro-id", macro) for symbol in ("S0", "S1")]
        selected, counts = select({r["sourceId"]: r for r in records}, ("S0", "S1"))
        self.assertEqual(1, len(selected))
        self.assertEqual({"S0": 1, "S1": 1}, counts)
        other = deepcopy(records[1]); other["data"]["accountId"] = "acct"
        selected, _ = select({records[0]["sourceId"]: records[0], other["sourceId"]: other}, ("S0", "S1"))
        self.assertEqual(2, len(selected))
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_batch import financial_excerpt, review_data
        published = {"observationId": "filing", "period": "2025-12-31", "publishedAt": "2026-04-01",
            "metrics": [{"key": "revenue", "period": "2025-12-31", "currency": "KRW", "value": 250,
                         "scope": "CFS", "sourceDocumentId": "filing-1", "provider": "OpenDART", "unused": "x" * 10_000,
                         "comparison": {"previousPeriod": "2024-12-31", "previousValue": 200, "basis": "year-over-year"}}]}
        excerpt = financial_excerpt(published)
        self.assertEqual(250, excerpt["metrics"][0]["value"])
        self.assertNotIn("unused", excerpt["metrics"][0])
        filing = c.source_record("S0", "company-report:annualFinancials", "filing", excerpt, "2026-04-01")
        draft = {"S0": {"business": {"refs": [{"sourceId": filing["sourceId"], "field": "metrics.0.comparison.previousValue"}]}}}
        witness = review_data({"selectedSources": {filing["sourceId"]: filing}}, draft)["citedSources"][filing["sourceId"]]
        self.assertEqual(200, witness["fields"]["metrics.0.comparison.previousValue"]["value"])
        self.assertEqual("filing-1", witness["fields"]["metrics.0.comparison.previousValue"]["context"]["sourceDocumentId"])
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_evidence import citation_catalog
        data["selectedSources"][filing["sourceId"]] = filing
        model_env = c.freeze(job, "write", data, c.CITED_VERSION)
        self.assertNotIn('"selectedSources"', model_env["prompt"])
        ids = citation_catalog(data)[1]
        key = next(k for k, ref in ids.items() if ref["field"] == "metrics.0.value")
        proposed = response(model_env, "input")
        proposed["S0"]["business"] = {"text": "공시에서 매출을 확인했습니다.", "status": "partial",
                                     "refs": [key], "missing": ["현금흐름"]}
        approved = c.admit_draft(proposed, data, version=c.CITED_VERSION)
        self.assertEqual(ids[key], approved["S0"]["business"]["refs"][0])
        foreign = {**filing, "symbol": "OTHER", "sourceId": "foreign-filing"}
        data["selectedSources"][foreign["sourceId"]] = foreign
        # Rebuild the map after introducing a second company's evidence.
        foreign_id = next(k for k, ref in citation_catalog(data)[1].items() if ref["sourceId"] == "foreign-filing")
        for bad in ("F-invented", "metrics.0.value", foreign_id):
            proposed["S0"]["business"]["refs"] = [bad]
            self.assertEqual("unknown", c.admit_draft(proposed, data, version=c.CITED_VERSION)["S0"]["business"]["status"])

    def test_review_rejection_is_visible_and_not_sent_as_approved_claim(self):
        worker, runs, model, job = fake_worker(1)
        state = runs.state; state["batch"] = worker._prepare(state)
        data = worker._data(state); draft = response(c.freeze(job, "write", data), "input")
        reviewed = c.reviewed(draft, {"approved": ["S0.portfolio"], "issues": [{"key": "S0.portfolio", "reason": "시각 미확인"}]}, c.DIMENSIONS)
        self.assertEqual("unknown", reviewed["S0"]["portfolio"]["status"])
        self.assertEqual([], reviewed["S0"]["portfolio"]["refs"])

    def test_summary_and_file_resume_independently_and_unknown_upload_is_not_repeated(self):
        document = report_summary(completed_fixture())["document"]
        notifier = TelegramNotifier("123:test", "100")
        notifier.post_message = Mock(return_value=NotificationResult(True, "Telegram", metadata={"messageIds": ["1"], "receiptVerified": True, "destinationVerified": True}))
        notifier.post_document = Mock(return_value=NotificationResult(True, "Telegram", metadata={"documentMessageId": "2"}))
        saved = []
        first = notifier.send_report_resumable("summary", document, on_checkpoint=lambda p: saved.append(deepcopy(p)))
        self.assertTrue(first.delivered)
        self.assertTrue(first.metadata["documentReceiptVerified"])
        second = notifier.send_report_resumable("summary", document, checkpoint=saved[-1], on_checkpoint=lambda p: saved.append(deepcopy(p)))
        self.assertTrue(second.delivered)
        self.assertEqual(1, notifier.post_message.call_count); self.assertEqual(1, notifier.post_document.call_count)
        uncertain = deepcopy(saved[-1]); uncertain["document"]["state"] = "sending"
        self.assertFalse(notifier.send_report_resumable("summary", document, checkpoint=uncertain, on_checkpoint=lambda p: None).delivered)
        self.assertEqual(1, notifier.post_document.call_count)
        foreign = deepcopy(saved[-1]); foreign["document"]["destinationFingerprint"] = "other"
        self.assertFalse(notifier.send_report_resumable("summary", document, checkpoint=foreign, on_checkpoint=lambda p: None).delivered)

    def test_analysis_endpoints_require_owner_and_read_never_starts_work(self):
        req = SimpleNamespace(command="GET", share_access=lambda: SimpleNamespace(role="viewer"), send_payload=Mock(), ensure_writable=Mock(return_value=False), read_json_body=Mock())
        factory = Mock()
        portfolio_report_response(req, "/api/ai-reports/analyses", {}, factory)
        self.assertEqual(403, req.send_payload.call_args.args[0]); factory.assert_not_called()
        req.share_access = lambda: SimpleNamespace(role="owner")
        service = SimpleNamespace(analysis=Mock(return_value=None), analyze=Mock()); factory.return_value = service
        portfolio_report_response(req, "/api/ai-reports/analyses", {"accountId": ["analysis-test"]}, factory)
        factory.assert_called_once_with(writable=False); service.analyze.assert_not_called()
        factory.reset_mock(); req.command = "POST"
        portfolio_report_response(req, "/api/ai-reports/analyses", {}, factory)
        factory.assert_not_called()
        path = "/api/ai-reports/analyses/" + "a" * 64 + "/resume"
        portfolio_report_response(req, path, {}, factory)
        factory.assert_not_called()
        req.ensure_writable.return_value = True
        req.read_json_body.return_value = {"accountId": "analysis-test"}
        service.resume_analysis = Mock(return_value={"status": "pending"})
        portfolio_report_response(req, path, {}, factory)
        service.resume_analysis.assert_called_once_with("analysis-test", "a" * 64)
        self.assertEqual(202, req.send_payload.call_args.args[0])


class HoldingResearchFocusTests(unittest.TestCase):
    def test_reviewed_question_preserves_fact_sources_remaining_work_and_publication_wait(self):
        from digital_twin.modules.ai_orchestration.domain import portfolio_research_focus as f, research_repeat
        from digital_twin.modules.ai_orchestration.domain.portfolio_report import reviewed_question
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_quality import review_new_report
        from test_ai_portfolio_report import question, NOW
        case = question()
        contract = {"target": "사업 실적", "period": "2026년 2분기", "answerCriterion": "같은 단위의 매출과 비용 확인"}
        case.update(questionContract=contract, capability="research", status="waiting")
        review = case["questionAssessment"]
        review["sources"][0]["documentHash"] = "original-document"
        review.update(questionContract=contract, missingRequirements=["부문 보강", "비용 표의 단위"],
            answerParts={"confirmed": [{"text": "공시에서 매출 증가를 확인했습니다.", "evidenceIds": ["fact-test"]}],
                         "gaps": [{"requirementIndex": 0, "role": "supplementary", "cause": "future-data", "nextAction": "다음 분기 보고서를 확인합니다."},
                                  {"requirementIndex": 1, "role": "essential", "cause": "verification-needed", "nextAction": "손익계산서 표의 통화와 단위를 대조합니다."}]})
        scope = (case["accountId"], case["symbol"], case["worldId"])
        answer = reviewed_question(case, *scope, NOW)
        candidates = f.candidates([case], [answer], *scope, NOW)
        focus = f.select({"subjects": [{"symbol": case["symbol"], "scope": "holding", "answers": [answer],
                                       "focusCandidates": candidates}]}, {})
        self.assertEqual("비용 표의 단위", focus["need"])
        report = completed_fixture(1)
        report["researchFocus"] = f.report_progress(focus, [])
        report["contentHash"] = c.digest({k:v for k,v in report.items() if k != "contentHash"})
        details = report["researchFocus"]["evidenceDetails"]
        self.assertEqual(["fact-test"], next(row for row in details if row["label"] == "당시 확인된 사실")["evidenceIds"])
        self.assertIn("손익계산서 표의 통화", report_summary(report)["body"])
        html = render_document(report)
        self.assertIn('href="https://example.com/report"', html)
        self.assertIn("다음 분기 보고서를 확인합니다.", html)
        dated = deepcopy(report)
        dated["periodDisplayVersion"] = 1
        dated["researchFocus"] = f.report_progress({**focus, "state": "waiting"}, [], show_periods=True)
        dated["contentHash"] = c.digest({k: v for k, v in dated.items() if k != "contentHash"})
        body = report_summary(dated)["body"]
        self.assertIn("질문 대상 기간 · 2026년 2분기", body)
        self.assertIn("마지막 답변 검토일 · 2026-11-01 KST", body)
        self.assertLess(body.index("이어가는 조사"), body.index(case["question"]))
        self.assertNotIn("당시 확인된 사실", body)
        full = render_document(dated)
        self.assertLess(full.index("전체 종합"), full.index("이어가는 조사"))
        self.assertIn("당시 확인된 사실", full)
        self.assertEqual(2, review_new_report(report)["questionEvidence"]["withNextAction"])
        candidate = deepcopy(candidates[0])
        def compared():
            current = {"symbol": case["symbol"], "scope": "holding", "answers": [answer], "focusCandidates": [candidate]}
            return f.select({"subjects": [current]}, {"researchFocus": focus})["evidencePlan"]["confirmed"][0]["comparison"]
        self.assertEqual("retained", compared())
        candidate["evidencePlan"]["confirmed"][0]["text"] = "같은 공시에서 비교 기간을 다시 검토했습니다."
        self.assertEqual("changed-explanation", compared())
        candidate["sources"][0]["documentHash"] = "revised-document"
        self.assertEqual("new-citation", compared())
        candidate["lastConclusion"] = "정정된 공시에서 비용 증가가 확인되어 마진 회복 판단이 약해졌습니다."
        old = {**focus, "lastConclusion": "매출 증가로 마진 회복 가능성을 열어 두었습니다."}
        subject = {"symbol": case["symbol"], "scope": "holding", "answers": [answer],
                   "focusCandidates": [candidate]}
        updated = f.report_progress(f.select({"subjects": [subject]}, {"researchFocus": old}), [])
        self.assertIn("이전 판단 · " + old["lastConclusion"], updated["lines"])
        self.assertIn("새 근거 검토 후 판단 · " + candidate["lastConclusion"], updated["lines"])
        candidate["sources"][0]["documentHash"] = old["sources"][0]["documentHash"]
        same_document = f.select({"subjects": [subject]}, {"researchFocus": old})
        self.assertNotIn("previousConclusion", same_document)
        research_repeat.initialize(case)
        research_repeat.remember(case, "planned")
        for gap in review["answerParts"]["gaps"]:
            gap["cause"] = "future-data"
        self.assertEqual("awaiting-publication", research_repeat.admission(case, "planned"))
        review["awaitingPublicationMaterials"] = []
        self.assertEqual("awaiting-publication", research_repeat.admission(case, "scheduled"))
        case["researchSourceState"] = {"fingerprints": ["new-filing"]}
        self.assertEqual("", research_repeat.admission(case, "planned"))

    def test_daily_question_continuity_and_exact_evidence_reuse(self):
        from digital_twin.modules.ai_orchestration.domain import portfolio_research_focus as f
        from digital_twin.modules.ai_orchestration.domain.portfolio_report_evidence import compact_answer
        worker, runs, model, job = fake_worker(1, c.CITED_VERSION)
        raw = runs.state['source']; sub = raw['subjects'][0]
        scope = dict(accountId='analysis-test', symbol='S0', worldId='w')
        case = {**scope, 'caseId': 'case', 'capability': 'research', 'status': 'blocked',
                'questionContract': {'target': '영업현금', 'period': '비교 분기', 'answerCriterion': '공시 원문 비교'},
                'question': '영업현금 유입이 계속됐습니까?'}
        answer = {'caseId': 'case', 'answerStatus': 'partial', 'question': case['question'],
                  'answer': '영업현금 유입은 확인했고 반복 여부는 미확인입니다.', 'at': '2026-11-01T00:00:00Z',
                  'missingRequirements': ['다음 분기 공시'], 'researchReviewInputId': 'original-review'}
        sub['answers'] = [answer]
        def baseline():
            sub['focusCandidates'] = f.candidates([case, {**case,'accountId':'other'},
                {**case,'worldId':'other'}], sub['answers'], *scope.values())
            self.assertEqual(1, len(sub['focusCandidates']))
            return f.select(raw, None)
        first = baseline()
        record = c.source_record('S0', 'reviewed-research', 'case', compact_answer(answer), answer['at'])
        src = {record['sourceId']:record}
        claim = {'status':'partial','text':answer['answer'],'refs':[{'sourceId':record['sourceId'],'field':'answer'}],
                 'reviewStatus':'approved','missing':['다음 분기 공시']}
        previous = {'reportId':'previous', 'researchFocus':first,'subjects':[{'symbol':'S0','scope':'holding',
            'sources':src,'claims':{'research':claim}}]}
        focus = f.select(raw, previous)
        self.assertEqual('waiting', focus['state'])
        other = {**sub['focusCandidates'][0], 'caseId': 'other', 'freshOpportunity': True}
        alternatives = {'subjects': [{**sub, 'focusCandidates': [sub['focusCandidates'][0], other]}]}
        self.assertEqual('other', f.select(alternatives, {**previous, 'researchFocus': focus})['caseId'])
        self.assertEqual('case', f.select(raw, {**previous, 'researchFocus': focus})['caseId'])
        self.assertIsNone(f.reusable_claim(focus,previous,{record['sourceId']:{**record,'asOf':'changed'}}))
        runs.state.update(researchFocus=focus,priorResearch=previous)
        def reply(env, input_id):
            c.validate_input(env)
            result = response(env,input_id)
            if env['phase']=='write':
                self.assertNotIn('research',env['outputSchema']['properties']['S0']['properties'])
                self.assertNotIn(record['sourceId'],env['data']['selectedSources'])
                result['S0'].pop('research')
            if env['phase']=='review' and 'S0' in env['data']['draft']:
                self.assertNotIn('research',env['data']['draft']['S0'])
            return result
        model.side_effect = reply
        while True:
            _, children = worker(job)
            if not children: break
            job=children[0];runs.state['taskId']=job['taskId']
        report=runs.state['report']
        self.assertTrue(report['researchFocus']['researchClaimReused'])
        self.assertEqual({**claim,'reviewedInReport':'previous'},report['subjects'][0]['claims']['research'])
        self.assertIn('새 검토 답변 대기',report_summary(report)['body'])
        self.assertIn(case['question'],render_document(report))
        answer.update(answerStatus='answered',missingRequirements=[],researchReviewInputId='next-review')
        baseline()
        resolved=f.select(raw,previous)
        self.assertEqual('resolved',resolved['state'])
        self.assertIsNone(f.reusable_claim(resolved,previous,src))
        self.assertEqual({},f.select(raw,{**previous,'researchFocus':resolved}))
