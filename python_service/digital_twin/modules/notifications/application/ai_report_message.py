"""Frozen summary of an explicitly requested report; never regenerate an opinion."""
import html
import hashlib
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from digital_twin.modules.ai_orchestration.contracts import verify_portfolio_report, portfolio_report_digest
from ..domain.notification.presentation import NOTIFICATION_KINDS
from ..domain.investment_notice_signal import signal_header

VERSION = "ai-report-summary-v1"


def date_label(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not moment.tzinfo:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo("Asia/Seoul")).strftime("%m/%d %H:%M KST")


def report_summary(report):
    if not verify_portfolio_report(report):
        raise ValueError("보고서 내용 검증에 실패했습니다.")
    if report.get("version") == "ai-portfolio-report-v2":
        return analysis_summary(report)
    coverage = report["coverage"]
    lines = [NOTIFICATION_KINDS["ai-report"].icon + " 보유·관심 종목 AI 보고서", "",
        "보고서 생성 " + date_label(report["createdAt"]),
        "계좌 자료 기준 " + date_label(report["snapshotAt"]),
        f"보유 {coverage['holdings']}개 · 관심 {coverage['watchlist']}개",
        f"검토된 과거 AI 관찰 {coverage['withOpinion']}종목 · 질문 답변 {coverage['reviewedAnswers']}건", "",
        "저장된 분석·자료를 모았습니다. 새 AI 판단을 내린 시각이 아니며, 아래 의견은 표시된 당시의 설명입니다."]
    included = 0
    for subject in report["subjects"]:
        block = []
        if subject.get("answers"):
            answer = subject["answers"][0]
            label = "부분 답변" if answer["answerStatus"] == "partial" else "검토된 답변"
            text = answer.get("answer") or " ".join(p["text"] for p in answer.get("answerParts", {}).get("confirmed", []))
            block = [f"{subject['name']} ({subject['symbol']}) · {label} · {date_label(answer['at'])}",
                answer["question"], text]
            if answer.get("missingRequirements"):
                block.append("아직 확인하지 못한 항목: " + " / ".join(answer["missingRequirements"]))
        elif subject.get("opinion"):
            opinion = subject["opinion"]
            block = [f"{subject['name']} ({subject['symbol']}) · 과거 AI 관찰 · {date_label(opinion['at'])}",
                     opinion["summary"], "반대 근거·한계: " + opinion.get("counterEvidence", "")]
        # Fit complete qualified claims; do not cut a caveat or partial sentence.
        if block and included < 4 and len("\n".join(lines + block)) <= 2800:
            lines += ["", *block]
            included += 1
    if not included:
        lines += ["", "요약에 실을 수 있는 검토된 의견·답변이 없거나 길이 제한을 넘었습니다. 종목별 기업 자료와 확인 한계는 전문에 담았습니다."]
    lines += ["", f"요약 {included}종목 · 전체 {coverage['subjects']}종목은 웹 보고서에서 확인",
              "Orbit Alpha → 중앙 AI → AI 보고서", "보고서 번호 " + report["reportId"][:12],
              "부분 답변은 질문 해결이나 매매 판단을 뜻하지 않습니다."]
    value = {"version": VERSION, "reportId": report["reportId"], "accountId": report["accountId"],
        "reportHash": report["contentHash"], "createdAt": report["createdAt"], "body": "\n".join(lines),
        "requestedByOwner": True}
    value["summaryHash"] = portfolio_report_digest(value)
    return value


def render_ai_report(value, *, include_signal=True):
    if (value.get("version") != VERSION or value.get("requestedByOwner") is not True
            or portfolio_report_digest({k: v for k, v in value.items() if k != "summaryHash"}) != value.get("summaryHash")):
        raise ValueError("요청 보고서의 저장된 요약이 일치하지 않습니다.")
    body = html.escape(value["body"], quote=False)
    return signal_header(body) if include_signal else body


