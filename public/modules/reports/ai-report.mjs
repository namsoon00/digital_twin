import { escapeHtml as e } from "../shared/text.mjs";
import { renderCompanyEvidenceReport } from "../instruments/company-report.mjs";

export function reportDate(value) {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"
  }).format(date) + " KST" : "시각 미확인";
}

function lines(rows) {
  return (rows || []).length ? `<ul>${rows.map(row => `<li>${e(String(row))}</li>`).join("")}</ul>` : "";
}

function sourceLink(source) {
  let url;
  try { url = new URL(source.sourceUrl); } catch { return e(source.title || source.factId || "출처 식별자 미확인"); }
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return e(source.title || "원문 주소 확인 필요");
  return `<a href="${e(url.href)}" target="_blank" rel="noopener noreferrer">${e(source.title || "원문 보기")}</a>`;
}

function focusEvidence(focus, showPeriods) {
  if (!focus.evidenceDetails?.length) return "";
  const sources = new Map(focus.sources.map(source => [source.factId, source]));
  const rows = focus.evidenceDetails.map(row => {
    const citations = row.evidenceIds.map(id => sources.get(id)).filter(Boolean).map(source =>
      sourceLink(source) + (source.periodEnd ? (showPeriods ? " · 자료 기간 종료 " : " · ") + e(source.periodEnd) : ""));
    return `<p><strong>${e(row.label)}</strong><br>${e(row.text)}${citations.length ? "<br>" + citations.join("<br>") : ""}</p>`;
  });
  return `<details><summary>질문별 근거와 다음 조사</summary>${rows.join("")}</details>`;
}

function answerView(answer) {
  const status = {answered: "답변 확인", partial: "부분 답변", dismissed: "질문 종료 검토"}[answer.answerStatus] || "검토 기록";
  const impact = answer.judgmentImpact || {};
  const changes = {new: "당시 첫 의견", unchanged: "당시 의견 유지", strengthened: "당시 근거 강화", weakened: "당시 근거 약화", withdrawn: "당시 의견 철회"};
  return `<article class="answer"><div class="meta">${e(status)} · 검토 ${e(reportDate(answer.at))}</div>
    <h4>${e(answer.question)}</h4><p>${e(answer.answer || "")}</p>
    ${lines((answer.answerParts?.confirmed || []).map(p => p.text))}
    ${answer.judgment?.summary ? `<h5>답변을 검토한 당시의 AI 의견</h5><p>${e(answer.judgment.summary)}</p>` : ""}
    ${answer.judgment?.hypothesis ? `<p><strong>가능한 설명</strong> ${e(answer.judgment.hypothesis)}</p>` : ""}
    ${impact.reason ? `<h5>당시 의견에 미친 영향 · ${e(changes[impact.opinionChange] || "근거 연결")}</h5><p>${e(impact.reason)}</p>` : ""}
    ${answer.judgment?.counterEvidence ? `<p><strong>반대 근거·한계</strong> ${e(answer.judgment.counterEvidence)}</p>` : ""}
    ${answer.missingRequirements?.length ? `<h5>아직 확인하지 못한 항목</h5>${lines(answer.missingRequirements)}` : ""}
    <details><summary>답변의 원문과 검토 근거</summary><ul>${(answer.sources || []).map(s => `<li>${sourceLink(s)}${s.periodEnd ? ` · 보고기간 ${e(s.periodEnd)}` : ""}</li>`).join("")}</ul>
    <p class="meta">실행 ${e(answer.taskId)}<br>독립 검토 ${e(answer.researchReviewInputId)}</p></details></article>`;
}

