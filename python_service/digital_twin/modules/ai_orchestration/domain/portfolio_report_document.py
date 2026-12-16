"""Self-contained, script-free full report attachment from the frozen artifact."""
from html import escape

from .portfolio_analysis import DIMENSIONS, GLOBAL_DIMENSIONS, field
from .portfolio_report import verify_report, safe_url
from .portfolio_report_evidence import statement_link_detail


def render_document(report):
    if report.get("version") != "ai-portfolio-report-v2" or not verify_report(report):
        raise ValueError("invalid full report")
    show_periods = report.get("periodDisplayVersion") == 1
    def claims(values, labels, sources=None):
        rows = []
        for key, label in labels.items():
            claim = values[key]
            status = ("확인된 범위" if claim.get("scope") == "cited-subset"
                      else {"supported": "근거 확인", "partial": "일부 근거", "unknown": "판단 보류"}[claim["status"]])
            rows.append(f'<h3>{escape(label)} <small>{status}</small></h3><p>{escape(claim["text"])}</p>')
            if claim.get("reviewedInReport"):
                rows.append('<p class="meta">같은 근거로 앞서 검토한 설명을 유지했습니다.</p>')
            if claim["missing"]:
                rows.append('<p class="gap">추가 확인: ' + escape(" / ".join(claim["missing"])) + '</p>')
            if sources:
                for ref in claim["refs"]:
                    record = sources[ref["sourceId"]]
                    data = record["data"]
                    value = field(data, ref["field"])
                    statement = statement_link_detail(record, ref["field"])
                    url = safe_url(statement["url"] or data.get("sourceUrl") or data.get("url"))
                    label = data.get("title") or data.get("label") or record["kind"]
                    title = '<a rel="noreferrer" href="' + escape(url, quote=True) + '">' + escape(str(label)) + '</a>' if url else escape(str(label))
                    basis = ('<p class="meta">' + ("실적 기간 · " if show_periods else "") +
                             escape(statement["text"]) + '</p>') if statement["text"] else ""
                    if show_periods and statement.get("publications"):
                        basis += '<p class="meta">공시 발표 · ' + escape(" / ".join(statement["publications"])) + '</p>'
                    clock_label = "재무 자료 조회 기준 " if show_periods and record["kind"] == "company-report:statements" else "자료 시각 "
                    rows.append('<details><summary>인용 근거 · ' + title + '</summary><p>' + escape(ref["field"]) + ': '
                                + escape(str(value)) + '</p>' + basis + '<p>' + clock_label
                                + escape(record["asOf"] or "미확인") + '</p></details>')
        return ''.join(rows)
    c = report["coverage"]
    subject_coverage = f'검토된 설명 {c["withReviewedAnalysis"]}종목 · 부족 항목 {c["withGaps"]}종목'
    synthesis = report.get("synthesisCoverage")
    if synthesis is not None:
        subject_coverage = (f'일부라도 근거를 확인한 종목 {c["withReviewedAnalysis"]}/{c["subjects"]}<br>'
                            f'종합 검토 · 종합 설명 {synthesis["synthesis"]} · 범위 한정 {synthesis["scoped"]} · 보류 {synthesis["withheld"]}')
    parts = ['<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
        '<title>' + escape(report["title"]) + '</title><style>body{font:16px/1.75 system-ui,sans-serif;color:#173043;background:#f6f8fa;max-width:960px;margin:auto;padding:32px}section{padding:24px;background:white;border:1px solid #dce4e8;border-radius:12px;margin:24px 0}h1,h2,h3{line-height:1.4}small,.meta{font-size:13px;color:#546675}.gap{background:#fff4df;padding:10px}details{margin:8px 0}a{color:#146b8c}p{white-space:pre-wrap;overflow-wrap:anywhere}@media print{body{background:white;padding:0}section{break-inside:avoid}}</style><body>',
        '<h1>' + escape(report["title"]) + '</h1><p>' + escape(report["boundary"]) + '</p>',
        '<p class="meta">분석 시작 ' + escape(report["analysisStartedAt"]) + '<br>완료 ' + escape(report["createdAt"]) + '<br>계좌 기준 ' + escape(report["snapshotAt"]) + '</p>',
        f'<p>전체 {c["subjects"]}종목 · 보유 {c["holdings"]} · 관심 {c["watchlist"]} · {subject_coverage}<br>확보 자료 {c["sourcesAvailable"]}건 중 본문 확인 {c["sourcesRead"]}건</p>',
        '<section><h2>전체 종합</h2>' + claims(report["overall"], GLOBAL_DIMENSIONS, report["overallSources"]) + '</section>']
    focus_section = ""
    if focus := report.get("researchFocus"):
        details = []
        sources = {s["factId"]: s for s in focus.get("sources", [])}
        for row in focus.get("evidenceDetails", []):
            links = []
            for fact_id in row["evidenceIds"]:
                src = sources[fact_id]
                title = escape(src.get("title") or "인용 근거")
                url = safe_url(src.get("sourceUrl"))
                if url:
                    title = '<a rel="noreferrer" href="' + escape(url, quote=True) + '">' + title + '</a>'
                period_label = " · 자료 기간 종료 " if show_periods else " · "
                links.append(title + (period_label + escape(src["periodEnd"]) if src.get("periodEnd") else ""))
            details.append("<p><strong>" + escape(row["label"]) + "</strong><br>" + escape(row["text"])
                           + ("<br>" + "<br>".join(links) if links else "") + "</p>")
        detail_view = '<details><summary>질문별 근거와 다음 조사</summary>' + ''.join(details) + '</details>' if details else ''
        title = "이어가는 조사" if show_periods else "보유 종목 조사"
        focus_section = '<section><h2>' + title + '</h2><p>' + '<br>'.join(escape(s) for s in focus["lines"]) + '</p>' + detail_view + '</section>'
        if not show_periods:
            parts[-1:-1] = [focus_section]
    briefs = report.get("holdingBriefs") or []
    if briefs:
        overview = ['<section><h2>보유 종목부터 확인</h2>']
        for brief in briefs:
            weight = f' · 계좌 비중 {brief["weightPct"]}%' if brief["weightPct"] is not None else ' · 계좌 비중 미확인'
            prior_review = show_periods and focus and focus.get("state") == "waiting" and brief["symbol"] == focus.get("symbol")
            change_label = "저장된 조사 판단" if prior_review else "이전 판단에서 달라진 점"
            overview.extend(['<h3>' + escape(brief["name"] + weight) + '</h3>',
                '<p><strong>' + change_label + '</strong><br>' + escape(brief["change"]) + '</p>'])
            if brief["evidence"]:
                overview.append('<p><strong>확인한 근거</strong></p><ul>' + ''.join('<li>' + escape(
                    f'{item["label"]} {item["value"]} {item["unit"]} ({item.get("statementDisplay") or item["period"] or item["asOf"] or "시각 미확인"})')
                    + '</li>' for item in brief["evidence"]) + '</ul>')
            availability = brief.get("statementAvailability", {})
            if availability and not availability["confirmed"]:
                overview.append('<p class="meta">재무 근거 미확인 · ' + escape(availability.get("unconfirmedDisplay")
                                or "기간·연결 범위·통화·단위 미확인") + '</p>')
            overview.append('<p><strong>다시 확인할 조건</strong><br>' + escape(brief["nextCheck"]) + '</p>')
        parts[-1:-1] = [*overview, '</section>']
    if show_periods and report.get("companyHighlights"):
        subjects = {s["symbol"]: s for s in report["subjects"]}
        parts.append('<section><h2>이번 보고서에서 확인한 사업·가치 근거</h2>')
        for item in report["companyHighlights"]:
            subject = subjects[item["symbol"]]
            claim = subject["claims"][item["dimension"]]
            parts.append('<h3>' + escape(subject["name"]) + '</h3><p>' + escape(claim["text"]) + '</p>')
            if item.get("statementPeriods"):
                parts.append('<p class="meta">인용 실적 기간 · ' + escape(" / ".join(item["statementPeriods"])) + '</p>')
        parts.append('</section>')
    if show_periods and focus_section:
        parts.append(focus_section)
    for subject in report["subjects"]:
        parts += ['<section><h2>' + escape(subject["name"]) + ' (' + escape(subject["symbol"]) + ') · ' + ('보유' if subject["scope"] == 'holding' else '관심') + '</h2>',
                  '<p class="meta">분석 ' + escape(subject["analyzedAt"]) + '</p>', claims(subject["claims"], DIMENSIONS, subject["sources"])]
        coverage = subject["sourceCoverage"]
        parts.append(f'<p class="meta">자료 {coverage["available"]}건 중 {coverage["read"]}건 확인 · 미열람 {coverage["unread"]}건</p>')
        if (availability := coverage.get("statementAvailability")) is not None:
            if availability.get("unconfirmedDisplay"):
                parts.append('<p class="gap">확정 재무 근거 미확인 · ' + escape(availability["unconfirmedDisplay"]) + '</p>')
            if availability.get("omittedMetrics") or availability.get("omittedCalculations"):
                parts.append('<p class="gap">용량 제한으로 일부 재무 수치·계산을 포함하지 않았습니다.</p>')
        if coverage.get("graphLimitation"):
            parts.append('<p class="gap">검증된 그래프 자료를 확보하지 못한 항목이 있습니다. 저장된 과거 조사와 계좌 자료의 범위로 제한했습니다.</p>')
        if coverage.get("macroCoverage") == "public-macro-graph-not-ready":
            parts.append('<p class="gap">종목별 검증 자료를 읽었으며 공용 거시경제 자료는 확보하지 못했습니다.</p>')
        if coverage.get("memoryCoverage", {}).get("caseReadLimitReached"):
            parts.append('<p class="gap">과거 질문 조회 상한에 도달했습니다. 모든 과거 조사 이력을 읽은 것은 아닙니다.</p>')
        parts.append('</section>')
    parts += ['<p class="meta">보고서 ' + escape(report["reportId"]) + '<br>내용 해시 ' + escape(report["contentHash"]) + '</p></body></html>']
    return ''.join(parts)
