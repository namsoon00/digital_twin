# Central AI control

## Source-backed investment meaning (2026-11-09)

New company observations use `investment-meaning-v1`: author v38, repair v34,
independent review v27 and retrieval v24. Runtime composition selects this
contract for the existing independent company observation lane. It evaluates a
dated economic question; it no longer installs the mandatory price-investigation
goal, price-clock preflight or price-only source-gap planner for that lane.
Current-state claims still require eligible current quotes. Original-question
research and previously frozen price-investigation inputs keep their contracts.

`investmentMeaning` records one question, the economic transmission mechanism,
usable source fields, two competing explanations with support/counter-evidence,
an explicit actual/expectation comparison state, and the next discriminating
source check. Metadata, prices and AI-derived summaries cannot be its economic
evidence. A compared expectation needs a separate original document or analyst
revision; valuation assumptions cannot become company guidance or consensus.
Missing expectations stay unavailable. Independent review checks the mechanism,
explanations, expectation basis and connection to a real `observe` question.
The deterministic validators check scope, source eligibility, references and
task linkage; they do not choose an explanation or investment action.

Approved partial question answers now supply document pointers to the market
observation reader too. Only documents actually issued by the frozen graph
inventory can be read. The original question, reporting period, remaining
requirements and approval state stay exact; a useful economic interpretation
does not mark the original question answered. Missing originals remain gaps.

The whole argument is covered by the independent-review digest, archived with
approved opinions and retained in the next dated memory brief. Successful
delivery receipts preserve its exact source fields, including counter-evidence
not used in the leading paragraph. New customer messages show the economic
mechanism, competing explanations, expectation limitations and source-triggered
support/weakening conditions. A next check must also exist as an actual scheduled
observation question. Existing quantitatively justified business checkpoints
remain the path for numeric report comparisons; old data-needed theses are not
retrospectively given invented ranges or relabelled as validated.

Contract and MySQL tests establish source-to-review-to-receipt continuity,
account isolation and duplicate-delivery prevention. They do not establish
investment accuracy. Live source-backed judgments and later reporting outcomes
are required to assess the quality of the research.

Owner-requested portfolio reports are available at `/ai-reports.html`.
See [AI portfolio reports](ai-portfolio-reports.md) for the frozen evidence,
review, account-access and one-time delivery boundaries. Report creation does
not run a model or change independent observation scheduling.

## Approved opinions and targeted memory (2026-11-01)

`reviewed-opinion-memory-v1` uses author v35, repair v31, observation review v24,
research review v9 and retrieval v21. Previously frozen prompt versions retain
their original contracts. A completed task alone is not an approved opinion:
history reads filter approved observation quality or independently approved
question assessments before applying the result limit, within account/symbol/world.
Rejected drafts and knowledge-only approvals cannot displace the latest approved
answer. `approvedOpinion` projects the question's admitted assessment for the UI
and memory; the latest attempted `hypothesisResolution` remains separate.

`judgmentImpact.evidenceRelation` describes support, contradiction, mixed evidence
or insufficient evidence. `opinionChange` separately describes a first opinion,
retention, strengthening, weakening or withdrawal relative to an approved baseline.
Unchanged question material cannot strengthen or weaken the opinion. Legacy
`effect` remains a compatibility field; old records are explicitly unclassified on
the new change axis rather than retrospectively relabelled.

Task completion appends compact approved records to `ai_opinion_records` in the
same transaction as the agenda and publication outbox. Records carry input/review
IDs, source material hashes, report periods and known-at time. Full prompts and
source artifacts remain in the existing immutable execution store. No historical
task or delivery body is rewritten. `search_memory` provides bounded keyword and
period searches within the captured subject and time cutoff: at most 80 metadata
rows per page and four selected PK payload reads. Older approved question/task
records have a read-only fallback. A next cursor or bounded empty page is not a
claim that all memory has been searched. Search results are historical context;
only issued `read_memory` paths reveal details, never current facts.

For an essential `unread-source` gap, the runtime first reads up to two available
linked documents or period-matched report excerpts. `gapReadWork` records the
requirements, actual requests and source IDs. These reads still require assessment;
they cannot mark a question complete or prove that an absent source is unpublished.
Further source acquisition continues through the existing bounded research owner.
Self-authored status/revision changes do not renew research, and a valid empty
research plan is reused until its material gaps or due work change. Missing a
usable source clock in the price-investigation lane now parks before paid routing
and authoring. Dated quotes remain usable where the existing purpose contract
allows them; original-question research is unaffected.

The research page shows evidence relation and opinion change separately. New AI
observation messages include admitted question contributions, or prior confirmed
answer parts only when the current observation cites the same unchanged source
basis. Prior research is dated and labelled as context, not a new answer or proof
of causal impact. Existing validation, delivery deduplication and activity notices
continue to apply. These changes establish traceability and avoid repeat work;
investment accuracy, token savings and financial performance require live samples.

## Operational activity notifications (2026-11-01)

`aiActivityNotificationsEnabled=true` records central task starts, evidence and
memory reads, frozen inputs, retrieval outcomes, model calls, result storage,
follow-up reservations, agenda transitions, waits and failures in the transactional
`ai_activity_events` outbox. Every audited gateway call is included, even outside
central observation. Enable `aiActivity` in `aiResearchTelegramMessageTypes` to
deliver these events through the configured research bot to its operator chat.
The standard notification worker drains up to 50 records per pass. Receipts retain
the event/stage/task identifiers and `deliveryRoute=ai-research`. Missing research
transport fails visibly instead of falling back to another destination.

Messages are rendered deterministically and require no model tokens. They contain
bounded operation metadata and measured usage, never raw prompts, model responses,
private reasoning or credentials. Calls and task stages have stable event identities;
transaction rollback and lease loss cannot produce successful activity records.
Repeated identical waiting/idle heartbeats do not create repeated notices. This
opt-in operational stream bypasses market hours, quiet hours and semantic similarity
filters, while investment-result validation and publication limits remain intact.
Delivery and task completion are operational evidence, not investment accuracy.

The internal daily allowance accepts up to 100,000,000 tokens. Increasing it does
not change provider subscription limits, model context limits, concurrency guards
or repeat-research protection. `request_execution_recheck()` is an explicit operator
recovery action when provider capacity may have returned: it advances one fenced
probe without erasing failure history or taking over an active probe. Another
provider failure restores the normal backoff. It is not an automatic quota reset.

## Independent evidence preparation (2026-11-01)

Central observation now reads a reasoning-owned `verified-observation-checkpoint-v1`
through `CheckpointEvidenceReader`. The separate managed `ai-evidence` worker
captures the existing TypeDB evidence contract without invoking any model or
waiting for a matched rule. It retains original facts, source clocks, graph
binding and the complete supported inventory; raw inputs or AI summaries never
stand in for a successful graph capture. A failed refresh preserves the last
verified copy and its original time. Copies are bounded to 12 MiB before
compression, checked by SHA-256, and scoped to account, symbol, world, public
market route and active/delivery deployment binding.

The producer seeds monitored subjects even during model quota waits. Idle
subjects request a refresh after 15 minutes; active observations may request
one after two minutes. Requests coalesce per exact scope and cannot reset
failure backoff or steal a lease. One graph preparation turn uses a separate
capacity slot, still subject to host critical-memory admission. Model/research
concurrency limits are unchanged. Native graph reads retain their existing
bounded transaction deadlines. Failed reads retry from one minute up to 30
minutes; a stale lease is reclaimable, and a late worker cannot replace a newer
copy or publish an event. Unused pending/ready routes retire after seven days
in batches of at most ten. These copies are a read model, not historical audit
storage; the existing frozen model inputs remain authoritative for replay.

Market observation accepts copies captured within 15 minutes, while documentary
question assessment can use a capture within 24 hours. These are maximum
capture ages, **not source freshness allowances**. Source quotes are reassessed
against the consumption clock, and purpose-specific evidence and publication
gates still apply. Freshness, scope, source completeness and original-document
requirements are not waived. No copy, an expired copy or an incompatible route
defers observation without calling a model; source research and research planning
remain independent. Previously frozen prompts keep their original constructors.
If a task already knows about a newer committed source, an older copy cannot
satisfy that wake. The reader requests a refresh without shortening failure
backoff. Capture start and finish clocks are both retained so a commit during
the graph read is not hidden by its later completion time.

Preparation commits its event atomically with the verified copy. Only material
evidence changes create a new event. A refreshed copy can resume its exact
checkpoint wait even when its sources did not change; this does not bypass
same-source model suppression, failed-task recovery, quota backoff or active
leases. The ordinary mailbox still bounds observation wakeups and delivery
compares successful receipts. A ready copy is neither an authored judgment nor
an alert. `evidenceCheckpoint` and wait `producer` diagnostics distinguish
preparation time, original capture time, source age and graph read errors.

Work attention additionally prefers already-scoped questions whose frozen
purpose records the uncertainty and how an answer would affect judgment. This
only affects importance turns; oldest-work turns, collection limits, source
cooldowns and model budgets remain intact. Rule feedback separately exposes up
to three source-linked hypothesis reviews or evidence repairs. Only eligible,
observed contradicted outcomes propose hypothesis review; missing observations,
delivery failures and expired sources never count as failed predictions.
Neither scheduler priority nor feedback grants rule modification authority.

Validation must cover graph outage reuse, source-clock expiry, cross-scope and
deployment rejection, full inventory preservation, corruption, lease loss,
publication rollback, exact wait resumption and independent capacity. Measure
preparation latency and failures separately from authored judgments, research
answers, actual delivery receipts and recorded token usage. No improvement in
forecast accuracy or investment return is established by these contracts.

`modules/ai_orchestration` owns independent observation, research scheduling,
execution accounting, bounded recall and recurring work. It is the thirteenth
business module. Domain-specific prompts and validators remain in their owning
contexts; runtime composition injects their capabilities into the controller.

Question-specific collection failures and bounded, same-revision focused reads
follow the [source recovery contract](source-recovery.md). Diagnostics return to
the original question and next plan without changing past answers or eligibility.

## Price-context explanations (2026-10-29)

New company observations attach `price-context-explanation-v1` after the
external-influence policy: retrieval v18, author v32, repair v28 and review v21.
Existing v17/v31 inputs retain their exact constructors and replay behavior.

The reasoning-owned `observation-event-index-v1` exposes at most twelve event
and twelve context pointers from the already captured, subject-scoped ABox.
Events rank by their actual publication clock, not a recent fetch clock. Future
publications are excluded; unknown dates, explicitly ineligible records and
publications after the quote remain distinguishable. The index is discovery
metadata only: an issued `read_fact` must fetch the original before its fields
can be selected or cited. Omitted counts remain visible. This is neither a web
crawl nor evidence that every relevant event was found.

The reader reserves an additional 8 KiB before admitting optional business
baselines. Its original 16 KiB audit reserve is consumed by the growing trace,
instead of being added in full again after every read (with a 2 KiB minimum).
The 96,000-byte source limit, whole-source provenance, required quality facts,
last delivered comparison and final prompt limit still apply. Budget exclusions
remain explicit, readable source candidates, not missing data. No model rounds
or daily spending limits are increased.

`missingEvidence` retains essential gaps. New `optionalEvidence` records up to
four gaps for explanations deliberately outside the chosen scope. A model may
finish a supported, limited explanation with optional gaps, but code never
promotes `defer` to `finish`. Missing essential sources, unusable current quotes,
unread references, stale source claims and unfinished reads still block their
corresponding conclusions. The optional gaps survive the frozen read trace and
reach both the author and independent reviewer.

The author separates measured movement, business background, possible drivers
and unknown causes. Same-period market/sector comparisons require captured,
comparable observations; they are not fabricated when absent. A financial
report, moving average or later publication alone does not establish the cause
of an earlier price move. The independent review must explicitly approve
`marketExplanation` timing, scope and limitations before publication. Existing
novelty, receipt, cooldown and source-refresh gates continue to apply.

`test_market_explanation_flow.py` covers discovery timing, read-before-selection,
optional versus required gaps, a crowded source packet, legacy input replay,
and isolated MySQL read proof through reviewed outbox delivery with a fake
transport. Private admission replay of twelve retained operating failures
validated seventeen old inputs and increased initial read headroom from
1,265–5,931 bytes to 9,000–15,794 bytes. Only retained initial facts and successful
reads were available; this is input-admission evidence, not a replay of every
failed source read or proof of better causal explanations.

## External events and company influence

New company `market-observe` runs with question-purpose support also freeze
`external-company-influence-v1`: retrieval v17, author v31, repair v27 and
customer review v20. Research-only runs and older immutable inputs retain
their constructors. The policy is attached in `application/control.py`; its
prompt, structured fields and validation live in `domain/external_influence.py`.

The author can record at most two `externalInfluences`: geopolitics, interest
rates, currency, policy/elections, trade/tariffs, commodities, supply chain,
technology, competition, disasters or another relevant category. This is an
extensible analysis scope, not a claim to collect every global event. The
reader uses the existing bounded macro, company and original-document
inventory. It does not scan every category or add a separate model stage.

Each path binds current event evidence to company exposure evidence, a possible
transmission mechanism, horizon, assumptions and counter-evidence. References
must identify usable fields in the captured graph packet; titles, identifiers,
AI analyses and price co-movement cannot stand in for event/exposure evidence.
`conditional` means a source-backed scenario, not verified causality or an
investment action. It must be explained and cited in the existing summary or
hypothesis. `unconfirmed` requires explicit missing evidence and limitations;
its event references cannot authorize a new notification. Other independently
supported explanations can still proceed. The independent reviewer checks the
actual delivery text against these paths before publication.

Important gaps link to the existing `questions` / `questionPurposes` contract
and its original-source collection, without increasing the two-question limit
or resetting repeat/attempt controls. Existing source collection (including
bounded web/original-document reads) must project newly acquired facts through
the ontology before the targeted evidence wake resumes observation. There is
no new unrestricted crawler, global subject fan-out or RuleBox mutation.

Paths survive in analysis memory and receipt-backed delivery history as prior
interpretations. Later observations must recheck their current sources and
explain meaningful changes. The narrative digest includes the paths, so changes
after review invalidate publication. Existing freshness-by-purpose checks,
cooldowns, quotas and cross-route delivery comparison still apply. The feature
does not change model/token budgets or establish analytical accuracy.

## Company research cycle

Company research with `question-answer-parts-v1` now freezes
`verified-partial-judgment-v1`: author v28, repair v24, customer review v17 and
independent research review v6. Other company observations retain v27 and
earlier frozen inputs keep their constructors. A partial answer may support or
weaken a specific business explanation only when its confirmed answer cites
usable, current, question-scoped evidence also cited in both summary and
hypothesis. Independent review checks the actual explanation and the effect of
remaining gaps. The parent question stays open until all original requirements
are met. This grants neither valuation readiness nor trading authority; an
unchanged explanation remains unchanged and unsupported explanations remain
insufficient. No extra model stage or automatic retry is added.

When delivered-notification context is enabled, its author/review contract wraps
the partial-judgment contract. Both the citation-bound impact validation and
independent added-meaning review remain active. Older delivery-context inputs
without the partial-judgment marker retain their original prompt and schema.

Before a bounded source collection, accepted documentary reviews supply the
outstanding requirements as `sourceFocus`. The immutable question and original
completion contract remain intact. Full requirement strings survive the
source assessment; they are no longer cut at 180 characters. Collection units
record their original task and assessment fingerprints. A deferred exploration
resumes its captured focus and operation without spending a second decision
call; a new review does not rewrite an in-flight read. Same-evidence review
reuse and existing attempt limits still apply.

DART questions needing correction history read issuer-bound regular-filing
lists even when two originals are cached. Following the
[OpenDART listing contract](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019001),
`last_reprt_at=N` retains original and amended receipts. At most two guarded
pages of 100 rows are read and at most 24 matching receipts enter the evidence.
Unvisited pages, changing pagination or output truncation explicitly make the
history incomplete. Listing hashes, issuer, receipt dates and report periods
travel with the original document through the research packet and graph
reference, within existing byte limits. A later polling clock alone is not new
research material. Listing completeness is limited to the recorded issuer,
filing type, dates and report periods; it cannot prove statement contents,
audit status, comparative units or absence of every possible correction.

Correction matching additionally requires the same issuer and reporting
period whenever either source identifies a period. Similar prose in a prior
year's report is retained as comparative evidence instead of being retired by
the current year's correction. Sources without reporting metadata retain the
existing news similarity policy.

`AI_COMPANY_RESEARCH_ENABLED=true` is the default for new company observations.
The equivalent persisted setting is `aiCompanyResearchEnabled`. Runtime wiring
enables the existing evidence and judgment policies before adding
`company-research-cycle-v1`: author v27, repair v23, customer review v16,
retrieval v16 and independent research review v4. Crypto observations retain
their existing contracts. Deployment uses the normal validation gate and direct
activation; it does not run old/new authors in parallel or add a second model
pipeline. Set the setting to false and restart managed workers to disable the
new input contract. Existing stored cases, reviews and delivered bodies retain
their original versions.

`news_intelligence` calculates `cash-flow-bridge-v1` from existing source-bound
reports. It requires matching provider, currency, consolidation scope and
duration, non-overlapping comparable reporting periods, and immutable source
references. The bridge records the contribution of operating cash flow and
capital expenditure to `OCF - abs(capex)`, explicitly distinguishing adjacent
quarters from the same period a year earlier. Provider-reported free cash flow
remains separate; reconciliation requires its own matching basis. Missing
values never become zero. Later source revisions cannot enter an earlier
snapshot. This arithmetic does not establish working-capital, product-demand
or other economic causes.
Unavailable bridges expose the exact periods, metrics and missing fields for
the existing question-directed original-document collection. Provider frequency
labels do not manufacture missing statement start dates. Cached provider rows
without start dates or a complete comparable pair remain explicitly unavailable
until the necessary original evidence arrives.

The existing `FinancialState` source projection exposes the bridge through
`derivedMetricEvidence.cashFlowBridge`. Bounded `read_report` accepts
`cashFlowBridge` and retains formula, source versions and calculation identity.
Only valid numeric contributions can support a changed business judgment;
calculation IDs and availability metadata cannot. No RuleBox, action scorer,
new trading rule or engine-release ontology is added.

AI research can register a `quantitative-business-checkpoint-v1` on the latest
comparable report metric. It freezes exact target period start/end, an absolute
expected range in the baseline currency/unit, assumptions and evidence IDs.
Ranges are explicitly `ai-assumption`, not company guidance or market consensus.
Unsupported ranges must be omitted and replaced by a concrete source question.
Existing valuation assumptions and sensitivity outputs can inform the
explanation; this change does not introduce a new valuation model or allow
ineligible calculations to become fair-value claims.

`outcomes` compares an immutable checkpoint with a later source-owned report
of the same period and basis. It records within/below/above-range status,
deviation and the exact observed source. Missing, incomparable or late-acquired
reports cannot manufacture a failed or successful forecast. The first observed
result survives restatements. Legacy directional checkpoints keep their
existing evaluation rules.

The existing atomic research handoff links independently reviewed theses to
`research_knowledge`. New observations become immutable assessments; range
misses propose a method review without automatically adopting a new method.
Research knowledge must also be enabled via `aiResearchKnowledgeEnabled`.
Its audit projection retains quantitative assessments with
`reasoningEligible=false`. Subsequent AI inputs receive the prior assumptions,
misses and review proposals. Research-progress notifications carry the frozen
range and actual deviation and remain subject to milestone deduplication.
This creates traceable learning material, not a demonstrated accuracy or return
improvement, and does not train model weights automatically.

## Complete evidence admission and receipt provenance

New quality-enabled inputs additionally freeze `business-insight-v1`: author
v26, repair v22, review v15 and retrieval v14. Earlier inputs retain their
original constructors, validation and rendered bodies.

The v3 business reservation orders financial evidence by the actual reporting
period, then source revision time, rather than collection time and lexical ID.
It reserves the newest and a preceding period for each available frequency,
using exact metric projections for earnings, operating cash, capital spending
and working capital. It keeps provenance, units, comparison evidence and the
original hash; omitted metrics remain queryable. Question-specific source
documents keep their priority. This selection is not permission to compare
different consolidated scopes, currencies, or cumulative/quarterly durations.

The frozen `reportRequirements` inventory survives total-input admission. A
market explanation selecting an older financial period without an available
newer period is deferred before authoring; database read-proof validation uses
the same disposition. Original-period research and explanations that do not
use financial reports do not inherit this requirement. Budget exclusions are
unread evidence, not proof that the source is missing.

`judgmentChange` separates business progress, market context and internal work.
It records the impact, reason and exact current source fields. `unchanged` and
`insufficient` cannot request delivery. Business progress needs source content
cited in both the summary and hypothesis; a price, account label, collection
clock or model approval status is insufficient. Identical previously delivered
business scalars cannot be renewed by a quote tick. Independent review must
separately approve the judgment change, including comparable periods and the
cash-flow alternatives. This remains an evidence/publication contract, not
empirical qualification or action authority. Missing research continues through
the existing bounded questions and source workflow.

New market observations omit the business-research and valuation checklist.
Business observations retain usable value ranges, or one short pending status;
complete diagnostics remain in the frozen result. Financial citations separate
reporting period from source time. Last-close references are labelled explicitly
and unused volume-ratio warnings are omitted. No historical receipt is rewritten
and no old notification is resent because of this presentation change.

When `judgment-quality-v1` is enabled, new inputs also freeze
`evidence-completion-v1`: author v25, repair v21, review v14 and retrieval v13.
Earlier versions retain their original prompt and schema constructors.