function opinionView(opinion) {
  if (!opinion) return `<p class="empty">이번 조회 범위에서 독립 검토와 원문 연결을 확인한 AI 관찰을 찾지 못했습니다. 아래의 질문 답변·기업 자료와 구분합니다.</p>`;
  return `<p class="meta">분석 ${e(reportDate(opinion.at))} · 당시 근거에 대한 의견 · 현재 유효성 재검증 전</p>
    <p class="lead">${e(opinion.summary)}</p>
    ${[["가능한 설명", opinion.hypothesis], ["당시 보유·관심 상황에서의 의미", opinion.portfolioImpact],
       ["반대 근거와 한계", opinion.counterEvidence], ["당시 이전 의견과 비교", opinion.comparison]].map(([title, text]) =>
      text ? `<h4>${e(title)}</h4><p>${e(text)}</p>` : "").join("")}
    ${opinion.externalInfluences?.length ? `<h4>당시 확인한 외부 상황의 영향</h4>${opinion.externalInfluences.map(r =>
      `<p><strong>${r.assessment === "conditional" ? "조건부 설명" : "영향 미확인"}</strong> ${e(r.transmission)}</p>
      <p>적용 기간: ${e(r.horizon)}<br>가정: ${e(r.assumptions)}<br>반대 근거: ${e(r.counterEvidence)}</p>${lines(r.missingEvidence)}`).join("")}` : ""}
    ${opinion.followUpConditions?.length ? `<h4>당시 등록한 확인 조건</h4>${opinion.followUpConditions.map(r =>
      `<p>${e(r.description)}<br><small>등록 기한 ${e(reportDate(r.expiresAt))} · 이후 충족 여부를 이 보고서에서 새로 판정하지 않았습니다.</small></p>`).join("")}` : ""}
    <details><summary>의견의 정확한 근거·시점</summary><ul>${(opinion.evidence || []).map(r =>
      `<li>${e(r.label)} · ${e(typeof r.value === "object" ? JSON.stringify(r.value) : String(r.value))} · ${e(reportDate(r.sourceAsOf))} ${r.sourceUrl ? sourceLink(r) : ""}</li>`).join("")}</ul></details>`;
}

export function renderAIReport(report) {
  if (report.version === "ai-portfolio-report-v2") return renderAnalysis(report);
  const c = report.coverage;
  return `<section class="report-intro"><h2>${e(report.title)}</h2>
    <p>생성 ${e(reportDate(report.createdAt))}<br>계좌 자료 기준 ${e(reportDate(report.snapshotAt))}</p>
    <p class="boundary">${e(report.boundary)}</p>
    <div class="metrics"><div><strong>${e(c.subjects)}</strong>전체 종목</div><div><strong>${e(c.withCompanySources)}</strong>재무 자료가 있는 종목</div>
    <div><strong>${e(c.withOpinion)}</strong>검토된 과거 AI 관찰</div><div><strong>${e(c.reviewedAnswers)}</strong>검토된 질문 답변</div></div>
    <p>금리·전쟁·선거·산업 등 모든 이슈를 새로 조사한 보고서는 아닙니다. 확인된 범위의 설명과 원문만 포함하며, 종목 간 매매 우선순위나 목표 비중을 새로 계산하지 않습니다.</p>
    <nav class="contents">${report.subjects.map((s, i) => `<a href="#subject-${i}">${e(s.name)} (${e(s.symbol)})</a>`).join("")}</nav></section>
    ${report.subjects.map((s, i) => `<section class="subject" id="subject-${i}"><header><span class="tag">${s.scope === "holding" ? "보유" : "관심"}</span><h2>${e(s.name)} <small>${e(s.symbol)}</small></h2></header>
      <h3>AI가 남긴 의견</h3>${opinionView(s.opinion)}
      <h3>질문에서 확인한 내용과 의미</h3>${s.answers.length ? s.answers.map(answerView).join("") : '<p class="empty">인용 근거와 독립 검토를 함께 확인한 답변이 없습니다.</p>'}
      ${s.coverage.omittedAnswers ? `<p>최근 답변 ${e(s.answers.length)}건을 표시했습니다. 추가 ${e(s.coverage.omittedAnswers)}건은 중앙 AI 조사 기록에서 확인할 수 있습니다.</p>` : ""}
      <h3>기업 가치·실적 자료</h3><p class="meta">수집 자료를 정리한 기업 보고서입니다. 위 AI 의견의 분석 시각과 별도로 확인하세요.</p>
      ${Object.keys(s.companyReport || {}).length ? renderCompanyEvidenceReport(s.companyReport) : '<p class="empty">기업 자료 보고서를 구성할 저장 자료가 없습니다.</p>'}
      <h3>다음에 확인할 질문</h3>${s.openQuestions.length ? `<ul>${s.openQuestions.map(q => `<li><strong>${e(q.question)}</strong>${q.reason ? `<p>${e(q.reason)}</p>` : ""}</li>`).join("")}</ul>` : '<p>이번 조회 범위에 열린 질문이 없습니다. 조사가 모두 완료됐다는 뜻은 아닙니다.</p>'}
      ${s.coverage.omittedOpenQuestions ? `<p>추가 질문 ${e(s.coverage.omittedOpenQuestions)}건은 중앙 AI 기록에서 확인할 수 있습니다.</p>` : ""}
      ${s.coverage.caseReadLimitReached ? '<p class="boundary">질문 조회 상한에 도달했습니다. 이 종목의 전체 조사 이력은 포함되지 않았습니다.</p>' : ""}
    </section>`).join("")}
    <footer class="meta">보고서 ${e(report.reportId)}<br>내용 식별자 ${e(report.contentHash)}</footer>`;
}

