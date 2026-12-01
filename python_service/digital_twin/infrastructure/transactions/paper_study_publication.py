"""Commit a paper result and its owner report to the notification outbox."""

from digital_twin.modules.notifications.public import paper_study_report_job
from digital_twin.modules.outcomes.contracts import paper_study_completed_event

from ..mysql_operational_events import insert_domain_event_with_connection


class PaperStudyPublication:
    def __init__(self, studies, notifications):
        self.studies = studies
        self.notifications = notifications

    @staticmethod
    def _report(study, result):
        event = paper_study_completed_event(study, result)
        return event, paper_study_report_job(event)

    def _enqueue(self, connection, event, report):
        insert_domain_event_with_connection(connection, event)
        accepted = self.notifications.enqueue_with_connection(connection, report)
        if not accepted and report.status != "suppressed":
            raise RuntimeError("Paper report outbox write was not accepted")
        return accepted

    def complete(self, study, result):
        event, report = self._report(study, result)
        with self.studies.transaction() as connection:
            saved = self.studies.mark_completed_with_connection(
                connection, study, {**result, "reportNotificationJobId": report.job_id}
            )
            if not saved:
                return False
            accepted = self._enqueue(connection, event, report)
        if accepted:
            self.notifications.delivery_wakeup().notify()
        return True

    def publish_completed(self, study_id):
        with self.studies.transaction() as connection:
            study = self.studies.completed_paper_for_update(connection, study_id)
            if study is None:
                raise ValueError("완료된 모의투자 비교를 찾을 수 없습니다.")
            existing = study.result.get("reportNotificationJobId")
            if existing:
                return {"status": "already-recorded", "jobId": existing}
            event, report = self._report(study, study.result)
            accepted = self._enqueue(connection, event, report)
            if not self.studies.attach_paper_report_with_connection(connection, study, report.job_id):
                raise RuntimeError("Paper study changed before report publication")
        if accepted:
            self.notifications.delivery_wakeup().notify()
        return {"status": "queued" if accepted else report.status, "jobId": report.job_id}