Admission measures the complete author packet, including the previous delivered
notification, required question contracts, thesis memory, valuation lineage and
reserved final trace space. Optional business facts are admitted whole; each
valuation assessment/input/estimate group stays together. Excluded items remain
in source inventories and are explicitly marked as unread, not missing. Source
facts remain subject to the 96,000-byte packet limit and the existing prompt
limit. A newly read mandatory quality fact or memory must fit the final input
before its read is admitted; overflow stops without a paid correction or an
extra identical read. Required memory is never silently removed to make room.

New successful-delivery memories preserve the original document validation
fields alongside cited scalars. Older compact memories can recover those fields
only from their own completed, delivered task input after account, symbol, task,
publication, fingerprint, chronology and recursive saved-field equality checks.
No receipt, prior judgment or historical prompt is rewritten. Today's source
cannot substitute for the old evidence. New output schemas apply the same
field-level eligibility as local validation; limitations remain separately citable.

`companyValueReadiness` distinguishes calculation completion, selected-input
eligibility, model review and exact input/result links. The v2 valuation evidence
view also retains excluded candidate reasons, separately from the inputs actually
selected. An `ai_applied_pending_review` model remains blocked; collecting the
same source again cannot complete its review. These diagnostics neither approve
models nor make reference calculations eligible for a customer valuation.

Validation includes frozen historical inputs, exact receipt restoration, bounded
read/author/review persistence and negative cases for tampered source text,
identity, approval and oversized required context. Replay success is not a
measurement of investment accuracy or customer delivery.

## Bounded evidence renewal and exact retention

Production enables `bounded-evidence-readiness-v1`: author v21, repair v17,
customer review v10 and retrieval v8. Earlier artifacts continue to use their
original prompt/schema constructors. The new read schema issues exact category,
fact, report-metric and memory-section arguments from the frozen session. Read
permission is separate from selection: an indexed but unread document cannot
be cited by the final author. A market `finish` which also declares required
missing evidence becomes `defer` conservatively, retaining the original response
in the audit and avoiding a paid correction that merely removes the warning.
When a model selects only the stock fact and finishes, the existing evidence
floor still parks the observation. V8 persistence derives that same conservative
disposition from the captured selection, instead of rejecting the server's own
wait as a changed result. It rejects a forged `ready` receipt for that selection;
neither raw model output nor historical inputs are rewritten.
New packets freeze `conservative-read-completion-v1` in their retry identity so
the repaired runtime can reconsider a previous output-invalid disposition once.
This does not reset source-research attempt limits or authorize timer-only
model retries; packets captured before this marker keep their original identity.

For existing research claims, `retain` offers the exact captured question,
mechanism, assumption, alternative and invalidation text in the output schema.
Changing that content requires an explicit `revise`. The owning validator and
independent research review remain authoritative; paraphrases are not silently
accepted as equivalent and no previous claim is rewritten automatically.

An unusable intraday source clock can request renewal through the existing
monitor queue before paid observation work when account queue mode is enabled.
The normal periodic monitor deliberately does not consume that optional queue.
In periodic mode the receipt is `awaiting-periodic-collection`, with
`requested=false`; it writes no unconsumed queue job and waits for the normal
collector and graph pipeline. This is not a completed renewal or a measured
time to fresh evidence. In queue mode the AI task's live lease, attempt
and account/subject scope are checked in the same transaction as the request.
Requests for one account coalesce for five minutes and preserve a live monitor
lease. Verified last-close references and documentary research do not request
this price renewal. A recorded request does not renew the frozen quote, authorize
publication, or block otherwise useful filing/news explanations. Only later
source collection, native graph completion and the existing evidence wake can
provide a new observation. Failures are operational receipts, not market facts.

Measure actual source clocks, v8 invalid/correction rounds, v21 author repairs,
original-question completion and transport receipts separately. A successful
schema replay or refresh request does not establish better research answers,
forecast accuracy, lower billing or investment performance.

## Running behavior

Task starts use `central-task-fairness-v2-isolated-market`: expired-lease recovery →
market observation → question assessment → source collection → market observation →
question assessment → research planning, skipping empty or currently
budget-ineligible lanes. A persisted cursor, task lease and daily usage update
commit together, so restarting or adding a second worker preserves the rotation.
Priority applies within each pending lane; after 20 minutes due work is ordered
oldest first. Expired leases are reclaimed oldest first on their own turn and
replace the old token, so interrupted workers cannot publish or create children.
Valid leases, source cooldowns, scheduled availability and existing call/task
limits remain enforced. The existing call-budget deferral can resume early only
when capacity is available. This bounds dispatch opportunities, not wall-clock
latency or research success; running model calls are not preempted.

`taskScheduling` reports due, live processing and expired leases per capability
across the active queue (account-scoped when requested), independently of the
latest-60 history or observation restart grace. Each task persists its latest
`taskDispatch` receipt, and the shared cursor counts dispatches and recovered
leases. Old frozen inputs/calls and their attempt identities are retained.

The `research-work-v1` workflow separates three states: cited source-answer
completion (`answerResolution`), further research (`researchPlan`), and investment
hypothesis disposition (`hypothesisResolution`). An answered documentary artifact
completes the source-answer requirement even when the market explanation is rejected.
The case can remain `review-needed` for hypothesis disposition; that does not retract
the source answer. Neither state grants empirical or trading qualification.

The existing central worker and leased queue execute `research-plan` jobs using
`independent-research-plan-v1` frozen inputs. They require scoped question memory,
not market ABox readiness, a completed narrative, or notification approval. The AI
chooses a missing-evidence search, a concrete wait condition, or a capability blocker.
Partial answers retain their original citations, unmet requirements and up to three
prior cited answers in working memory; full history remains in tasks and case events.
Observation continuity uses `research-work-memory-v1` previews for non-due work:
answer text/status, unmet requirements, contract, next plan and exact source task/hash
references remain mandatory; large provider audits stay in detailed recall/storage.
Omission is explicit. Due hypothesis reviews retain their full captured case memory.
Repeated missing-requirement lists share the exact `answerResolution` value in the
observation preview. Plans retain the action, resumption condition and original input
reference without duplicating their reason and missing requirements in each question.
Current questions acquire immutable target/period/answer-criterion contracts.
Merging requires already identical contracts in the same account/subject/world and
preserves the retired question with `mergedInto`. Unknown periods cannot be merged.
An incomplete internal read can enqueue a bounded gap-planning job. At most one new
question is allowed, with the existing twelve-active-question limit and contract
deduplication. This is operational research planning, not graph investment inference.

New source plans allow at most six lifetime collection attempts per question and
two per search intent; the legacy observation-author path retains its three-attempt
limit. At or beyond three attempts, the new planner must change the search intent.
There is still a six-hour collection interval, active-task coalescing, frozen lease
and case revision checks, and the global AI call/task budget. Repeated unchanged
plans back off up to seven days; exhaustion is recorded, not converted into success.
Source planning has priority 4, ahead of the recurring observation backlog (0–3)
and behind source collection (5). It can consume capacity that would otherwise
serve observations, so its queue and call usage must be included in operational review.
Source receipt reconciliation is idempotent and requires the completed task's exact
answer, account, subject, world and original question link. It neither replays old
notifications nor rewrites historical market judgments.

Timer-based agenda wakeups cannot advance an observation created after the old
case deadline. New source/development results may still wake an owning observation.
Market draft quality failures stay in web/audit history rather than generating
repeated research-progress pushes. The owner page at `/ai-control.html` displays
source-answer counts, question contracts, missing work and resumption conditions.

Business thesis expiry is enforced independently of AI review, including theses
with no checkpoints. At the deadline the thesis leaves active memory and tracking;
the original contract and first observed metric outcomes remain immutable. Expiry
is not a negative market judgment. A new tracking period needs a new thesis contract.

Publication selects a positive finite source quote whose symbol matches the
frozen observation subject: `stock` for stock profiles, `crypto-asset` for the
`independent-observation-v4-crypto` profile. A `currentPrice` on relative valuation, a market
proxy, or another subject is not that quote. Citation and source-clock gates
still apply to the selected quote; selection cannot substitute an uncited or
stale quote to pass those gates. New publications persist
`quoteSelectionVersion=subject-source-quote-v2`, shared by admission, rendered
price, diagnostics and delivery price-basis metadata. Previous stock-v1 and
unversioned queued messages retain their original rendering contract. Historical rejected
observations are not automatically replayed or sent.

The managed `ai-control watch` worker discovers live portfolio/watchlist subjects
from persisted monitoring snapshots, plus configured BTC/ETH market references
for each live account. See [crypto observation and research](crypto-ai-observation.md)
for source units, research scope and frozen follow-up baselines. It seeds one durable observation chain per
account and symbol. A matching RuleBox rule or a decision candidate is **not** a
prerequisite. Each observation reads bounded facts from the portfolio ABox and
its shared premise ABox, recording both snapshot identities and source clocks.
The versioned [observation evidence protocol](observation-evidence-protocol.md)
owns subject/linked/shared discovery, category budgets and explicit coverage.
Changing graph generations, missing facts and ownership mismatches defer work.

The model first chooses internal reads over a captured inventory, as described
below. An observation compares selected facts with up to three prior analyses (including
their dated numeric facts) and three research results. It produces an explicitly
unverified hypothesis, counter-evidence, comparison, up to two research questions
and a next-check interval of 60–1440 minutes. Identical monitored inputs and
research memory skip the model for up to six hours, with another check in three
hours. The fingerprint covers supplied business fields by default, including
nested source revisions, quality and eligibility. Only declared polling/storage
metadata is ignored. Excluded and unsupported facts retain an inventory digest.

## Internal retrieval and committed-data wakeups

The same managed worker now runs a bounded **read → inspect → read again →
conclude/defer** loop. No MCP server, additional daemon or message broker is added.
`StructuredObservationModel` is the model adapter; composition injects the current
Codex process runner. The application supplies the read capabilities and owns
iteration limits, while existing evidence and publication owners retain validation.

Before any model call, reasoning captures the subject's active portfolio and
shared-premise inventory in a short read transaction, then closes that transaction.
The initial routing prompt contains the required quote, bounded macro baseline, coverage/catalog,
successful-delivery baseline, mandatory continuity summaries and memory counts. It does
not contain all financial/news bodies or all previous analyses. The model chooses:

| Internal function | Scope |
| --- | --- |
| `query_facts` | One evidence category, optional kind, server-issued cursor |
| `read_fact` | A known fact ID within that same captured subject/category |
| `recall_memory` | Bounded recent analyses or research/question/service memory |

These functions read the immutable in-memory capture, not an unrestricted SQL,
TypeQL or URL supplied by the model. The source inventory includes facts omitted
by the earlier automatic category budgets. Each read returns whole facts, source
snapshot identities, pagination and explicit byte exclusions. Historical memory
cannot become current investment evidence. Due questions remain mandatory final
context even if the model does not request optional memory. This does not add
arbitrary-depth graph traversal, unverified external web evidence or semantic
search over the full lifetime history.

There are at most three routing calls, two internal reads per routing call and
four records per page. Page size and offsets belong to the server. The v2 model
schema and validator share the same tool-specific field definitions; numeric
offsets/limits and unused fields are not accepted. A cursor must have been issued
by the same captured session for the same tool/category/kind. Fact responses allow 32 KiB and all admitted read results
share 40 KiB. The configured prompt budget and the 96,000-byte evidence-packet
limit still apply. Failed/oversized reads and missing coverage are explicit;
repeated identical reads stop the loop. The final author sees selected facts plus
the required quote, selected memory, due cases and a compact read audit. Reaching
the round limit retains its partial coverage; explicit deferral, repeated reads
and context failure block publication and agenda closure. Existing numeric checks,
independent review, delivery limits and research-only authority remain in force.

Every routing prompt is frozen in `ai_control_inputs` before its model call,
using the same lease and call-budget accounting as final author/reviewer calls.
The final generation v12 / repair v8 artifact also preserves the complete read
trace, whose hash is bound to the compact audit in the evidence packet. Historical
v11 / repair v7, v10 / repair v6, v9 / repair v5 and retrieval v1 prompts/traces remain exactly replayable. The owner page shows what was
queried, why, and the remaining coverage. Extra routing calls increase latency and
call usage; the daily quota still includes each of them.
Routing reserves the remaining author/reviewer capacity: with only those calls
left, it records `budget-fallback` and uses the existing automatic bounded packet.
Small configured quotas therefore do not repeatedly spend every call on retrieval
without ever reaching a final observation. The per-call hard gate remains final
authority if another worker consumes quota concurrently.

An invalid request gets at most one local correction within those same three
routing calls and the shared daily quota. The entire batch is checked before any
read; earlier admitted evidence is retained. Each response and its validation
errors/results are saved in `ai_control_retrieval_rounds` against the exact frozen
input, task attempt and live lease before proceeding. The local audit keeps up to
32 KiB of response JSON text, otherwise its byte count/hash and explicit omission;
it is immutable and expires with its parent input. The owner UI shows error fields
and correction attempts without exposing raw responses.

If correction fails or no routing call remains, the task records a terminal
`ai-retrieval-invalid-request` failure without authoring or publishing a judgment.
Its normal delayed recovery successor remains available. This is distinct from
`deferred` (insufficient evidence), `context-budget`, and operational failures
such as provider timeouts, which retain their existing bounded retry behavior.
Execution success and accepted explanation quality remain separate measures;
successful retrieval is not proof that an investment hypothesis is correct.

The production V2 worker publishes `ontology.observation_evidence_ready` in the
same lease-fenced transaction as job completion and market-source receipts. The
current delivery deployment is locked and checked again at that boundary, so a
shadow or retired deployment cannot wake live observations. Native completion,
aligned ABox identity and per-account evaluated symbols are required even when
no rule matched and no alert was emitted. The compact result preserves the
portfolio world from `ontologyWorld` as well as direct world metadata.

The legacy `ontology.reasoning_completed` event also carries the explicit world.
A transactional consumer of both events admits only matching active subjects
with a completed native inference run, aligned ABox identity and explicit target
symbols; an empty rule result is allowed. Collection alone, another world and
uncommitted/unaligned results cannot wake this path. `ai_control_evidence_events`
stores per-event receipts, so late event commits are not lost behind a timestamp
cursor. `ai_control_evidence_wakes` coalesces new snapshot identities per
account/symbol/world. Receipt, mailbox and scheduled task timing commit together.

Pending, never-attempted observations can move forward, with a minimum fifteen
minutes after the last completed observation for this event-driven wake. An
already-earlier scheduled check remains earlier. Processing work and retry backoff
are untouched; their mailbox remains pending until a successor can accept it.
Restarts resume the durable mailbox. Unchanged snapshots do not create repeated
wakes, and material fingerprints still suppress unnecessary model calls. Normal
periodic observation remains the fallback for old events without world metadata,
shared-premise-only changes and any projection path without this completion event.

`test_ai_directed_retrieval.py`, `test_ai_retrieval_recovery.py`, and `test_ai_evidence_wake.py` cover excluded-fact
retrieval, scope, immutable capture, repeated/oversized reads, lease loss, exact
legacy replay, late event commits, coalescing, retry preservation, live V2 routing,
deployment/attempt fences and atomic completion/event/receipt rollback.

### Mandatory continuity and question-specific research

`observation-continuity-v1` provides one latest usable prior judgment with dated
comparison facts, open-question state, service-feedback summaries and recent
research/development status. It reaches both routing and final generation even
when the model never chooses `recall_memory`. Non-due summaries share a 24 KiB
budget; due questions retain their existing whole-record mandatory contract.
Long summary fields explicitly name their truncation, and a mandatory overflow
fails before calling the model. Repairs preserve required memory. Detailed recall
remains optional, and coverage counts a summary and its source record once.
Historical judgments and research completion are never promoted into current facts.
The independent reviewer v4 receives the same server-captured prior judgment in
`judgmentContinuity`, so it can check claims about earlier analysis. First analysis
and first delivered notification are distinct. Review v3 remains replayable.

New questions and research case reviews carry `observation-research-request-v1`:
one to four public query phrases, approved `news`/`official-filing` sources, and a
60–10080 minute source-age requirement. The durable case and child job preserve
this intent; the existing research orchestrator passes it to the news query builder
alongside the server-owned company identity. A news task requires the actual
`news-full-text` evidence type. It still verifies sources and assessments before
projecting facts, and completion only requests another assessment of the question.
Other capabilities must supply an empty research specification. Unsupported sources,
URLs and the account identifier in queries are rejected. This is a bounded public
query contract, not general detection of every possible personal-information string.
Previously queued jobs without intent retain an explicit `legacy-subject-refresh`
scope. Existing retry, cooldown and call-budget limits remain in force.
Author v12 / repair v8 also enforce the existing one-to-eight captured evidence
IDs per case review or feedback item in the response schema. A live-input probe
exposed a v11 research review with an empty evidence list that the validator
correctly rejected; the old schema remains replayable instead of being rewritten.

The evidence profile `independent-observation-v2-macro-prints` also recognizes
existing KOSIS production, leading-cycle and retail-sales `MacroPrint` facts.
They belong to the shared `macro:market` scope, participate in material change
detection and can enter MarketWorld. Persistence retains their complete ABox nodes
even when only stock rules are active; it does not invent company sensitivity.
Automatic macro selection keeps its 8000-byte
whole-fact, kind-round-robin budget, and that bounded baseline survives directed
retrieval. Unit, observation period and original provenance remain unchanged.
Additional macro facts are available through the existing internal reads.
The current monitored account's server-owned market identity selects the public
  MarketWorld. Monthly prints are read there in the same native snapshot as the
account evidence, retaining both world/snapshot identities. This read admits only
`macro-print` facts without account ownership; it never discovers another account
by database ordering. An unavailable configured market snapshot fails explicitly.
MarketWorld's immutable scope generations select the rows directly: shared
manifests need not contain the per-scope pointers used by portfolio reads. Account
mirrors of a monthly print are not counted again as independent evidence.
The existing native completion event owns AI wakeups; a collection receipt alone
does not bypass ontology projection or authorize another judgment.

`test_ai_continuity_research.py` covers no-recall continuity, repair/overflow,
question contracts, the actual research orchestration/query handoff, macro scope
and immutable input changes, and historical author/repair replay. The owner page
shows required-memory counts, included macro facts and captured research intent.
This first bundle does not add war/election event ontologies, unrestricted browsing,
automatic rule promotion or evidence of improved investment accuracy.

Validation on 2026-10-03:

- All 100 inputs in the final production sample replayed exactly (author v10/v11
  and retrieval v2). An earlier sample also covered repair v6 and reviewer v3.
- An isolated fixture through the configured real model made three routing
  calls, including a detailed prior-analysis recall. The final input retained
  one required judgment, one service-feedback memory and one monthly macro fact.
  After one bounded wording correction, the independent reviewer accepted the
  explanation with the same prior-judgment context. No notification was written
  by this probe. Its author input was 26,883 bytes; the correction was 46,868 bytes.
- Repeating a captured production input with the v12 response schema passed
  plan and local quality validation as `observation-only`, with no quality errors.
  It retained one prior judgment and seven work memories in a 49,369-byte input.
  This isolated call did not write a production task or notification. Saved
  v11 author and v7 repair inputs also replayed after the schema revision.
- Two different research questions produced distinct query phrases at the real
  orchestrator and encoded Google RSS transport boundary (stubbed HTTP response).
  This verifies execution of search intent, not retrieval relevance or answer quality.
- The current ECOS/FRED/KOSIS source rows contained ten normalized macro series.
  All three KOSIS monthly series survived persistence with a stock-only catalog,
  retaining their `macro:market` identity. Existing units and periods were preserved.
- After the normal shared-world projection completed, the native production read
  exposed all three monthly prints. Its 7.76-second capture reported nine available
  macro facts and five included by the existing byte budget, including the monthly
  production index (118.7, original unit `2020＝100`, period `2026-08`). Remaining
  facts stayed in the captured inventory for directed reads; no production graph
  rows or source-change events were inserted by the verification script.
- The final full suite passed 1,843 Python tests, 54 frontend tests, syntax checks
  and the web smoke checks. One preceding smoke run exceeded the 60-second
  `/api/ontology/audit` request allowance; complete reruns passed with the test-only
  `SMOKE_REQUEST_TIMEOUT_MS=120000`. No production timeout was changed. Desktop
  and 390-pixel mobile browser checks also passed, including escaping and overflow.

These checks establish data and memory continuity. They are not a paired
production latency benchmark, a forecast-accuracy study or a return measurement.

Questions explicitly select an allowed capability. Future price/order-flow
checks remain observations and wait for the existing collectors; they do not
launch unrelated news searches. Documentary research questions call the existing research orchestration service, retaining
source verification, durable ResearchRun records, and source-change events into
graph projection. AI-generated account IDs, commands, URLs, trading actions or
unregistered capabilities are rejected. Hypothesis development requests now enter
the existing governed experiment lifecycle described below; the central AI does
not acquire rule or model promotion authority. The owner-requested central AI cutover retires the former
rule-triggered AI review and AI-authored `investmentInsight` route. The 2026-10-02
correction restores deterministic TypeDB relation observations as an independent
`PUBLISH_TYPEDB` path. Graph collection, RuleBox inference and internal case history
continue as evidence; they cannot trigger the former customer AI queue.

## AI and ontology development

### RuleBox improvement feedback (2026-10-18)

`rulebox-improvement-feedback-v1` adds bounded historical feedback to the next
independently scheduled observation. It reads scoped subject publication cases,
including cases without notification jobs, actual notification policy results,
successful delivery records, and stored outcome evaluations known at capture.
It distinguishes source rechecks, duplicate/cooldown control, transport failure,
and contradicted predictions. A publication record alone does not prove a
production failure or customer delivery; unrecorded execution modes remain
unverified. Older outcome records are labelled account/subject history, not
current-world evidence. Missing, excluded and duplicate outcomes are never
counted as successful or failed independent predictions.

