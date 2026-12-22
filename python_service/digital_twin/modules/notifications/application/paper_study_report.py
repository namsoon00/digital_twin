"""Render the compact owner-facing comparison from its saved result event."""

from digital_twin.modules.outcomes.contracts import PAPER_STUDY_COMPLETED

from ..domain.message_types import PAPER_STUDY_REPORT
from ..domain.notification.presentation import NOTIFICATION_KINDS
from ..domain.notifications import NotificationJob


GAPS = {
    "no-verified-strategy-observations": "검증된 가격 회복 신호가 저장되지 않았습니다.",
    "no-observed-setup-in-window": "비교를 시작할 첫 회복 신호가 없었습니다.",
    "incomplete-quote-coverage": "진입·청산을 비교할 수 있는 정규장 시세가 부족했습니다.",
}
ARMS = {"first-setup": "첫 신호에 진입", "wait-for-entry": "추가 확인 후 진입", "cash": "현금 유지"}


def _trial_gap(trial):
    if trial.get("status") == "unfilled" and not trial.get("entry"):
        return "정해진 진입 시간 안에 가상 체결에 사용할 시세가 없어 성과를 계산하지 못했습니다."
    if trial.get("status") == "unmeasurable" and trial.get("entry") and not trial.get("exit"):
        return "가상 진입은 확인됐지만 정해진 청산 시간 안에 시세가 없어 성과를 계산하지 못했습니다."
    first, last = trial.get("entry") or {}, trial.get("exit") or {}
    if first.get("provider") and last.get("provider") and first["provider"] != last["provider"]:
        return "가상 진입과 청산 시세의 공급자가 달라 성과 비교에서 제외했습니다."
    return "정규장 진입·청산 시세가 부족해 가상 체결 성과를 계산할 수 없습니다."


def paper_study_report_job(event):
    if event.name != PAPER_STUDY_COMPLETED:
        raise ValueError("Paper study completion event required")
    data = event.payload
    study_id = data["studyId"]
    if data["mode"] == "rulebox-opinion":
        from ..domain.rule_event_presentation import ACTION_LABELS
        trial = data["opinionTrial"]
        action = ACTION_LABELS[data["opinionAction"]]
        baseline = data.get("paperVariant") == "candidate-baseline"
        title = "룰박스 후보 비교 모의투자" if baseline else "룰박스 모의투자"
        description = "가상 검토 후보" if baseline else "가상 투자 의견"
        lines = [f"📊 {title} · {data['symbol']}", f"{description} {action} · {data['startDate']} · 30분 단위 가상거래"]
        lines.append("연구용 비교 결과이며 현재의 실제 매매 판단과는 별개입니다.")
        if trial["status"] == "closed":
            first, last = trial["entry"], trial["exit"]
            advantage = trial["netAdvantagePct"]
            result_label = "유리" if advantage > 0 else "불리" if advantage < 0 else "동일"
            lines.extend([f"• 가상 진입 {first['price']:g} {first['currency']} · {first['sourceAsOf']}",
                f"• 가상 청산 {last['price']:g} {last['currency']} · {last['sourceAsOf']}",
                f"• 주가 변동 {trial['underlyingReturnPct']:+.2f}%",
                f"• 아무 대응도 하지 않았을 때 대비 {advantage:+.2f}%p · {result_label} (가상 거래 비용 편도 {data['costBpsPerSide']/100:g}% 반영)"])
        else:
            lines.append(_trial_gap(trial))
        lines.append(f"연구용 단위 거래 · 원장 {study_id[:10]}")
        return NotificationJob(job_id=study_id + "-paper-report", account_id=data["accountId"], account_label="",
            message_type=PAPER_STUDY_REPORT, text="\n".join(lines), source_event_id=event.event_id,
            source_event_name=event.name, dedupe_key=study_id + "-paper-report",
            context={"messageType": PAPER_STUDY_REPORT, "symbol": data["symbol"], "paperStudyId": study_id})
    summary = data["summary"]
    paired = int(summary.get("pairedCount") or 0)
    trials = int(summary.get("trialCount") or 0)
    mode = "사전 등록 비교" if data["mode"] == "forward" else "과거 비교"
    lines = [
        f"{NOTIFICATION_KINDS['paper-study-report'].icon} 모의투자 리포트 · {data['symbol']}",
        f"{data['startDate']}~{data['endDate']} · {mode} · 편도 비용 {data['costBpsPerSide'] / 100:g}%",
        "연구용 비교 결과이며 현재의 실제 매매 판단과는 별개입니다.",
        "",
        f"검증된 신호 {data['usableSignalCount']}건 · 비교 시작 {trials}건 · 비교 가능 {paired}건",
    ]
    if paired:
        for key, label in ARMS.items():
            arm = (summary.get("arms") or {}).get(key) or {}
            mean = arm.get("pairedMeanNetReturnPct")
            worst = arm.get("pairedWorstObservedReturnPct")
            if type(mean) not in (int, float) or type(worst) not in (int, float):
                continue
            lines.append(f"• {label} · 비용 반영 평균 {mean:+.2f}% · 최저 관측 {worst:+.2f}%")
        lines.append(
            f"기다려서 피한 손실 {int(summary.get('avoidedUnprofitableFirstEntries') or 0)}건"
            f" · 기다리다 놓친 수익 {int(summary.get('missedProfitableFirstEntries') or 0)}건"
        )
    else:
        lines.append(GAPS.get(data["coverageGap"], "비교 가능한 진입·청산 결과가 없습니다."))
    if trials > paired:
        lines.append(f"비교에서 빠진 세션 {trials - paired}건 · 미체결 또는 청산 자료 부족")
    lines.append(f"연구용 가상 체결 · 원장 {study_id[:10]}")
    job_id = study_id + "-paper-report"
    return NotificationJob(
        job_id=job_id,
        account_id=data["accountId"],
        account_label="",
        message_type=PAPER_STUDY_REPORT,
        text="\n".join(lines),
        source_event_id=event.event_id,
        source_event_name=event.name,
        dedupe_key=job_id,
        context={"messageType": PAPER_STUDY_REPORT, "symbol": data["symbol"], "paperStudyId": study_id},
    )
