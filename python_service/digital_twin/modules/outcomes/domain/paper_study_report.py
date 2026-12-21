"""Result contract for the owner-requested paper study report."""

from digital_twin.shared_kernel.events import DomainEvent

from .price_recovery_paper import PAPER_STUDY_COMPLETED


def paper_study_completed_event(job, result):
    study = job.request
    return DomainEvent(
        event_id="paper-study-completed:" + job.job_id,
        name=PAPER_STUDY_COMPLETED,
        aggregate_id=job.job_id,
        payload={
            "studyId": job.job_id,
            **{key: study[key] for key in (
                "accountId", "symbol", "mode", "startDate", "endDate", "costBpsPerSide",
            )},
            "coverageGap": result.get("coverageGap") or "",
            "observationCount": int(result.get("observationCount") or 0),
            "usableSignalCount": int(result.get("usableSignalCount") or 0),
            "summary": dict(result.get("summary") or {}),
            **({"opinionTrial": {k: result.get(k) for k in ("status", "entry", "exit", "netAdvantagePct", "underlyingReturnPct")},
                "opinionAction": study["action"], "paperVariant": study.get("paperVariant") or "composed", "deploymentId": study["deploymentId"]} if study.get("mode") == "rulebox-opinion" else {}),
        },
    )