The feedback is frozen with the existing required continuity and prompt audit.
It does not become a current ABox fact or a citable market premise. Changes to
real records participate in input identity; a later polling clock alone does
not create another input. A reader failure is explicit unavailable feedback,
not evidence of zero failures. The inventory is bounded recent history, not a
complete missed-opportunity census or a new performance/qualification score.

Central AI may use it to request `develop-hypothesis` with usable current facts
or propose service/management-policy improvements through `serviceFeedback`.
Those existing writers, isolation, comparison, review and release-promotion
checks retain authority. No inference-triggered AI task, rule editing privilege,
new worker, schedule, or customer data-status push is added. The normal runtime
composition wires all three readers; tests cover feedback capture, subject/time
isolation, frozen prompt reuse and the existing development-question handoff.

The ontology is the shared model of facts, meanings and evidence. Central AI
compares explanations, identifies missing knowledge and chooses the next bounded
research task. TypeDB owns semantic rules and action envelopes; the existing
evolution control plane owns empirical admission, deployment and rollback.

```mermaid
flowchart LR
  F[Immutable ontology facts] --> A[AI observation and questions]
  A --> R[Source research]
  R --> F
  A --> P[Evidence-bound development request]
  P --> H[Existing hypothesis design worker]
  H --> X[Isolated candidate experiment]
  X --> V[Paired future outcomes and release checks]
  V --> D[Adopt, reject or restore]
  D --> M[Scoped development memory]
  X --> M
  M --> A
```

`develop-hypothesis` is a third planner capability, limited to one question in
the existing two-question budget. It is intended for a concrete explanatory gap
or contradiction, including the observed follow-up of a previous explanation.
Missing documents remain source research, and future prices remain observation.
AI chooses whether a development question is warranted; a condition transition
alone does not automatically create a new rule or count as predictive success.

The observation must pass its local evidence checks; a rejected draft cannot
create development work. Customer delivery is independent: a valid internal
observation with `send=false` can request an experiment. Completion verifies the
exact persisted generation/correction input and completed model call, then saves
the request and observation in one lease-fenced MySQL transaction. Delivery
outbox and successor failures roll back that handoff as well.

The versioned `observation-development-v1` request preserves the complete bounded
evidence packet, source snapshots, selected evidence IDs, question, tentative
explanation, follow-up results and execution-input identity. It never fabricates
a matched rule, inference generation or DecisionEpisode. The existing
`investment_hypothesis_proposal_requests` queue consumes it, verifies its content
and subject, and passes proposed hypotheses to `HypothesisDevelopmentService`.
Only usable captured evidence can support a proposal. The initial explanation
and observed condition transitions remain explicitly empirically unverified.

At most one request per account/symbol/UTC capture date is admitted. Same-day
rewordings coalesce onto the first immutable request without resetting its
attempts or replacing evidence, including while it is pending or failed. The
existing proposal/development workers retain their workload accounting, capacity
limits and bounded authoring policy; they do not use the independent-observation
call quota. No worker or external scheduler is added.

Before the next observation, up to three scoped development records are read
alongside source-research memory. Linked cases are read at their current state,
including validation blockers and adoption/rollback. Changes participate in the
observation input identity and the exact selected memory is frozen before a
model call. This is experiment-status memory, not fresh investment evidence or
proof that a model improved. Missing case records stay unavailable. The owner
page shows the current progress separately from the original handoff receipt.

The executable improvement scope remains the one in
[ontology evolution](ontology-evolution.md): new conditional hypotheses using
registered models and existing ontology vocabulary, isolated trials, empirical
comparison, governed adoption and post-adoption recovery. New collectors, new
TBox types, model implementations and service-code changes require development.
This loop does not train the underlying LLM weights or let it rewrite its own
validation criteria. Actual improvement still requires future observations.

Generation v6 and correction v2 introduced the capability. Historical inputs
retain their original prompts and schemas. Tests in
`test_ai_ontology_development.py` cover the existing worker handoff, immutable
evidence, scope isolation, historical input compatibility, feedback memory,
daily coalescing and transactional failure/lease-loss behavior.

## Persistent questions and service feedback

The existing observation worker now owns a durable agenda in `ai_brain_cases`
and an append-only assessment history in `ai_brain_case_events`. These are
operational work records owned by `ai_orchestration`, not market ABox facts,
investment decisions or proof that the underlying model learned. The central
worker coordinates this memory; existing research and hypothesis-development
modules still own their execution and validation. No additional model service,
daemon or MCP server is needed for this loop.

Each question preserves its original explanation, counter-evidence, captured
fact values and source snapshots, exact model-input identity, completion
criterion, follow-up date and linked work. Observations review questions against
current captured facts and append an assessment with its own input and evidence
IDs. The original evidence is not replaced by a later interpretation. Historical
explanations are work memory and cannot substitute for fresh source evidence.

At most five active questions, ordered by due date, enter each scoped observation,
alongside up to three service proposals and the existing research/development
memory. Due questions are mandatory context: optional recent analyses and
research are trimmed first, including in correction prompts. If the required
packet does not fit, execution fails visibly without silently forgetting due
questions. Questions from another account, symbol or strategy world cannot be
reviewed. Completed questions remain in the ledger; this first iteration does
not implement semantic search over all past closed questions.

Each due case requires a reasoned `caseReviews` entry: wait, source research,
answered, blocked or dismissed. An answer needs usable current evidence but
remains an AI assessment, not independent proof of the answer's meaning. A
rejected observation cannot close a question. Research completion or failure
marks the original question for reassessment and wakes an unstarted observation;
it does not mean the question was answered. Due dates can also wake observations
without a user prompt or a market-data change. Existing budgets, pause controls
and lease fencing still apply. Wake-ups preserve failed-task retry intervals;
terminal observation failure defers due cases to the same recovery window as its
successor task (30 minutes for input capture failures, otherwise six hours).

Work is bounded to twelve active questions per account/symbol/world, three
research tasks per question and at least six hours between new research tasks.
Pending research and unchanged input suppress another task. Each task retains
the existing bounded failure retries. Exact questions coalesce after whitespace
and case normalization; this is not semantic deduplication of paraphrases.
Saturated cases remain visible as blocked/deferred instead of gaining unlimited
execution authority. Question state, research successors, model-development
handoff and notification outbox commit together under the task lease.

`serviceFeedback` allows at most one evidence-bound proposal per observation,
covering analysis, data, experience or operations. It records the observed
limitation, proposed change and a checkable success criterion. Inputs currently
focus on captured domain evidence, not arbitrary UI sessions or full production
telemetry, so the model may not claim to have observed screen failures or user
complaints absent from its input. There is at most one open proposal per subject
and category; daily coalescing preserves the original evidence. Proposals can be
retained from rejected observations, but are always explicitly unverified.

The owner can record planned, implemented or dismissed with a reason using
`PUT /api/ai-control/feedback`. Scope and captured revision must match. Owner
reports return in subsequent observation memory; an implementation report is
not an automated deployment or an empirical success measurement. The owner page
shows original evidence and recent case history. This workflow does not modify
service code, install collectors, rewrite goals or bypass the governed ontology
adoption process. Measuring whether a service change helped still requires
actual before/after outcomes.

Generation v7 and correction v3 add the agenda contract while retaining exact
historical v3–v6 and correction v1–v2 replay. `test_ai_brain_agenda.py` covers
due-memory capture, scope, owner permissions, lease loss, rollback, research
feedback, failure backoff and immutable origin evidence. Browser coverage also
checks proposal review and draft preservation on mobile and desktop.

## Independent observation notifications

The planner must explicitly return `notification: {send: boolean, reason: string}`.
It sees the last **successfully delivered** observation, including its dated facts,
as well as prior internal analyses. It should notify only for a useful new
interpretation: a hypothesis-changing trend, conflicting signals or important
new evidence. Price changes, polling timestamps or repeated missing data alone
are insufficient. There is no rule-match trigger. A second call critiques admitted
drafts against their exact evidence; it does not rewrite the customer message.

An actionless `aiObservation` outbox entry is committed in the same transaction as
the lease-fenced observation and successors. Unknown evidence IDs, trading
directives, ungrounded numbers and oversized narrative blocks cannot be published.
Facts come from the immutable ABox packet; text generation is not a source of
prices. The message shows price, change, holding cost/P&L when held, available
moving averages/volume/flows, price clock, novelty, comparison, hypothesis,
counter-evidence and next questions. Missing metrics are omitted. Financial
claims still require their source verification; this route grants no trading
authority and never manufactures a `DecisionEpisode`.

Before transport, an account lock covers durable task/job ownership verification,
active subject membership, exact rendered-content verification, repeat checks and
recording the transport receipt. Quotes must have a known source time no more than
24 hours old; captured analysis input must be no more than 30 minutes old. The
message labels the price's own time, not the send time. A pending alert that ages
out remains in history and the normal next observation reconsiders the subject.

Frequency policy: **180 minutes per account/symbol, at most two per symbol and
eight per account per UTC day**. A newly verified false-to-true transition of a
previously delivered `invalidates` condition may use a 60-minute interval. Daily
limits still apply. A price movement or model-authored urgency cannot waive them. Only successful delivery receipts
consume these limits and become the next comparison baseline. Identical input
fingerprints, an advanced comparison baseline, replay of delivered jobs and
retired subjects are suppressed. Policy/validation silence remains visible on
the central AI page. Partial transport retries preserve the exact text and clock;
as with existing delivery, a provider success followed by a process crash before
receipt persistence cannot promise exactly-once external delivery.

Runtime settings pin `investmentNotificationRoute=ai-control`; the old worker
count cannot revive it. New legacy queue admissions, claims, completions, direct
notification admission and final sends are blocked. The central worker retires
pending/in-flight legacy requests as superseded and old pending notifications as
suppressed, retaining their history and reason. A deterministic TypeDB observation
is exempt only when its graph observation contract, `NO_ACTION`, writer provenance,
dispatch route, account, symbol, subject case, generation and ABox identities agree.
The same predicate applies at queue admission, worker processing, legacy retirement
and final transport. Writer flags alone cannot reopen the old AI route. Production
dispatch converts graph-verified handoff candidates to direct TypeDB observations
without enqueueing AI; unchanged relationships remain archived. TypeDB delivery
does not advance central AI receipts, memory or cooldowns. Historical component tests can
still exercise old contracts using an explicit non-runtime settings fixture;
there is no production UI switch back to that route.

## Capture recovery and diagnostic reproducibility

Observation input-read failures (`evidence-read:*`) and a changed capture
generation retry after 30 seconds, then 120 seconds. The third failure terminates
that task and schedules its idempotent observation successor after 30 minutes.
These errors precede the model call. Model failures and ownership/validation
errors retain the general 30/60-minute retries and six-hour recovery window.
Lease fencing, three-attempt limits, immutable input attempt IDs and separate
budget deferrals apply to both policies. This is bounded recovery, not an inline
loop repeatedly running an expensive read or model.

Operations diagnostic section order is canonical, including after MySQL JSON
normalization. Equal frozen values reproduce identical text for the exact-body
delivery guard; modified drafts or messages remain blocked. Existing suppressed
history is not rewritten or resent automatically.

## Execution and limits

### Execution health and shared recovery (2026-10-07)

The common model entry point records a classified, secret-free failure in
`ai_control_call_metrics.failure`: quota, authentication, rate limit, network,
provider availability, timeout, invalid request or unknown process failure.
Only approved signal names, a canonical explanation, exit code and diagnostic
hash are retained. Raw stdout/stderr, provider messages and credentials are
never persisted as error diagnostics. A structured failed model turn remains
a failure even when the CLI exit code is zero. Older generic `RuntimeError`
records cannot be retrospectively classified from their exit code alone.

`ai_control_execution_state` holds two bounded records: shared local model
recovery and observation progress. Three consecutive execution failures pause
model calls; quota/authentication errors pause immediately. Recovery probes use
60-second exponential delays capped at 15 minutes. Authentication starts at
15 minutes. Quota failures wait 1, 2, 4, then 6 hours; subsequent failed probes
remain at 6 hours until a fenced successful call resets the quota streak. Row locking and a fenced, 15-minute probe lease allow one worker
to check recovery. Cancellation releases the probe without declaring success.
A late success cannot erase a newer failure or a replacement worker's probe.
Invalid requests, local capacity waits and application validation errors do not
trip the shared provider pause.

Blocked calls are not recorded as model invocations or charged against the
model call budget. Central work is durably deferred without consuming its
failure retry allowance; immutable attempt/input identities are preserved.
An observation checks the shared pause before graph capture. When resumed,
the existing workflow captures current evidence again. Actual model failures
retain their terminal task audit and schedule a fresh observation successor
after five minutes; historical failed tasks are not bulk-replayed or erased.

`GET /api/ai-control/status` includes `executionHealth` for the shared runtime,
separate from account-filtered task cards. It reports the last committed
judgment/check, a one-hour call window, overdue observation work, expired leases,
the classified last failure and recovery time. Call success alone does not
establish a saved judgment: the UI explicitly distinguishes awaiting a result,
recovery, delay, idle and paused states. New progress tracking starts when the
new runtime commits observation work. These are operational signals, not
judgment correctness or return measurements. External daily-report scheduling
remains owned by the reporting automation.

### Restart, observation gaps and operational reporting

Observation jobs capture the latest available verified graph snapshot when they
execute; their scheduled time is not a historical source cutoff. New results retain
`resumption` with scheduled/claimed/captured clocks, the source snapshot identity,
schedule delay and `historicalChecksReplayed=false`. Capturing now does not refresh
the quote's source clock or override its evidence eligibility.

After a fenced successful observation/check, the completion transaction coalesces
at most 100 already-due, never-attempted plain observation reservations with the
same account, symbol, world and exact watch questions. Each remains in the ledger
as a `superseded` result linked to its replacement. It is not an authored judgment.
Research, case/evidence wakes, different questions/worlds, retries, future work,
new arrivals after claim and active leases remain separate. Rollback preserves
both the original reservation and the replacement; no historical failed task or
customer delivery is replayed.

A condition checked after its horizon is `expired`, `evaluationState=unevaluable`,
`reasonCode=observation-window-missed`, even if the latest available quote predates
the deadline. A previously verified transition remains historical evidence;
missing checks never become a hit or miss. Existing stored results are unchanged.

Execution timeouts use `ai-execution:timeout` in both the call ledger and task
retry policy. Legacy `TimeoutExpired`/`TimeoutError` tasks use the same bounded
60/120/240-second retries and five-minute successor after exhaustion. The shared
execution pause still controls admission. Error records retain stage and safe
reason codes, never raw exceptions. Follow-up validation distinguishes malformed
output, unsupported fields and an unusable baseline instead of silently dropping
conditions without a reason. An unusable frozen baseline skips prose-only repair;
the scheduled next observation captures data and runs the existing bounded read
loop again. This does not bypass source eligibility or manufacture missing data.

The worker persists a pulse before each tick and every 45 seconds while holding
a job lease. `ai_control_runtime_intervals` starts a new interval on process change
or a pulse gap exceeding 150 seconds. Its indexed, bounded report exposes heartbeat
coverage, unobserved time, truncation and `exactDowntimeSeconds=null`; absent pulses
are not proof of an exact shutdown time. Coverage describes worker presence,
including paused/budget-wait periods, not model utilization or investment quality.
Do not divide judgment counts by wall-clock deployment age and call it AI throughput.
Before this instrumentation, uptime is unmeasured. No historical interval is filled.

Operational health v2 counts calls since the later of one hour ago and the current
runtime interval's start. It separately reports judgment/check persistence since
resumption and carried reservations, with a 20-minute restart grace before labeling
old reservations delayed. Missing/stale runtime pulses produce `runtime-unconfirmed`,
not an AI provider failure. Calls alone cannot establish a saved judgment. Daily
reports must separate host availability, actual execution failures, current-state
resumption and historical gaps; `superseded` reservations are not recovered analyses.

### Observation price presentation

New customer outbox entries opt into `observation-price-basis-v1`. The renderer
uses the immutable quote and the rendering clock to distinguish recent
observations, last-close references, aged references, unknown quote clocks or
budgets, and evidence excluded from judgment. A fresh fetch timestamp does not
establish a source quote timestamp. A last-close quote remains a reference
even when within its age budget. Only explicitly usable evidence can receive
the recent-observation presentation.

Reference purpose and limitations precede the AI narrative; comparison rows
refer to prices at their observation times. Successful delivery receipts retain
both rendered and pre-send price-basis assessments. These display assessments
do not grant investment authority or change the existing advisory freshness
and market-hours policy. Account switches, frozen facts, prompts and independent
reviews remain separate. Existing queued/partial deliveries retain their old
renderer and receipt bytes; no historical customer message is re-sent.

Observation, repair and independent review prompts default to **256 KiB of UTF-8
text**. Set `aiObservationPromptMaxBytes` or `AI_OBSERVATION_PROMPT_MAX_BYTES` to
override this operational limit (64–512 KiB). It is a byte budget, not the model's
token context window. Current evidence and the delivered comparison baseline are
preserved intact, together with mandatory continuity and due case memory. Optional prior analyses (64 KiB)
and research memory (48 KiB, including the space already used by due cases) are admitted
as whole records in recency order, subject to the total budget. Due cases may
exceed the research allowance but must still fit the total budget. Oversized optional
records are skipped with hashes and exclusion reasons in the frozen input.
Repairs can drop optional memory to fit the rejected draft and feedback; an
oversized required packet fails explicitly instead of silently losing facts.
The producing evidence contract retains its own category and 96,000-byte packet
limits; increasing the prompt budget does not override evidence admission.

Source-clock prompts (author v8, repair v4, review v2) distinguish immutable
source quality from elapsed time at capture. The evidence owner supplies a
versioned `quoteAssessment`; fresh capture/fetch clocks cannot renew old quotes.
Publication renders source age again at its fixed rendering clock and preserves
both capture and pre-send assessments in the successful receipt. Age is advisory:
dated and last-close analysis remains possible under the existing publication
policy, with explicit source-time wording. No new intraday TTL or market-hours
delivery gate is introduced. Prior prompt and review versions remain replayable.
See `docs/observation-evidence-protocol.md` for clock integrity and failure-stage
diagnostics. A successful replay is not evidence of a new model call or delivery.

Clock citation prompts (author v9, repair v5, review v3) give `counterEvidence`
an explicit `period=assessment` reference. `factId` still names the captured
stock; the allowed scalar fields resolve to its `quoteAssessment` entry and
the shared `checkedAt`. Every resolution recomputes the assessment from frozen
facts and capture time. Changed assessments, missing clocks and other fact IDs
cannot manufacture evidence. These references cannot support a market
hypothesis, numerical market comparison or follow-up condition. The reviewer
also recognizes sourceAsOf/maxAgeMinutes citations for a matching clock-only
limitation instead of requiring fields absent from facts. Independent review
and receipt admission stay mandatory; old prompts and schemas replay byte for
byte, and rejected historical results are never rewritten or automatically sent.

Independent observation calls first persist their exact input, selected memories
and prompt locally, including failed attempts; calls require a matching task and
prompt hash. Existing domain workloads retain their own audit contracts.
All existing background Codex adapters, investment judgement and interactive
chat enter the central execution ledger. The ledger records workload, prompt
hash, start/completion state and a safe error category, never the prompt or raw
provider errors. Existing capacity reservations and domain-specific validation
remain in effect. News, disclosure and model-review queues retain their own jobs. The former
rule-triggered investment AI workers are retired.

Background process calls also persist safe timing metadata in
`ai_control_call_metrics`: capacity wait, model process lifetime (including
termination cleanup), total execution time, configured timeout, UTF-8 prompt size,
return code and termination reason. These distinguish capacity contention from a
process timeout without storing raw process errors. Historical calls do not have
these timings. Rendering observation citations sorts section keys so equivalent
JSON objects produce the same message after database round trips.

Background model calls wait for `localAiCapacityWaitSeconds` (default 300,
bounded to 1–900 seconds); the notification lane's zero-wait setting does not
shorten that wait. A `LocalAICapacityUnavailable` result preserves the leased
task as pending, with 30-second increments capped at five minutes. Its separate
`capacityDeferrals` counter keeps capacity contention out of the three-error
failure allowance while preserving attempt IDs, call accounting and lease fences.

### Shared token accounting and admission

All calls through `ai_execution` (news, observation/retrieval/review, background
research, legacy judgment and app chat) share a separate UTC-day token budget.
`aiTokenBudgetEnabled=true` and `aiDailyTokenBudget=1000000` are the defaults;
the owner page can change them independently of task/call-count limits. Zero
permits no new calls. Disabling the token limit retains all accounting.