def analysis_summary(report):
    from digital_twin.modules.ai_orchestration.contracts import render_portfolio_report_document
    c = report["coverage"]
    new_synthesis = bool(report.get("synthesisVersion"))
    show_periods = report.get("periodDisplayVersion") == 1
    review_coverage = report.get("synthesisCoverage")
    if review_coverage is None:
        coverage_lines = [f"검토된 설명 {c['withReviewedAnalysis']}종목 · 부족 항목이 남은 종목 {c['withGaps']}개"]
    else:
        coverage_lines = [f"일부라도 근거를 확인한 종목 {c['withReviewedAnalysis']}/{c['subjects']}",
                          f"종합 검토 · 종합 설명 {review_coverage['synthesis']} · 범위 한정 {review_coverage['scoped']} · 보류 {review_coverage['withheld']}"]
    lines = [NOTIFICATION_KINDS["ai-report"].icon + " 보유·관심 전체 AI 분석", "", "분석 완료 " + date_label(report["createdAt"]),
        *(["계좌 자료 기준 " + date_label(report["snapshotAt"])] if new_synthesis or show_periods else []),
        f"전체 {c['subjects']}종목 · 보유 {c['holdings']} · 관심 {c['watchlist']}",
        *coverage_lines, ""]
    if report["overall"]["market"]["status"] == "unknown" and any(
            subject["sourceCoverage"].get("macroCoverage") == "public-macro-graph-not-ready" for subject in report["subjects"]):
        lines += ["공용 거시경제 자료를 확보하지 못했습니다. 시장·산업 판단은 보류했습니다.", ""]
    briefs = report.get("holdingBriefs", [])
    focus = report.get("researchFocus") or {}
    if focus and not show_periods:
        lines += [*focus["lines"], ""]
    for brief in briefs[:2]:
        weight = f" · 계좌 비중 {brief['weightPct']}%" if brief["weightPct"] is not None else " · 계좌 비중 미확인"
        if brief["symbol"] == focus.get("symbol") and focus.get("state") == "waiting":
            lines += ["보유 · " + brief["name"] + weight, ""]
            continue
        lines += ["보유 · " + brief["name"] + weight, "이전 판단에서 달라진 점 · " + brief["change"],
                  "다시 확인할 조건 · " + brief["nextCheck"], ""]
        if report.get("financialPeriodPolicy") == "statement-period-v2":
            value = next((row for row in brief["evidence"] if row.get("statementDisplay")), None)
            if value:
                lines.insert(-1, f'재무 근거 · {value["label"]} {value["value"]} {value["unit"]} · {value["statementDisplay"]}')
            else:
                basis = brief.get("statementAvailability", {}).get("unconfirmedDisplay")
                lines.insert(-1, "재무 인용 근거 미확인 · " + (basis or "기간·연결 범위·통화·단위는 보고서에서 확인"))
    if "companyHighlights" in report:
        subjects = {s["symbol"]: s for s in report["subjects"]}
        if report["companyHighlights"]:
            lines += ["종목별로 확인한 사업·가치 근거"]
            for item in report["companyHighlights"]:
                subject = subjects[item["symbol"]]
                claim = subject["claims"][item["dimension"]]
                scope = "보유" if subject["scope"] == "holding" else "관심"
                state = "부분 확인" if claim["status"] == "partial" else "근거 확인"
                lines += [f"• {subject['name']} ({scope} · {state})", claim["text"]]
                if show_periods and item.get("statementPeriods"):
                    lines.append("인용 실적 기간 · " + " / ".join(item["statementPeriods"]))
                if claim["missing"]:
                    lines.append("남은 확인 · " + " / ".join(claim["missing"]))
            lines.append("")
        else:
            lines += ["이번 자료에서 기업의 사업·가치를 설명할 검토된 공시·재무·가치평가 근거를 확보하지 못했습니다.", ""]
    deferred = []
    for key, title in (("overview", "전체 판단"), ("market", "시장·산업"), ("portfolio", "보유 구조와 위험"), ("priorities", "다음 확인")):
        claim = report["overall"][key]
        if (claim.get("reviewStatus") == "not-approved" or (new_synthesis and claim.get("reviewStatus") != "approved")
                or (review_coverage is not None and claim["status"] == "unknown")):
            deferred.append(title)
            continue
        if claim.get("scope") == "cited-subset":
            title += " · 확인된 범위"
        lines += [title, claim["text"]]
        if claim["missing"]:
            missing = [text for text in claim["missing"] if text != claim["text"]]
            if missing:
                lines.append(("미확인 · " if new_synthesis else "미확인: ") + " / ".join(missing))
        lines.append("")
    if deferred:
        lines += ["종합 판단 보류 · " + " / ".join(deferred), ""]
        if len(deferred) == 4 and review_coverage is None:
            lines[-1:] = ["종목별로 검토한 내용은 있지만, 계좌 전체의 결론을 낼 만큼 검증된 근거는 없습니다.", ""]
    if focus and show_periods:
        lines += ["이어가는 조사", *focus.get("summaryLines", focus["lines"]), ""]
    lines += ["모든 종목의 분석·반대 근거·원문은 함께 보내는 전문 HTML 파일에서 확인할 수 있습니다.",
              "확보한 자료 범위의 설명이며 매매 지시가 아닙니다.", "보고서 번호 " + report["reportId"][:12]]
    document = render_portfolio_report_document(report)
    value = {"version": VERSION, "reportId": report["reportId"], "accountId": report["accountId"],
        "reportHash": report["contentHash"], "createdAt": report["createdAt"], "body": "\n".join(lines), "requestedByOwner": True,
        "document": {"filename": "orbit-alpha-" + report["reportId"][:12] + ".html", "html": document,
                     "sha256": hashlib.sha256(document.encode()).hexdigest()}}
    value["summaryHash"] = portfolio_report_digest(value)
    return value