export function deliveryLabel(delivery) {
  if (delivery?.status === "delivered" && delivery.receiptVerified === true && delivery.deliveryRoute === "account") return "고객 채널 전송 확인 · " + reportDate(delivery.deliveredAt) + " · Telegram 서버 접수 기준";
  return ({"not-requested": "아직 발송을 요청하지 않았습니다.", "other-channel": "연구 봇으로만 전송된 보고서입니다. 고객 채널로 발송할 수 있습니다.", pending: "발송 대기 중", processing: "전송 중", failed: "발송 실패 · 알림 이력에서 확인",
    suppressed: "발송 설정에 따라 보류됨", "receipt-unconfirmed": "실제 전송 영수증을 확인하지 못했습니다.", "retry-wait": "전송 재시도 대기 중"})[delivery?.status] || "발송 상태 확인 중";
}


const dimensions = {business: "사업과 실적", value: "기업 가치와 가격", price: "가격 흐름", external: "시장·산업·외부 요인", portfolio: "보유·관심 상황", research: "기존 질문·의견의 변화", risks: "반대 근거와 다음 확인"};
const globalDimensions = {overview: "전체 판단", market: "시장·산업의 공통 영향", portfolio: "보유 구조와 공통 위험", priorities: "우선 확인할 변화"};
function referenceValue(source, path) {
  return path.split(".").reduce((value, key) => value?.[key], source?.data);
}
function reportStatementDetail(source, path) {
  const parts = path.split(".");
  if (source.kind === "company-report:statements") {
    const row = source.data[parts[0]]?.[Number(parts[1])];
    const publications = [...new Set((row?.operands || [row]).map(value => value?.publishedAt).filter(Boolean))];
    return {text: row?.statementDisplay || "", url: row?.sourceUrl || row?.operands?.[0]?.sourceUrl, publications};
  }
  if (source.kind === "reviewed-report-section" && parts[0] === "claims") {
    const witnesses = source.data.claims?.[parts[1]]?.evidence || [];
    return {text: [...new Set(witnesses.map(w => w.context?.statementDisplay).filter(Boolean))].join(" / ")};
  }
  return {text: ""};
}
function claimsView(claims, titles, sources = {}, showPeriods = false) {
  return Object.entries(titles).map(([key, title]) => {
    const claim = claims[key];
    const status = {supported: "근거 확인", partial: "일부 근거", unknown: "판단 보류"}[claim.status];
    return `<article><h3>${e(title)} <small>${e(status)}</small></h3><p>${e(claim.text)}</p>
      ${claim.missing.length ? `<div class="boundary">추가 확인${lines(claim.missing)}</div>` : ""}
      ${(claim.refs || []).filter(r => sources[r.sourceId]).map(ref => {
        const source = sources[ref.sourceId];
        const statement = reportStatementDetail(source, ref.field);
        return `<details><summary>인용 근거 · ${e(source.data.title || source.data.label || source.kind)}</summary>
          <p>${e(ref.field)}: ${e(String(referenceValue(source, ref.field)))}</p>
          ${statement.text ? `<p class="meta">${showPeriods ? "실적 기간 · " : ""}${e(statement.text)}</p>` : ""}
          ${showPeriods && statement.publications?.length ? `<p class="meta">공시 발표 · ${e(statement.publications.join(" / "))}</p>` : ""}
          <p class="meta">${showPeriods && source.kind === "company-report:statements" ? "재무 자료 조회 기준" : "자료 시각"} ${e(reportDate(source.asOf))}</p>${sourceLink({...source.data, sourceUrl: statement.url || source.data.sourceUrl, factId: source.originalId})}</details>`;
      }).join("")}</article>`;
  }).join("");
}
function qualityReviewView(report) {
  const review = report.qualityReview;
  if (!review) return "";
  const names = new Map(report.subjects.map(subject => [subject.symbol, subject.name]));
  const comparisons = {"same-text": "직전 조사 판단의 설명과 같음", "changed-text": "직전 조사 판단의 설명과 달라짐", "no-prior-review": "직전 조사 판단과 비교할 근거 부족"};
  const holdings = review.holdings.map(holding => {
    const findings = [
      comparisons[holding.comparison],
      holding.reviewedResearchImpact ? "기존 조사에서 판단에 미친 영향을 인용함" : "조사가 판단에 미친 영향의 인용 근거 부족",
      ...(holding.newReviewedAnswerCited ? ["직전 보고서 이후 검토된 답변을 인용함"] : []),
      holding.datedBusinessEvidence ? "사업 설명의 공시 수치 확인" : "사업 설명의 공시 수치 근거 부족",
      holding.datedValuationEvidence ? "가치 설명의 공시 수치 확인" : "가치 설명의 공시 수치 근거 부족",
      holding.weightBacked ? "계좌 비중 인용 확인" : "계좌 비중 인용 근거 부족",
      holding.nextCheck === "reviewed-narrative" ? "검토된 위험 설명 있음 · 후속 조건의 지표·시점·기준은 아래 종목 분석에서 확인" : "후속 조건의 인용 근거 부족"
    ];
    return `<article><h3>${e(names.get(holding.symbol) || holding.symbol)}</h3>${lines(findings)}</article>`;
  });
  const trace = review.questionEvidence;
  return `<section class="subject"><h2>작성 시 자동 검증</h2>
    <p class="meta">${review.priorReportCreatedAt ? "비교 보고서 " + e(reportDate(review.priorReportCreatedAt)) : "비교 범위에 이전 전체 AI 분석 없음"} ·
      전체 종합 ${e(review.overallSectionsReviewed)} / ${e(review.overallSections)}항목에 검토된 설명 있음</p>
    ${trace ? `<p>출처를 추적할 수 있는 확인 사항 ${e(trace.traceableParts)} / ${e(trace.confirmedParts)}건 · 다음 조사 방법이 기록된 부족 항목 ${e(trace.withNextAction)} / ${e(trace.outstanding)}건</p>` : ""}
    ${holdings.length ? holdings.join("") : "<p>이 보고서의 보유 종목이 없습니다.</p>"}</section>`;
}
function renderAnalysis(report) {
  const c = report.coverage;
  const showPeriods = report.periodDisplayVersion === 1;
  const focus = report.researchFocus;
  const research = focus ? `<section class="subject"><h2>${showPeriods ? "이어가는 조사" : "우선 확인할 보유 종목 질문"}</h2>${lines(focus.lines || [])}${focusEvidence(focus, showPeriods)}</section>` : "";
  const highlights = showPeriods ? (report.companyHighlights || []).map(item => {
    const subject = report.subjects.find(subject => subject.symbol === item.symbol);
    const claim = subject?.claims[item.dimension];
    if (!claim) return "";
    return `<article><h3>${e(subject.name)}</h3><p>${e(claim.text)}</p>
      ${item.statementPeriods?.length ? `<p class="meta">인용 실적 기간 · ${e(item.statementPeriods.join(" / "))}</p>` : ""}</article>`;
  }).join("") : "";
  const holdingBriefs = (report.holdingBriefs || []).map(brief => {
    const index = report.subjects.findIndex(row => row.symbol === brief.symbol);
    const weight = Number.isFinite(brief.weightPct) ? ` · 계좌 비중 ${e(brief.weightPct)}%` : " · 계좌 비중 미확인";
    const basis = (brief.evidence || []).map(item => `${item.label} ${item.value}${item.unit ? " " + item.unit : ""} (${item.statementDisplay || item.period || reportDate(item.asOf)})`);
    const changeLabel = showPeriods && focus?.state === "waiting" && brief.symbol === focus.symbol ? "저장된 조사 판단" : "이전 판단에서 달라진 점";
    return `<article><h3>${e(brief.name)}${weight}</h3><p><strong>${changeLabel}</strong><br>${e(brief.change)}</p>
      ${basis.length ? `<p><strong>확인한 근거</strong></p>${lines(basis)}` : ""}
      ${brief.statementAvailability && !brief.statementAvailability.confirmed ? `<p class="meta">재무 근거 미확인 · ${e(brief.statementAvailability.unconfirmedDisplay || "기간·연결 범위·통화·단위 미확인")}</p>` : ""}
      <p><strong>다시 확인할 조건</strong><br>${e(brief.nextCheck)}</p>
      ${index >= 0 ? `<a href="#subject-${index}">${basis.length ? "인용 근거와 종목 분석 보기" : "보류 이유와 종목 분석 보기"}</a>` : ""}</article>`;
  });
  return `<section class="report-intro"><h2>${e(report.title)}</h2><p class="boundary">${e(report.boundary)}</p>
    <p>분석 ${e(reportDate(report.analysisStartedAt))} ~ ${e(reportDate(report.createdAt))}<br>계좌 기준 ${e(reportDate(report.snapshotAt))}</p>
    <div class="metrics"><div><strong>${e(c.subjects)}</strong>전체 종목</div><div><strong>${e(c.withReviewedAnalysis)}</strong>검토된 설명이 있는 종목</div>
      <div><strong>${e(c.withGaps)}</strong>부족 항목이 있는 종목</div><div><strong>${e(c.sourcesRead)} / ${e(c.sourcesAvailable)}</strong>본문 확인 / 확보 자료</div></div>
    <nav class="contents">${report.subjects.map((s, i) => `<a href="#subject-${i}">${e(s.name)} (${e(s.symbol)})</a>`).join("")}</nav></section>
    ${showPeriods ? "" : research}
    ${qualityReviewView(report)}
    ${holdingBriefs.length ? `<section class="subject"><h2>보유 종목부터 확인</h2>${holdingBriefs.join("")}</section>` : ""}
    <section class="subject"><h2>전체 종합</h2>${claimsView(report.overall, globalDimensions, report.overallSources, showPeriods)}</section>
    ${highlights ? `<section class="subject"><h2>이번 보고서에서 확인한 사업·가치 근거</h2>${highlights}</section>` : ""}
    ${showPeriods ? research : ""}
    ${report.subjects.map((s, i) => `<section class="subject" id="subject-${i}"><header><span class="tag">${s.scope === "holding" ? "보유" : "관심"}</span><h2>${e(s.name)} <small>${e(s.symbol)}</small></h2></header>
      <p class="meta">분석 ${e(reportDate(s.analyzedAt))} · 확보 자료 ${e(s.sourceCoverage.available)}건 중 ${e(s.sourceCoverage.read)}건 확인</p>
      ${claimsView(s.claims, dimensions, s.sources, showPeriods)}
      ${s.sourceCoverage.statementAvailability?.unconfirmedDisplay ? `<p class="boundary">확정 재무 근거 미확인 · ${e(s.sourceCoverage.statementAvailability.unconfirmedDisplay)}</p>` : ""}
      ${s.sourceCoverage.statementAvailability?.omittedMetrics || s.sourceCoverage.statementAvailability?.omittedCalculations ? '<p class="boundary">용량 제한으로 일부 재무 수치·계산을 포함하지 않았습니다.</p>' : ""}
      ${s.sourceCoverage.graphLimitation ? '<p class="boundary">검증된 그래프 자료를 확보하지 못한 항목이 있어 과거 조사와 계좌 자료 범위로 제한했습니다.</p>' : ""}
      ${s.sourceCoverage.macroCoverage === "public-macro-graph-not-ready" ? '<p class="boundary">종목별 검증 자료를 읽었으며 공용 거시경제 자료는 확보하지 못했습니다.</p>' : ""}
      ${s.sourceCoverage.memoryCoverage?.caseReadLimitReached ? '<p class="boundary">과거 질문 조회 상한에 도달해 모든 이력을 포함하지 못했습니다.</p>' : ""}
      <h3>아직 열린 질문</h3>${lines((s.openQuestions || []).map(q => q.question))}</section>`).join("")}
    <footer class="meta">보고서 ${e(report.reportId)}<br>검증된 내용 해시 ${e(report.contentHash)}</footer>`;
}

