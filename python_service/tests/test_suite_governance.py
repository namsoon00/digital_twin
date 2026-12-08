import ast
import json
import unittest
from collections import Counter
from functools import lru_cache
from pathlib import Path


TEST_DIR = Path(__file__).resolve().parent
MANIFEST = TEST_DIR / "suite_manifest.json"


def _entries():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["tests"]


@lru_cache(maxsize=None)
def _test_methods(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]


class TestSuiteGovernanceTests(unittest.TestCase):
    def test_manifest_covers_every_discovered_test_module_exactly_once(self):
        declared = [entry["file"] for entry in _entries()]
        discovered = sorted(path.name for path in TEST_DIR.glob("test_*.py"))
        self.assertEqual(len(declared), len(set(declared)))
        self.assertEqual(sorted(declared), discovered)

    def test_curated_suite_stays_within_the_deliberate_size_budget(self):
        total = sum(len(_test_methods(TEST_DIR / entry["file"])) for entry in _entries())
        self.assertGreaterEqual(total, 600)
        # Recovery watchdog, immutable decision audit, isolated replay, and
        # user-impact-separated operational health are independent production
        # boundaries and each keeps its own contract. Official issuer,
        # financial, corporate-action, and market-index ingestion also keeps
        # adapter, ABox, world-routing, and semantic validation contracts.
        # Notification AI single-flight additionally protects semantic join,
        # material replacement, terminal suppression, and publish races.
        # Outcome-contract storage width, terminal-source queue health, and
        # material-event-to-alert coverage are separate production boundaries.
        # Durable post-retention outcomes and batch-to-subject suppression
        # resolution protect two additional alert-coverage failure modes.
        # Physical TypeDB relation-endpoint preflight prevents silent zero-row
        # match-inserts from creating incomplete candidate ABox generations.
        # Stable item ownership additionally proves that complete and
        # target-scoped graphs cannot move one logical ABox fact between
        # physical scope owners.
        # Scoped relation rebind separately protects semantic preservation,
        # evidence-node cardinality, and fail-closed behavior when a reused
        # endpoint generation changes. Frozen releases also preserve authored
        # extension fields when a graph store is restored. Candidate Manifest
        # closure also verifies unchanged endpoint reuse, unrelated relation
        # exclusion, model-signal scope isolation, and bounded failure audit.
        # Transactional quote-alert admission separately protects stale anchor,
        # material follow-up, and cooldown-disabled concurrency paths. Browser
        # process ownership also keeps its independent runtime regression.
        # Physical generation retention additionally protects nodes that remain
        # role players in a different relation generation. Shared crypto scopes
        # retain their native source ownership for authoritative event routing.
        # Mixed target batches separately prove physical replacement ownership,
        # while descendant dependency keys keep native crypto rules reachable.
        # Explicit ABox change/patch contracts now fail closed before TypeDB
        # writes, while DecisionDelta keeps investment meaning independent from
        # delivery policy and verifies compatibility against persisted cases.
        # The staged investment actionability contract separately proves
        # evidence, hypothesis qualification, causal lineage, action-plan
        # consistency, and observable follow-up before publication.
        # Durable outcome scheduling, source-time admission, monitor-owned
        # observation, and compact long-history calibration independently
        # protect the feedback path that qualifies those hypotheses.
        # Reasoning disposition ownership, evidence-backed coverage repair,
        # shadow hypothesis outcomes, atomic relation-generation rebind, and
        # persisted-snapshot material routing now protect the customer alert
        # boundary and the queue ingress that feeds it.
        # Exact TypeDB evidence assertions, admissible-action comparison, and
        # fingerprinted multi-horizon outcome replay add independent fail-closed
        # coverage for the inference-to-learning boundary.
        # Subject-scoped TBox/ABox/RuleBox lineage, AI replay isolation, and
        # persisted hypothesis-calibration links now protect the complete
        # graph-to-AI explanation boundary from silent relation loss.
        # Stable claim-identity calibration also proves that feedback reaches
        # a current hypothesis after its transient family shape changes.
        # Hypothesis calibration scope ownership independently prevents a
        # claim-contract identifier from reclassifying reasoning state as evidence.
        # Native matched-fact slicing also keeps a separate bounded read
        # contract so historical calibration reaches current AI comparison.
        # Evidence-bound investment insight and semantic-transition contracts
        # separately protect interpretation quality from execution authority;
        # structured insight recovery also prevents execution blocks from
        # suppressing evidence-verified research conclusions.
        # Final AI delivery authority, counter-evidence and falsifiability
        # checks, release-cohort health, and AI-direction outcome attribution
        # independently protect the insight publication feedback loop.
        # Immutable TypeDB dispatch routing and TypeDB/AI fan-out isolation add
        # two independent contracts at the inference publication boundary.
        # Data-source recovery, completed-session candle admission, and shared
        # ontology projection recovery add independent production boundaries.
        # Exact claim revisions, prediction/premise outcomes, PIT financial
        # reads, explicit action denial, and independent comparison cohorts
        # each need positive and negative contract regression coverage.
        # Cold-start rule coverage, numerical display equivalence, and model
        # completion events each protect a distinct production failure path.
        # Flexible notification requests, authoritative kind labels, optional
        # template recovery, account isolation and queue delivery are separate
        # contracts; none may silently manufacture an investment decision.
        # Twelve-module imports, synchronous CRUD, scoped concurrent writes,
        # and transactional event failure add eight boundary regressions.
        # Lazy runtime composition and narrow account storage additionally
        # protect startup isolation and cross-owner create/delete rollback.
        # TypeQL compiler byte parity, import isolation, acyclic ownership and
        # scoped failure plans guard the reasoning adapter extraction.
        # Inference publication adds transaction-order, injected-I/O, rollback,
        # empty-result, fallback and scoped-retention extraction contracts.
        # ABox persistence adds separate row/control ports, original execution
        # parity, endpoint gates and fail-closed atomic activation boundaries.
        # Driver sharing, deadline isolation, cache scope, resumable schema
        # bootstrap and optional HTTP/driver failure contracts are independent
        # of investment rule semantics and need dedicated runtime coverage.
        # Candidate-image closure and guarded recovery separately preserve
        # semantic facts, physical ownership and pending-generation safety.
        # The remaining backend owners retain their frozen control flow,
        # explicit capabilities and guarded public entry points.
        # Source-bound input assembly separately protects query scope, cache
        # identity/copy isolation, optional-source failures and replay parity.
        # Immutable seed ownership and atomic static-manifest replacement add
        # independent schema parity, authored release and rollback contracts.
        # Integrated storage ownership and projection recovery additionally
        # protect single-call mutations, verified rule caches and lease cleanup.
        # Projection phases, owner transaction rollback and attempt-fenced
        # completion/receipt recovery add 25 focused boundary tests.
        # Integrated domain ownership, HTTP access/payloads, atomic history and
        # isolated multi-account recovery add 76 focused regressions.
        # Production claim retry keeps rollback, ambiguous failure and model
        # execution separate. Legacy notification contracts and passive live
        # evidence protect policy gates and distinguish observation from proof.
        # Literal-only MySQL scope checks also guard account identity and
        # JSON_TABLE collation without constructing application stores.
        # Durable hypothesis retry, frozen outcome repair, baseline retention,
        # and shared AI/web memory add 13 unit and isolated SQL boundaries.
        # Scoped authoring, classified blockers, ready-queue fairness and a
        # persisted SQL schedule add eight anti-stagnation boundaries.
        # Relevant contract retrieval, unqueried-data claims, explicit blockers,
        # and account/symbol-scoped model receipts add four authoring regressions.
        # Source/lineage resolution, counter-evidence and missing-data counts,
        # trailing/forward EPS periods and lightweight authored notification
        # summaries add four independent read-side presentation regressions.
        # Saved hypothesis candidates, scoped native preview and post-authoring
        # requirements plus persisted-history formats add fifteen regressions.
        # Six read-only investor presentation cases cover authored meaning,
        # unknown opinions, evidence roles, source clocks and compact identity.
        # Ontology evolution adds 27 independent outcome, immutable release,
        # authorization-scope and automatic rollback boundaries.
        # Frozen experiment inputs add 25 provenance, retention and collection-contract boundaries.
        # Source-bound briefs and official release/read-model isolation add 25 focused regressions.
        # Twenty source recovery, official statistics and event-window regressions.
        # Nine authoring response, bounded repair, owner-lock interruption and
        # immutable saved-candidate revalidation regressions.
        # Eight registered-design, immutable repair, collector and comparator regressions.
        # Three experiment-worker, source-ingress and rollback ownership regressions.
        # Nineteen free-source/follow-up/health boundaries and two transactional storage regressions.
        # Nine document-recovery provenance, exact-revision and digest identity regressions.
        # Twelve compact-calibration parity/rollback and cold-input planning regressions.
        # Ten decision/insight scope, immutable memory and exact outcome-schedule regressions.
        # Seven KIS wire-layout, stream-fragmentation and stage-provenance regressions.
        # Six outcome-repair isolation, immutable experiment restart/rotation
        # and lossless bounded input-storage regressions.
        # Fourteen index-outcome collection, source-clock, replica, retention and atomic history regressions.
        # Eight focused regressions cover policy binding, schema loss and outcome recovery.
        # Fifteen primary-news-source, numeric provenance, repair budget and storage regressions.
        # Four registered AI follow-up, retention memory and atomic observation regressions.
        # Twenty-five websocket, actionless narrative, dated-memory, queue timing,
        # experiment lifecycle and durable delivery-trace regressions.
        # Thirty reporting-date, financial comparability, prompt/ABox lineage,
        # source ownership, correction and customer-document regressions.
        # Seven final-prompt retention, crowded-ledger, exclusion and budget regressions.
        # Five financial continuity, delivered-baseline, causality and shared-document regressions.
        # Twenty-one evidence preservation, source admission, outcome and real SQL/lock regressions.
        # Sixteen shared AI contract, canonical repair, nested freshness and
        # bounded request/outcome accounting regressions.
        # Twenty-two valuation snapshot, company-driver causality, pure DCF,
        # reverse-DCF, isolated release and point-in-time quality regressions
        # protect the new accuracy-first investment-assistant boundary.
        # Three point-in-time historical multiple regressions protect look-ahead,
        # stale-consensus and comparable-sample admission boundaries.
        # Four operational DCF input regressions protect exact source lineage,
        # missing-driver, consensus-unit and forecast-anomaly fail-closed behavior.
        # Eleven trade-strength quality regressions protect raw-ratio semantics,
        # opening maturity, repeated-value staleness, ABox gating and messages.
        # Nine evidence identity, timeline projection and calendar replay
        # regressions protect source-aware deduplication without merging distinct filings.
        # Two valuation regressions were added concurrently to the shared suite.
        # Hypothesis audit regressions cover interval/version isolation, graph
        # research, immutable valuation inputs and whole-cohort experiment storage.
        # Storage rotation additionally verifies frozen recorder composition
        # and seed-fingerprint propagation across the rebuild subprocess.
        # Maintenance admission and embedded failure/cooldown recovery protect
        # bounded cleanup while the live reasoning queue remains nonempty.
        # Nine company-report regressions protect comparable accounting inputs,
        # conditional valuation and scoped, revision-bound AI interpretation.
        # One source-bound digital-asset loss regression covers ingestion, sign,
        # filing/period isolation and accounting-to-cash interpretation.
        # Ten retention regressions cover protected references, bounded marker
        # completion, retry/timeout behavior and honest physical-delete counters.
        # Three report-delivery regressions cover semantic changes, quiet source
        # updates and durable coalescing/receipt cooldown across restarts.
        # Measured retention budgets independently verify safe timing admission.
        # Five temporal-company regressions cover exact bridges, durable review,
        # future exclusion, SEC passages and bounded AI question continuity.
        # Three retention regressions cover cross-window relation dependencies,
        # interrupted scans and durable worker cursor recovery.
        # Receipt-clock cooldowns, incident identity and resumable chunk delivery
        # protect distinct loss/duplication failures reproduced by the audit.
        # Relation authorization, frozen explanations and successful-receipt baselines.
        # Central AI: independent planning, scope retirement, process audit, durable leases and budget transactions.
        # Nine storage regressions cover cleanup-first admission, ineffective
        # shared-disk rotation, rollback preservation and measured reclamation.
        # Four cutover regressions cover measured gain, staging estimates,
        # unreadable storage and preserving live workers on a deferred swap.
        # Five regressions cover JSON-order delivery, oversized optional memory,
        # repair headroom, timeout diagnostics and capacity sampling under load.
        # Five storage regressions protect overdue admission, fair lock turns,
        # durable retention progress, active source SQL and lossless compression.
        # Four agenda contracts cover scoped memory, due review, transactional
        # research feedback, and owner review without inventing empirical success.
        # Ten source-clock/read regressions preserve immutable quotes, distinguish
        # invalid/stale clocks, audit input and receipt times, retain legacy
        # replay, keep read-stage failures out of model execution, and bound
        # the union of separately queried subject and macro evidence.
        # Six independent-observation regressions cover proof-scoped cutover,
        # unchanged archival, complete source-clocked display, observed zero,
        # small/unsupported measurements and real queue/worker delivery.
        # Seventeen stability regressions cover snapshot/lease isolation,
        # generation membership, safe retries and agenda clocks, quote lineage,
        # deterministic diagnostics, lossless storage and bounded cache/history
        # reads. These include four real MySQL lifecycle regressions.
        # Five incident regressions cover verifiable clock metadata and legacy
        # prompt replay, coupled provider/price clocks, lossless byte-bounded
        # claims and one-at-a-time history reads against isolated MySQL.
        # Hypothesis-scoped wording preserves distinct changes, checks and qualification through transport.
        # Pool discard/factory recovery, bounded broken sockets, atomic AI
        # completion/retry, and independent episode endpoints add six cases.
        # Frozen temporal proof, subject/version/cutoff isolation, unavailable
        # comparisons and outcome-unit prose need independent alert contracts.
        # Native inventory hydration/fences, capture isolation, fair compatible
        # claims and physical rollback accounting add six failure boundaries.
        # Historical metadata also skips discarded output before copying facts.
        # Twelve directed-read, exact-replay, quota and durable ABox wakeup regressions.
        # Four live V2 evidence-ready scope, completion, deployment and rollback regressions.
        # Ten scoped-cursor, local correction, legacy replay and durable audit/failure boundaries.
        # Eleven external-fact read regressions cover consistent paging, retained
        # membership, cache lifetime/isolation/budgets and unchanged valuation inputs.
        # Seven memory-continuity, question-specific research and macro projection contracts.
        # Nine source-bound volume, session/DST, provider merge and readable tracking contracts.
        # Nine count-churn, canonical source-proof, data availability, source-clock,
        # independent transport and condition-explanation incident regressions.
        # Twelve operational regressions cover incident direction/hysteresis,
        # safe diagnostic retention, isolated cycle reaping/checkpoints and bounded reads.
        # Thirteen worker-lifetime regressions cover swap-aware measurement,
        # garbage reclamation, unavailable probes, supervisor ownership,
        # settled writer/receipt boundaries and bounded event/error retention.
        # Ten storage forecast regressions cover allocation bursts, sustained
        # depletion, immediate thresholds, durable confirmation, sampling gaps,
        # ETA hysteresis, clock rollback and truthful forecast availability.
        # Five source-integrity regressions cover span-based article bodies,
        # DOM/JSON-LD footer boundaries, stored contamination, retryable DART
        # error envelopes and the valid-ZIP versus missing-file distinction.
        # Nine business-research contracts cover immutable baselines, forced report
        # input, missed outcomes, source/identity proof, replay and atomic storage.
        # Six research-notification contracts cover milestones, collection versus
        # answers, negative outcomes, channel/setting isolation, directive removal
        # and real atomic outbox rollback/retry/worker delivery.
        # Four reply/KST regressions cover transport, frozen clocks, durable lineage and legacy recovery.
        # Seven causal conversation contracts cover source ownership, producer lineage,
        # receipt-backed replies, ambiguity isolation, rollback, concurrent roots and monitor admission.
        # Ten source-clock and notification-cause regressions cover midnight replay,
        # model proof gaps, exact thresholds, reassessment transport and hypothesis naming.
        # Six documentary-answer contracts cover source review independence, scope,
        # exact receipts, partial answers, table context and reply/blocker deduplication.
        # Three maintenance regressions protect preserved evidence and recovery,
        # non-error source visibility, and durable dataset-scoped API admission.
        # Three error-page admission, read-model and durable retry regressions.
        # HTML outage deferral and its restart-persistent storage admission.
        # Five incident regressions cover nested send locks, pool retry bounds,
        # recovered document authority, source passage boundaries and repair budgets.
        # Five source-renewal regressions cover weekend counter retention, initial
        # close-only baselines, independent news/flow, unknown data and duplicate samples.
        # Thirteen source-exploration contracts cover API gaps, original question
        # lineage, execution deferral/resume, provenance, PDF/HTML extraction,
        # missing requirements, public-address safety and bounded model/tool work.

        # AI status: existing-schema index migration, scoped recency and retryable database failure.
        # Six source-answer recovery contracts cover bounded citation repair,
        # cached review, cooldown resumption, task/case leases and failure allowance.
        # Eight collector timeout regressions cover summary isolation, retention
        # cooldown/drain, uncertain writes, phase diagnostics, migration retry,
        # bounded read reconnects, deletion limits and scheduler error reporting.
        # Data-status delivery explanations independently reject missing
        # receipt baselines and mismatched transition evidence at the final gate.
        # Three maintenance failure contracts protect bounded retry, lock-error
        # visibility and query/policy diagnostics without replaying completed work.
        # Four indexed-retention contracts execute bounded selection, shared byte
        # budgets, state/clock races and current-head preservation.
        # Subject retention additionally protects child/parent progress,
        # concurrent completion changes, byte budgets, and failed child reads.
        # Twelve source follow-up contracts cover receipt-scoped interruption /
        # recovery, quiet expiry, ambiguous parents, compact explanations,
        # actual clocks and model inputs, and destination-safe retained replies.
        # RuleBox decision briefs separately verify scope, empirical authority,
        # candidate-versus-check semantics and frozen policy/price boundaries.
        # Subject quote selection covers shared presentation/receipt identity
        # and rejects non-quotes without waiving citation or freshness checks.
        # Nine research-work regressions cover independent source completion,
        # frozen planning, scoped merges, graph outages, thesis expiry, original
        # criteria, bounded retries, atomic leases and idempotent receipt recovery.
        # Four real task-dispatch contracts protect restart fairness, expired
        # leases, cooldown/budget rollback and concurrent account-scoped queues.
        # Relation causes, exact historical boundaries, named qualification and investor amount units.
        # Seven receipt-backed diagnostic recovery and immutable rendering contracts.
        # Three source-recovery extraction, checkpoint and central-memory contracts.
        # Five original-document and independent research-review regressions:
        # exact projection, invalid sources, frozen reads, review proof and atomic agenda persistence.
        # Ten rule-scoped readiness regressions: independent hypotheses, native
        # proof gaps, source/model distinctions and receipt-backed final reasons.
        # Eleven shared company-preparation contracts protect holding/watchlist
        # scope, receipt-backed stages, source clocks, bounded restart recovery,
        # the normal two-slot pool, and atomic monitor/TypeDB queue handoffs.
        # Twelve price-path/episode regressions and one receipt-backed conversation test.
        # Nine conservative-repeat contracts cover source identity, bounded cached
        # reads, pre-model admission, partial-answer retention and progress,
        # legacy/paraphrased questions, and material-driven storage resumption.
        # Rule-authored notification purposes protect evidence polarity,
        # receipt novelty, policy-only changes and registered outcome replies.
        # Two policy-guidance regressions protect native weight denominators,
        # excluded-vs-admitted candidates and the final transport heading.
        # Five native management-response regressions cover persistence,
        # evidence admission, allocation arithmetic and RuleBox governance.
        # Twelve knowledge contracts cover method content, source/time/scope,
        # immutable revision and observation lineage, budgeted graph context,
        # frozen AI review, native atomic rollback and next-research recall.
        # Six scoped judgment, compact transport and immutable detail regressions.
        # Two writer-contention regressions cover queue repair and live-turn yielding.
        # Six scoped-knowledge regressions cover real read budgets, question
        # isolation, partial-research authority, dated progress, SQL rollback
        # and controller review/store/recall/revision across two source inputs.
        # Stable valuation admission and management-response comparison each
        # protect an independently observed runtime defect. Operational delivery
        # diagnostics additionally preserve unknown versus no-candidate states.
        # Logical input proof regressions cover isolated storage identities,
        # missing dependencies and deterministic source/subject batch boundaries.
        # Four concurrent memory/review regressions retain their own test
        # ownership; include their declared methods in the shared suite budget.
        # Comparison-only execution additionally verifies zero anchor writes.
        # Paired ingress verifies immutable source time, scope and control drift.
        # A real rollback rehearsal covers the observed outcome-save deadlock.
        # Reused candidate bootstrap must bind a verified executable readback.
        # Frozen policy migration review rejects unapproved actions and numeric/input gaps.
        # Exact paired inputs need complete dependencies without widening live events.
        # Seventeen bounded-evidence contracts cover exact retention, safe read
        # arguments, original-question continuity, DART source/graph proof,
        # immutable v21 replay and lease-fenced source renewal/rollback.
        # Three concurrent relation regressions preserve regrouped lifecycle
        # continuity, owned reply parents and frozen comparable measurements.
        # Includes the captured price-only finish/receipt disposition regression.
        # Five crypto-observation regressions cover native causal proof without
        # an investment hypothesis, identity rejection, receipt novelty, direct
        # publication and the source-measured customer message.
        # Twelve evidence/composition and immutable-rollout contracts.
        # Four source-closure regressions preserve focused original contracts,
        # bounded filing-history coverage, graph-readable source receipts and
        # immutable AI counter-evidence across the article delivery ledger.
        # Mixed market/policy messages preserve each active release target
        # and the distinguishing measurement from each contributing rule.
        # Four paired-input regressions cover immutable source binding, actual
        # projection use, subject-only retirement and real MySQL cutoff reads.
        # Two clock regressions cover the observed BTC queue-boundary divergence
        # and rejection of future/stale evidence in frozen native evaluation.
        # Six crypto observation regressions cover source facts, scope, frozen
        # follow-ups, delivery, research continuity and external renewal.
        # Three graph-routing regressions cover separate native snapshots,
        # pre-model readiness deferral and persistent wait/failure budgets.
        # Ten purpose-scoped regressions cover dated/current publication, frozen
        # replay and DB proof, quote-wait resumption, quiet follow-ups, news-only
        # discovery, publisher/revision/date admission and public macro context.
        # Fourteen web-read regressions cover atomic inbox projections and
        # concurrent backfill, bounded diagnostics with current release fences,
        # summary/detail parity, transport disconnects and authorized telemetry.
        # Three source-status regressions distinguish processing expiry from
        # real outages, enforce one display clock, and verify durable rechecks.
        # Four crypto ingress/native-scope and projection wait/wake regressions.
        # One quote-delta versus total unrealized P&L regression, both alert paths and missing cost.
        # Six receipt-clock/qualification/trend contract regressions.
        # One isolated-DB receipt/import/idempotency regression.
        # Two real stored-quote regressions cover 3m receipt/horizon reads and scoped recovery.
        # Eight value evidence/lineage/presentation regressions and one actual
        # MySQL read/author/review proof regression preserve the new contract.
        # Eight frozen strategy/native proof/real storage regressions.
        # Operational strategy release, native phase delivery and receipt/freshness continuity.
        # Eight source-session regressions cover persisted model/ABox inputs,
        # DST/close boundaries, provider closure, feed identity, missing clocks,
        # legacy isolation, source aging and generation-scoped outage reasons.
        # Four native MySQL parity/index/rollback regressions for outcome reads.
        # Eight response-value, receipt-correction, dispatch and presentation regressions.
        # Seven exact-history/cache, commit/wakeup and writer/claim-fence latency regressions.
        # Six input admission, receipt restoration and valuation-stage contracts.
        # Four bounded delivery burst, backoff, cache parity and runtime-wiring regressions.
        # Twelve event lineage, observation freshness and deployment-bound diagnostic regressions.
        # Nine complementary-source scheduling, lease/backoff and transport regressions.
        # Seven source-preparation regressions cover SQL/delta parity, exact
        # authority, copy/namespace isolation, memory bounds and atomic rollback.
        # Twelve original-period/statement collection, dated-source and finite recovery contracts.
        # Seven sibling-execution regressions cover immutable boundaries,
        # source coverage, native budgets and independently fenced subjects.
        # Six source-owner, lost-plan repair/rollback and scheduling-batch regressions.
        # Ten period-selection, judgment-progress, immutable prompt, original-question and message contracts.
        # Six failed-usage, scoped question progress, fenced wait and cross-plan notice contracts.
        # Six computation parity regressions preserve digests, source lifetime,
        # quality output and endpoint validation while bounding repeated work.
        # Six work-order/closure/native-evidence regressions.
        # Fifteen authored scenario, source-order, receipt, publication, quiet-candidate and atomic history contracts.
        # Fifteen cash-flow, quantitative-contract, immutable-outcome, notification and atomic knowledge regressions.
        # Seven scope-encoding/policy and optional-cache byte-budget regressions:
        # exact digests, copy isolation, early rejection, wire/readback parity,
        # envelope accounting and the combined graph/context budget.
        # Seven cited answer/gap, completion authority, legacy replay and bounded exhibit-recovery contracts.
        # Seven execution-preparation regressions preserve exhaustive dependency
        # matching, downstream/cyclic invalidation, scoped routing, sparse
        # evidence normalization and external endpoint persistence.
        # Seven collected-statement regressions cover canonical source selection,
        # retained alternatives, prior interim fields, original-period corroboration,
        # conflicting values, committed lineage and bounded paired-filing recovery.
        # Nine current-flow source, missing-data, legacy, phase and multi-strategy notice contracts.
        # Nine exact-routing, historical-input, review-reuse, resume/freshness,
        # citation-repair and measured-token/outcome separation regressions.
        # Eight filing-history, immutable focus/resume, partial-judgment and
        # delivered-context composition contracts.
        # Ten granted-turn/crash, exact-native-witness and replay-packet
        # integrity regressions for the candidate starvation/parity repair.
        # Eleven delivered-context regressions protect cross-route receipts, scoped
        # history, legacy replay, same-source reinterpretation and send locking.
        # Three retained-input regressions cover authority changes during delivery,
        # cooldown/claim loss and unusable source rejection without a native wait.
        # Two replay-receipt regressions preserve temporal identity when the
        # optional packet exceeds its limit and reject unbound cached context.
        # Nine answer-led inquiry contracts cover cited lineage, repeat limits,
        # independent review, immutable inputs and atomic child scheduling.
        # Purpose/evidence lineage, split review admission and atomic question continuation
        # protect eight additional production boundaries without paid model tests.
        # Six external-influence contracts cover bounded reads, original source
        # and company exposure, scoped research, review/memory, legacy wake
        # isolation, and persisted delivery receipts without paid model calls.
        # Six producer-to-transport, frozen scope and rule-cause presentation regressions.
        # Price-context discovery, partial evidence, bounded reads, replay and delivery proof.
        # Eight fixed-price survey, source-clock, bounded-read, outcome and receipt contracts.
        # Three collection-clock and dispatch-reason regressions span stored
        # source facts, native condition evidence and the final expiry gate.
        # Eleven alert-recovery contracts cover exact article proof, scoped gaps,
        # bounded repeats, quote expiry, protected budget and persisted read replay.
        # Earnings source clocks, review-only projection, period reconciliation,
        # isolated collection failures and bounded target rotation add eight contracts.
        # Twelve bounded abstention, source delivery, replay, persistence and omission review contracts.
        # Lossless decision inputs, capacity admission, and execution-only startup
        # preserve sixteen additional production boundaries.
        # Seven startup/history isolation, bounded repair and rollback contracts.
        # Three bounded delivery/background fairness and repair fallback contracts.
        # Ten automatic-calendar contracts protect live targets, per-source
        # retry persistence, collection coverage and bounded discovery fairness.
        # Two collection-scope contracts keep unrelated provider health and
        # other issuers' failures out of automatic calendar retries.
        # Sixteen prepared-history regressions cover committed invalidation,
        # point-in-time visibility, bounded reuse, corruption and covering reads.
        # One outer-context contract prevents reuse after same-source repairs.
        # Seventeen evidence-checkpoint, isolated-capacity and question-purpose
        # contracts cover persistence/fencing, freshness, exact wakeups and fairness.
        # Fourteen archive/recovery contracts cover lossless restoration,
        # low-space deferral, concurrent correction, receipt atomicity, protected
        # AI lineage, candidate cold restart and exact process ownership.
        # Fourteen scheduling/recovery and activity contracts added since that
        # boundary protect fairness, read-only status, receipts and fenced rechecks.
        # Twelve reviewed-opinion contracts protect immutable memory, scoped
        # evidence retrieval and notification contributions (2026-11-01).
        # Eight bootstrap-boundary contracts cover side-effect-free construction,
        # bounded sockets, failure recovery, and stored data/lineage preservation.
        # Twenty-three already registered source-progress, retrieval-completion,
        # causality and bounded-retention regressions since that count.
        # Eleven requested-report contracts protect dated evidence, owner-only
        # access, immutable retries, atomic publication and verified receipts.
        # One historical-route correction regression retains the original receipt.
        # Seven temporal-history contracts preserve ABox facts, source replay,
        # isolation, corrections, rollback, failure visibility and backfill races.
        # Whole-portfolio scope, frozen paid-step recovery, attachment delivery,
        # and transactional run ownership add nine distinct regressions.
        # Seven concurrently landed valid-observation path contracts also
        # belong to the current manifest (bea6bc9b1).
        # Five feature-migration contracts cover preserved artifacts, explicit
        # release binding, real source proof, strict rejection, and review audit.
        # Two real-lock regressions cover prepared-candidate fairness and its wait boundary.
        # Ready candidate claim fairness also covers idle/control cancellation.
        # Five already landed preparation-grace contracts (9efb4409a/c6d9932ed).
        # Ten economic-meaning contracts protect source access, alternatives,
        # expectation provenance, real follow-ups, review and atomic delivery.
        # Five frozen-flow contracts (0ed0c2416), plus fourteen concurrently
        # registered storage-observation and operational-read latency contracts.
        # Three shared-world retirement/manifest-admission contracts, plus
        # concurrently registered storage, read and worker-lifecycle coverage.
        # Calendar source-cache isolation and transient wake failure isolation
        # retain their own boundaries; required evidence still fails closed.
        # Active checkpoint claims cannot be starved by a retired deployment.
        # Four concurrently registered storage/watchdog and index-preservation contracts.
        # Receipt cleanup pages persist across restarts and late source removal.
        # Four consolidation/retirement contracts cover explicit activation,
        # unchanged correctness gates, protected data and shared database ownership.
        # Six already committed lost-acknowledgement contracts (284c4b108) cover
        # exact artifact readback and lease fencing; the committed terminal-news
        # revision contract (ed97f9ca4) preserves retry admission after corrections.
        # Four latency regressions cover safe audit retry diagnostics,
        # post-observation/exact-clock cache reuse, follow-up preselection,
        # and lossless coverage index installation.
        # One shadow-history regression preserves scope, limit/order, a
        # consistent read snapshot and fail-closed bounded payload batches.
        # Two latency contracts cover durable latest/fair source-ordered
        # claims and exact indexed temporal reads/watermarks on real MySQL.
        # Three scope/context contracts protect shared physical endpoint reuse,
        # missing endpoints and preparation without native writer ownership.
        # The current HEAD already declares 3131 methods. Thirty compiled
        # RuleBox contracts cover predicate semantics, durable proofs, scope
        # isolation, governed saves and real atomic release rollback/races.
        # Two managed-runtime regressions protect compiled candidate ownership
        # and preserve the authoring database during physical rotation.
        # One full-catalog roundtrip preserves authored condition triggers and
        # inherited actions across TypeDB read reconstruction.
        # Eight same-machine latency contracts cover atomic compiled evidence
        # rollback/restart/retention, one-pass preparation, deferred diagnostics,
        # live admission, memory recovery and source-compatible batch bounds.
        # Five storage-admission contracts preserve lossless evidence, corrupt
        # input rejection, immutable replay, scoped rollback and yielding locks.
        # One concurrently landed BLS unpublished-comparison-period contract.
        # Two exact field-selection/cache-restart contracts retain source authority.
        # Nine quote-source/data-reference regressions cover concurrent account
        # changes, exact evidence, restart, rollback, clocks and delivery scope.
        # Two bounded normalization-cache contracts preserve clocks, subject
        # scope, types, mutation isolation and uncached calculation parity.
        # Three rule-observation digest contracts preserve scoped witnesses,
        # multiple thresholds, qualification and the policy/action fallback.
        # Concurrent 91567f7c9 added ten net observation-delivery, source-age
        # and durable recheck contracts already present in the manifest.
        # Two live source scheduling contracts cover bounded priority and claim fencing.
        # One receipt contract verifies a negative relative-performance witness.
        # Two contracts cover deduplication after internal expiry and crypto evidence display.
        # One contract checks the response-plan conclusion at the top of observation notices.
        # Two storage-warning contracts landed in ea8f15c28 with its operational diagnostics.
        # One startup contract checks ownership before adopting a surviving MySQL listener.
        # One contract covers concise counter-evidence and a verified account response.
        # One notification contract distinguishes a failed range from another rule's current measurements.
        # Four paper-study contracts cover scope, net returns, missing quotes, durable scheduling and owner access.
        # One compiled observation checkpoint checks source identity, scope and independent readiness.
        # Thirteen market quote regressions cover evidence, share changes, old alerts and delivery receipts.
        self.assertLessEqual(total, 3131 + 33 + 8 + 5 + 1 + 2 + 9 + 2 + 3 + 10 + 2 + 1 + 2 + 1 + 2 + 1 + 1 + 1 + 4 + 1 + 13)

    def test_no_single_module_recreates_a_monolithic_regression_suite(self):
        counts = {
            entry["file"]: len(_test_methods(TEST_DIR / entry["file"]))
            for entry in _entries()
        }
        self.assertTrue(counts)
        self.assertLessEqual(max(counts.values()), 50, counts)

    def test_tiers_and_core_gate_are_explicit_and_distinct(self):
        entries = _entries()
        self.assertEqual({entry["tier"] for entry in entries}, {"unit", "contract", "integration", "system"})
        core = {entry["file"] for entry in entries if entry["core"]}
        full = {entry["file"] for entry in entries}
        self.assertTrue(core)
        self.assertLess(core, full)

    def test_test_method_names_are_unique_across_the_curated_suite(self):
        names = []
        for entry in _entries():
            names.extend(_test_methods(TEST_DIR / entry["file"]))
        duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
        self.assertEqual(duplicates, [])


if __name__ == "__main__":
    unittest.main()