Only numeric `turn.completed.usage` from [Codex JSONL output](https://learn.chatgpt.com/docs/non-interactive-mode)
is recorded. Input plus output is the budget basis; cached input and reasoning
output are subsets, never extra additions. Multiple completed turns in one
process are summed. Missing/invalid usage stays unknown, not zero. Failed calls
with reported usage still consume it. No prompt, model prose or provider error
body is copied into token metrics.

Before each invocation, a transaction reserves 100,000 tokens in a shared daily
row in `ai_control_execution_state`; another worker cannot reserve the same
remaining allowance. Completion replaces that reservation with reported usage,
or retains a clearly labeled 100,000-token unknown-usage allowance. A crashed
call retains its reservation for that day. A local capacity rejection before
process launch releases the reservation without inventing reported usage.
Completion is idempotent and attributed
to the admission date even across midnight. These are operational allowances,
not estimated billing. Actual in-flight usage may exceed the reservation and
thus the daily budget: this is an admission limit, not provider-side cancellation
or a strict spend cap. The next call waits when less than one reservation remains.

`tokenUsageToday` shows reported totals, reserved/unknown allowances, counts and
numeric usage per workload, reset time and `trackedSince`. History before this
feature, unrelated Codex tasks and this development conversation are excluded.
There is no retrospective reconstruction from prompt byte lengths. The status
view separates these measured tokens from call completions and customer analysis
success. A raised limit permits pending token-budget tasks to resume early;
budget waits never consume failure retries. Source capture precedes unchanged
input suppression: a brain-case review timer alone no longer bypasses that gate.
Changed source facts, questions/answers, policies and verified follow-up transitions
still trigger evaluation; independent publication review remains required.

### Compact routing inputs

Purpose-aware routing introduced `independent-observation-retrieval-v11-compact-routing`.
The persisted envelope retains the complete frozen source packet, continuity and
read trace. Only the planner presentation is compacted: old delivery fact bodies
and large research-knowledge sections become exact read references; duplicate
memory path listings and raw model-response copies leave the routing text.
Current facts, financial values/provenance, original question/checkpoint
contracts, reviewed missing requirements, counter-premises and follow-up
observations remain intact. The final author still receives the selected original
facts and required memories. Historical V9/V10 prompts remain reproducible.

New company research uses `independent-observation-retrieval-v16-efficient-routing`.
It gives the reader a short routing contract instead of repeating the final
author's valuation, prose and forecast instructions. Reported values, units,
periods, quality and contrary premises stay visible. Large provenance,
comparison/calculation detail and administrative memory become exact
`read_context` references. The complete originals remain in the frozen envelope
and final author input. Allowed read arguments occur in the output schema;
descriptive report/question indexes remain in the routing prompt. Large details
inside prior read results are addressable only after that result is recorded.
Neither source JSON nor another request in the same batch can grant a read path.
V15 and earlier frozen inputs keep their original renderers and validation.

Documentary collection persists `documentary-review-reuse-v1` checkpoints inside
the same research run. An unchanged task/eligible-packet fingerprint reuses its
previous source review instead of making another paid planning call. A partial
answer retains missing requirements and counter-citations; collection can still
continue along an untried path. New/revised evidence, changed requirements or
eligibility trigger reassessment. Checkpoints are scoped to the run, account,
subject, question, original task and research brief. Rejected reviews stay
rejected and the existing single citation-repair bound survives a resume.
Transport failures are not cached as successful reviews. This does not change
cross-run repeat admission, source eligibility, author/reviewer authority or
notification policy.

`read_context(path)` reads only paths issued from that same frozen packet and
continuity. It never queries a newer database snapshot or an external URL. Large
sections return child paths; a scalar that cannot fit returns an explicit context
limit. Results retain source hashes and are checked at input validation, round
persistence and research receipt verification. Source JSON cannot issue its own
paths. These context reads do not manufacture new fact IDs, resolve a research
question, or grant publication authority. Missing detail means unread, not absent
or contradicted. Existing per-round, total read and prompt limits still apply.

Read results are presented once with request receipts. A round containing only
repeated requests stops as `repeated-read` before another planning call. Existing
material-change and source-readiness gates continue to suppress unchanged waits;
changing this presentation does not force an otherwise unchanged judgment to run.
Token budgets, independent publication review and receipt-based delivery controls
are unchanged.

### Purpose-specific quality and paced completion

New inputs use `independent-observation-retrieval-v12-purpose-quality`, author
`independent-observation-v24-purpose-quality`, repair V20 and review V13. Frozen
V11 routing and older authored contracts remain replayable. The quality policy
participates in the material-change key once; polling that same policy is not
new evidence and does not authorize repeated paid reviews.

The `paced-completion-v1` token policy releases cumulative capacity each UTC hour
with a bounded initial burst. Preparation can use at most 60% of released capacity,
and retrieval at most 40%. The remaining 40% is protected for final authoring,
repair and independent reviews. Retrieval admission also leaves two call
reservations for completion. Actual usage can exceed a reservation, so this does
not guarantee that every in-flight draft completes. The daily admission ceiling,
provider quota and capacity guards still apply independently. `AI_DAILY_TOKEN_BUDGET`
sets the local ceiling; `AI_TOKEN_BUDGET_POLICY=legacy` selects the former daily-only
policy. General test fixtures use legacy pacing; fixed-clock tests exercise hourly
allocation, protected completion, settlement and increased-budget wakeup explicitly.

Task claims may perform source checks, retirements and repeat suppression during a
token wait. Model calls still require a transactionally reserved allowance. A
budget increase or hourly release wakes only token-deferred tasks, in batches,
without clearing their usage, failure counters or source-research checkpoints.
Call metrics retain the prompt version and charged pool; cached input and reasoning
tokens remain subsets of input and output.

The daily portfolio report takes its normal turn in the capability cycle.
When question work is ready or waiting for today's hourly allocation, report
model calls leave up to three call slots and 300,000 released tokens for
question work, within the configured daily limits. Question calls and charged
tokens consume that reservation. The report keeps its saved stage if it must
wait. The call and token counters share a transactional admission check.

The V5 research planner sends due questions and a short reference for any
identical merge target. Its input retains the original contract, confirmed
answer, remaining requirements and prior source failures. The planner reads
these records to choose follow-up work. Original documents and full judgment
history stay with their owners. Frozen V1–V4 planning inputs remain replayable.

Macro data remains in the readable catalog but is no longer automatically inserted
into every final judgment under the new policy. Required memory and evidence
provenance remain frozen. A source-dated explanation may omit numerical price
conditions only when both core claims cite usable, dated documentary facts and
it leaves a concrete question for the next source review. The plan is derived and
hash-checked; it is not a price prediction or proof that a hypothesis succeeded.
Current-price explanations retain their existing checks. Causality guard V4 accepts
explicit unknown-cause statements without accepting an adjacent affirmative causal
claim; V1–V3 remain available for historical replay.

Question research carries `original-source-requirements-v1`: original target,
period and completion criterion, stable identifiers for remaining evidence gaps,
and issuer/date/period/passage checks. Numeric material additionally needs units,
currency, consolidated scope and quarter/cumulative-period checks. These are
collection requirements, never an answer approval. Existing partial answers and
resume checkpoints remain intact. Repeating the same source operation stops the
exploration, and exhausting useful tool actions no longer spends an extra model
call just to finish. Hypothesis authoring checks that registered predictive models
and additional conditions exist before calling the author; semantic fit and all
subsequent validation remain required.

`judgmentLinks` records the authored evidence hashes, question impacts, thesis
reviews and follow-up observations together. Its authority is audit lineage only.
An accepted review, a partial/answered source question, an observed price condition
and an empirically qualified hypothesis remain distinct states. Company valuation
uses the existing governed calculations and explicit portfolio/alternative limits;
this change does not manufacture fair prices or introduce automatic trading.

Use `python3 scripts/audit-ai-judgment-quality.py --since <ISO-time> --output <private-path>`
for an explicit read-only snapshot. It selects bounded IDs through time indexes,
reads necessary result paths and call metadata by key, and joins delivery receipts
even when queue jobs have been removed. Authored cohorts use the result-root prompt
version and frozen retrieval version. Tokens per authored task are reported only for retained central calls with
complete usage coverage; separate source jobs and deleted history are excluded.
Unmeasured calls, billing and investment accuracy are explicit. The tool never
initializes stores, changes queues, invokes models or schedules another report.
Audit v2 also separates input/output/cache tokens (cache is a subset of input)
and groups documentary answer states with source writes, exploration receipts,
new passages and skipped planning calls. Source row writes can include refreshed
governance metadata and are not counted as newly acquired sources. Research costs cover calls started in the
window linked to tasks updated in the window; they are not lifetime task costs.
Absent progress measurements remain unmeasured. Collected evidence and partial
answers are not counted as completed answers or proven investment quality.

Replay private captures without model calls, database writes or notifications:

```bash
python3 scripts/verify-compact-ai-retrieval.py /private/captured-inputs.json.gz
python3 scripts/verify-compact-ai-retrieval.py /private/company-inputs.json.gz --target efficient
```

The input is a list of objects with an `envelope` field. The report compares prompt
and output-schema bytes separately, validates both versions, and verifies source
and history preservation. Byte reductions are not measured token savings,
provider billing savings, judgment accuracy or evidence of customer delivery.

Independent work defaults to **48 task starts and 24 model calls per UTC day**.
The owner can set `aiControlBudgetEnabled=false` to remove both daily limits.
Usage accounting, duplicate-input suppression, leases, process concurrency and
notification quality/frequency policies still apply. Numeric limits remain saved
for re-enabling; zero keeps its existing meaning of no capacity when limits are
enabled. Unlimited operation does not erase consumed calls or task history.
Retries that execute work consume budget too. Admission checks both budgets
before claiming a task; a new observation needs room for generation and an
independent critique. Exhaustion is `budget-wait`, not an idle worker or a
failed analysis. It preserves the pending job without using task attempts.
A call-budget race during execution defers the same leased task until the next
UTC day and does not consume its failure allowance; a raised limit lets that
task resume earlier. Counters and frozen input history are never reset to
manufacture capacity. The owner page shows the independent call counter,
remaining capacity, limit wait and next reset separately from other AI workloads.
Tasks use MySQL leases, heartbeat renewal, fenced
completion, stable root identities and transactional successor creation. A
completed ResearchRun is reused after retry. Source-provider work is at-least-once
when a process dies before its result is saved; this is not exactly-once external
execution. Three failed attempts terminate the task; failed observations start a
new recovery check six hours later (capture failures use their existing shorter
recovery policy). Capacity and budget deferrals do not exhaust this allowance.
Removed subjects are retired when claimed.
Older in-progress process audit rows may remain `running` after an abrupt kill;
they must not be interpreted as proof the process still exists.

`aiControlEnabled=false` pauses central tasks and suppresses pending central
notification delivery; in-flight analyses may finish and remain in history.
`notificationAiQueueWorkerCount` no longer controls central AI. The managed central
worker has its own enable switch and reloads settings before each tick. News,
disclosure and other domain AI features retain their own admission budgets.
Priority is research follow-up before new observations, then oldest due work.

## Operator surfaces

Publication progress distinguishes retry waiting, exhausted failure, recovery
waiting and expiry. It shows the persisted retry time and attempts. A completed
job without a transport receipt is explicitly unconfirmed; only a delivered
transport receipt establishes success. Retrying a message still revalidates its
frozen evidence age and publication policy; an expired observation is suppressed.

The `observation-causality-v2` local guard recognizes explicit denials of causality
and reasons to retain, limit or defer an analysis. Positive claims that a market
move occurred because of a particular cause remain rejected. New quality records
include `causalGuardVersion`; explicit v1 replay remains available without
rewriting or resending historical judgments. Replaying 357 frozen observations
from the October 5 audit removed 15 false causal errors: 11 became valid silent
observations, while four retained other blocking errors. Independent review,
numeric grounding and delivery controls remain mandatory.

Question-directed official research now carries the task's question and query
terms into SEC report paragraph selection. It selects relevant report forms
(excluding ownership Form 4), scans beyond the initial document prefix, and may
follow one earnings exhibit in the same issuer/accession directory. Each collection
call attempts at most three documents and retains whole matching paragraphs,
publication date, URL, accession and content hashes. Matching text is evidence to
review, never proof that the question is answered. It follows the existing
ResearchEvidence governance, persistence and graph projection path. SEC access
deferrals keep their retry time; inaccessible or unmatched documents remain
unresolved. DART and other existing sources retain their collection paths; new
question-directed document fetching is currently SEC only.
The v2 research request allows an explicitly selected 60–527,040 minute window
only for an `official-filing`-only task (up to 366 days). Any task including news
retains the 60–10,080 minute limit. Author v13 and repair v9 explain this distinction;
old author v11/v12, repair v7/v8 and v1 research requests retain their original
prompts, schemas and seven-day bound for replay. Publication dates still determine
evidence age: widening a historical filing query never refreshes a market quote
or silently changes an existing task's requested window.
A read-only live probe against the stored CPNG filing inventory retrieved matching
paragraphs from two 10-Q reports in three document requests; both met the existing
document verification and analysis readiness checks. This validates collection,
not the truth of a causal conclusion or a new completed AI research assessment.

An explicit send candidate that fails final publication validation now creates
one `aiObservationDiagnostic` operations notification in the same transaction as
the completed observation. It shows the rejected prose, validator/reviewer
reasons, correction status and the original captured quote. The prominent
`검증 미통과 초안` label also makes possible validator false positives visible;
it does not claim every rejected sentence is false. Ordinary `send=false`
observations remain silent, and an accepted corrected draft follows the normal
observation route. Parse/provider failures without a completed usable draft stay
in the task error ledger; this is not a fallback that invents an AI message.

Diagnostics use the configured operations/global-owner destination, never the
observed account's notification destination. They bypass account quiet hours and
investor cooldowns/quotas; the stable task-based outbox key and successful receipt
prevent duplicate sends. They do not update the investment delivery baseline,
follow-up conditions, decision outcomes or notification quota. The final transport
guard compares the exact diagnostic body with the completed task. An unavailable
operations transport remains a visible delivery failure, without account fallback.

Diagnostic v2 includes both `validationRepair` (format/required-field correction)
and `repair` (narrative correction). A successful format correction does not mean
final publication passed. Existing v1 bodies remain reproducible byte-for-byte.

The notification worker reconciles durable `ai_observation_diagnostic_followups`
cursors against exact observe `next`, `wait`, `unchanged`, `recovery` successors
and explicitly persisted `replacementTaskId` coalescing links. Every hop checks
account, symbol and world; ticker similarity alone never establishes ancestry.
Each cycle handles at most 20 originals and 24 hops per original, without model
calls. Immutable `ai_observation_diagnostic_events`, the reply outbox and the
cursor commit together. Transaction failure leaves the cursor retryable. A later
rejected draft in a delivered original's lineage produces a follow-up status
instead of another independent diagnostic. Its full draft stays in the AI task.

Replies distinguish reviewing, missing-data wait, still rejected, validated but
awaiting delivery, actual delivery, delivery block, retry and closure. Repeated
unchanged waits and timer-only changes do not create another reply. Completion
requires the successor's verified normal-AI transport receipt; validation alone
cannot close it. Delivery is to the successful original's operations destination
and message ID, preserving partial-send checkpoints and exact body verification.
No original receipt, changed destination or broken scope means no standalone or
account-channel fallback. Normal AI receipt memory, quotas, cooldowns and follow-up
conditions are unchanged. Retained receipts can anchor replies after the original
job is purged; missing AI lineage closes only the internal cursor as unavailable,
never as a successful correction. Reconciliation failures enter worker run details.

For existing diagnostics the reconciler examines the latest 30 completed jobs
within seven days and adopts the newest verified original per account/symbol/world
without an existing case. It still requires persisted successor ancestry and does
not resend originals or trigger analysis merely to populate a reply.
Bounded catch-up advances its cursor without publishing intermediate historical
states. Queued replies wait while that lineage is incomplete; once caught up,
only the latest status is eligible and superseded unsent statuses stay in audit.

- `/ai-control.html`: owner-only data, recent analyses, dated facts, schedules,
  process counts, enable switch and daily limits; linked from Operations.
- `GET /api/ai-control/status`: bounded owner-only task and call summary.
- `PUT /api/ai-control/settings`: writable-owner settings, validated limits.
- `PUT /api/ai-control/feedback`: writable-owner service-proposal review with revision checks.
- `python3 python_service/service.py ai-control status|once|watch`.

Tests in `test_ai_control.py` cover untrusted plans, independent operation,
account retirement, pause, lease loss, audit redaction, durable deduplication,
atomic successor creation, rollback and call/task budget enforcement. Existing
AI model, module-boundary and runtime-composition tests cover compatibility.

`test_ai_control_publication.py` verifies retirement, manual/replay blocks, stale
quotes, numeric/actionless validation, account isolation, cooldown boundaries,
atomic outbox rollback, successful-receipt memory and end-to-end worker delivery
without invoking the legacy reviewer.

## Evidence-bound customer explanations

`observation-insight-v1` requires a current/baseline fact ID and exact field path
for each of six explanation sections, observed numeric comparisons and one to
three executable follow-up conditions. Free prose cannot supply quantities;
values, labels, units and clocks are rendered from frozen facts. Small nonzero
ratios display as less than 0.01 instead of zero. Missing zero/default changes
are omitted when the quote is partial. The source is the provider, not the
holding/watchlist role. Daily-volume ratios are explicitly not same-time-of-day
comparisons.

The output JSON schema is generated from captured fact IDs and scalar paths and
persisted alongside the exact prompt. Model generation uses this schema; local
validation still checks field ownership, time, comparison truth/units, unsupported
flows, reference-only evidence and selected unsupported causal/certainty language.
Generation v4 binds each reference to its actual fact, field and period. Reference
facts are available only to the limitation section; numeric comparisons exclude
monetary facts without a recorded currency. Historical generation v3 inputs retain
their original prompt/schema validation and are never rewritten for this upgrade.
Period shorthand such as `5·20·60일선`, explicit negated certainty and statements
about limited data reliability do not by themselves assert a quantity or a price
cause. Unsupported quantities, asserted causes and investment directives still fail.
The draft's natural-language meaning is then independently critiqued with
`observation-review-v1`. Every section must be supported; generic or repeated
explanations remain internal. This critique is another AI assessment, not proof
of every possible semantic claim or commercial usefulness.

Generation, correction and review consume the existing central call budget. Only an
explicit send candidate that passes local checks receives a critique. Each review
has a frozen draft/input/schema, persisted execution record and completed model
call. Admission and final transport recheck that proof and the draft hash. Legacy
observations without this contract cannot pass the new final gate. Successful
receipts preserve the cited fields, explanation fingerprint and registered
conditions. Exact price jitter with the same cited relationships does not create
a new explanation; the reviewer also compares meaning with the last receipt.

If a send candidate fails deterministic validation, or independent review finds
grounding errors in an otherwise useful new explanation, it gets at most one correction
on the same frozen facts. The original draft, validation errors, comparison
diagnostics, any independent critique and parent input ID are persisted before that call. The correction may
choose silence and still needs full validation and independent review before
publication. Repetition and generic content do not trigger review-driven correction.
A failed correction never grants delivery permission. Rejected work
and results from an older generation prompt cannot activate the six-hour unchanged
input shortcut; only validated observations or accepted drafts from the current
prompt may reuse an unchanged input. No historical failed alert is auto-delivered.

Legacy receipt summaries omitted some quote fields, including currency and the
five-day average. For a new observation only, memory may recover those fields from
the original completed delivery task's frozen stock facts. Account, subject, task,
receipt job, input fingerprint, source/capture clocks and every retained scalar
must agree. Missing originals or mismatches remain incomplete. Added fields carry
explicit original-input provenance; neither receipt rows nor historical execution
inputs are rewritten, and current market data is never used for this recovery.

Follow-up evaluation belongs to `outcomes`. It compares the next collected stock
values with the two registered fields, using source clocks and a fixed horizon.
An already-true condition must become false before a new true transition counts.
Unchanged clocks, unavailable data and expired windows cannot become a success or
failure. Conditions support/weakening/invalidation describe an observation
contract, not calibrated prediction performance, and do not create investment
DecisionEpisodes. Checks run at scheduled observations, not on every market tick.
The next delivered explanation supersedes the prior receipt's active conditions.
Skipped model calls still persist condition state. Source currency changes and
unusable observations cannot trigger a check; cross-period comparisons require
chronological source timestamps.

The owner page shows rejection reasons, sentence references, condition results and
the actual transported text from the receipt (not a freshly rendered replacement).
Its review counts are operational quality diagnostics, not paid-service or return
qualification. User usefulness and willingness to pay still require a pilot.

Question resolution (`independent-observation-v16-question-resolution`) connects
reviewed research/development questions to a business thesis, an isolated
experiment, a documented deferral or an explicit non-applicable decision.
`questionResolutions` is required for those reviewed cases; targets and evidence
are validated against the frozen author input and revalidated at commit. When
notification review runs, its immutable draft hash also covers these decisions.
A business thesis and its question link commit together.
Experiment requests preserve the original question ID/revision and its research
receipt. Their scope includes account, symbol and world. Daily coalescing never
pretends a different question's request examined the current question.

Linked development results are read by exact request ID, including older runs
outside recent memory. Changed candidate/experiment status is revision-fenced
into the original question, wakes only its scope and reaches the next frozen
input. Merely waiting in the queue does not trigger another analysis. Failure,
no valid proposal, insufficient data, unavailable history and empirical
qualification remain distinct. The owner UI shows the disposition and blockers.
Saved proposals are reused after a development-ingress failure, which remains
retryable instead of becoming a completed request with a hidden error.
Proposal workers renew their lease while generating/compiling, claim the next
item only after finishing the current one, and fence completion/failure by the
worker and attempt. A late worker cannot overwrite a reclaimed or completed
request.
Malformed model arrays fail before any partial proposal save; a string cannot
be silently split into character-sized causal stages.
Rejected narrative quality cannot close a question or create a thesis/experiment.
It can still schedule a validated, bounded source-owner research request to fill
the evidence gap. This is recorded as source verification, with the rejected
origin retained, and never grants publication or hypothesis authority. Deferral
decisions remain visible even when the accompanying narrative is rejected.

Explicit maintenance can restore a missing historical development-question link
through `AIControlDevelopment.restore_question`. It validates the retained
immutable request, appends a restoration event and preserves the original
captured clock. It does not rewrite the old proposal, fabricate missing causal
stages, replay observations or promote a rule. Character-array damage in old
cases is surfaced as a data-shape error for a new evidence-based assessment.
Pre-v16 author/repair/review artifacts remain reconstructible with their original
prompts and schemas.

Directed retrieval separately bounds one tool result (40 KiB) and all admitted
results (96 KiB), while retaining the configured prompt limit. Previously the
single-result allowance was also the entire multi-round allowance: a financial
page could consume most of it and prevent reading an independent source or
counter-evidence. The model sees the remaining total allowance. Rejected pages
do not publish pagination cursors; oversized individual memories and incomplete
retrieval still block publication.
Each page is also checked against the separate final evidence-packet limit,
including delivery context, thesis memory and reserved later trace metadata.
An oversized page becomes an explicit omission before admission; it cannot make
the author step crash after successful tool calls. A later `finish` cannot erase
an earlier budget omission or bypass the publication guard.

The live causal wording guard (`observation-causality-v3`) recognizes a tentative
past explanation and a conditional future source confirmation. It still blocks
an asserted cause, including one followed by a separately hedged clause. Explicit
v1/v2 replay retains its original wording policy; this change does not qualify
missing evidence or bypass retrieval and independent publication review.

Question-specific research returns retain the source owner's task assessment in
`lastResearch.result.questionAssessment`. Coverage, semantic review state,
missing requirements and evidence counts remain attached to the original case,
even when unrelated newer runs displace it from recent research history. These
bounded work-status summaries contain no source claim text or citable evidence
IDs. Missing legacy assessments are `unavailable`; collection counts never mean
the question has been answered. The central observation must still cite usable
current graph facts and pass the existing assessment/publication gates.
Reusing a completed source run preserves the same summary, completion clock and
stop reason without collecting again. Both research completion and due-case
scheduling wake only pending, never-attempted observations in the case's exact
account, symbol and world. Historical cases are not rewritten by this change.

Verification:

- `test_ai_insight_quality.py`: wrong price/cost and return/weight claims, unsupported
  causes and moving-average slopes, timestamps, units, critique tampering, semantic
  repetition, durable follow-up state and review failure.
- `test_ai_control_publication.py`: actual isolated MySQL review proof, atomic
  outbox, delivery receipt and retirement boundaries.
- `node scripts/test-ai-control-browser.cjs`: desktop/mobile receipt display,
  rejected explanations, expired checks, escaping and layout.
- `python3 scripts/replay-ai-observation.py /private/capture.json --output /private/output`:
  real model generation/critique from preserved historical facts, with zero queue
  writes or transport calls. Historical evidence is never enriched with later
  facts. It writes private local inputs, outputs and rendered messages. Central
  execution audit rows are recorded for model calls. Passing this replay is not
  a live delivery receipt.

## Business research continuity

The v15 observation contract adds source-bound business theses and durable report
checkpoints. See [business research loop](business-research-loop.md) for evidence
reservation, registration, immutable review, company relationships and limits.

### Status read limits

The owner status endpoint selects at most 60 task IDs using global or account-specific
recency indexes before fetching their result bodies by primary key. Existing databases
receive the indexes through the control-store schema bootstrap. Status list queries
have a five-second server execution limit; dashboard connections use a separate pool
and an eight-second socket timeout. Database timeouts return retryable HTTP 503 without
fabricating empty tasks or successful AI health. These limits do not change worker
execution budgets or investment publication rules.

### Research assessment and dated original documents

`research-assessment-review-v1` separates research acceptance from customer
notification acceptance. If an otherwise rejected observation proposes answering
or dismissing a question, or changing a business thesis, one bounded independent
review checks the original questions, captured ABox facts and proposed changes.
Its frozen input, completed call, task attempt, parent author input, exact memories
and proposal must all match before the agenda transaction can apply it. An absent,
failed or rejected research review retains the previous deferral. Experiment
handoffs still require the existing development admission and receipt.

`researchQuality` grants research assessment authority only. It does not change
`quality`, publication novelty, price freshness, notification receipts, trading
authority or empirical hypothesis qualification. A factual question can therefore
be answered with `not-applicable` for hypothesis creation while its notification
remains rejected. Pure waiting and source collection do not require another model
call. The retry identity includes the research review policy so an older quality
failure can be assessed again without rewriting its frozen input or result.

The v5 ontology projection input reserves up to eight original question filings
within the existing twelve-record research limit, prioritizing sources referenced
by open questions. Completed source answers take priority in the bounded question
memory and source reservation so unfinished collection work cannot crowd out
pending assessments. The source owner validates issuer identity, active lifecycle,
governance, document hash and exact passage hashes. It preserves table line breaks
and checks the source normalizer's representation against the stored document.
Invalid, superseded, conflicting or oversized documents receive no historical
reference. This does not extend the seven-day current-event admission window.
Changed question filings request an ABox refresh even when the inference-eligible
fact set is unchanged. Lifecycle changes also refresh these references so expired,
retracted or invalidated originals cannot remain in the graph. This handoff keeps
`inferenceChangedSymbols` and eligible-set revisions unchanged; it grants no
current-event or investment authority. Unchanged source polls create no new work.

`historicalDocumentReference` is a bounded ABox property for the stated reporting
period, with original publication/observation times and document/passage hashes.
It is available for actionless period comparisons even when current-event
admission is stale; no TypeDB rule/action eligibility is promoted. Central AI
receives `questionDocumentIndex`, resolves source IDs against the same immutable
graph inventory, and explicitly selects the necessary original facts. Publication
claims using this path must cite the historical reference fields and independently
pass the normal semantic review. Missing periods remain missing; historical
statements do not establish current conditions or price causation.
Persistence retains the selected stock's `HAS_OBSERVATION` edge to verified
historical question documents even when no active RuleBox rule consumes it.
Keeping a detached node alone is insufficient for scoped graph inventory reads.
The frozen question document index also grants `read_fact` access to originals
omitted from the initial byte reservation. Indexed IDs are not selectable or
authoritative until their actual read succeeds and enters the audited working set.

`available-question-assessment-v1` prioritizes source-answered questions by their
original scope and period. Retrieval may finish when the selected facts support
at least one such question; unrelated missing quarters, quote freshness or future
hypotheses must not turn every answer into a global data wait. Questions without
their own current evidence remain pending. No deferred retrieval is automatically
promoted, and independent research and notification reviews retain their authority.

New prompt instructions are conditional on the new reference/index contract;
previous frozen prompts remain byte-identical and replayable. Original question
answers are pointers to sources, never a substitute for current captured facts.

## Conservative repeat admission (2026-10-15)

The owner requested conservative suppression of repeated work to reduce model
usage. `research-repeat-v1` applies before the research planner and before queued
source execution. A deadline, rephrased query, revised answer prose or another
immutable fetch ID is not new research material. The first investigation is
admitted; later automatic planning/collection requires newly observed source
content that has not already been consumed by that phase. Each question retains
the existing lifetime ceiling of six investigations. Query changes cannot reset
that ceiling or the content ledger.

The source owner supplies `research-material-v1` identities for cached report
values, units, period/scope and actual passages/body content. Collection clocks,
fetch IDs, source revisions and AI paraphrases do not change this scheduling
identity. Exact immutable evidence IDs, input hashes, source clocks and review
fingerprints remain intact for audit and factual admission. These content checks
grant work permission only; they never approve a fact, answer or investment claim.

Every six hours, due source questions may check bounded, locally cached material
without an AI call or provider request. The reader reserves at most sixteen rows
per applicable source kind, caches checks for five minutes, and respects explicit
ISO report periods in the original question contract. Missing/failed reads do not
reopen work. New cached content may reopen an eligible question once, subject to
the remaining lifetime budget. This conservative policy can delay discovery when
there is no new cached source content; a changed search phrase alone is deliberately
insufficient. The code does not claim semantic understanding of free-text periods.

Existing repeated or already-planned questions establish a baseline on upgrade
and wait for subsequent content changes. Legacy queued research is checked again
before it can call a model. New questions with the same source scope are deferred
while an unresolved question is stalled, unless a distinct explicit period is
present; they are not silently merged or assigned an answer. Suppressed work is
recorded in the agenda, with its reason visible in the existing research view.

For a past Korean filing investigation whose owned source receipt explicitly
records `unsupported-document-source`, a configured DART original-document route
grants one `question-source-route-v1` planning opportunity per original case.
The model still decides whether to investigate; the original question, partial
answer, six-investigation ceiling, per-intent ceiling and six-hour retry delay
remain intact. Planning and source scheduling consume separate phases of that
single opportunity in the existing task transaction. A timer, deployment, changed
wording or another receipt cannot reset it. Route support is not evidence that a
document is available, nor a completed answer; unchanged source fingerprints
remain unchanged. Other source failures retain the normal conservative guard.

New source tasks carry explicit ISO reporting-period ends from the original
question contract as `question-collection-scope-v1`. DART and SEC selection
prioritize those periods over newer unrelated reports. Bounded index discovery
may find a missing comparison period within the existing document-read limits.
Collection receipts distinguish requested, selected, collected and still-missing
periods. Independent review must still check individual facts, accounting scope
and corrections; reading both periods alone cannot complete the question.
Interrupted exploration retains its captured task fields and replay identity.
DART XML extraction retains each statement's own title, period/unit header table
and cell delimiters, including TE/TU cells. It does not carry a consolidated
statement's labels into a separate statement. Question passages V4 prioritizes
operating-cash/working-capital rows over generic cash-flow-hedging prose and keeps
the bilingual topic terms within the existing term limit. Whole-row, document
and UTF-8 byte limits remain enforced; selecting a table grants no answer authority.
An original rejected solely for age may enter `question-historical-original-v1`
only after its unchanged issuer/document/clock/hash and lifecycle checks pass and
its reporting period matches the original question. General rejection and current
investment ineligibility remain intact. Question review and the dated graph
reference can read those originals; unrelated periods, news, quality failures,
conflicts, withdrawn documents and future knowledge remain excluded. No answer
is completed without a separate cited review of the original criteria.

Partial answers retain their cited content when a later collection fails.
Follow-up source tasks carry the known answer and missing requirements as dated
work context, while the original question's full completion criterion remains
binding. Planning inputs omit duplicated answer history and operational hash
ledgers. Frozen historical inputs are never rewritten.

Partial-answer notifications compare source-content identities and answer status;
different prose, regrouped missing requirements and repeated fetches do not create
another milestone. A newly completed answer or changed cited content can still
notify. Legacy notification markers are seeded without replaying the old update.

Observation retries also require change: an expired `retryAt` is a cheap check,
not permission to rerun the same rejected or evidence-blocked input. Identical
accepted judgments and completed internal research (`research-reviewed` or
`research-only`) have no timer-based reauthoring expiry. Unchanged tasks schedule
a future six-hour check so suppression cannot create a past-due queue loop. New
source/work identities, applicable policy changes and verified follow-up
transitions retain their existing admission paths.
An additional versioned observation key omits agenda-only revision, timer and
self-authored review fields, so a suppressed source check cannot itself trigger
another accepted observation. Source evidence, original questions, known answers
and hypothesis resolutions remain in that key; frozen input fingerprints and
historical replay validation are unchanged.

## Source-linked research knowledge

`modules/research_knowledge` owns professional research content independently of
source collection and model execution. Its initial, versioned methods cover
growth/cash conversion, price-implied conditions and portfolio common risks.
Each method includes applicability, competing explanations, required evidence,
limits and primary educational references. Methodology references are not
empirical validation of a security, causal claim or trading threshold.

The owner persists immutable method releases, scoped current claims and
append-only claim revisions in `research_knowledge_frameworks`,
`research_knowledge_claims` and `research_knowledge_revisions`. Every claim binds
account/symbol/world/purpose, the original frozen AI input, source snapshot and
evidence hashes, assumptions, counter-evidence, invalidation and next check.
Point-in-time retrieval excludes records first known after its cutoff. Missing
data, zero, source changes and omission from the selected input remain distinct.
Method editions are append-only: the completed catalog is edition two and
preserves any previously registered edition-one content. Existing claims stay
bound to their original method edition until explicitly revised. A composite
filing may support one part of a claim and contradict another; both graph roles
point to one source reference with one independence key, never two independent
observations.

V17 freezes a bounded `current.researchKnowledge` containing the service purpose,
methods, company source references, prior claims and observation assessments.
The reasoning-owned graph projection uses the canonical TBox/ABox classes and
relations for methods, claims, revisions, source references and method proposals.
This research-memory graph is frozen with the AI input and exposed in the
knowledge read model; it does not switch the active TypeDB investment generation
or insert unqualified research into its evidence inventory. Current investment
facts continue through the existing source-owner/TypeDB path. Every research
node has `reasoningEligible=false`, `investmentJudgmentEligible=false` and no
action authority. TBox additions do not mutate frozen engine release artifacts.

The AI returns `knowledgeResearch={claims,coverageNote}`. Claims explicitly bind
an admitted method and propose create/retain/revise/retire with current evidence,
counter-evidence, gaps and an optional exact business-thesis link. Retain cannot
silently rewrite a thesis. Independent, frozen research review is required for
every authored knowledge change, including observations that do not notify.
The completion coordinator verifies the reviewed proposal and writes knowledge,
agenda, follow-up work, notification handoff and `research_knowledge.claim_revised`
events in one existing MySQL transaction. Failure rolls them back together.

Business checkpoint assessments reuse the existing source-owner observations.
A direction miss creates a scoped, unadopted method-review proposal, never a
causal verdict, success probability or automatic rule/prompt update. Purposes
without an outcome contract remain awaiting observation. The next AI input
receives these assessments and failed explanations. Self-authored rephrasing
and timer changes cannot wake another AI call; method release changes and
independent observations can. The portfolio method can use same-snapshot
position weight/role and policy fields already on the stock fact, but marks
whole-account common exposures missing when the producer has not supplied them.

`GET /api/ai-control/status` includes owner-only `researchKnowledge` with the
service policy, persisted methods and recent scoped claims, including when
integration is disabled. Read failures are reported as unavailable, not empty
knowledge. Source facts keep their existing input budget; validated research
context has a separate 64,000-byte limit inside the unchanged total prompt
budget. Graph projection includes at most three claims and lists omitted IDs;
the full selected research records remain available in the frozen input.
Integration defaults off for controlled activation. Set
`AI_RESEARCH_KNOWLEDGE_ENABLED=true`, or save `aiResearchKnowledgeEnabled=true`,
to activate it after validation. Set
`AI_RESEARCH_KNOWLEDGE_ENABLED=false`, or save `aiResearchKnowledgeEnabled=false`
through the existing control settings endpoint, to disable the new integration.
V16 author/repair/review inputs and V1 research review remain replayable.

### Question-scoped progress and partial research

When knowledge integration is enabled, retrieval uses
`independent-observation-retrieval-v5-indexed-memory` for newly captured managed
work (see the indexed-memory correction below). V4 and V3 retrieval are retained
unchanged for historical replay and the integration-disabled route. Both final
source validation and retrieval's displayed `authorBudget` use the same
reasoning-owned source byte measurement. Knowledge memory is excluded from that
source allowance, validated within its own limit, and included in the actual
whole-prompt measurement; adding memory cannot create extra source or model
capacity. The author estimate includes the current knowledge instructions.

Each retrieval decision carries `questionScopes` for the original question IDs,
selected evidence and missing requirements. `finish` can advance an assessable
question while other questions remain waiting. `research` is a distinct route
for an internal provisional explanation grounded in usable company, documentary
or valuation evidence. It requires explicit missing evidence, preserves the
source/freshness/period checks, and cannot send an observation notification or
mark questions answered/dismissed. Every new knowledge claim still requires the
frozen independent review. No source fact, trading rule or prediction
qualification is manufactured to make this route succeed.
The internal route does not spend an extra narrative-repair call to satisfy
customer-notification presentation checks; those checks remain unchanged and
the separate frozen research review still decides knowledge admission. Stored
claim revisions preserve the accepted review IDs, author/review input hashes
and proposal hash as a small provenance receipt. Hash receipts do not recreate
expired raw source/input bodies or establish empirical correctness.

A window admits up to three original agenda questions, prioritizing available
source answers, then research questions, due work and its existing check time. The
bounded agenda read also prioritizes research questions so an older price-wait
case cannot fill the source-question cohort before retrieval starts. Included and excluded
question IDs are explicit in the input; exclusion never closes, merges or changes
a question's contract. The source agenda remains the owner of questions and
collection. Further model calls still obey the existing capacity and repeat
policies. Reading/storing a progress record does not itself wake another call.

New frozen inputs carry `question-evidence-work-v1`. Their question index keeps
the original contract and revision, reviewed source-answer status, bounded source
pointers, unresolved requirements and source-access blockers. These are read
directions, not factual evidence or answer approval. The author packet retains
only the small ownership pointers; it does not duplicate the whole source answer.
Any `ready` question requires `finish` and an explicit `caseReview` and hypothesis
disposition. The author may still defer it when the original period, metric or
completion criterion is not met. An `answered` review still requires the existing
frozen independent research review before agenda completion.

Completed read decisions attach `evidenceProgress` to the existing question in
the same task-completion transaction. The writer checks account, subject, world,
captured revision and unchanged original contract; an answer assessment that
already advanced that revision wins. Data waits require the completed frozen
retrieval proof, and author results require the existing frozen author proof.
Rollbacks undo both the task and the checkpoint. Unchanged source/contract/scope
checkpoints are not rewritten merely because missing-evidence prose changed.
The checkpoint is `read-progress-only`, cannot close a question, and emits no
customer research milestone. The next eligible research plan sees these missing
items alongside the preserved partial answer. `question-recovery-v1` permits
one bounded follow-up plan per original case when a verified read has recorded
missing requirements. A persisted research plan must request an untried source
or query scope before collection can use that opportunity. Rewording the gap or
editing the question contract cannot renew it. The six-attempt lifetime ceiling,
per-intent limits, six-hour source-request interval and source-availability gate
still apply. Subsequent work requires newly available source material.

An already answered source assessment can wake a pending observation once for
that assessment and recovery policy, even when the next observation was created
after the source answer. The wake marker and scheduling change commit together.
This schedules independent question review; it does not close the agenda case
or qualify a hypothesis. Answer completion requires a frozen independent research
review even when the separate market narrative review was accepted.

Original question references can reserve exact structured financial-report
revisions and verified issuer IR passages as well as SEC filing passages. The
source owner validates identity and provenance before projection into the ABox.
Projection input v6 retains a complete financial source contract only within a
32 KB bound; a newer report cannot silently replace the cited revision. Structured
values are explicitly distinguished from a full filing, notes or correction
history. Issuer document publication time never supplies an invented report period.

A newly persisted follow-up task can emit one `researchProgress` milestone,
“부족한 자료 추가 조사 예약”, with its missing requirements. Dedupe uses the actual
scheduled task, and wait/blocked plans emit nothing. The case events stay separate;
customer scheduling notices from one account/subject/world/planner execution are
coalesced transactionally into one `research-followup-batch-v1` message. The batch
has its own conversation anchor and retains the constituent question/event IDs.
Claimed, attempted or delivered bodies cannot be changed. Question answers retain
their own threads and material-change gates. A scheduling notice is not answer
delivery or empirical validation; delivery still requires a notifier receipt.

Central source runs belong exclusively to the central task ledger, including
while a model budget or cooldown defers them. The general research queue excludes
the `ai-control-` run prefix and both central request-context ownership markers
from stale recovery, claiming and backlog counts. Its executor rejects foreign
owners before any write; missing queued context cannot become `not-required`.

`scripts/repair-research-ownership.py --task-id <id>` previews a narrowly scoped
repair. `--apply` creates one deterministic replacement execution only for a
completed central task whose exact same-account source run lost its task plan
and became `not-required`. The original completed task/run and historical case
events remain intact. The current case, original question/contract, latest partial
answer and consumed research/intent/route limits must match and are preserved.
Changed, answered, already replaced or recursively repaired work is rejected.
Replacement insertion, case ownership and the repair audit commit together;
repair does not emit another scheduling notification. Budget admission remains
unchanged. Missing checkpoints are not reconstructed as previously observed facts.

Internal research retry identity includes original question contracts and source
content/answer state, but excludes its own checkpoint, failed-attempt bookkeeping,
plan wording, timers and repeated fetch IDs when source material identity exists.
The new prompt rules apply only to inputs carrying the marker. Previously frozen
V4/V17 inputs and review prompts remain byte-for-byte replayable.
Due question memories keep their exact question contract, revision and due flag
in the author input. Long historical answer previews are explicitly truncated
with a content hash and detailed-recall reference; their raw histories do not
consume the mandatory working context. Source document indexing and local
recall still use the original captured records. Legacy continuity is unchanged.

The existing task-completion transaction also appends
`research_knowledge_progress`, including for data waits with no authored summary.
The coordinator verifies the exact completed model calls, frozen retrieval
inputs, immutable read rounds, subject/cutoff/snapshot, final evidence and scope
before recording progress. A missing proof fails closed. Progress binds original
question IDs, read-source references/hashes, selected-versus-unselected status,
unresolved requirements and the captured read disposition. It is explicitly
`read-progress-only` and `not-an-answer-or-thesis`, and emits
`research_knowledge.progress_recorded` atomically. Rollback or task retry cannot
create a duplicate record/event or a fake claim.

Context V2 recalls bounded, same-account/symbol/world progress known by the input
cutoff alongside prior claim revisions. Context V1 stays valid for replay. The
read model reuses the existing `ResearchTask`/`HAS_RESEARCH_PLAN` vocabulary with
zero reasoning/investment authority; the active TypeDB investment generation and
frozen engine artifacts remain unchanged. Omitted references/questions are
explicit and never interpreted as absent sources or answered questions.

Owner-only `researchKnowledge.activity` separates store connectivity from
pipeline activity: claim/progress counts, last saved timestamps, last confirmed
inclusion of previous claim/progress records in a completed input, read-stage
counts, latest question scopes and missing requirements. `awaiting-knowledge`
means reads have been recorded but no claim has been saved; `knowledge-recorded`
and `knowledge-recalled` report execution receipts, never investment performance.
Operational qualification requires a real source-backed author/review/write and
later recall, not just a ready store or a successful synthetic prompt freeze.

Provisional authors additionally use `provisional-knowledge-only-v1`, frozen in
the retrieval context/round and resulting research scope. Existing agenda
questions are deferred from this author cohort, with their original IDs,
contracts and due flags retained in `researchDeferredQuestions`; the owner rows
are not updated. Its `caseReviews`/`questionResolutions` arrays are constrained
to empty in both schema and validation. Thus an unrelated price/flow waiting
question cannot invalidate a grounded documentary knowledge proposal or force
a financial report to serve as price evidence. Independent research review is
unchanged in authority and still rejects unsupported knowledge. Earlier V4/V17
inputs without this explicit subpolicy retain their original schema and prompt.
The policy is also frozen as `researchExecutionPolicy` in observation and
repeat identities, so an earlier accepted observation cannot suppress the
corrected author cohort. A subsequent identical policy does not create another
call; self-authored progress and rephrasing remain non-material.

### Indexed memory correction (2026-10-19)

New managed knowledge-enabled reads freeze `indexed-continuity-v1` and retrieval
V5. Author/repair inputs use V18/V14; V17/V13 and V4 remain reconstructible from
their original frozen artifacts. The initial brief retains the previous usable
judgment, original question/period/completion contract, current work status,
missing requirements, and exact business checkpoint contracts. Provider audits,
source-answer prose, company history and nested notification/development records
are no longer automatically attached again during author input assembly.

`memoryIndex` identifies each captured historical row by hash, category, identity
and available top-level paths/byte sizes. `read_memory(category,memoryId,path)`
returns an exact historical section, with source/section hashes persisted in the
existing read-round audit. It accepts only same-session IDs and issued paths.
Sections above 24 KiB return a bounded child-path index (at most 32, with omitted
count) instead of an oversized body; an indivisible oversized value is explicitly
unavailable within the read budget. Unexposed children are not absence or
counter-evidence. `recall_memory` returns briefs on this route. Only explicitly
read details join author memory; every intermediate author budget includes those
details. Read historical facts remain historical and do not become current ABox
evidence. Original question requirements and checkpoint baselines are never
silently shortened to make a brief fit.

This reuses the existing three-round/two-request limit, repeated-read suppression,
40 KiB single-result/96 KiB total-result audit limits and whole-prompt bound. It
does not grant SQL, arbitrary URL, cross-account, write or trade access. The memory
policy enters the operational retry identity once; unchanged work is still
suppressed afterwards. Selection, independent research review and question-answer
admission retain their previous authority.

Knowledge context V3 budgets its final hash and exclusion metadata too. Excluded
claims/progress use counts by reason, a ledger hash and at most four examples,
instead of an unbounded exclusion list. Optional records are removed whole until
the complete context fits 32,000 bytes; missing core methodology remains an
explicit failure. Exclusion does not refute, retire or erase stored research.
`indexed_memory_checks.py` covers large captured rows, exact targeted reads,
ownership/path rejection, preserved question/checkpoint contracts, V17/V13 replay
and a 24-claim exclusion-growth counterexample. Reduced input or successful
validation alone establishes neither lower billed cost nor better predictions.

### Original-question closure and active graph reads (2026-10-19)

The central reader resolves the existing `reasoning_engine_control` and active
deployment binding before each capture. It reads that deployment's portfolio
and public macro worlds, then checks the binding again. Missing, candidate,
delivery-misaligned or concurrently switched bindings fail before model work;
there is no fallback to the old configured graph. The exact deployment, database
binding and control version are frozen as `reasoningBinding`. The resolver uses
bounded primary-key reads and does not initialize a registry, create a database,
change a release, or request inference. This corrects a stale-reader path where
newly projected question documents existed in the active database but were
absent from the central AI's older graph.

Knowledge-enabled management uses `original-question-assessment-v1`, retrieval
V6, author V19, repair V15 and research review V3. Earlier V5/V18/V14 and review
V1/V2 inputs retain their original validators. `read_document(factId)` accepts
only this capture's question document index. Its exact field view retains the
complete admitted excerpt, document hash, issuer/source clocks, provenance and
quality, or all reported values and their original periods/units for a structured
report. It removes duplicated analysis/provider fields, never rewrites an
excerpt, and records the original fact hash and omitted field names. Structured
reports remain distinct from complete filings, notes and correction histories.
Dated source use cannot renew a price or admit a conflicting/retracted source.

`assess` advances source-backed partial work to an internal question assessment.
It requires an explicit review of each question with selected evidence, preserves
every unmet requirement, prohibits customer delivery and cannot close a waiting
question as answered. A final answer still requires a ready question and an
independent review against the complete original criterion. A ready question's
`finish` is also an internal assessment: a factual answer does not require a
market-price follow-up, a forced business thesis or notification approval. Every reviewed
research question records its authored `judgmentImpact`, missing requirements,
source citations, original contract, hypothesis disposition and exact author
input. Research review V3 receives the accompanying explanation and captured
prior-judgment continuity too. The web console displays source-owner completion,
final question completion, partial answers and their judgment impact separately.
Its bounded forty-case view reserves up to eight recent final answers so a
completed answer stays visible when the active backlog exceeds the view limit.
An accepted review is not empirical hypothesis validation or investment profit.

Documentary work is keyed by the original question/contract, source-answer
coverage and frozen document/report inventory. Quotes, polling clocks, our own
assessment wording and due timers do not renew that key. Completed read progress
or an assessment parks the same work; the bounded window advances to other
unreviewed questions. A changed source or original contract can reopen it. The
pending work keys participate in the operational retry identity, so parking one
cohort does not suppress the next unreviewed cohort.

If an independently accepted final partial assessment contradicts a source
owner's earlier `answered` receipt, that receipt is preserved. The final missing
requirements can enter the existing once-per-original-case gap follow-up. The
six-attempt lifetime ceiling, two-attempt intent ceiling, six-hour interval and
previously consumed recovery slot remain authoritative. Merely rewording the
question or changing a completion label grants no additional research calls.

### Independent market observations and question work (2026-10-19)

Production composition enables `independent-observation-lanes-v1`. A durable
`market-observe` root is seeded once per account/symbol/world; existing `observe`
roots retain original-question work and history. Both use the same central model,
read tools, frozen-input ledger and shared provider/call limits. Dispatch grants
separate turns to market observation, question assessment, source collection and
source planning. Successors, coalescing and failure recovery retain their lane.
A question's six-hour recovery wait cannot delay a market job. Provider capacity,
authentication or quota failures remain shared because those limits are real.

Market history is queried separately. Documentary cases appear as read-only
research context with indexed exact sections; unfinished questions do not select
the internal-assessment-only route. Existing market observation/development
tasks remain reviewable, and research claims cannot be changed by the market
lane. The question lane owns documentary answers and reads other work as context.
Market repeat identity uses current material evidence and original market task
contracts. Question identity uses the original completion contract and source
inventory; quote ticks and self-authored wording cannot reopen it. Empty or
unchanged question work waits without a paid retrieval. Stable output/contract
failures are parked until material input or the versioned policy changes;
transient provider failures retain bounded recovery.

An independently accepted original-question assessment is a new market-memory
receipt. Its work/review identity can reopen market observation and bring a
pending market check forward to within fifteen minutes. Reworded answers,
unreviewed notes and case revision counters cannot do so. Thus new reviewed
research can inform the shared brain without unfinished research blocking it.
Market memory also retains up to four recently closed, independently reviewed
question cases, so marking an answer complete cannot remove its judgment impact
from the next observation's read index.

Retrieval V7 admits one documentary question per pass. `assess` uses that single
question's ready/waiting state and gap list; a conflicting nonempty global gap
list is rejected rather than silently overwritten. Other questions keep their
original requirements and explicit deferred IDs. The duplicated knowledge
ontology projection is omitted under its owning context-hash contract, while
methods, claims, provenance and exact source sections remain available. A valid
selection exceeding the final input budget records a capacity wait without an
extra model correction or a false answer checkpoint. Author V20, repair V16 and
customer review V9 preserve the old frozen versions' reconstruction contracts.

The owner console separates market judgments, internal question assessments,
checks without a new judgment, notification proposals and delivery receipts.
`executionHealth` uses market calls/progress, so research activity alone cannot
establish market judgment health. `executionLanes` reads a bounded 24-hour index
window (2,000 task IDs, at most 300 results per lane in PK batches) and discloses
truncation. Proposed or queued alerts are never displayed as actual delivery
without a transport receipt. These operational changes establish neither better
predictions nor investment returns; natural authored results and actual receipts
must be observed after deployment.

### Remaining source requirements and frozen notification evidence (2026-10-20)

An existing partial answer's recorded missing requirements travel to the source
owner as `source-research-focus-v1`. The original question and completion
contract remain unchanged. Question passages V3 prioritizes those gaps, including
segment definitions, reclassification, rounding and correction notes, within the
existing three-document and eight-passage limits. Finding a relevant passage is
not an answer; independent source and question reviews still decide coverage.

For a correction/history question, the official source adapter may make one
provider-guarded read of the issuer's SEC submissions index. Its bounded
`sec-filing-history-v1` receipt records issuer identity, exact source hash,
observation cutoff, covered forms and date interval. The collector scans the
complete recent array before retaining at most 24 matching records. Overlapping
unread archives, an uncovered start date or a truncated result make coverage
incomplete. At most one discovered amendment for a selected reporting period
gets priority within the same three-document budget.

This receipt establishes submission-list coverage only. It cannot establish the
contents of a correction or the absence of a financial restatement. The source
assessment and bounded graph document reference retain that limitation. A graph
reference that cannot fit the receipt explicitly reports its omission. Polling
clocks and an unchanged index do not create new research material or another
question-work identity. Existing case attempt limits and repeat guards remain
authoritative.

Central `aiObservation` and its diagnostic messages retain the complete frozen
input used for their result. The generic sent-article filter must not remove an
already delivered filing that is still cited as counter-evidence or a source
limitation. Central publication still checks review provenance, freshness,
rendered-body equality, and successful prior delivery receipts. News digest
deduplication remains separate. Existing failed outbox rows are not automatically
repaired or resent with old market data.

### Purpose-scoped evidence and quiet recovery (2026-10-21)

New bounded-lane executions capture `purpose-scoped-evidence-v1`, author V22,
retrieval V9, repair V18 and review V11. Historical constructors and frozen
input verifiers remain available. Retrieval records `purpose` and `blocker`:
`current-state` requires an eligible source quote, `source-dated` explains the
explicit source period, and `original-question` retains the original question's
period and completion criteria. Fetch time never renews source time. A quote
with a missing/future time or a fetch-time fallback cannot become a dated price
reference. Public documents and commentary remain attributed source claims.

An incidental periodic quote-refresh receipt no longer labels an otherwise
completed observation as a data wait. For a dated observation, publication does
not require a current quote; it still requires cited non-quote evidence, frozen
input/review proof, a recent analysis capture and novelty/delivery checks. Cited
prices must have a verified source clock and are labelled by their observation
time. Current-state delivery rechecks quote eligibility at send time. This does
not relax rule-triggered measurement validity or authorize trade actions.

After an explicit current-quote wait, another unusable quote tick does not
justify a paid model call. The source-owned wait identity retains all other
evidence and excluded-inventory changes; usable quotes, changed source evidence,
question receipts, policy changes and verified follow-up transitions can resume
work. A known quote refresh gap does not generate another documentary research
plan. Missing source answers and partial answers still retain their independent
question contracts and bounded research budgets.

Diagnostic follow-ups persist their latest state on every check. Reviewing and
validation-queue progress is quiet. A repeated waiting cause is announced once
per original draft, independent of reworded prose or intermediate stages.
Verified delivery/closure and changed failure states remain separately tracked.
The AI control page shows the stored wait reason, analysis purpose, last check
and resume condition. These records are operational status, not investment
accuracy or model running time.

News-only questions may use the existing bounded original-document explorer
after fixed-source collection is exhausted. Exact registered publisher hosts
and public-authority hosts can contribute dated HTML sources to article
governance and independent review; issuer documents retain their own admission
path. Authority documents without a company mention require at least two
explicit question terms and enter as market context, never direct company
results. Redirect hosts, publication metadata, selected passages and exact
document hashes are retained. Missing dates, unknown sources and insufficient
passages remain reference-only. News cannot satisfy official-filing criteria.
Stable article identities and source-owned content revisions distinguish real
revisions from incidental transport/HTML changes. The two-search/three-read
budget, persistent recovery budget and public-network safeguards are unchanged.

## Company value explanations (2026-10-23)

New managed equity market observations carry `company-value-observation-v1`.
Author v23, repair v19, review v12 and retrieval v10 retain their exact frozen
prompts. Original-question and crypto lanes keep their existing contracts.
Retrieval v10 uses the unchanged v9 decision/trace grammar; it adds the company
value read policy, not another execution lane or additional model calls.

The reasoning owner reserves up to two existing ABox valuation calculation
chains (assessment, input bundle, estimate) within a 32,000-byte allowance.
Exact views retain scenario values, assumptions, source revisions, clocks,
eligibility, sensitivity and implied-expectation evidence. Omitted payload
fields, omitted model groups and source hashes remain explicit. Implied-value
results retain their exact assumptions and admission limits; solver iterations
and duplicate scenario input trees remain in the source artifact with explicit
nested-field omissions. The final
selected input cannot silently discard these reserved chains. No calculation,
model approval, TBox/RuleBox release or source fact is invented by this read model.

A usable per-share range requires matching subject, bundle and estimate lineage,
known clocks, reproducible source inputs, explicit decision eligibility, matching
currency/per-share basis and ordered finite downside/base/upside values. Blocked
or incomplete calculations cannot be promoted by AI prose; their numbers do not
appear in the customer value panel. Original quality and publication gates,
independent review, actual delivery receipts and actionless authority still apply.
AI explains business drivers, assumptions, alternatives and the concrete business
conditions that would change the assessment. A value explanation cites the actual
estimate in summary/hypothesis; it need not invent a short-term price condition.

The result and delivery snapshot preserve the value context. Bounded memory keeps
model/version, assumptions, calculation range, source clocks and a business-basis
fingerprint. The fingerprint excludes the quote and capture identifiers. A quote
change can update the deterministic price/range comparison without being called a
business-value change. Identical business bases and the same below/within/above
price range do not manufacture another value notification. Existing market-work
budgets and admission remain in force; this does not claim that all market AI
calls are skipped on every price tick.

Notifications render the calculated range, valuation/data clocks and a separately
dated price comparison; KRW valuation amounts use whole won. The AI cannot write
a target price, automatically approve an assumption, or select a trading action.
Missing calculations remain an explicit data/model gap. This release connects
existing valuation capability to central AI; it does not guarantee every company
has sufficient source material or an approved valuation model.

### Confirmed answer parts and remaining work (2026-10-25)

New question assessments carry `questionAnswerPolicy=question-answer-parts-v1`
in the frozen input. `questionResolutions.answerParts.confirmed` contains at most
three bounded answers with citations to usable facts selected for that exact
question and cited by its review/resolution. `gaps` links each original missing
requirement once by its array index, with essential/supplementary role, a cause
and a concrete next action. This avoids copying long requirement prose again.
Independent `research-assessment-review-v5-answer-parts` checks the answer against
the original question and sources before persistence. It retains the existing
quantitative research checks when that policy is enabled.

Essential source identity, units, periods, accounting scope and explicit original
criteria cannot be waived. Calling a gap supplementary does not permit `answered`
while an original requirement remains. Partial answers cannot grant investment
authority or customer delivery. An unread excerpt, inaccessible source or missing
attachment is not evidence that the company never disclosed the information.
The focused research planner v2 narrows newly created questions to one factual
target and period; it never rewrites existing contracts to make them easier to
complete. Legacy frozen planner inputs and assessments remain readable.

`question-closure-v2` separates answer coverage from execution state. The web
view shows retained source answers awaiting final review, independently reviewed
confirmed parts, remaining essential/supplementary items, cause and next action.
Queue waits, unchanged-material stops, collection blocks, review waits and attempt
limits have separate labels. Old rows are read as recorded partial answers without
inventing structured confirmed parts. These read models do not mutate cases,
reset limits, trigger calls, change notification policy or count partials as final
answers. A changed display or prompt policy does not renew question material.

`question-passages-v5-event-originals` prioritizes an explicitly requested 8-K/6-K
before unrelated quarterly reports, preserving the original reporting-period
filters. For SEC event filings that mention Exhibit 99 but omit a usable attachment link,
the collector can read the official index in that same issuer/accession directory.
Index-row exhibit types resolve opaque filenames; all discovered URLs still pass
the existing official-host and accession checks. Primary, index and attachment
share the existing three-document transport budget and provider circuit. Index
contents locate a document but never become answer evidence. Failures retain any
usable primary passages and record the failed role; they do not claim absence of
disclosure. Parked questions are not automatically replayed by this change.

Validation covers the frozen read/author/review/assessment path, foreign and
unusable citations, omitted/duplicated gaps, false completion via supplementary
classification, source retention, independent execution labels, legacy replay,
bounded exhibit recovery and failed/unsafe index reads. Frontend checks cover
escaping and prevent an unverified assessment from replacing a source answer.
These are execution-contract checks, not measured improvements in answer quality.

### Execution waits, failed usage and question completion (2026-10-25)

`question-progress-v1` is a read-only operational view for the visible agenda,
not investment evidence. It follows the exact source/planner/assessment task
references in batches of at most 20 primary keys, checking account, symbol,
world and source-question identity. Queue completion is never answer completion.
Only a scoped completed authored task with the persisted independently reviewed
original-question assessment can mark the final answer complete. Partial answers
remain visible during source/execution waits. Hypothesis disposition is a research
record, never empirical qualification. The linked AI observation publication is
resolved through the existing transport-receipt reader; a queued/done job without
its receipt is not confirmed delivery. Research notices and internal answers do
not imply an AI observation was sent.

The shared provider gate and the local token budget are separate. Question and
task views label provider quota, other provider failures and local allocation
waits separately. Provider retry times are probe schedules, not provider reset
promises. Shared recovery still admits only one probe; this change never clears a
quota block, forces a model call, increases the budget or creates recovery notices.
Fenced task deferrals retain their safe category and preserve existing results.

Usage accounting accepts explicit numeric usage on completed and failed terminal
turns. Every terminal turn must have valid usage and no started turn may remain
unaccounted for. A missing failed-turn receipt cannot be hidden behind an earlier
successful turn. Explicit zero usage settles zero; quota text alone never proves
zero usage. Unknown failures retain their conservative reservation and are broken
out as `failedUnknownTokensAllowance`, a subset of `unknownTokensAllowance`, not
an additional charge or measured provider billing. Older unknown allowances stay
unclassified; their history is not rewritten. Repeated completion remains
idempotent, and positive measured usage cannot be refunded by a conflicting
process-not-started flag.

Scheduling notice milestones now use the original question contract and source
material fingerprints across planner tasks. A new task ID, route, clock or
reworded missing requirement cannot create another notice on the same material.
A newly changed source or question period may notify. Existing legacy milestones
are seeded quietly, while answer notices keep their separate material-progress
policy and per-question conversation. This suppresses only repeated scheduling
notices; source tasks, case events, limits and independently verified answers are
preserved.

Validation: `test_research_execution_progress` covers complete/partial failed
usage receipts, secret-free metrics, scoped question linkage, legacy and cross-plan
notice suppression, actual MySQL settlement idempotence, read-only progress and
lease-fenced waits. Frontend regression verifies explicit provider/local waits,
partial answers, escaped text and receipt-only delivery claims. Live provider
recovery and new answers must be verified separately from these tests.

## Bounded work attention and question completion (2026-10-25)

`central-task-fairness-v3-work-attention` preserves the capability cycle, recovery
leases, provider gate and all retry/budget limits. Within each capability it
alternates the existing oldest/priority order with an importance turn over at
most 20 eligible rows. Importance uses an owned pending question's existing
source answer/partial answer and reviewed counter-evidence, plus current subject
holding status and account weight from the monitor snapshot. Holding hints older
than 72 hours, future clocks and different account/world identities are ignored.
These hints authorize work ordering only: they never enter the AI evidence
packet or create an investment action. The bounded window is not a global scan
or a claim that the globally most important question was selected. The per-lane
cursor and the selection reasons survive restart and are stored with the task
lease. Watchlist and older tasks retain alternating fair turns.

Question workflows expose `question-closure-v1`: the preserved answer, original
missing requirements, existing next action and resumption condition. This is a
read model; it cannot reopen research, create a new question, exhaust another
call or replace the original contract. `question-performance-v1` aggregates only
the visible question sample. Reviewed answer links, supports/weakens/unchanged/
insufficient effects and actual transport receipts are separate counts; shared
notification jobs count once. Historical rows whose linked task is no longer
retained do not become verified completions. Accuracy and investment returns
remain unmeasured.

Validation adds six Python regressions for alternating fairness, scoped/fresh
holding hints, owned question progress, lease-persisted selection reasons,
receipt deduplication, and frozen native portfolio evidence. The suite ceiling
increases by six, from 2626 to 2632, with no tests removed or disabled.

## Added meaning across delivered notifications (2026-10-26)

Market observations now freeze `delivered-insight-context-v1` alongside the
unchanged `lastDeliveredNotification` AI baseline. The notifications owner reads
successful receipt bodies for AI observations, rule observations, raw price
notices and research progress in the same account and symbol, at or before the
source capture cutoff. This context contains at most two messages per route
from the last seven days, with bounded, link-redacted excerpts and explicit
missing-body/truncation coverage. It is a view of identifiable retained receipts,
not a complete lifetime notification history. Failed jobs and unverified drafts
are excluded. Retired legacy research jobs without a receipt subject cannot be
reconstructed; new receipts retain the subject independently of the job.
The reader uses the existing completion-time index and parses receipt metadata
once in a single bounded query, rather than rescanning large bodies per route.
Unavailable history fails the observation into its existing retry path; it is
never represented as an empty first observation.

These messages are historical conversation context, never new ABox facts or
current investment evidence. Original facts, source clocks, business hypotheses
and the prior AI judgment remain available. A new notification does not refresh
market data or complete a research question. The original-question lane retains
its existing source/research contract.

Author V28, repair V24 and review V17 add `notificationContribution`. The author
must compare the captured receipt IDs and identify the actual delivered section
and current source fields that support its added meaning. An independent review
separately judges that contribution. Same-source reinterpretation, correction,
changed assessment and a material risk change can qualify even when the overall
conclusion is maintained. New measurements with no additional meaning, reworded
rule conditions, and generic caution remain internal. Source equality alone no
longer vetoes an independently reviewed explanation under this new contract.
Insufficient evidence, actionless authority, quote validity, exact-repeat guards,
cooldowns and account/subject daily limits remain enforced.

All four routes share a subject delivery lock. Immediately before an AI send,
new successful receipts since capture require the next observation to compare
them; the frozen analysis is never rewritten during transport. Receipt identity
can renew that comparison, while a new polling clock alone cannot. Already frozen
older prompts, hashes, review schemas and notification bodies keep their original
contracts. No extra model phase or new worker is introduced.

Eleven regressions cover scope, failed/future receipt exclusion, bounded and
missing bodies, source reuse, semantic-review rejection, legacy prompt replay,
tamper detection, retained receipt identity, shared locking and a rule delivered
during AI analysis. The suite ceiling increases from 2718 to 2729. These checks
verify the execution and publication contract, not investment prediction quality.

### Question purpose and source continuity (2026-10-27)

`question-purpose-v1` enables author V30, repair V26 and narrative review V19
on the existing company research path. Every new research question carries its
current evidence IDs, decision relevance, unresolved explanation, expected
insight and at most three evidence tasks (target, period, completion criterion).
These tasks describe work inside the original case; they do not create separate
jobs or increase source attempts. The source planner V3 reads that purpose while
preserving the original question contract, confirmed answers and missing items.
Existing questions keep their original contracts. New research questions require
independent assessment approval; answer-led successors retain the one-child,
maximum-depth and transactional parent-answer checks.

Original source pointers are retained across partial/failed source responses,
bounded to eight per case, including the existing three-entry answer history.
DART question originals use `kind=disclosure` and now participate in both normal
and preferred source reservation, alongside SEC filings and issuer IR. They must
still pass original-source governance, current graph projection and exact scoped
reads. The final input preserves already-read question-owned documents as
`questionSourceHandoff`; unread archive content is never injected directly into
an observation. `researchScope` remains the exact router decision. Its missing
conditions and waiting status cannot be cleared by source handoff. If preserved
originals exceed the existing prompt limit, the existing context-budget stop
applies rather than another paid correction or silent evidence loss.

Research review V8 returns independent `assessment` and `knowledge` admissions
in the same review call. The assessment group includes the answer, business
explanation, purposes and continuations because those changes depend on each
other. An unrelated rejected knowledge revision does not discard an accepted
partial answer. A knowledge proposal linked to a rejected new business thesis is
also blocked. Both writers verify the exact original frozen proposal and review
receipt before using their own admission. `partially-accepted` is recorded
explicitly; it does not imply full review approval or investment accuracy.
Reviewed partial answer parts stay visible in bounded historical memory with
an explicit historical-only authority, including unresolved conditions.

The existing work ordering (answer ready, contrary evidence, held exposure,
partial answer, alternating oldest-work turn) and conservative retry/token
limits remain in force. No new worker, automatic question fan-out, trading
permission, or forced historical task replay is introduced. Earlier prompt
versions remain reproducible. Tests cover immutable replay, question ownership,
source retention, false completion, section dependencies, forged approval,
transaction rollback, child deduplication and persisted purpose memory.


## Evidence-scoped abstention and selective omission review (2026-10-30)

Market observations use `independent-observation-v34-abstention-bounds`.
The immutable writer packet carries `sourceDelivery`, recomputed from the exact
selected facts. Event metadata, collector `bodyRead` flags and derived summaries
are not original text. Referenced passages require their original text hash;
parent source eligibility remains authoritative. A successful source read is
neither an exhaustive search nor proof of relevance or causality. Missing event
text does not prohibit an independently grounded risk explanation.

`abstention` and recorded `publication.reasonCode` distinguish missing delivery,
missing text, absent/ineligible candidates, insufficient evidence, unconfirmed
causes, execution failures, invalid outputs and actual repetition/no material
change. The original author reason is retained. Diagnostic follow-ups for
unresolved evidence remain waiting instead of falsely closing as no added value.
Legacy results without this evidence contract get a neutral `not-requested`
reason; persisted legacy publication text and frozen prompts are not rewritten.

A held, locally valid market draft receives at most one omission review when
there is a verified weakening/invalidation transition, a crossing of an existing
position limit, a withheld source-backed judgment change, or a newly published
usable original source in the captured event scope. These are review candidates,
not investment signals. Price ticks, headlines and unusable/future sources alone
do not trigger another call. The review prompt is capped at 48 KiB, includes all
captured delivered-message context and exact selected source facts, and persists
before the existing model runner is called. Existing shared token/call limits
still apply; this change does not raise budgets.

The reviewer may retain silence or cite a missed explanation for one rewrite.
It cannot publish: any rewritten send candidate must still pass the full
independent narrative review and the unchanged receipt/freshness/cooldown gates.
The omission review artifact is deliberately rejected as delivery approval.
Failed or budget-blocked optional reviews preserve the authored work and expose
an execution limitation. A bounded 16-key attempt history prevents retries over
the same source/receipt context, including after failure; new source content,
verified conditions or actual delivered context can reopen review. No timer-only
paid retry is added. This conservatively trades automatic retry after a transient
review failure for avoiding repeated author/reviewer spending on unchanged data.

`test_observation_abstention` covers source-delivery distinctions, source/receipt
bounds, exact frozen replay, rejected/unseen citations, selective admission,
cache reuse, failed attempts, rewrite limits and actual MySQL persistence.
The MySQL memory projection retains a compact `priceInvestigationMemory` so the
existing three-hour same-source cost gate remains usable after full input removal;
a policy-version change, new source or meaningful price/condition change still
reopens observation.
These checks establish execution behavior, not analyst accuracy or returns.

## Operational waits and progress (2026-11-01)

Central AI has one execution slot separate from historical replay and other
research workers. Evidence preparation retains its existing separate slot.
Memory pressure protection and the shared model-process limit still apply.
The central worker records liveness and activity before and after admission;
an admission wait is not downtime or a successfully authored judgment. Its
ledger is initialized once per worker instead of at each admitted turn.

During provider recovery waits, up to 50 due observations and research plans
are parked at the next retry time without incrementing attempts, consuming
task/model budgets, or freezing inputs. Source collection remains eligible.
The gate is checked again before observation evidence and memory preparation.
Recovery wakes only tasks whose current error is still the provider wait;
later data/error waits and independent future schedules are retained. Existing
single-probe recovery and provider backoff remain authoritative. A retry time
is not a confirmed quota reset; increasing internal budgets does not restore
provider capacity.

Successful `unchanged-wait` completion may coalesce identical unattempted
regular reservations. Account, symbol, world, market route and original
questions must match. Research, evidence wakes and previously attempted tasks
retain their own records. Coalesced reservations are `superseded`, not authored
judgments or recovered historical observations. The web view shows provider
wait counts, the oldest reservation and current worker activity separately
from the existing saved-judgment timestamps and verified delivery receipts.
Status reads reuse the existing schema; managed startup owns initialization
and index migration. A dashboard request does not repeat schema setup.

## Reliable opinion completion (2026-11-01)

New executions use retrieval v22 and author/repair/review v36/v32/v25. Frozen
v21/v35 and earlier artifacts retain their original prompts and schemas.
The progress transaction now accepts both opinion retrieval versions, verifies
their completed-call receipts, issued context paths, source scope and immutable
trace, and rejects changed evidence. A successful read is not an authored answer.

Single-question `defer` copies the exact scoped missing requirements into the
legacy global list, just as `assess` does. No requirement is invented, dropped or
semantically rewritten and no model correction is spent on this normalization.
The final retrieval round permits completion or deferral, with no further reads.
The remaining trace reserve shrinks as the trace grows for question research as
well as market work; the required baseline does not pay a second discovery
reserve. Source and prompt size limits still apply. An oversized required
baseline becomes an explicit `required-input-budget` wait before any model call;
safe byte counts and a packet hash explain the limit without storing raw errors.
The versioned policy renews failed work once; clocks and self-authored text do
not reopen unchanged research repeatedly.

The new prompt encoding minifies JSON and represents exact repeated containers
with backward `$sameInput` JSON pointers. A deterministic expansion must equal
the original payload; original facts, contrary evidence, question contracts and
memory stay in the frozen artifact. A source-supplied reserved key disables
reference encoding. Author, repair and independent review share this contract,
and retain the prior citation and publication validators. This reduces duplicate
input, not evidence coverage, and does not establish model accuracy or token
savings until actual usage is recorded.

Targeted gap reads carry stable requirement IDs and source receipts. The author
input distinguishes read-but-unselected, selected-but-unassessed and no additional
issued source. Approved question archives retain this coverage alongside the
reviewed answer status, remaining requirements and review input ID. Reading a
source never automatically closes a requirement. The prompt asks for competing
explanations and supported links to company cash flows and holding relevance;
it cannot manufacture an economic cause, recommendation or delivery approval.

Live rollout also exposed a causal-guard false positive on the explicit phrase
"하락 원인으로 채택하지 않았습니다". Guard v5 removes only a complete negative
attribution predicate before the existing clause checks. An affirmative cause
elsewhere in the sentence and double negation remain rejected. Guard v4 is
retained for historical replay; no source, review or delivery gate is bypassed.

## Source progress before repeated explanation (2026-11-01)

`insight-source-progress-v1` adds a market-observation admission check. The
reasoning owner supplies a separate operational identity over the full captured
inventory, including unread and budget-excluded facts. For macro prints with a
verified observation date matching `sourceAsOf`, a collector-only `asOf` change
does not renew model work. Values, source periods, revisions, eligibility and
coverage still participate. Frozen evidence, source clocks and historical
fingerprints are unchanged.

After retrieval, an unchanged, previously accepted observation-only explanation
with `cause-unconfirmed` and no notification may wait before authoring again.
This requires identical selected facts, quote/holding facts, reviewed question
context and delivered-receipt context. New facts, risk changes, verified follow-up
transitions and due business-thesis reviews remain eligible. Rejected drafts are
not trusted as the previous judgment. The wait preserves retrieval input IDs and
source requirements, without an authored summary, opinion or customer delivery.

Missing actual event text and missing numeric market observations are distinct
requirements. `bodyRead` and generated summaries do not substitute for original
text; valid original passages take precedence over duplicate metadata during
new-policy discovery. Numeric presence alone never proves matching return periods.
This change does not add a benchmark feed or authorize fabricated comparisons.

An event-text gap can create one stable, scoped `research-plan` task through the
existing transactional completion path. Polling time, parent observation and
benchmark changes cannot duplicate it. The captured title/publication date guides
the request. A new gap may be planned even when unrelated cases are parked, but
existing question deduplication, source availability, attempt limits and execution
admission still apply; a plan is not proof of source acquisition. Benchmark-only
gaps are not sent to the news/filing research route. A later observation performs
a cheap source check and waits again until material evidence changes.

Causal guard v6 also recognizes a completed explicit denial such as
"이번 하락의 원인은 증명하지 않습니다". Separate affirmative causes and double
negation remain subject to the existing guard. Guards v1–v5 remain available for
historical replay. None of these operational changes grants publication authority.


## 요청형 전체 포트폴리오 보고서

`/ai-reports.html`의 전체 분석은 `POST /api/ai-reports/analyses`로 한 번 요청한다.
계정의 보유·관심 종목 목록과 계좌 기준 시각을 고정하며, 동일 요청 재전송 및
같은 계정의 진행 중 요청은 기존 실행을 돌려준다. GET은 실행·수집·발송을 만들지 않는다.
기존 `ai-portfolio-report-v1`은 저장된 자료의 모음이며 새 AI 분석으로 재표시하지 않는다.

`portfolio-report`는 중앙 AI 대기열의 별도 실행 기회를 사용한다. 새 분석은
최대 여덟 종목씩 검증된 그래프 체크포인트, 계좌, 기업 자료, 검토된 과거 조사·의견을
준비한다. 종목마다 자료 용량을 배정하고 동일한 공용 거시 자료는 묶음에서 한 번만
전달한다. 묶음마다 작성과 독립 검토에 한 번씩 호출한다. 검토에는 초안이 인용한
원문 값과 자료 시각, 사용 제한을 전달한다. 모든 묶음을 마치면 검토된 결과로 전체
종합과 별도 검토를 수행한다. 각 종목의 사업·가치·가격·외부 요인·보유 상황·연구
변화·반대 근거가 고정 항목이다. 기존 세 종목 묶음의 실행 입력은 기존 계약으로 재현한다.
기업 재무 발췌는 매출·이익·현금흐름 등 선별 지표의 값, 통화, 보고 기간, 비교 기준과
공시 식별자를 보존한다. 시세 발췌는 검증된 관측 시각과 사용 제한을 유지한다.
신규 작성 입력 v3는 계좌 자료, 검토된 기존 답변, 공시를 우선 포함한다. 시스템이
선별한 원문 값마다 짧은 근거 ID를 발급하고, 보고서 저장 시 해당 원문 필드로 바꾼다.
다른 종목의 ID와 제공하지 않은 ID는 거절한다. 부분 답변의 미확인 요건과 기존 의견에
미친 영향을 보존하며, 동일 평가 기준의 스냅샷에서 확인되는 보유 비중을 보고서 첫머리의
변화·근거·다시 확인할 조건과 함께 표시한다. 이전 v1·v2 입력과 보고서 영수증은 재현한다.

모델 호출은 기존 실행 게이트·일일 예산·토큰 예약을 그대로 거친다. 호출 전 입력은
`ai_control_inputs`에 고정하고, 응답은 임대권을 확인하여 `ai_portfolio_analyses`에
체크포인트로 저장한다. 다음 단계 예약과 보고서 저장은 중앙 작업 완료 트랜잭션에
포함된다. 예산·제공자 대기와 재시작 시 완료된 모델 단계를 다시 호출하지 않는다.
통신 오류로 모델 응답을 받지 못한 호출까지 정확히 한 번 실행을 보장하는 것은 아니다.
작성·전체 종합을 시작할 때 검토 한 번까지 여유를 확인하고, 실행 가능한 요청형 리포트가
대기하면 다른 모델 작업이 그 여유를 다 쓰기 전에 대기시킨다. 제공자 한도에 걸린
리포트는 별도 대기로 표시한다. 소유자 요청의 작성·검토는 남은 일일 배정을 사용할 수
있다. 백그라운드 자동 작업에는 시간대별 배정 정책을 적용한다. 일일 총 한도는 동일하다.
분석 화면은 진행 중인 실행과 최근 완료·실패 실행을
조회할 수 있고, 실패한 단계와 자료 기준 시각을 보여준다.

최종 `ai-portfolio-report-v2`에는 모든 대상 종목, 읽은 자료 수와 미열람 수,
질문 이력 조회 상한, 그래프 자료 미확보, 보류 항목, 원자료의 필드 인용과 시각,
단계별 입력 ID·응답 해시를 저장한다. 검토가 거절된 문장은 보류로 치환한다.
숫자는 원문 인용 패널에서 표시하며 설명 문장의 임의 숫자는 허용하지 않는다.
이는 확보 자료 범위의 분석이다. 보고서 요청 자체가 새 외부 웹 수집을 실행하거나
전 세계의 자료·전체 과거 질문을 모두 읽었다는 뜻은 아니다. 외부 자료는 기존
자료 소유자의 수집·검증·그래프 반영 경로를 통과한 뒤 후속 보고서에 사용할 수 있다.

고객 발송은 기존 `aiReport` 계정 경로로 요약과 스크립트 없는 HTML 전문을 함께
보낸다. 연구 봇 경로로 대체하지 않는다. 요약의 전송 조각과 파일의 영수증을
따로 저장하고 둘 다 확인된 경우에만 전송 완료로 표시한다. 파일 업로드 결과가
불명확하면 자동 재전송을 멈춰 중복 파일을 방지한다. 보고서 열람·다운로드와
분석 요청은 소유자에게만 허용되며, 정기 발송을 새로 등록하지 않는다.

실패한 전체 분석은 소유자가 `POST /api/ai-reports/analyses/{analysisId}/resume`
또는 화면의 재개 버튼으로 이어간다. 원래 기준 시각, 완료 종목, 성공한 모델 응답과
실패 작업을 보존하며 새 작업 ID를 발급한다. 같은 재개 요청은 한 작업으로 합쳐지고
다른 계정으로 재개할 수 없다. 미완료 호출의 재시도는 현재 임대 회차에 속하는 새
입력 ID를 저장한다. 이전 회차의 입력 ID를 재사용하여 호출 검증에서 거절되는 문제를
방지한다. 이미 저장된 응답은 다시 호출하지 않으며, 재개는 과거 자료를 최신으로 만들지 않는다.

## 진행 중인 조회와 최종 부족 판정 (2026-11-10)

`action=read, blocker=none`은 현재 허용된 읽기를 계속한다는 뜻이다. 이때
`missingEvidence`에 아직 확인할 항목을 기록할 수 있으며 조회 기록에 그대로
보존한다. 진행 중인 부족 항목을 최종 보류로 오인해 `blocker` 오류를 내거나,
모델이 같은 정상 응답을 다시 작성하게 하지 않는다. 기존 프롬프트·스키마가
허용한 조합에 검증기를 맞춘 수정이며 읽기 범위·완료·발송 권한 변경이 아니다.
최종 defer의 부족 원인은 계속 필요하고, 부족 항목을 선언한 finish는 기존대로
보수적으로 defer로 처리한다. 정상 조회 완료도 작성·독립 검토를 대신하지 않는다.
명시적으로 최신 시세를 기다리는 판단은 이전 조회 버전에서도 오래된 시세의
숫자 변동만으로 재호출하지 않는다. 새 시세·비시세 원문·질문 변화는 기존처럼 재평가한다.

## 남은 조회 회차에 따른 입력 예약 (2026-11-10)

`remaining-retrieval-trace-budget-v1`은 조회 완료가 가까워졌는데도 전체 조회
기록을 위한 공간을 계속 예약해, 이미 확보한 재무자료를 선택하지 못하는 문제를
줄인다. 기존 조회 기록은 그대로 보존하고 남은 결정 한 회당 4KiB와 종료 여유
2KiB 이내에서만 추가 공간을 예약한다. 기존 예약 계산보다 커지지 않으며 최종
결정 뒤에는 2KiB만 예약한다. 원천 자료 96,000바이트·과거 기억·전체 작성 입력의
하드 한도, 원문·인용 검증, 회차·호출 예산은 그대로 적용한다. 이 예약은 추정
여유이며 마지막 응답이 실제 한도를 넘으면 계속 차단한다.

용량 보류는 `retrieval-context-budget`으로 기록하고, 검증 단계와 안전한 수치
진단만 보존한다. 같은 요청 반복·회차 소진·필수 근거 미충족도 별도 사유로
남겨 자료 부재와 구분한다. 소스 원문이나 DB 오류 문장을 진단에 복사하지 않는다.
기존 용량 보류만 동결 작업의 world와 정책을 확인해 새 예약 정책에서 한 번
재평가할 수 있다. 대기열을 초기화하거나 과거 결과를 수정하지 않는다. 같은
정책으로 다시 용량 보류된 작업과 자료 부족·동일 조회 보류는 새 근거가 필요하다.
새 정책이 시장 자료의 변화나 고객 알림의 허가가 되지는 않는다.

용량 보류를 저장할 때 `budgetFailure`는 완료된 동결 조회 라운드의
`admissionFailure`와 정확히 대조한다. 기본 조회 요약만 비교해 정상적인 보류를
`retrieval-receipt-evidence` 오류로 처리하지 않는다. 근거 값·출처·범위·완료 호출
검증은 계속 적용하며, 진단 수치 변경도 거부한다. 저장된 조회 라운드가 없는
라우팅 입력 초과는 용량 보류 상태만 남기고 미증명 진단을 첨부하지 않는다.

Telegram 전송 회로는 메서드와 봇 자격증명 해시로 분리한다. 연구 봇의 제한이나
통신 실패가 고객 봇·운영 봇의 전송을 차단하지 않으며, 같은 자격증명의 다른
수신자는 기존 회로를 공유한다. 원문 토큰은 회로 키에 보존하지 않는다. 기존
429 대기·전송 조각 체크포인트·중복 방지·수신처 영수증 검증은 그대로 적용한다.
전송 회로 복구와 고객용 분석 승인·발송 여부는 별도 지표로 확인한다.

## 거절된 분석의 검토 기억 (2026-11-10)

`company-evidence-wait-v1`은 원문 시점의 기업 분석이 명시적으로 근거 부족으로
내부 보류된 경우에만 적용한다. 조회 전에 전체 캡처 재고로 비교 키를 만들고,
읽기 뷰의 `sourceFactHash`만 바뀐 것은 새 원천으로 세지 않는다. 실제 원문·수치·
보고기간·정정·자료 사용 가능성·시세 값은 유지하고, 미조회·입력 한도 제외 자료의
변화도 비교한다. 원본 해시와 동결 입력은 변경하지 않는다. 새 자료·질문 답변·
전달 기록·판단 정책·확인 조건 전환·사업 가설 검토 시점은 기존 재평가 경로를 따른다.

동일 키의 기업 자료 부족은 조회·작성 모델 호출 전에 보류한다. 키는 기존 대기
기록에 새 정책의 증명이 있을 때만 비교하므로 과거 결과를 소급 변경하지 않는다.
보류는 의견 승인·질문 완료가 아니며, 새로운 시장 판단이나 알림을 만들지 않는다.

필요한 원천은 원래 기간·완료 기준이 있는 기존 조사 질문에만 연결한다. 조사
반복·횟수·재시도 간격을 통과한 질문에만 중복 방지 ID의 `research-plan`을 만들며,
표현만 바뀐 부족 항목이나 시세 틱으로 같은 계획을 다시 만들지 않는다. 실행 시에도
질문과 기한을 다시 확인해 이미 대기·종료된 작업은 모델 없이 정리한다. 이 경로의
계획 v4는 지정된 기존 질문만 검토하고 `questions=[]`를 강제한다. 별도 원문 수집은
기존 승인된 출처·요청 검증 경로로 진행하며, 미래 미공개 자료나 소진된 경로를
새 질문으로 우회하지 않는다. v1~v3 동결 조사 계획은 기존대로 재현한다.

`purpose-aware-observation-quality-v1`은 발송하지 않기로 한 결과 중 명시적으로
`investmentMeaning.status=insufficient`이거나, 기존 전달 비교 계약에서
`repetition`/`no-added-value`를 선택한 경우만 내부 보류로 구분한다. 이때 빈
관측 비교와 빈 가격 확인 조건을 채우기 위해 관계·가설·질문을 만들지 않는다.
문장별 근거·수치·원인 단정과 실제 제시된 비교·확인 조건의 검증은 계속 적용한다.
조건을 제시했다가 검증에 실패한 결과도 오류로 남는다. 발송 요청은 기존 비교와
확인 조건·독립 검토를 모두 통과해야 한다.

이 내부 결과의 `quality.status=not-published`는 승인된 의견이 아니다. 독립
검토 함수를 직접 호출해도 고객 승인으로 승격하지 않으며, 고객 발송과 승인된
시장 의견 기억에 들어가지 않는다. 별도 검토를 통과한 질문 연구의 권한도 시장
분석 승인으로 확대하지 않는다. 처리 결과는 `data-wait`로 보관하고 자료 부족·
반복·추가 의미 없음을 구분한다. 자료 부족은 기존 `nextCheck`의 질문과 필요한
원천을 `requiredEvidence`에 보존한다. 이 항목만으로 새 조사 과제를 복제하거나
모델을 재호출하지 않으며, 기존 원천 갱신·질문별 추가 조사 경로를 유지한다.

원인 검사 v7은 모든 인과 표현이 ‘때문인지’로 질문되고 문장 끝에서 판별·구분
불가를 명시한 경우를 원인 단정과 구분한다. 앞선 확정적 인과 주장·인용 속 면책·
이중 부정은 계속 차단한다. v1~v6 검사는 과거 결과 재현용으로 보존한다. 기존
저장 결과를 다시 쓰지 않으며 새 검증 정책 자체도 동일 자료의 재호출 사유가 아니다.

`grounded-economic-argument-v1`은 기존 기업 의미 계약의 출력 형식과 근거를
유지하며 작성·수정·독립 검토를 각각 v39/v35/v28로 구분한다. 한 문단의 모든
사실에 정확한 원천 필드를 연결하고, 같은 결과·기간·범위를 설명하는 대안을
비교한다. 회계 분해와 사업 개선처럼 동시에 성립하는 설명을 경쟁 관계로
만들지 않으며, 지지·약화 조건이 같은 관측에서 함께 성립하는지도 검토한다.
기존 동결 v38 입력과 검증은 그대로 재현한다. 추가 모델 호출·출력 항목은 없고
조회·작성 입력 한도와 기존 독립 검토의 발송 기준을 유지한다.

작성 결과의 `reviewFeedbackUse`는 과거 지적의 해시, 최종 작성 입력 ID·해시,
해당 지적의 입력 포함 여부와 현재 검사 결과를 연결하는 실행 감사다. 수정
입력에서 선택적 피드백이 제외되면 `not-in-final-input`, 같은 검사가 실패하면
`repeated`, 해당 독립 검토 플래그가 통과하면 `check-passed`로 구분한다.
로컬 검사 통과·검토 미실시도 별도 상태다. 현재 초안 해시와 일치하지 않는
검토를 재사용하지 않으며, 일부 검사 통과를 의미상 해결·최종 승인·투자 성과로
승격하지 않는다. 이 기록은 과거 거절 결과와 현재 원천을 변경하지 않는다.

작성 지침 버전과 검토 기억의 변화만으로 동일 자료의 재호출을 허가하지 않는다.
이 정책은 기존 변경 감지 키를 갱신하지 않으며, 이미 통과한 신규 자료·질문
변경 경로의 다음 작성에서 적용된다. 검토자는 과거 거절 초안이나 피드백을
받지 않고 현재 근거와 최종 초안만 독립적으로 검토한다.

`rejected-observation-feedback-v1`은 승인된 의견과 분리된 실행 품질 기억이다.
새 근거가 없어 호출을 생략하는 기존 판단을 통과한 시장 관찰에만 최근 7일의
동일 계정·종목·world·capability 완료 작업 ID를 인덱스로 최대 16개 고른다.
제한된 PK 조회로 동결 입력 해시와 완료된 작성 호출을 확인하고, 독립 검토는
완료된 검토 호출·정확한 초안 해시까지 일치해야 지적을 재사용한다. 로컬 검증
오류도 당시 결과에서 재현되는 항목만 사용한다. 보존 기간이 지나 입력 증명이
없으면 피드백을 생략하며, 원문 부족이나 검토 완료로 추정하지 않는다.

최대 두 건·4KiB의 `review-feedback`을 기존 조회·작성의 `researchResults`에
넣는다. 필수 기억의 40KiB 한도가 차거나 이미 선택한 원천 자료와 함께 작성
입력 예산에 들어가지 않으면 피드백을 생략한다. 원문이나 거절 초안
전체를 복사하지 않고 지적·발생 시점·입력/작업 연결만 보존한다. 피드백 자체는
현재 facts, 승인 의견, 새 자료, 재호출 또는 고객 발송 허가가 아니다. 근거 변화
식별자에 포함하지 않으며 별도의 조사·모델 호출을 만들지 않는다. 같은 범위의
더 최근 승인 인사이트가 있으면 그보다 오래된 지적은 더 이상 전달하지 않는다.

이는 기존 프롬프트에 전달하는 버전 있는 기억 데이터이며 프롬프트 템플릿이나
검토 기준 변경이 아니다. 과거 입력의 재현은 유지하고 독립 검토 입력에는 이
기억을 추가하지 않는다. 내부 연구만 승인된 결과의 거절된 시장 설명은 시장
관찰의 승인 의견 기억이나 과거 의견 검색 결과로 읽지 않는다. 질문 답변의 독립 연구 승인은 유지한다.
피드백 전달 성공은 인사이트 정확도·고객 전달 또는 투자 성과 개선의 증거가 아니다.

## 기업 판단에 실제로 쓰이는 기억 (2026-11-03)

새 시장 관찰은 `analyst-memory-v1`과 조회 v23·작성 v37·수정 v33·검토 v26을 사용한다.
조회 단계부터 가격 상태만으로 조사가 충분하다고 끝내지 않고, 기존 기억에 연결된
사업·현금창출·기업 노출의 추가 의미를 검토한다. 자동 열람된 자료는 반복 조회하지 않는다.
기존 승인 질문·답변 최대 네 개와 기업 가설 최대 세 개를 `analystMemory`의 작은
목록으로 연결한다. 각 항목에는 기존 기억 ID, 원천 자료 ID, 기억 해시와 상세 경로가
있다. 별도 지식 저장소나 매매 권한을 만들지 않는다. 과거 입력·프롬프트의 재현은 유지한다.

현재 캡처가 읽기 권한을 부여한 원문 중 기억에 연결된 미열람 자료를 최대 두 개
내부 함수로 읽는다. 읽지 못한 원문은 미확인으로 남기며, 읽기 성공을 답변 완료로
승격하지 않는다. 입력 예산 심사를 통과한 사업 자료 두 개와 실제로 읽은 기억 연결
자료는 최종 작성 선택에서 조용히 빠질 수 없다. 전체 입력 한도는 그대로 적용한다.
최종 조회 결정이 이미 기록된 뒤에는 미래 조회용 전체 기록 공간을 다시 예약하지 않는다.
마무리 메타데이터 여유만 남겨, 한도 안에 들어오는 원문이 불필요하게 보류되는 것을 막는다.

`analystAssessment`는 각 기억이 강화·약화·유지·미해결·무관 중 무엇인지, 그 이유와
현재 원천 필드, 다음 판별 자료를 기록한다. 강화·약화에는 사용 가능한 원천 인용이
필수다. 이 기록은 질문 종료나 가설의 실증 검증이 아니다. 최종 판단 연결과 승인된
의견 이력에도 보존하여 검색과 상세 조회에 재사용한다.

알림의 핵심 설명·가설·보유 의미에는 사업·가치·외부 요인의 구체적인 영향 또는
새로운 보유 위험을 뒷받침할 근거가 있어야 한다. 가격·평균선 설명의 수정이나 계속된
비중 초과만으로는 통과하지 않는다. 뉴스가 반대 근거에만 첨부된 경우도 제외한다.
기존 전략의 비중 한도를 새로 넘은 사실은 이전 영수증과 같은 한도로 비교하여 허용한다.
독립 검토는 기억과 원문이 실제 핵심 문장을 뒷받침하는지 따로 판단한다. 원문을 하나
인용했다는 사실만으로 분석의 품질이나 원인 설명이 확인되는 것은 아니다.

누락 검토가 시세만 인용해 발송 재고를 요청하면 최초 보류를 유지하고 재작성 호출을
생략한다. 원래 검토 응답과 실제 적용한 보류 사유를 구분해 저장한다. 같은 자료의
재문구화로 가치 있는 근거를 만들 수 없으므로 이 경우 자동 수정 호출도 생략한다.
새 모델 호출 단계, 무제한 웹 수집, 자동 전략 변경은 추가하지 않는다.

## 조회 효율과 실패 진단 (2026-11-09)

새 실행은 원천 소유자의 `scoped-history-budget-v1`을 사용한다. 현재 사실·출처 시각·
coverage·조회 영수증의 96,000바이트 한도는 유지하고, 마지막 발송·실제 전달 문맥·
승인 질문·기억 인덱스는 별도 64KiB 이내에서 원문 그대로 보존한다. 기존 연구 지식의
검증과 최종 작성 프롬프트 한도도 적용한다. 이 구분은 과거 기록을 현재 원천 사실로
승격하거나 원문을 잘라 용량을 맞추는 방법이 아니다. 이전 입력의 계산은 바꾸지 않는다.

조회 v25는 큰 발송 본문·출처 상세를 같은 동결 입력의 `read_context` 경로로 제공한다.
질문의 완료 조건·확인한 답·반론은 유지하며, 조회한 경로와 내용 해시를 저장·재검증한다.
최종 작성에는 선택된 원문과 기존 발송 기준선이 그대로 들어간다. 기존 v21~v24 조회
영수증과 연구 진척 증명도 유지한다. v24의 저장 계층 인식 누락도 함께 보완한다.

질문 답변·후속 질문·조사 목적의 출력 오류는 허용된 고정 사유와 필드로 기록한다.
미분류 오류는 소유 검증기 이름·행 번호만 남기며 예외 원문·프레임 변수는 저장하지 않는다.
실패한 작성에는 입력 ID, 응답 해시·크기, 수정 예산 사용 여부를 연결한다. 요약 영수증에
모델 응답 원문을 복사하지 않는다. 알려진 출력 계약만 한 번 수정하며, 같은 오류가 남으면
추가 작성 없이 종료한다. 이 수정은 원문 검증이나 발송 승인이 아니다.

공식 HTML 원문은 첫 열람부터 표 주변의 제목·단위·범위를 보존한다. 차입금·신용약정·
리스·희석 질문의 영문 대응어를 보강해 관련 주석과 표를 우선 발췌한다. 타임아웃은
자료 부재나 미공개가 아닌 전송 실패로 기록하고 다른 공식 경로의 탐색 대상으로 남긴다.
발행일·발행사·원문 해시·정정 확인과 독립 답변 검토는 계속 필요하다.

발송 기억 조회는 `notification_delivery_attempts`의 원본 metadata에서 계산한 가상
계좌·메시지 종류·종목 열과 전용 인덱스를 사용한다. 전체 발송 JSON을 반복 검사하지
않으며, 인덱스 후보도 원본 identity로 다시 확인한다. 실제 성공 영수증의 내용과 정렬
기준은 유지하고, outbox job이 보존 정책으로 삭제되어도 이전 발송 기억을 읽을 수 있다.
이 인덱스는 모델 호출이나 고객 알림을 새로 만들지 않는다.
다른 경로의 성공 알림을 함께 비교할 때도 계좌·알림 종류를 인덱스로 먼저 한정한 뒤
원래 metadata와 종목·발송 본문을 검증한다. 연구 활동 로그는 비교용 알림 본문 조회에서
제외하며, 원본 알림 삭제 후의 영수증 보존과 기존 경로별 비교 범위는 유지한다.
종목 식별자가 있는 영수증은 공통 종목 가상 열도 인덱스에 포함해 원문을 읽기 전에
범위를 한정한다. 종목이 없거나 JSON null인 과거 영수증은 계좌가 일치하는 기존 알림의
종목으로 확인하는 이전 경로를 유지한다. 원본 metadata와 본문은 변경하지 않는다.

AI 입력과 조회 라운드의 저장 COMMIT 응답이 끊기면 쓰기를 반복하지 않고 새 연결에서
한 번만 PK로 확인한다. 정확한 원문·해시·작업/시도 식별자·계좌/종목/월드와 현재
유효한 실행 lease, 활성화된 활동 outbox의 존재가 모두 일치할 때만 원래 성공값을 반환한다.
조회 실패·불일치·만료된 lease는 원래 저장 오류를 유지한다. 이 확인은 모델 호출,
예산 차감, 판단 완료 또는 고객 발송의 성공을 대신하지 않는다. COMMIT 응답 유실은
일반 조회 연결 오류와 구분해 `mysql-commit-unconfirmed` 및 확인 상태만 기록한다.
모델 호출의 완료·토큰 정산과 실행 회복 상태의 COMMIT 응답 유실도 동일하게 한 번만
조회한다. 호출의 완료 시각·상태·오류·기록된 사용량 전체와 활동 outbox, 또는 해당
회복 상태의 정확한 내용·수정 시각이 일치해야 한다. 정산·호출·상태 쓰기는 재실행하지
않고, 더 최근 상태가 있어 일치 여부를 확인할 수 없으면 오류를 유지한다.
실행 슬롯 승인과 모델 호출 시작/예산 예약의 응답 유실도 같은 원칙으로 확인한다.
고유 호출 ID의 정확한 시작 기록·예약 지표·동결 입력 연결·활동 outbox와 현재 유효한
작업 시도를 확인한 뒤에만 아직 시작하지 않은 모델 본문으로 진입한다. 확인되지 않은
승인·만료된 lease는 오류로 남기고, 슬롯 승인이나 예산 예약을 다시 쓰지 않는다.

`research-plan-unchanged`는 이전의 실행할 조사 없음 판단과 자료 조건이 같아 모델을
호출하지 않은 정상 no-op이다. 완료 시 새 동결 모델 입력을 요구하지 않고 원래 질문·
부분 답·조사 예약을 변경하지 않는다. 유효한 빈 계획 키와 `modelCalled=false`를
요구하며 새 작성 결과·입력 ID·후속 작업을 이 경로에 섞으면 거부한다. 실제 작성한
조사 계획에는 기존 완료 호출·동결 입력·계약 검증을 계속 적용한다.

실패한 관찰의 재시도는 이전 시도의 완료된 입력·조회 라운드에서 공시/보고서 읽기
요청만 최대 4개 찾는다. 현재 lease와 계좌·종목·월드·작업 종류, 동결 입력/라운드
해시와 완료 호출을 확인하며, 정식 복구 후속 작업은 검증된 `recoveryOf` 한 단계만
따른다. 오래된 답변·조회 완료 결정·커서·원문 내용은 복사하지 않는다.
현재 질문 계약과 현재 발급된 원문/지표가 일치하는 요청을 최대 2건·24KiB까지
현재 동결 자료에서 다시 읽는다. 원문 변경 여부와 미재개 사유를 기록하고 기존
96KiB 누적 조회 한도·작성 입력 한도를 유지한다. 재개한 원문도 현재 facts로 동결하고
AI가 선택·재평가해야 하며, 재개 자체로 질문·가설을 완료하거나 고객에게 발송하지 않는다.
이 입력은 `independent-observation-retrieval-v26-read-continuation`으로 구분하며
기존 v25 동결 입력은 원래 프롬프트로 재검증한다. 원문을 열었다는 진행 정보는
후속 실패에서도 보존하지만 추가 유료 호출이나 조사 한도를 부여하지 않는다.

시장 관찰의 첫 조회에는 최신 분기 등 우선 보고 기간의 공시 핵심 수치를 먼저
포함한다. 전체 입력 한도 안에서 과거 질문 자료와 함께 선택하고, 빠진 자료는
기존 공시 목록과 추가 조회로 확인할 수 있다. 원래 질문을 조사하는 경로의 자료
순서와 작성·독립 검토를 유지한다.

조사·근거 이벤트 갱신 중의 일시적 MySQL 잠금·연결·조회 제한 오류는
`preparationFailures`로 구분한다. 이 경우 이미 예약된 작업은 계속 선택할 수 있지만,
해당 작업의 필수 근거·기억 조회와 원문·계좌·world·독립 검토 검증은 그대로 필요하다.
갱신 트랜잭션과 이벤트 영수증은 원래의 원자성·중복 방지 계약을 유지하며 다음 회차에
재시도한다. 코드 오류나 스키마 오류는 이 경로로 무시하지 않는다. 워커와 저장된 작업
실패에는 단계, MySQL 오류 번호, 안전한 테이블 표기와 조회 소요 시간만 남기고 SQL,
파라미터나 원래 예외 문구는 남기지 않는다. 근거 준비 실패도 같은 기준으로 구분한다.

처리 영수증 정리는 별도의 PK 커서를 같은 트랜잭션에 저장하고 회차당 최대 백 건의
키만 확인한다. 실제 이벤트 소비 순서에는 이 커서를 사용하지 않는다. 보존 중인 원본
이벤트의 영수증은 유지하며, 원본이 나중에 삭제된 경우에도 커서가 순환하면서 정리한다.

의견 변화와 근거 관계의 조합 오류는 기존 출력 수정 예산 안에서 한 번만 수정한다.
경제 설명이 가격·메타데이터·부적합한 자료를 인용한 경우는 `economic-source-reference`로
기록하며 추가 작성 호출로 근거를 만들게 하지 않는다. 기존 원문·독립 검토 조건은 유지한다.
생존 기록의 일시적 DB 오류도 실제 작업 실패와 구분한다. 같은 회차에 생존 기록 쓰기를
반복하지 않고 `telemetryFailures`를 함께 반환하며, 이미 저장된 작업 결과를 생존 기록
실패 때문에 실패로 표시하지 않는다. 생존 기록이 없는 구간을 정상 가동으로 간주하지는 않는다.

근거 준비 워커는 현재 계좌·종목·world와 활성 배포 binding으로 계산한 scope만 선택한다.
이전 배포의 오래된 예약이나 만료 lease를 먼저 처리하느라 현재 AI가 요구한 사본이
밀리지 않는다. 활성 scope 안에서는 만료 lease 복구와 실패 대기를 유지하며, 기존 사본을
새 자료로 바꾸거나 출처 시각·신선도 조건을 완화하지 않는다. 비활성 만료 lease는
기존 보존 기간을 지난 뒤 제한된 묶음으로 정리한다.

MySQL 운영 연결에는 소켓 제한보다 짧은 서버 측 읽기 제한도 설정한다. 클라이언트가
포기한 SELECT가 서버에서 수분간 계속 실행되며 다른 워커를 막는 일을 줄이기 위한
제한이며, 제한 초과는 빈 자료가 아닌 조회 오류다. 쓰기·커밋·DDL을 이 설정으로
강제 취소하지 않는다. 명시적 SQL 힌트와 읽기 전용 SELECT에 대한 적용 범위는
[MySQL max_execution_time 문서](https://dev.mysql.com/doc/refman/8.4/en/server-system-variables.html#sysvar_max_execution_time)를 따른다.

## 중앙 AI 모델 및 호출 비용 (2026-11-28)

중앙 관찰·연구는 운영 Codex 실행 파일에 `gpt-6.2-sol`을 명시한다.
동결 자료의 조회 대상 선택은 낮은 강도, 원문 계획은 중간 강도, 판단 작성·수정·독립
검토는 높은 강도로 실행한다. 중앙 조사에서 문서 검색이 필요할 때만 기존 공개 웹
검색 경로를 사용한다. 수집한 기사마다 별도의 모델을 호출하지 않고, 최종 질문
검토에서 필요한 원문을 함께 평가한다. 구조화된 실행은 사용자 도구 설정을
불러오지 않는다. 발송 승인과 질문 답변·후속 질문의 증거 검증은 기존 계약을 유지한다.

조회가 유효하게 끝난 시점에 원문 부족으로 기업 분석을 보류했다면, 보류 기록에
반복 판단용 자료 식별자를 남긴다. 원문·실제 수치·사용 가능성·검토된 질문과 발송
기록의 변화, 후속 조건의 전환 또는 가설 검토 기한은 다시 평가한다. 조회 한도·실행
실패를 원문 부족으로 저장하지 않는다. 동결 입력과 원문 인용 검증에는 원래 해시를
계속 사용한다.

실행 원장에는 요청 모델과 강도, 제공자가 보고한 입력·출력 토큰과 캐시 토큰을
기록한다. 성과는 호출 단계별 중앙값과 검토된 답변·후속 질문당 사용량으로
비교한다. 호출 전 예약량과 실제 사용량, 제공자 청구액은 서로 다른 수치다.
