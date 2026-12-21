"""Atomic admission of a paper trial from the durable inference event."""

from digital_twin.modules.outcomes.domain.historical_replay import HistoricalReplayJob
from digital_twin.modules.outcomes.domain.rulebox_opinion_paper import KIND as OPINION_KIND, plan_from_event
from .mysql_historical_replay_jobs import MySQLHistoricalReplayJobStore


def register_opinion_paper_with_connection(connection, event):
    study = plan_from_event(event)
    if not study:
        return
    if connection.execute("SELECT job_id FROM historical_replay_jobs WHERE job_id = %s",
                          (study["studyId"],)).fetchone():
        return
    # A candidate/shadow deployment cannot create a live paper report. Lock
    # the owner pointer while admitting the durable job, including cutovers.
    control = connection.execute("SELECT delivery_deployment_id FROM reasoning_engine_control "
        "WHERE control_id = 'global' FOR UPDATE").fetchone()
    if not control or control["delivery_deployment_id"] != study["deploymentId"]:
        return
    job = HistoricalReplayJob.create(OPINION_KIND, study)
    job.job_id = study["studyId"]
    job.created_at = study["knownAt"]
    MySQLHistoricalReplayJobStore.insert_with_connection(connection, job, idempotent=True)