export function analysisLabel(run) {
  if (!run) return "";
  const phases = {read: "자료 조회", write: "종목 분석", review: "근거 검토", synthesis: "전체 종합", "synthesis-review": "전체 종합 검토", deliver: "고객 채널 발송 예약", done: "완료"};
  const waitReasons = {
    "ai-execution:quota": "모델 제공자 사용 한도",
    "ai-execution:recovery-wait": "모델 제공자 복구 대기",
    "ai-token-allocation-budget-exhausted": "시간대별 토큰 배정 한도",
    "ai-token-budget-exhausted": "일일 토큰 한도",
    "ai-call-budget-exhausted": "일일 모델 호출 한도",
    "evidence-contract:observation-checkpoint-not-ready": "검증된 자료 준비 대기"
  };
  const reason = waitReasons[run.waitReason] || run.waitReason;
  const progress = `${run.completedSubjects} / ${run.totalSubjects}종목 검토 완료 · ${phases[run.phase] || "대기"}`
    + (run.snapshotAt ? ` · 자료 기준 ${reportDate(run.snapshotAt)}` : "");
  if (run.status === "failed" || run.taskStatus === "failed") return progress + " · 실행 중단" + (reason ? ` (${reason})` : "");
  if (run.runtimeWait === "memory-pressure") return progress + " · 시스템 메모리 부족으로 대기 중. 여유가 생기면 자동으로 재개합니다.";
  if (run.runtimeWait === "central-ai-paused") return progress + " · 중앙 AI가 설정에서 일시 중지되어 있습니다.";
  if (reason) return progress + " · 실행 대기 (" + reason + ") · 다음 확인 " + reportDate(run.nextCheckAt);
  return progress + (run.taskStatus === "pending" ? " · 중앙 AI 실행 순서 대기" : "");
}
