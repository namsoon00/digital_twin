"""Explicit request/report lifecycle; browsing never creates work or delivery."""
from datetime import datetime, time, timedelta, timezone

from ..domain.portfolio_report import build_report, instant, request_identity


DAILY_TIME_KST = time(9, 5)
SEOUL_TIME = timezone(timedelta(hours=9))


class PortfolioReportService:
    def __init__(self, repository, source_reader, publisher, now=None, analyses=None):
        self.repository, self.sources, self.publisher = repository, source_reader, publisher
        self.now = now or (lambda: datetime.now(timezone.utc).isoformat())
        self.analyses = analyses

    def analyze(self, account_id, request_id, send_when_ready=False):
        self._account(account_id)
        request_identity(request_id)
        old = self.analyses.existing(account_id, request_id)
        if old:
            return self.analyses.status(old)
        source = self.sources.capture(account_id, self.now(), full=True)
        return self.analyses.status(self.analyses.create(account_id, request_id, source, send_when_ready))

    def schedule_daily(self, account_id):
        captured_at = self.now()
        local = instant(captured_at).astimezone(SEOUL_TIME)
        if local.time() < DAILY_TIME_KST:
            return None
        request_id = "portfolio-daily-" + local.date().isoformat()
        if self.analyses.has_request(account_id, request_id):
            return None
        if self.analyses.has_active(account_id):
            return {"status": "waiting-for-active-analysis"}
        if account_id not in {account["accountId"] for account in self.accounts()}:
            return {"status": "account-unavailable"}
        try:
            source = self.sources.capture(account_id, captured_at, full=True, daily=True)
        except ValueError:
            return {"status": "source-not-ready"}
        run = self.analyses.create(account_id, request_id, source, send_when_ready=True)
        if run["requestId"] != request_id:
            return {"status": "waiting-for-active-analysis"}
        return {"status": run["status"], "reportDayKst": local.date().isoformat()}

    def analysis(self, account_id, analysis_id=""):
        self._account(account_id)
        run = self.analyses.get(account_id, analysis_id) if analysis_id else self.analyses.latest(account_id)
        return self.analyses.status(run)

    def accounts(self):
        return self.sources.accounts()

    def resume_analysis(self, account_id, analysis_id):
        self._account(account_id)
        return self.analyses.status(self.analyses.resume(account_id, analysis_id))

    def _account(self, account_id):
        if account_id not in {a["accountId"] for a in self.accounts()}:
            raise ValueError("사용 가능한 계정을 선택해 주세요.")
        return account_id

    def create(self, account_id, request_id):
        self._account(account_id)
        request_identity(request_id)
        old = self.repository.by_request(account_id, request_id)
        if old:
            return old
        captured_at = self.now()
        source = self.sources.capture(account_id, captured_at)
        report = build_report(account_id, captured_at, source["snapshotAt"], source["subjects"], request_id=request_id)
        return self.repository.save_once(report)

    def list(self, account_id):
        return self.repository.recent(self._account(account_id))

    def get(self, account_id, report_id):
        return self.repository.get(self._account(account_id), report_id)

    def send(self, account_id, report_id):
        report = self.get(account_id, report_id)
        if not report:
            raise LookupError("보고서를 찾지 못했습니다.")
        return self.publisher(report)
