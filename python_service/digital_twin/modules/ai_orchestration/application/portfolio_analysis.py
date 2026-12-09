"""One bounded model step per central task; checkpoints survive worker waits."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone

from digital_twin.modules.reasoning.contracts import EvidenceContractError, EvidenceNotReady, quote_use_assessment
from ..domain import portfolio_analysis as contract
from ..domain import portfolio_report_batch as batched


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class PortfolioAnalysisWorker:
    def __init__(self, runs, control, evidence, subjects, model, publisher, accounts):
        self.runs, self.control, self.evidence, self.subjects = runs, control, evidence, subjects
        self.model, self.publisher, self.accounts = model, publisher, accounts

    def _prepare(self, run):
        compact = run["version"] in contract.COMPACT_VERSIONS
        prioritize = run["version"] == contract.CITED_VERSION
        policy = run.get("financialPeriodPolicy", "")
        size = batched.BATCH_SIZE if compact else contract.BATCH_SIZE
        start = run["batchIndex"] * size
        subjects = run["source"]["subjects"][start:start + size]
        active = {(s["accountId"], s["symbol"], s["worldId"]): s for s in self.subjects()}
        records, metadata = {}, {}
        for subject in subjects:
            scope = active.get((run["accountId"], subject["symbol"], subject["worldId"]))
            session, limitation = None, ""
            checkpoint_conditions = []
            if scope:
                try:
                    session = self.evidence({**scope, "capability": contract.CAPABILITY})
                except (EvidenceNotReady, EvidenceContractError) as error:
                    limitation = getattr(error, "code", "verified-graph-unavailable")
                    checkpoint_conditions = [reason for reason in getattr(error, "conditions", [])
                                             if reason in ("checkpoint-preparing", "checkpoint-expired", "newer-verified-evidence-pending")]
            else:
                limitation = "subject-no-longer-active"
            packet = session.packet() if session else {}
            captured = now()
            records.update(contract.inventory(subject, session, captured, snapshot_at=run["source"]["snapshotAt"],
                                              include_company=compact, prioritize=prioritize, financial_policy=policy,
                                              statement_cutoff=run["createdAt"]))
            metadata[subject["symbol"]] = {"capturedAt": captured, "sourceSnapshots": packet.get("sourceSnapshots", {}),
                "quoteAssessment": packet.get("quoteAssessment", {}), "coverage": packet.get("coverage", {}),
                "graphLimitation": limitation, "memoryCoverage": subject["coverage"]}
            if checkpoint_conditions:
                metadata[subject["symbol"]]["checkpointConditions"] = checkpoint_conditions
            if packet.get("macroCoverage"):
                metadata[subject["symbol"]]["macroCoverage"] = packet["macroCoverage"]
            if compact:
                metadata[subject["symbol"]]["quoteUse"] = quote_use_assessment(packet)
        batch = {"subjects": [{k: s[k] for k in ("symbol", "name", "scope")} for s in subjects],
                 "metadata": metadata, "trace": [], "draft": {}}
        if compact:
            if prioritize:
                batch["financialPeriodPolicy"] = policy or "statement-period-v1"
            focus = run.get("researchFocus") or {}
            selected, read = batched.select(records, metadata, prioritize=prioritize, focus=focus, financial_policy=policy)
            if policy == contract.STATEMENT_PERIOD_POLICY:
                for symbol in metadata:
                    statements = next((r["data"] for r in selected.values()
                                       if r["symbol"] == symbol and r["kind"] == "company-report:statements"), None)
                    original = next(r["data"] for r in records.values()
                                    if r["symbol"] == symbol and r["kind"] == "company-report:statements")
                    if not statements:
                        statements = {"omittedExcerptMetrics": len(original["metrics"]),
                                      "omittedCalculations": len(original["calculations"])}
                    metrics = statements.get("metrics", [])
                    unavailable = [m for m in original["metrics"] if m["statementState"] != "confirmed"]
                    candidate = unavailable[0] if unavailable else None
                    metadata[symbol]["statementAvailability"] = {
                        "confirmed": sum(m["statementState"] == "confirmed" for m in metrics),
                        "unconfirmed": len(unavailable),
                        "issues": sorted({issue for m in unavailable for issue in m["selectionIssues"]}),
                        "omittedMetrics": statements.get("omittedExcerptMetrics", 0),
                        "omittedCalculations": statements.get("omittedCalculations", 0),
                        **({"unconfirmedDisplay": candidate["statementDisplay"]} if candidate else {}),
                    }
            if focus.get("symbol") in metadata:
                from ..domain.portfolio_research_focus import reusable_claim
                claim = reusable_claim(focus, run.get("priorResearch"), selected)
                if claim:
                    batch["retainedResearch"] = {focus["symbol"]: claim}
                    batch["retainedSourceIds"] = sorted({r["sourceId"] for r in claim["refs"]})
                    metadata[focus["symbol"]]["retainedResearchSources"] = len(batch["retainedSourceIds"])
                    read[focus["symbol"]] -= len(batch["retainedSourceIds"])
            return {**batch, "selected": selected, "selectedCount": read,
                    "availableCount": dict(Counter(r["symbol"] for r in records.values()))}
        return {**batch, "records": records, "selected": contract.baseline(records)}

    @staticmethod
    def _data(run):
        batch = run["batch"]
        if run["version"] in contract.COMPACT_VERSIONS:
            focus = run.get("researchFocus") or {}
            hint = ({"holdingQuestion": {k: focus[k] for k in ("symbol", "caseId", "question", "need", "state")}}
                    if focus.get("symbol") in batch["metadata"] else {})
            if "holdingQuestion" in hint and focus.get("evidencePlan"):
                plan = focus["evidencePlan"]
                hint["holdingQuestion"]["originalContract"] = plan["originalContract"]
                if plan.get("decisionRelevance"):
                    hint["holdingQuestion"]["decisionRelevance"] = plan["decisionRelevance"]
            if "financialPeriodPolicy" in batch:
                hint["financialPeriodPolicy"] = batch["financialPeriodPolicy"]
            if hint.get("financialPeriodPolicy") == contract.STATEMENT_PERIOD_POLICY:
                hint["statementAvailability"] = {s: m["statementAvailability"] for s, m in batch["metadata"].items()}
            return {**hint, **({"retainResearchFor": list(batch["retainedResearch"])} if batch.get("retainedResearch") else {}),
                    "subjects": batch["subjects"], "snapshotAt": run["source"]["snapshotAt"],
                    "selectedSources": {k: v for k, v in batch["selected"].items() if k not in batch.get("retainedSourceIds", ())}, "quoteUse": {s: m["quoteUse"] for s, m in batch["metadata"].items()},
                    "unreadBySubject": {s: batch["availableCount"].get(s, 0) - batch["selectedCount"].get(s, 0)
                        for s in batch["metadata"]}}
        return {"subjects": batch["subjects"], "snapshotAt": run["source"]["snapshotAt"],
                "sourceMetadata": batch["metadata"], "selectedSources": batch["selected"],
                "unreadCount": len(batch["records"]) - len(batch["selected"]), "readTrace": batch["trace"]}

    def _call(self, job, run, phase, data, version=None):
        version = version or run["version"]
        if not run.get("work"):
            envelope = contract.freeze(job, phase, data, version)
            input_id = self.control.save_execution_input(job, envelope)
            if not input_id:
                raise RuntimeError("portfolio-report-lease-lost")
            run["work"] = {"envelope": envelope, "inputId": input_id, "attempt": job.get("attempts", 0)}
            self.runs.checkpoint(job, run)
        work = run["work"]
        if "response" not in work:
            # Frozen input ownership includes the claim attempt. A timeout must
            # keep its original audit, but the next claim needs its own input
            # identity before begin_call can admit another model execution.
            if (work.get("attempt") != job.get("attempts", 0)
                    or work["envelope"]["current"]["taskId"] != job["taskId"]):
                previous = work["inputId"]
                envelope = contract.freeze(job, phase, work["envelope"]["data"], version)
                input_id = self.control.save_execution_input(job, envelope)
                if not input_id:
                    raise RuntimeError("portfolio-report-lease-lost")
                work.update(envelope=envelope, inputId=input_id, attempt=job.get("attempts", 0))
                work.setdefault("previousInputIds", []).append(previous)
                self.runs.checkpoint(job, run)
            self.control.execution_wait()
            response = self.model(work["envelope"], work["inputId"])
            # A provider timeout remains uncertain; no fabricated completion.
            work["response"], work["respondedAt"] = response, now()
            self.runs.checkpoint(job, run)
        run["execution"].append({"taskId": work["envelope"]["current"]["taskId"], "inputId": work["inputId"],
            "phase": phase, "promptVersion": work["envelope"]["promptVersion"],
            "promptBytes": len(work["envelope"]["prompt"].encode()), "respondedAt": work["respondedAt"],
            "responseHash": contract.digest(work["response"]), "response": deepcopy(work["response"])})
        return work["response"]

    @staticmethod
    def _batch_done(run, claims):
        batch = run["batch"]
        for subject in batch["subjects"]:
            symbol = subject["symbol"]
            if symbol in batch.get("retainedResearch", {}):
                claims[symbol]["research"] = deepcopy(batch["retainedResearch"][symbol])
            refs = {r["sourceId"] for c in claims[symbol].values() for r in c["refs"]}
            original = next(s for s in run["source"]["subjects"] if s["symbol"] == symbol)
            if run["version"] in contract.COMPACT_VERSIONS:
                available = batch["availableCount"].get(symbol, 0)
                read = batch["selectedCount"].get(symbol, 0)
            else:
                available = sum(r["symbol"] == symbol for r in batch["records"].values())
                read = sum(r["symbol"] == symbol for r in batch["selected"].values())
            run["results"].append({**subject, "claims": claims[symbol], "analyzedAt": now(),
                "position": original.get("position", {}), "sources": {k: batch["selected"][k] for k in refs},
                "sourceCoverage": {"available": available, "read": read, "unread": available - read,
                    "omittedReads": [v for t in batch["trace"] for v in t.get("omitted", [])
                        if not v.get("sourceId") or batch.get("records", {})[v["sourceId"]]["symbol"] == symbol],
                    **batch["metadata"][symbol]}, "openQuestions": original.get("openQuestions", [])})
        run.pop("batch", None)
        run["batchIndex"] += 1
        run["readRound"] = 0
        if len(run["results"]) == len(run["source"]["subjects"]):
            run["phase"] = "synthesis"
        else:
            run["phase"] = "write" if run["version"] in contract.COMPACT_VERSIONS else "read"

    def __call__(self, job):
        run = self.runs.get(job["accountId"], job["analysisId"])
        if not run or run["taskId"] != job["taskId"]:
            raise ValueError("portfolio-report-task-mismatch")
        if run.get("completedStep") == job["step"]:
            return self._transition(run, job)
        if run["accountId"] not in {a["accountId"] for a in self.accounts()}:
            raise ValueError("portfolio-report-account-disabled")
        run["status"] = "processing"
        phase = run["phase"]
        if phase in {"read", "write", "review"} and "batch" not in run:
            run["batch"] = self._prepare(run)
            self.runs.checkpoint(job, run)
        if phase == "read":
            data = {**self._data(run), "availableSources": contract.catalog({k: r for k, r in run["batch"]["records"].items() if k not in run["batch"]["selected"]}),
                    "remainingReadRounds": contract.READ_ROUNDS - run["readRound"]}
            response = self._call(job, run, "read", data)
            selected, omitted = contract.select_sources(run["batch"]["records"], run["batch"]["selected"], response)
            run["batch"]["selected"] = selected
            run["batch"]["trace"].append({"inputId": run["work"]["inputId"], "selection": response, "omitted": omitted})
            run["readRound"] += 1
            if not isinstance(response, dict) or not response.get("sourceIds") or run["readRound"] >= contract.READ_ROUNDS:
                run["phase"] = "write"
        elif phase == "write":
            data = self._data(run)
            response = self._call(job, run, "write", data)
            try:
                run["batch"]["draft"] = contract.admit_draft(response, data, version=run["version"])
                run["phase"] = "review"
            except (ValueError, TypeError):
                rejected = {s["symbol"]: {d: contract.missing_claim("분석 결과의 인용·범위를 검증하지 못했습니다.") for d in contract.DIMENSIONS} for s in data["subjects"]}
                self._batch_done(run, rejected)
        elif phase == "review":
            data = self._data(run)
            run["batch"]["draft"] = self._review_draft(run, data, run["batch"]["draft"])
            data = self._review_data(run, data, run["batch"]["draft"])
            response = self._call(job, run, "review", data)
            self._batch_done(run, contract.reviewed(data["draft"], response, contract.DIMENSIONS))
        elif phase == "synthesis":
            # Runs that have not frozen their synthesis can adopt this
            # contract without rewriting their completed subject reviews.
            if run["version"] == contract.CITED_VERSION and not run.get("work"):
                run.setdefault("synthesisVersion", contract.NUMBERED_SYNTHESIS_VERSION)
            version = run.get("synthesisVersion", run["version"])
            data = contract.synthesis_data(run)
            response = self._call(job, run, "synthesis", data, version)
            try:
                run["overallDraft"] = contract.admit_draft(response, data, synthesis=True, version=version)
                run["phase"] = "synthesis-review"
            except (ValueError, TypeError):
                run["overallDraft"] = {"portfolio": {d: contract.missing_claim("전체 종합의 근거 검증을 통과하지 못했습니다. 종목별 결과를 확인해 주세요.") for d in contract.GLOBAL_DIMENSIONS}}
                self._finalize(run, run["overallDraft"]["portfolio"])
        elif phase == "synthesis-review":
            data = contract.synthesis_data(run)
            run["overallDraft"] = self._review_draft(run, data, run["overallDraft"], synthesis=True)
            data = self._review_data(run, data, run["overallDraft"])
            response = self._call(job, run, "review", data, run.get("synthesisVersion"))
            overall = contract.reviewed_synthesis(data["draft"], response)
            self._finalize(run, overall)
        elif phase == "deliver":
            report = self.runs.reports.get(run["accountId"], run["reportId"])
            self.publisher(report)
            run["status"], run["phase"] = "completed", "done"
        else:
            raise ValueError("unknown portfolio report phase")
        run.pop("work", None)
        run["completedStep"] = job["step"]
        run["step"] = job["step"] + 1
        self.runs.checkpoint(job, run)
        return self._transition(run, job)

    @staticmethod
    def _review_draft(run, data, draft, synthesis=False):
        # Reopen a saved author reply exactly once, before freezing the review.
        # Existing review inputs and completed model steps retain their scope.
        if run["version"] not in contract.COMPACT_VERSIONS or run.get("work") or not run["execution"]:
            return draft
        previous = run["execution"][-1]
        expected = "synthesis" if synthesis else "write"
        version = run.get("synthesisVersion", run["version"]) if synthesis else run["version"]
        if (previous["phase"] != expected or previous["promptVersion"] != version + "-" + expected
                or contract.digest(previous["response"]) != previous["responseHash"]):
            raise ValueError("portfolio-report-author-response-mismatch")
        return contract.admit_draft(previous["response"], data, synthesis=synthesis, version=version)

    @staticmethod
    def _review_data(run, data, draft):
        if run["version"] in contract.COMPACT_VERSIONS:
            if data.get("retainResearchFor"):
                draft = {s: {k: v for k, v in claims.items() if k != "research" or s not in data["retainResearchFor"]}
                         for s, claims in draft.items()}
            return batched.review_data(data, draft, prioritize=run["version"] == contract.CITED_VERSION)
        return {**data, "draft": draft}

    @staticmethod
    def _finalize(run, overall):
        run["report"] = contract.build_analysis_report(run, overall, now())
        run["reportId"] = run["report"]["reportId"]
        run.pop("overallDraft", None)
        run["status"] = "ready"
        run["phase"] = "deliver" if run["sendWhenReady"] else "done"

    @staticmethod
    def _transition(run, job):
        children = [] if run["phase"] == "done" else [contract.task(run, run["step"])]
        return {"status": "report-step-completed", "analysisId": run["analysisId"],
                "completedSubjects": len(run["results"]), "phase": run["phase"]}, children
