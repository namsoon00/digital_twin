# Reasoning Input Latency

## Exact source decoding and input timing (2026-12-18)

One live job spent about 365 seconds reading its input snapshot during a
window of widespread MySQL timeouts; its 128-rule evaluation took about four
seconds. The historical input packet was 606,359 stored bytes and 11,898,947
expanded bytes. The exact reason for the concurrent host/database latency
spike is not established by those timings.

The reasoning source now rechecks durable fingerprint authority as before,
caches the encoded packet, and decodes into a caller-owned object tree. The
expanded JSON port remains available for other consumers. Integrity checks
still run on each decode, and an unavailable named source never substitutes
the current monitor state. The portfolio adapter transfers ownership only
from an isolated source, preserving defensive copying for other callers.
The V2 graph candidate builder already ignores the duplicate previous-state
argument; composition opts out of that copy, leaving the exact previous
observations in the metadata. Full replay, cross-asset dependencies, portfolio
state and existing target-scoped projection are unchanged.

A read-only comparison of the same historical packet (three local repetitions,
excluding the common DB query) measured medians of 2,098 ms for the previous
cold decode/assembly, 1,358 ms for the previous hot path and 317 ms for the new
path. Rehydrated snapshots and both scoped and full compacted external signals
compared equal. This is an input-cost comparison, not an end-to-end inference
or delivery benchmark.
The new source adapter also read the same packet through a read-only DB
transaction: cold packet read/decode/rehydrate 10/426/2 ms and cache-hit
1/332/2 ms, with equal positions, external facts and previous observations.

Job stage receipts now separate source packet read (including authority check
and pool acquisition), packet decode, source-state read and snapshot
rehydration. Slow SQL telemetry labels the authority and payload queries
separately. Preflight timing is retained even on deferral; an exception while
reading immutable source metadata defers the job instead of falsely proving
that its packet is permanently missing. Confirmed missing packets still fail
closed. No timeout, rule, release, queue priority or investment action is changed.

## Source-aware queue turns and indexed temporal reads (2026-11-10)

An entry that waited two minutes previously preempted fresh live work on every
turn. Queue creation time intentionally survives mailbox coalescing, so a slot
could contain fresh quotes yet keep an old scheduling debt. Normal turns now
prefer the newest supersedable realtime source within its existing priority.
After two live micro-batches, the oldest eligible pending work gets a turn;
explicit critical/paired-validation priority remains first. The turn cursor is
per deployment and commits atomically with the claims. Empty/failed claims and
worker restarts cannot erase or consume fairness debt. No source, request,
queue-entry time, priority, evidence or delivery contract is rewritten.

Different mixed-fact and current-state slots can exist for one subject. An
older unfinished source for that subject is a dependency even across accounts
and during a delayed retry. Both lane selection and claiming enforce it, so
newer work cannot run first and then be rolled back by the older frozen source.
Unknown subject boundaries conservatively overlap. The indexed pending slice
is inspected; completed source history is not scanned. Durable research and
unique events retain their normal execution rather than being discarded to
make a queue-age statistic look better.

The source-order barrier uses the current source event's indexed lineage keys,
including the empty/global subject, rather than parsing each pending request's
JSON. Missing legacy lineage conservatively overlaps and cannot permit source
rollback. A read-only same-snapshot production comparison returned the same
ordered seven eligible jobs: JSON lookup took 1,761 ms and lineage lookup 740 ms.
Lane/claim SQL has distinct safe telemetry labels. This is a bounded query
observation under concurrent load, not an end-to-end speedup ratio.

The raw temporal reader now fetches the exact newest N rows per account/symbol/
granularity using primary-key tails, at most four source groups per statement,
instead of ranking each full group with ROW_NUMBER. A read-only consistent
snapshot covers all batches and granularities. Cutoffs, per-group limits,
global/account preference, daily selection, flow enrichment and row contents
remain unchanged; a later batch failure fails the entire read. Very old replay
cutoffs can still require walking rejected tail rows. This is not a newly
bounded historical replay guarantee.

The global source watermark was a hot, unindexed MAX(observed_at) over every
observation. It is now the exact maximum of indexed group maxima, using the
existing account/symbol/granularity/observed_at index and no history mutation or
DDL on the large table. In one read-only production comparison the old query
exceeded its 1.5-second server deadline (1,684 ms elapsed); grouped maxima
completed in 165 ms. This is a component measurement, not total alert latency.
The real-MySQL temporal contract compares complete windows against the original
ranked query, foreign/future/empty cases, unchanged raw rows, exact watermark
after deletion, and a failing later batch.

Passive MySQL receipts now distinguish slow statement, COMMIT and pool-acquire
time without issuing diagnostic queries. They contain only safe operation
labels, numeric connection/process/error IDs, timestamps and elapsed time;
no SQL parameters, payloads or exception text. The default threshold is 1,000 ms
(`ORBIT_MYSQL_SLOW_OPERATION_MS=0` disables it). Telemetry failure cannot change
transaction, retry, timeout or durability behavior. Production COMMIT durability
is unchanged. Full source-to-delivery latency still requires a fresh live
execution and, for actual transport, an eligible customer notification receipt.

### Measured local redo-thread scheduling

Passive receipts after the restart exposed simultaneous 18–30 second COMMIT
waits across the monitor, quote feed, delivery, web and independent AI workers,
including driver 2013 failures. A one-second native MySQL sample placed its log
flusher in fsync and client commits in redo-flush waits. These are storage-path
observations, not evidence that TypeDB native predicates caused those waits.
The first changed live job still took 239,531 ms; its temporal context took
2,783 ms, decision-memory preparation 35,991 ms, ABox persistence 61,069 ms and
native inference 24,039 ms. Component timings can overlap and are not additive.

A tiny, isolated diagnostic schema on the production server alternated the
log-writer-thread setting ON/OFF/ON/OFF, four 8 KB row transactions per phase.
Commit medians across eight samples each were about 128 ms ON and 31 ms OFF;
maximums were 825 and 80 ms. The probe restored ON and removed its own schema.
The local owner runtime then selected OFF for continued live observation,
retaining `innodb_flush_log_at_trx_commit=1` and doublewrite ON throughout.
This short controlled comparison establishes the small-transaction difference;
it does not establish that intermittent 30-second stalls or full alert latency
have been resolved, nor is it a crash-recovery test.

`MYSQL_INNODB_LOG_WRITER_THREADS` / `mysqlInnoDbLogWriterThreads` now carries that
explicit ON/OFF choice into the next managed MySQL start. `auto` (the repository
default) leaves the server default unchanged; other hosts need their own
measurement. The local selection is private environment configuration. Runtime
worker restarts alone do not reconfigure an already-running MySQL server, so the
live global variable is checked separately. This changes log work scheduling,
not durability or native rule/admission semantics. The startup guard regression
in `test_typedb_service_manager` covers default, explicit environment/settings
and invalid input. MySQL documents the optional dedicated thread behavior in
[InnoDB system variables](https://docs.oracle.com/cd/E17952_01/mysql-9.7-en/innodb-parameters.html#sysvar_innodb_log_writer_threads).

### Keep fixture DDL off the production MySQL process

A bounded process-list observation still found fixture DELETE/DDL work in an
`orbit_alpha_test` schema on the production server during this investigation.
This session independently verified its fixture connections used port 33306,
but the repository's default runner previously forced only a different schema
name. Another ordinary test run could therefore compete with live commits.
Python/HTTP runners and direct fixtures now select the separate test process by
default. Only test-specific endpoint settings admit an external CI/test server;
ordinary app URLs/credentials are ignored, the app data directory is rejected,
and setup failure never falls back to production. See [Testing](testing.md).
Tests already started by another session are not interrupted or killed.

The existing research-store semantic-hash failure matched the parent of the
already committed fresh-news queue change `7a949196c` exactly. Its inactive/
exhausted-work reconciliation, live-lease exclusion, source recency and terminal
retry behavior were reviewed against the existing real-MySQL news regressions
before recording the missing review. This updates the review receipt only.
The already committed bounded monitor/timeout helpers from `82a6cca49` likewise
retain explicit added-declaration ownership and reviewed body hashes, with
canonical source/SQL-byte and timeout regressions in
`test_reasoning_source_preparation`; the frozen v1 ownership baseline is intact.

## Source-bound preparation and source-audit retry (2026-11-10)

Context reuse must retain the exact source observation clock. Material-value
normalization intentionally omits polling clocks and is therefore unsuitable
for a cache that contains `asOf`, session and freshness facts. Runtime context
cache contract v2 hashes the complete causal source snapshot. A new source
clock rebuilds its context; this is not permission to extend source validity.

Synchronous outcome observation can change its own history revision. On a miss,
the decision-memory owner now captures the revision after that effect and before
reading memory. The context verifies it again after preparing all inputs and
stores under that revision only when it is unchanged. A same-source Manifest
repair can reuse the prepared input instead of missing an entry written under
the obsolete pre-observation revision. Concurrent repair, missing revision or
verification failure prevents cache storage. The operational token and timings
do not enter ABox facts or the frozen execution/progress contract.

Follow-up observation first reads candidate symbols in bounded groups of 32.
It includes pending conditions and satisfied/invalidated transitions still
waiting for reasoning. The existing per-subject evaluator retains ownership,
its 80-condition limit and compare-and-set writes. An unavailable selector
falls back to independent subject reads; it never becomes an empty-work result.

Account-wide observed-outcome coverage uses an index containing account, status,
observation time and episode identity. The query keeps its exact DISTINCT,
cutoff and account semantics without loading historical table rows through the
due-work index. Symbol-specific and unscoped reads retain their existing plans.
One read-only same-snapshot production comparison counted the same 1,865 shadow
episodes through both indexes: the old index took 1,092 ms; the covering index
took 475 ms cold and 40 ms after that comparison. These are query measurements,
not an end-to-end alert-latency claim.

Source-audit errors retain safe statement/operation labels and elapsed time
through the completed job receipt. Recovery UPDATE, source INSERT and an
unconfirmed COMMIT are distinguishable without persisting raw SQL, parameters
or exception text. A transient source-audit failure preserves the active ABox
and uses the existing durable retry path with a ten-second backoff. Permanent
storage failures remain blocked. No failed source audit authorizes native
publication or customer delivery.

The same classification also applies to storage errors after native inference,
including a lost COMMIT response while finalizing the current-state transition.
An unconfirmed write remains an error with no aligned publication authority;
the existing recovery journal and exact-source queue own the retry. Safe SQL
labels and phase survive job compaction. Permanent credentials/schema failures
are not retried. `test_projection_stages` exercises late transient/permanent
failures, pool exhaustion, suppressed follow-ups and the compact retry receipt.

Keep operational diagnostics bounded too. Two Codex-owned whole-history
`OCTET_LENGTH(payload_json)` aggregate probes were canceled after 975 and 916
seconds while production commits were waiting. Administrative read probes need
a finite server-side SELECT deadline and indexed, bounded identities; a client
socket timeout alone does not cancel server work. Test validation used a
temporary separate MySQL server so fixture DDL did not compete with production
or another development session. Its test-only durability setting is not a
production configuration change or a database crash-durability test.

## Bound shadow calibration payload reads (2026-11-10)

A read-only production profile reproduced the account-wide shadow-history
query exceeding its 4.5-second server deadline. The preceding completed worker
spent 32.117 seconds preparing performance inputs and could use the existing
subject-history fallback after the broad read failed. The native rule query
itself took 11.901 seconds in that execution; it was not the only bottleneck.

Shadow calibration now selects the same ordered, scoped outcome identities
before reading payloads in batches of at most 20 primary keys. Each referenced
episode body is read once even when several selected outcomes share it. All
phases use one read-only repeatable-read snapshot, preserving episode-owner
scope, orphan exclusion, cutoff, tie order, limit and original payload values.
An error in any batch propagates after rollback; partially read history is not
a successful result. No cache validity, qualification or alert rule changes.

The same account and historical cutoff completed a cold-history report in
5.152 seconds with the new reader, including decision history, evaluation and
fresh archive/coverage counts. This is a bounded component observation under
concurrent production load, not a controlled whole-pipeline speedup ratio.
A subsequent warm comparison in one database read snapshot returned identical
2,000 outcomes grouped into 1,062 episodes (digest
`cd68f4944e6ffab04cbc1858f50b38fcd35ee6e7a5b37eba083c81713d2bfc9e`).
The old and new reads took 3,098 and 3,047 ms respectively; this does not establish
a meaningful warm speedup. The batching bounds individual payload reads and
removes repeated episode transfer; full latency still needs live validation.
`test_prepared_outcome_inputs` compares exact raw join rows, including tied and
shared outcomes, orphan/future/foreign rows, misleading outcome metadata,
concurrent correction visibility and a failing later batch.

## Keep recovery available during automatic rotation preparation (2026-11-10)

A supervisor-owned blue-green rotation previously entered maintenance before
building its isolated candidate. A slow candidate build therefore blocked
operational recovery and code restarts for its entire duration, although the
active TypeDB server and workers were still serving. It now retains the
exclusive rotation lease during preparation and validation, and enters
supervisor maintenance only after a useful candidate passes storage preflight.
Cutover requires supervisor acknowledgement before stopping active workers.
A rejected candidate or missing acknowledgement preserves the active runtime.
Manual rotation and non-blue-green reset retain their existing maintenance
boundary. Cleanup ends only maintenance acquired by this operation.

During this incident, an automatic candidate still carried a 4 GB WAL trigger,
while the current owner settings required 12 GB. Its measured WAL was about
6.5 GB with about 119 GB free, and cutover had not started. The obsolete
candidate operation was interrupted through its process group and manager
cleanup; the active server PID, database binding and control version 222 were
preserved. This removes an unnecessary maintenance wait. It is not evidence
that source preparation, native execution or queue debt has disappeared.

## Owner-requested single-engine operation and retired-data deletion

The Nov 9 owner request explicitly asks to align the running version and delete
old-version data. The local `reasoning-engine consolidate` command is distinct
from ordinary promotion: it still requires a healthy selected candidate, five
fresh paired comparisons and every native/source/fact/rule correctness gate.
Only latency/queue SLO blockers may remain as recorded operational warnings.
It never changes the original readiness result to passing, waives native
execution failures, changes hypothesis qualification or relaxes send-time
evidence validation. Post-cutover live performance must be measured separately.
Explicit paired validation receives bounded operator execution priority rather
than a fabricated market review level. It retains its original source/queue
timestamps and hard zero-delivery contract; ordinary market priority is unchanged.

Successful consolidation aligns active/delivery/configured deployment and graph
bindings, clears the rollback/candidate pointer and retires the preceding
workers. `--purge-retired` enables bounded maintenance of retired-only execution
data. Actual deletion requires a new, non-validation, delivery-authorized native
result with aligned generations after the current control change. Each batch
locks/rechecks control ownership and preserves every selected deployment.

Retired jobs, their source-lineage copies, unused inference caches, disposable
subject/batch cases and their children are hard-deleted without writing another
archive copy. Current comparison proofs, published/AI memory case roots and
cases linked to hypothesis-observation candidates or decision-outcome generations
remain intact, alongside shared model outcomes, prices, portfolios and customer
delivery history.
The candidate-set lookup in hypothesis observations is indexed: otherwise the
locking deletion preflight repeatedly scans observation history for each case.
Selection failures name the table and roll back the bounded batch.
Completed retired releases retain a cleanup marker, so routine maintenance does
not rescan their protected historical cases. Graph ownership is still checked
separately, including already-cleaned releases. Key selection has no forced
primary-key ordering: the optimizer may use the narrow subject/ownership index
instead of reading wide historical payload rows to satisfy an irrelevant sort.
Discovery is nonlocking; only the discovered primary keys are locked and
rechecked in the same control-fenced transaction using READ COMMITTED. A new
publication between discovery and recheck protects its case. This avoids
locking every scanned historical case or observation during an empty scan.
Child deletion locks its exact parent case first, matching publication's case
fence. Protection predicates are then read separately, so anti-joins cannot
turn the bounded key lock back into a locking scan of protected history.
Old release IDs remain as small ownership/audit records; artifacts still needed
by retained canonical cases or current comparisons remain protected. Native
database deletion rechecks all current/experimental bindings under the control
lock and never deletes a shared store merely because an older release used it.
MySQL row deletion does not itself guarantee immediate file-size reduction.

The explicit `maintenance retired-reasoning --owner-request ...` command defaults
to preview. `--apply` deletes bounded batches; `--prune-graphs` additionally
removes eligible, unreferenced project-owned TypeDB databases. Future maintenance
remains opt-in through the persisted owner-requested purge policy.
Automatic maintenance removes MySQL execution rows only. Native database drops
use the explicit command during a maintenance window; a large database deletion
must not delay the next live TypeDB inference.

## Verify the operational notification path before reporting completion

A running worker, a pushed commit, or a healthy shadow deployment does not
complete an operational cutover. Confirm the active and delivery control pointers,
the persisted read-side graph binding, and the managed delivery worker all refer
to the promoted release. Verify a new, non-validation source request completes
native inference with aligned generations, the intended feature version, and
delivery authorization. Stop the former comparison worker when it no longer owns
an admitted candidate; leaving both versions running retains writer contention.

Use the normal promotion gates and fresh paired evidence. Expired comparison
records require new same-input comparisons; do not reset execution history or
increase thresholds to make a release appear ready. Historical queue recovery
warnings must remain visible even when the current queue has drained.

When a customer reports missing alerts, inspect the last successful relation
receipt, source ingestion, current delivery jobs, subject-case dispatch reasons,
and notification outbox separately. A completed inference archived for unchanged
meaning or an unqualified hypothesis is different from failed inference, an
expired send premise, or an unavailable transport. An authorized execution with
no newly eligible notice verifies the processing path, not customer delivery or
the accuracy of a trading signal. Report those outcomes separately.

## Bound short input preparation before operational cutover (2026-11-03)

Overnight candidate telemetry showed 127 successful executions and no shadow
delivery. Five frozen-input migration comparisons passed, but complete execution
P95 was 214.693 seconds. The separately measured prepared-writer wait P95 was
135.938 seconds; subtracting each run's own wait yielded an execution P95 of
130.544 seconds. These are diagnostic measurements, not replacement gates:
all original duration, queue and end-to-end promotion limits remain unchanged.

Writer contract v6 releases the physical writer during source preparation while
retaining the already-granted candidate turn for at most thirty seconds. An
independent timer drops that reservation even if the source reader is blocked.
Short reads can continue without waiting behind another complete delivery run;
long reads yield and retain the existing bounded prepared-input wait. Grace is
clamped to 0–30 seconds by `reasoningEngineV2InputPreparationGraceSeconds`.
Delivery priority, native exclusivity, control/claim/readiness checks and source
identity remain unchanged. A canceled timer cannot release a newer turn or an
active native writer. Errors and process exit still release all ownership.

The first v5 rollout showed that a 12.17-second source read crossed the original
10-second grace and waited behind another complete delivery turn. The 30-second
bound accommodates that measured read without an unbounded reservation. It is
not a minimum wait: an eight-second read continues at eight seconds. A blocked
reader still loses its turn on the independent timer. Promotion latency limits
are unchanged, and the v5 execution history is retained separately.

`test_graph_writer_guard` exercises the real timer and OS locks, bounded grace,
stale callbacks and cleanup. `test_rule_delivery_latency` covers both quick
preparation and the existing lease/control failure paths after grace expires.
Operational promotion requires a new release's actual executions and paired
comparisons under this scheduler; the earlier latency samples remain recorded.

Prepared candidate fairness (2026-11-02): a candidate releases both the physical
writer and its turn reservation during immutable source reads. If its completed
input has waited ten seconds, it reserves the next turn while the current writer
finishes. This prevents consecutive delivery turns from starving an already
leased validation batch. Claim, control, shutdown and cooldown checks still
apply; failure or process exit releases the reservation. Real-lock regressions
are in `test_graph_writer_guard` and `test_rule_delivery_latency`.
The same bounded turn reservation applies before claiming a ready candidate
job, so continuous delivery cannot prevent it from reaching preparation at all.
An empty queue or changed control binding cancels that reservation; immutable
source reads still release it completely.

Paired validation also captures the complete, secret-filtered factual runtime
context once. Its compressed receipt binds account, exact source snapshot,
source clock and subject set; both independent engines verify that receipt
instead of re-reading mutable outcome and research records several minutes
apart. Each engine still owns its feature calculator, native rules, graph store
and zero-delivery execution. Missing/tampered receipts fail before graph work.
Ordinary market jobs continue to read through their normal source ports.
Legacy portfolio-only receipts remain auditable and retain strict fact-parity
requirements; they are not relabelled as complete shared-input proofs.

## Preserve executed temporal input identity (2026-10-26)

A paired equity validation produced identical assembled and persisted facts,
but was correctly rejected because both temporal feature receipts were absent.
The graph assembly derived that small receipt from an optional replay packet;
when the packet exceeded its existing size limit, it also lost the identity of
the feature snapshot that scoring had actually consumed.

Assembly now carries the exact scoring result's small feature receipt directly.
Optional replay limits remain unchanged. A graph without an account-bound,
verified replay context is not cached or reused. Failed scoring cannot inherit
a previous feature identity, including through a subsequent cache hit. Complete
source fallback and manifest repair replace the receipt with the identity of
the graph actually used, or explicitly leave it absent when unavailable.

This changes audit provenance, not native investment predicates, source clocks,
immutable releases or comparison thresholds. Old incomplete comparisons remain
rejected; promotion requires new valid evidence. Packet-size, invalid-cache,
failed-scoring and fallback regressions exercise these boundaries without live
delivery. A live paired comparison is still required after deploying the fix.

## Yield delivery priority while retaining prepared input (2026-10-26)

The v4 turn reservation removed repeated candidate source reads but also blocked
delivery during those MySQL reads. Independent reasoning now fully releases a
candidate's writer and turn reservation before source preparation. If delivery
owns the writer when preparation finishes, the suspended engine call retains
exactly one prepared batch and waits without rebuilding it or opening a native
transaction. Delivery preserves its existing priority during its own source
reads. The server still has exactly one native writer.

The original attempt heartbeat remains active during this wait. The exact claim
token and current control binding are checked periodically and again after
writer acquisition; execution readiness is rechecked before TypeDB. Lease loss,
uncertain ownership, control changes, shutdown and server cooldown retain their
normal fail-closed behavior. Resident waiting is bounded by one configured lease
interval (600 seconds by default). Timeout or restart retries the durable
original source, without substituting a newer snapshot or refreshing its clock.
No global prepared-input cache or shared result between engines is introduced.

`preparedInputWriterWaitMs` records this wait separately from `inputAssemblyMs`.
It remains included in the complete execution duration and all existing
promotion limits; moving the wait outside a writer lease does not make it free.
This change only releases the source-read boundary. Already-running native
projection, persistence and inference still finish under their writer fence.
An unusable source returns its original preflight reason without waiting for a
writer, because it has no native work to execute.
Candidate bootstrap cost, initial queue admission, temporal comparison parity
and the 10-second complete-path target remain separate unresolved work.

Regressions in `test_rule_delivery_latency` prove that delivery can acquire the
actual OS writer during candidate preparation, that the exact prepared snapshot
is consumed once afterward, and that lease/control/readiness/shutdown changes
cannot enter native inference. Bounded timeout and cooldown cases also preserve
the original retry and single-writer contracts.

## Granted turns and reproducible native witnesses (2026-10-26)

The candidate could acquire the TypeDB writer, release it for immutable source
preparation, then lose its turn to delivery before inference. Its prepared input
was discarded and prepared again on the next retry. Writer contract v4 retains
an OS-backed background turn reservation across that preparation. A waiting
delivery worker reserves the next turn; newly arriving background workers still
yield to delivery. Normal completion, input/lease failure and process death
release the reservation. This removes repeated preparation after admission; it
does not remove the initial wait or make TypeDB transactions concurrent.

One failed comparison had identical logical ABox scope fingerprints but selected
different witnesses for `graph.security_line.coverage_gap.v1`: a stale ADR gap
versus a fresh ETF gap. Grounding ordered matches by physical assertion hashes,
which change across worlds/snapshots. Native engine v20 selects a usable witness
among the exact TypeDB matches, then orders ties by logical endpoint identity.
All-stale, missing-clock, future and explicitly unusable witnesses remain
unusable. Native predicates and source clocks are unchanged. A successor release
records the current native engine contract instead of inheriting its predecessor's
interpreter tag; historical failed comparisons remain immutable.

Replay packet serialization no longer deep-copies the complete history before
encoding or after decoding into a newly owned JSON tree. Canonical bytes,
compression, hashes, secret filtering, size/account checks and mutation isolation
are preserved. A fixed ETH source/context replay with graph caches disabled and
profiling enabled measured assembly at 3.450s before and 2.243s after; the logical
graph digest and all 51 entities/55 relations were identical. This is a limited
input-preparation measurement, not a production end-to-end latency claim or a
stock trading test. Live queue, TypeDB execution and notification latency still
need separate observation.

An unprofiled alternating three-run benchmark over the same 3,660,069-byte
context measured packet encode/decode medians of 0.4489s and 0.1846s. The full
packet, including compressed bytes and source clocks, was identical. The native
witness smoke passed both physical identity orders; all 96 existing current-flow
TypeQL checks also passed, with zero delivery and no operational graph writes.
V20 compiler snapshots differ only in the diagnostic engine-version profile;
query predicates, schema and static restoration fingerprints remain unchanged.

Regressions: `test_graph_writer_guard`, `test_rule_delivery_latency`,
`test_native_evidence_witness`, `test_runtime_packet_integrity`, and
`test_reasoning_engine_versions`. `native_evidence_witness_smoke.py` exercises
the actual TypeQL witness set in an isolated temporary database; the existing
`native_current_flow_smoke.py` checks source/clock/session/linked-phase gates.
The curated runner now acquires the existing test-schema lock before loading
fixtures. Direct AI storage fixtures use that same lock and the configured
managed test schema, including nested recovery checks. Concurrent local test
sessions must not delete one another's rows while validating a release.

## Indexed execution preparation and the acceptance boundary (2026-10-26)

The execution profiler found 5.29 million structural dependency comparisons in
one frozen initial projection. This happened while selecting affected rules,
before TypeDB evaluated their predicates. The planner now indexes exact,
colon-delimited ancestor/descendant keys and uses an inverse consumer index for
the transitive rule closure. Direct triggers, invalidation consumers, cycles,
per-symbol boundaries and shared dependencies retain the same semantics. An
index belongs to one plan; it cannot retain an old observation or rule release.

Native evidence normalization now visits only fields present in each evidence
row, preserving nested overrides, the allowed vocabulary and the complete
fingerprint validation. Persistence preparation builds node rows once and
derives the insertable subset while retaining external relation endpoints.
These are reductions in actual preparation work. They do not omit conditions,
skip persistence verification, move required work into an untracked background
task, or add another investment-rule evaluator.

The acceptance goal for a future realtime path is **P95 receipt-to-durable-decision
within 10 seconds**, including preparation, writer/queue wait and publication.
This is separate from notification transport and provider observation age.
The existing deployment health/promotion limits do not certify this goal.
Do not add separate stage percentiles to claim a complete-path percentile.
Cold rebuilds and warm incremental executions must be reported separately;
unchanged-source replays cannot stand in for new market observations.

Frozen replay compares the same source, runtime context, model releases and
RuleBox in independently seeded temporary TypeDB databases. Graph caches are
disabled; release seeding is outside the projection timer. Full input/topology,
scope/impact plans, rule/subject matches, native completion and generation
alignment must agree. Frozen context omits live history/source reads, queueing,
decision publication and notification transport, so this replay alone cannot
establish the 10-second goal or trading accuracy. The fixture has no stock
entry/exit decision. Temporary databases are deleted and no customer message is
sent. `test_reasoning_critical_path` additionally checks exhaustive dependency
equivalence, downstream/cyclic invalidation, boundary/value changes and external
endpoint persistence; it is included in `npm test`.

The unprofiled before/after replay against `0c498627e` measured:

| Projection | Before | After |
| --- | ---: | ---: |
| Initial complete projection | 107.284s | 93.054s |
| Next subject from the same frozen source | 20.817s | 15.589s |

All 30 complete-payload comparisons passed: source/material identity, native
planner topology, logical scopes, impact plan, incoming/persisted comparison
scope, request context, RuleBox identity, executed/matched counts, exact native
matches and the resulting InferenceBox collections. Both generations aligned.
The second projection contains no new physical fact rows; it measures switching
subjects on an already persisted source, not a fresh-price update. These are one
paired local run under normal worker load, not a statistically established P95.

**Decision: retain the verified preparation reduction, but do not accept it as
a solution to the 10-second realtime goal.** Even the reduced second projection
takes 15.589s before live queue/source reads and decision publication. Its native
rule-query stage is 2.497s, while ABox persistence is 3.497s, including 2.218s of
manifest/control writes, and the complete native inference path is 6.299s,
including those queries. These nested measurements must not be added together.
Query tuning alone cannot remove the remaining preparation/publication cost.

The next structural experiment must consume a versioned, subject-bounded fact
packet and an immutable release dependency plan without re-preparing the complete
manifest for every request. It must prove the same source, downstream-rule and
counter-evidence closure, then use native TypeQL and an atomic durable result.
The complete graph/audit projection can follow only through a durable outbox
with replayable proofs. This requires a new projection contract and full-path
comparison; the current change does not implement or activate that replacement.

## Bound discarded cache serialization and repeated assertion encoding (2026-10-25)

The r13 candidate's slow paired runs spent 11–15 seconds constructing an
optional persistent cache payload that was then rejected as `skipped-oversized`.
The cache serialized both complete graphs before checking its 8 MiB limit.
Serialization now counts the encoded UTF-8 row bytes across both graphs and the
frozen context packet, stopping when that lower bound exceeds the limit. The
complete graph used for TypeDB remains intact. Small cache entries retain their
exact wire payload, version, key, TTL and copy isolation. A final exact size
check includes envelope fields and punctuation before any database write.

Scope preparation also repeatedly encoded the same assertions in overlapping
field and kind/field dependency groups. Each immutable scope calculation now
reuses each row's exact spaced sorting string and compact digest string. The
array digest, duplicate multiplicity and ordering remain unchanged. Field-family
classification is reused only within a single build; subsequent builds recheck
the policy and all observed values. No market freshness or judgment is cached.

Three runs per revision on the same preserved full graph measured median
oversized-cache work of **7.767s before / 1.107s after**. Scope identity preparation
measured **9.698s before / 8.746s after**. All six identity runs produced the same
48,109,872-byte complete graph/manifest payload and SHA-256 digest. This is a
component comparison, not an end-to-end latency or trading-accuracy claim.
Local workers were running during measurement; no production state or customer
notification was written by these benchmarks. The real paired worker comparison
and existing promotion gates remain required for activation.

`test_projection_computation_parity` verifies overlapping/duplicate assertion
digests, changed policy/value isolation, bounded UTF-8 serialization, a shared
two-graph/context budget, the final envelope check, no writes or partial cache
entries on rejection, and exact small-cache persistence/readback.

## Reduce graph rebuild and quality-record computation (2026-10-25)

Profiling a frozen operational source found repeated JSON hashing, field-name
normalization and research-event parsing during complete graph construction.
Quality recording also rendered the complete RuleBox/InferenceBox/AI presentation
only to read its constant prompt version. Validation scanned every entity twice
for each relation endpoint.

Field-name normalization now uses bounded 4,096-entry vocabulary caches; policy
membership and observed values are always evaluated anew. Semantic groups that
contain the same immutable assertion objects share their digest only during one
scope calculation. The exact spaced-JSON sort, compact-JSON hash, duplicate
multiplicity and persisted scope identities remain unchanged. Overlapping temporal
windows parse each exact research source once per subject build. No market value,
outcome, judgement or parsed research result is cached between source builds.

Quality records read the existing prompt-version constant directly and retain
the complete validation report. Endpoint validation builds one entity lookup,
preserving first-match behavior even for duplicate IDs and all missing/wrong-type
endpoint errors. Quality recording remains synchronous and auditable; this does
not move required records into an unprotected background thread.

The complete-source repair remains mandatory when a retained relation's endpoint
disappears from a partial source. Avoiding that rebuild requires a separately
proven completeness/deletion contract. This change reduces the cost of that
rebuild without granting partial evidence deletion authority or bypassing native
rules, freshness, lease, generation or delivery checks. Shared-world preparation,
native writes and waiting for another execution remain separate latency sources.

`test_projection_computation_parity` covers exact persisted digests, local cache
lifetime, bounded vocabulary caches, live policy membership, quality output,
duplicate/missing endpoint validation and overlapping research windows. Existing
fact-slot, ABox lifecycle, preflight and logical-input regressions also apply.
Historical measurements use the same frozen source, runtime context and release
artifact against commit `361ff8206`, with graph caches disabled. They do not
replay current market data into old source clocks or send investment alerts.

The frozen source at `2026-10-24T08:05:20.480934Z` produced 4,887 entities and
9,939 relations. Six fresh-process constructions (three per revision) produced
exactly equal complete graph and persistence payloads. Local median construction
time fell from **24.121s to 19.489s** (19.2%). Six quality calculations per revision
produced exactly equal records, including sample IDs and validation issues;
median calculation fell from **6.398s to 0.197s**. These measurements exclude
native execution, database writes, queue waits and notification transport; they
are component measurements on one captured source, not an end-to-end SLO.

Both revisions also replayed that source through actual TypeDB in separate
temporary databases restored from the same release artifact. Both completed
native inference with aligned generations and the same source manifest, five
executed native rules and three portfolio rule/subject matches. All five subject
input/evidence maps and the complete quality records matched exactly; MarketWorld
and KnowledgeWorld material fingerprints also matched. Complete native match
payloads and both shared-world payloads were exactly equal. This includes shared-world
preparation/serialization and quality calculation, using recording sinks instead
of operational MySQL writes or notifications. Both temporary databases were
deleted. Native runs overlapped regression checks/local workers, so their elapsed
times are audit data, not a controlled latency comparison. This source has no
stock entry/exit match and establishes computational parity, not trading accuracy.

## Share execution for complete sibling source shards (2026-10-24)

The queue and runner can execute complete sibling shards from one verified
monitor event together. Previously, the compatibility key included the exact
symbol list, so two subjects from the same source repeated account preparation,
graph construction and the TypeDB publication pipeline. The second subject also
waited for the entire first execution. This change removes that repeated work
within one execution; it does not cache mutable performance or outcome history
across source snapshots.

Eligibility requires the same parent event, account, immutable snapshot and
source clock, a ready fact-change contract, complete captured source facts, and
matching remaining payload fields. Validation, reconciliation, coalesced,
non-fungible and governance/research requests keep their existing boundary.
Different source facts and per-symbol dependencies/revisions remain in the
combined request. Native symbol limits and the 1,200-fact request limit apply
before jobs are leased and again before execution. Duplicate symbols, shard
indices or fact identities are kept separate; facts are never truncated to make
a batch fit. Unknown payload differences also prevent sharing.

Every source keeps its durable job, lineage, claim token and completion result.
A subject absent from native coverage cannot be completed by another subject's
result. Writer ownership, control/release checks, native generation activation,
per-subject decisions, freshness and notification eligibility stay authoritative.
There is still one TypeDB writer. The result's `execution_batch` records whether
source preparation was shared and how many jobs/subjects were included. This can
increase the first subject's wait within a pair, so acceptance must compare the
whole source-to-completion path as well as individual durations.

Sharding now also updates same-source `verifiedSourceSnapshots` aliases with
the shard's actual source-fact counts. Otherwise durable ingress could restore
the parent's count over the corrected primary boundary. Explicitly incomplete
aliases and other account/source identities are preserved, and an absent legacy
alias is not introduced.

`test_reasoning_sibling_batch` covers exact request lineage and dependencies,
boundary exclusions, fact/symbol limits, single preparation, isolated real-MySQL
claims, untouched overflow jobs, partial subject coverage and writer release.
Historical native replay uses task-owned temporary TypeDB databases and sends no
investment notifications. Runtime observations must distinguish queue removal
from native processing time and from a successful external transport receipt.

A historical same-source pair was replayed into two independent temporary
TypeDB databases, each restored from the same frozen release artifact. Serial
projection took 142.933s in total (122.368s initial construction + 20.565s second
subject); combined projection took 116.940s. Both modes completed native
execution and generation alignment. The same three portfolio rule/subject
matches were preserved, as were ten exact comparisons of the two subjects'
source identities, properties, relation kinds and evidence. This fixture has no
stock entry/exit match; `native_strategy_smoke.py` separately checks positive,
incomplete and stale stock strategy subjects together and individually. The
historical timing includes initial ABox construction but excludes release
seeding, live source/history reads and notification transport. It is one local
replay under concurrent worker load, not a steady-state or tail-latency SLO.

## Reuse transaction preparation and exact source packets (2026-10-24)

The monitor now serializes each final account state once for the current row,
historical row and canonical ingress comparison. Sorted-key normalization remains
mandatory, including corporate-action maps whose insertion order previously
created false deltas. The value is scoped to the current transaction and discarded
after the account's ingress comparison. The already prepared previous-state
projection in the immutable source packet is also reused for scoped input rows.
Current/history/source/input/mailbox writes retain their SQL, order and shared
commit/rollback boundary; mutable outcome and performance history is still read
independently by the reasoning worker.

Each source repository has a cache of serialized immutable packets, bounded to
four entries and 64 MiB of retained string storage. It rechecks the durable row's
existence and fingerprint on every hit. Deleted sources return missing, changed
fingerprints reload payload and fingerprint together, and DB failures do not
grant cached authority. Different repository instances never share this cache.
Each subject decodes its own object, avoiding another full deep copy after JSON
decoding. Rehydrated account metadata is already isolated and needs only a
top-level copy for replay labels. Source timestamps, settings, target selection,
freshness rules and release identities are unchanged; no cross-subject decision
or mutable outcome is cached here.

A frozen operational current/previous pair (15.02 MB current JSON, 10.55 MB source
packet) was compared against `ff4aaac36` four times in alternating order. All SQL
strings/parameters, normalized state and ingress payloads were exactly equal.
Local median preparation, including the unchanged ingress gate, fell from
9.193s to 7.744s. This used a recording DB port and excludes database writes.
A separate read-only real-MySQL comparison of the same immutable packet returned
identical data in four reads: median read/decoding/isolation time was 0.589s before
and 0.175s after. Full-payload reads decreased from four to one, with three fresh
fingerprint checks. These are component measurements on one historical pair,
not full native-inference replay, a trading-accuracy test, or an end-to-end SLO.
The complete rehydrated account snapshot, including replay metadata, also matched
the original reader exactly in a separate real-MySQL read-only comparison.
Native execution and waiting for the previous subject still need their own
operating measurements.

`test_reasoning_source_preparation` covers byte-for-byte persistence/delta parity,
previous/future/missing baselines, caller and repository isolation, source repair,
deletion, malformed data and DB failures, LRU/byte budgets, the actual live reader
constructor, and real MySQL rollback of source plus failed ingress. The existing
replay, writer, projection and runtime-wiring suites remain applicable. Benchmarks
use private temporary captures; no account data or fabricated investment alert is
committed or sent.

## Bounded delivery bursts and optional cache storage (2026-10-24)

The managed delivery/active V2 worker now immediately checks its next turn after
a completed, non-retryable job when the existing `next_lane` query finds work
whose source boundary and availability time permit a claim. At most three
successful turns run consecutively before the normal polling sleep. The writer
is released between every turn; candidate/configured workers, idle/failed turns,
writer backoff and an unavailable queue probe retain normal polling. This removes
the fixed five-second sleep between the first three ready delivery turns without
making candidate writers wait behind an unbounded drain. The advisory probe
cannot claim a job or bypass deployment, lease, source or native execution checks.

Only the managed worker serving the current delivery deployment omits the optional
durable graph-assembly cache port. It does not change projection settings, source
keys, frozen releases, the process-memory cache or authoritative TypeDB writes.
Candidate, explicitly configured/replay and other non-delivery builders retain
the existing durable cache. A cold live process rebuilds its graph from the same
authoritative sources instead of reading a saved assembly copy. The previous
eight completed jobs had no graph-cache hits and spent 0.87–2.83 seconds storing
these optional copies; this is a removable component, not an end-to-end guarantee.

`test_rule_delivery_latency` covers real local writer locks across seven bounded
turns, retirement, due-work/probe failures, retry/backoff isolation, managed role
wiring, exact graph/context equality with and without the optional port, memory
reuse, caller mutation, changed source clocks and cold replay from durable cache.
`test_independent_reasoning_engine`, `test_graph_writer_guard`,
`test_projection_input_ownership` and `test_runtime_composition` retain the wider
execution/replay contracts. No investment alert is fabricated to measure latency.

## Rule delivery preparation and wakeup (2026-10-24)

Six recent delivery jobs showed 0.7–77.4 seconds in the queue, 5.4–17.6
seconds in runtime-context preparation, 5.6–11.7 seconds in ABox persistence
and 3.5–7.6 seconds in native inference. These components overlap; they must
not be added to graph-build totals or presented as end-to-end delivery time.

Shadow performance history now limits the same ordered, account/symbol/cutoff
identities before reading large episode/outcome JSON. A read-only repeatable-read
comparison of 1,102 shadow episodes preserved every returned value and order:
the old query took 1.42/1.46 seconds and the revised query 1.22/1.24 seconds.
No historical observations, qualification criteria or source clocks are omitted.

Pure performance evaluation selects independent observations once per metric
slice. A bounded process-local cache reuses a report only after the full
authoritative episode read produces an identical key, including repairs,
qualification receipts, ordering, account, cutoff-visible contents and the
minimum-sample setting. Archive counts and coverage are still read anew. Cached
reports are copied, never exposed as shared mutable state. A frozen 1,761-episode
replay produced exactly equal reports: original calculation 1.81 seconds,
revised calculation 1.31 seconds, first cached evaluation 1.61 seconds and an
identical-input hit 0.32 seconds. These are local component benchmarks, not a
promise that later market snapshots will hit the cache.

The independent runner retains its existing writer fence when claiming jobs,
then releases the TypeDB writer only for immutable MySQL source assembly.
Delivery retains its existing priority reservation during this read, so candidate
or maintenance work cannot overtake it. A candidate's preparation can yield to
live delivery, and the normal turn exit releases both reservations and ownership.
Before graph preparation it reacquires the writer, verifies the exact durable
claim tokens, rechecks control deployment and execution readiness. Busy writers
defer the original source; lost or unverifiable claims cannot reach inference.
Source-read failures leave the writer released. Graph-dependent runtime context,
effectful outcome observation, ABox publication and native inference remain in
the writer boundary. This does not add parallel native writers or change frozen
release identity. Small scoped ABox patches now use the existing bounded union
delete, reducing round trips inside the same atomic activation transaction.

Direct notification enqueue emits a local wake hint only after its transaction
commits. The existing notification worker checks it at most one second apart,
including hints emitted during delivery. The hint contains no account or message
data and cannot authorize a send. Missing hints fall back to ordinary polling;
transaction-bound producers without a post-commit hook also retain polling.
Deduplication, leases, cadence, send-time freshness and successful-receipt rules
are unchanged. An already busy worker and external transport can still delay
delivery. No synthetic investment alert is sent to measure this change.

Regressions: `test_rule_delivery_latency`, `test_abox_persistence`,
`test_independent_reasoning_engine`, `test_graph_writer_guard` and
`test_rule_notification_repair`. Tests exercise cross-process wake hints,
rollback, real MySQL history selection and loss of writer/claim/control authority.
Steady-state latency still requires observation from source time through the
successful transport receipt; these changes alone do not establish a 60-second
delivery guarantee.

## Indexed outcome recovery reads (2026-10-23)

Recent delivery traces spent a median 12.6 seconds preparing runtime context
and 56.2 seconds in projection/inference. Outcome observation queried pending
targets twice per subject: baseline collection includes future targets, then
due-outcome collection applies the original observation cutoff. Both reads
repeatedly examined completed shadow outcomes to find legacy data gaps.

The existing MySQL schema tuning now adds an indexed, virtual
`recovery_candidate` field to decision and shadow outcomes. It computes the
exact existing data-gap and automatic-retry-stop predicate from the authoritative
JSON; legacy rows and repairs update it atomically. No history backfill, extra
worker, TTL cache or qualification rule is introduced.

The reader selects pending and recoverable target identities in disjoint,
bounded branches before loading their payloads. Recovery starts at the new
outcome index and joins targets by outcome identity. Each branch retains its
earliest N, then the original order and limit choose the final N. The fifteen
minute retry age, `nextRetryAt`, account scope, future-target mode, missing
outcomes and legacy observed gaps retain their previous meaning. Decision
episode orphan exclusion occurs before either branch's limit.

A read-only, repeatable-read comparison at source cutoff
`2026-10-23T06:40:09.796740Z` ran the original and revised readers twice in
alternating order against the same stored data:

| Read | Original | Indexed | Exact returned rows |
| --- | ---: | ---: | ---: |
| Due outcome targets | 2.486–3.393 s | 0.016–0.030 s | 6, identical |
| Baseline collection targets | 2.221–2.229 s | 0.047–0.065 s | 200, identical |

These measurements cover two input queries, not total alert latency. Native
TypeDB persistence/inference, other history reads, queue debt and dispatch
revalidation retain their own costs. The frozen subject/snapshot batch boundary,
investment rules, source freshness and receipt cooldowns are unchanged.

`test_outcome_recovery_reads` exercises both outcome stores on isolated MySQL:
exact pre-change selection parity, bounded interleaving, source cutoffs, retry
backoff/stops, legacy gaps, other accounts, orphan episodes, generated-index
repair/rollback and native index plans. An attempted compact shadow-history
projection was slower in the measured workload and is not part of this change.

## Reuse exact performance observations within one calculation (2026-10-19)

The account performance calculation previously reconstructed the same outcome
observations for both action and insight reports, including claim parsing and
fingerprinting. It now builds those observations once per calculation and
computes each episode's claim identity once before visiting its outcomes.
There is no cross-request cache, changed cutoff, reduced history or altered
qualification policy. Outcome observation still commits before history and
performance reads; those dependent stages are not run concurrently.

A read-only replay of 1,728 frozen operational episodes returned exactly the same
complete report: calculation time was 2.748s before and 1.513s after. This measures
calculation only. Input assembly, TypeDB persistence/execution, queue waiting and
transport latency remain separate operating measurements.

## Current-state queue and conditional history reads (2026-10-19)

Unclaimed, supersedable price and portfolio deltas from a verified complete
monitor packet share one latest-state slot for the same account and symbols.
The existing coalescer retains both events' fact families, dependency keys and
durable source lineage while selecting the newest verified immutable snapshot.
Research, disclosures, non-fungible events, validation pairs and incomplete
source packets keep their existing separate lanes. Processing leases and
completed inputs are never rebound. Backlog migration retains the earliest
queue-entry clock instead of resetting measured waiting time.

The performance history reader obtains the large original episode payload
through a conditional second join only when a compact input is absent, stale,
wrong-version or missing an individual field. The original source and compact
version still share one SQL read view. This avoids off-page audit reads for
complete compact inputs without removing history or changing qualification.

A read-only comparison at `2026-10-19T04:31:21.810005Z` returned exactly the same
659 episodes from one consistent snapshot: the original reader took 2.547s
and the revised reader 0.728s. This is one component measurement, not a claim
that total queue latency meets its SLO. Native execution, persistence and
dispatch expiry continue to be measured and validated separately.

## Measured Bottlenecks

The realtime path was repeatedly extracting hypothesis contracts from large
decision audit documents before TypeDB ran. In a local account profile,
`performance_episodes` took 10.149 seconds while evaluating the returned
performance metrics took only 0.204 seconds. Shadow history took 0.087 seconds;
the decision-history SQL alone took 8.480 seconds. Moving the metric calculation
to another worker would not directly address that expensive read.

A separate cold-start trace rebuilt its source twice: a partial assembly took
26.416 seconds and the subsequent required full assembly took 55.055 seconds.
The cold request took 178.740 seconds overall. These are observations, not a
latency guarantee or a benchmark of every account and market condition.

## Compact Calibration Inputs

`outcomes` owns the disposable `investment_decision_calibration_inputs` read
model. It has one row per decision episode:

- `episode_id`: original decision identity and primary key.
- `source_updated_at`: exact original row version.
- `format_version`: projection contract version.
- `hypotheses_json`: ordered hypothesis IDs and their original claim contracts.

The original decision, outcome, evidence and audit documents remain authoritative.
No article bodies, credentials, full decision facts or generated narrative are
copied into this table. Hypothesis order and duplicate-ID first-match behavior
are retained.

Decision creation, outcome updates and legacy qualification repair update the
compact row in the same transaction as the original episode. A write failure
rolls back both. The performance reader uses the compact row only when its source
version and format match. Missing or stale rows fall back to the original JSON,
so deployment and repair do not hide historical observations or reset a model's
qualification. There is no TTL cache, delayed aggregate or relaxed as-of cutoff.

The existing low-priority MySQL maintenance worker repairs at most 25 rows per
pass by default, with an explicit maximum of 100. Its candidate scan does not
lock the whole history. It locks only each selected primary key with
`FOR UPDATE SKIP LOCKED`, re-reads the source under that lock, and skips busy
decisions. Bounded orphan cleanup removes only compact rows whose originals no
longer exist. The table is reconstructible and does not accumulate generations.

## Cold Source Preflight

After acquiring the existing projection lease, source assembly reads the active
manifest once. A missing, incomplete, old-version or migration-requiring manifest
selects full input immediately. A ready manifest can still use targeted input.
The later detailed patch checks and full-source fallback remain in place;
preflight does not bypass publication validation or expand investment authority.

TypeDB remains the sole investment-action authority. Account/world/release
identity, frozen input timestamps, source lineage, notification admission,
cooldown and shadow delivery isolation are unchanged.

## Verification

On 2026-09-14, a repeatable-read transaction compared the previous reader with
the compact reader at the same cutoff (`2026-09-14T00:00:00Z`):

| Measurement | Previous | Compact |
| --- | ---: | ---: |
| History read | 8.065 seconds | 0.370 seconds |
| Returned episodes | 751 | 751 |
| Exact episode equality | Yes | Yes |
| Exact computed performance equality | Yes | Yes |

This is about a 95% reduction in that history-read component, not in total
TypeDB, AI or notification latency. The existing 3,266 decision rows were
backfilled in bounded batches without deleting source history or sending an
investment alert. New worker receipts are verified separately during handoff.

Regression tests cover exact SQL/raw fallback parity, source and format changes,
future/account exclusion, same-transaction rollback, locked-row repair and orphan
cleanup (`test_decision_calibration_inputs`). Source preflight tests cover cold,
warm, explicit fresh, incomplete and incompatible manifests, full target sets and
the final safety fallback (`test_projection_input_preflight`). Structural
governance records exact reviewed implementation hashes rather than disabling
baseline checks.

Remaining latency must be measured by stage: source assembly, TypeDB persistence,
native inference, AI processing and delivery are distinct. Further optimization
must preserve exact evidence and outcome qualification, rather than removing
waiting controls or generating messages without investment evidence.

## Writer Contention and Current-State Queue Maintenance

The independent worker maintains ingress, expired observations, comparisons and
dead leases before acquiring the physical TypeDB writer. These MySQL operations
continue during writer contention, at most once per existing heartbeat interval.
Job claims and graph execution still require the single server-wide writer lock;
the control binding is rechecked immediately before claiming. Shared-world
projection and maintenance take a separate lease after the inference turn.
Every completed watch turn also yields for its configured polling interval.
Previously a successful delivery turn could immediately reclaim the writer while
the candidate slept, starving candidate validation even with no execution errors.

Replaceable observation expiry uses both queue age and the current immutable
source timestamp. A mailbox that has waited a long time but now contains fresh
coalesced facts is retained. Shards use the existing per-symbol work-class
contract, so an unrelated company's research cannot protect an obsolete quote.
Mixed evidence, disclosures and research remain durable. Queue health exposes
`oldestPendingSourceAt`, `oldestPendingSourceAgeSeconds` and missing source clocks
separately from the original queue debt; no timestamps or latency gates are reset.

Health queries exclude request packets and successful terminal-result bodies.
Completed execution metrics and failed result diagnostics remain exact, preserving
promotion counts, latency percentiles, failure resolution and source lineage.
These operational changes do not promote a candidate or authorize its delivery.

A read-only comparison on 2026-10-16 used one transaction and the same clock:
all returned health metrics matched. The active deployment's returned row bytes
fell from 98,054,187 to 7,919,754, and the candidate's from 7,956,191 to 1,434,251.
The measured active read took 0.879 versus 0.320 seconds. This reduces health-read
cost and memory; it is not evidence that total inference latency meets its SLO.

Receipt cooldown lookup was another live bottleneck: candidate construction
repeatedly took about 30 seconds, while the original JSON-scanning SELECT was
still executing on MySQL after 52 seconds. The V2 cadence reader now passes
the actual event account/symbol pairs to the receipt store. The store uses the
existing subject indexes, joins delivered receipts before inspecting JSON and
keeps the opaque cadence-key comparison plus maximum receipt completion clock.
The server execution deadline matches the existing MySQL connection timeout,
so a timed-out client does not leave an indefinitely running read behind.
Legacy readers and unscoped events retain their compatible lookup path.

A same-transaction, read-only probe of 19 delivered jobs (90,249,873 source
payload bytes) returned the exact original receipt clock in 4.782 seconds.
This measures the scoped receipt query, not the full candidate-build stage.
Regression coverage includes account IDs and opaque keys containing colons,
failed receipts, other-account/subject traffic and legacy reader compatibility.

## Valuation Audit Churn and Comparison Inputs (2026-10-18)

Two actual immutable NVDA snapshots four minutes apart had identical DCF
values and release decisions after the existing clock/identity normalization.
Their only remaining delta was `modelRelease.audit.auditId`, regenerated as a
`driver-dcf-release-audit:` identity. V7 verified-monitor admission removes
only that recognized identity at that exact nested path from its comparison
projection. The full source and audit remain unchanged. Numerical inputs,
assumptions, approval decisions, release contents and other audit identities
still request native reasoning. This removes redundant work; it is not a new
market-hours gate, a notification quota or a change to investment thresholds.

Independent comparison input V5 additionally requires verified incoming and
persisted semantic ABox manifests. The durable compact projection retains the
original manifests, counts and fingerprints. A matching event/source/temporal
clock cannot stand in for equal assembled facts. Invalid, different or missing
manifests are recorded as input exclusions, never as successful comparisons.
Old V4 receipts remain in history; their missing proofs are not reconstructed
from today's graph or counted toward V5 promotion. Exclusion receipts use their
own contract identity so old incomparable pairs cannot starve later comparisons.
Release fingerprints, validation-start clocks and latency requirements remain
unchanged.

Post-restart native runs retained valid ABox proofs, but two runs for the same
verified subject snapshot used different joint subject batches. Their complete
temporal and ABox footprints were not equal, so V5 rejected the comparison.
Paired validation still needs demonstrably identical assembled inputs; this
revision does not waive that requirement or promote the management candidate.

Decision comparison now includes native management-response codes, objectives,
bound numerical facts, release conditions and adjustment scenarios, while
excluding graph-local decision IDs. Rules used by the frozen judgment also
participate in comparison, including context rules that supplied its conditions.
Differences expose the exact changed decision fields. A declared management
upgrade is visible as a difference and still requires review; it is never
automatically accepted merely because both market actions are `NO_ACTION`.

Operational delivery diagnostics reuse existing status reads, adding no history
scan. CLI and the operations reasoning view distinguish processing delays,
source waiting, candidate rules not yet serving customers, the last scoped
analysis with no alert candidate, and recorded admission outcomes. Unknown
candidate counts remain unknown. Unavailable queue reads are never reported as
an empty queue. Queue health and admission do not prove a
successful customer receipt or an absence of market opportunities.

## Logical input proof and reproducible subject batches (2026-10-18)

A later exact single-subject pair had identical incoming ABox and temporal
inputs. Its persisted link hashes still differed because each isolated database
had independently rebound copy-on-write endpoint generations. V6 comparison
now requires `target-scope-logical-input-v2`: each original logical fragment's
complete `baseFingerprint`, its dependency IDs, and the transitive dependency
closure. Physical storage generations remain untouched and auditable. A changed
value, logical relation or dependency still changes the proof; missing fragments
or legacy receipts cannot establish completeness. Proofs are captured by each
new execution, never backfilled from today's graph.

Queue and runner batch compatibility now include the exact subject bundle.
The same verified snapshot can no longer combine NVDA with different unrelated
subjects depending on which worker reaches the mailbox first. Point-in-time
source and temporal equality checks remain mandatory. New release registration
binds the actual registering runtime revision and comparison contracts while
preserving the authored rules; existing releases and validation clocks are not
rewritten. This is required before independently validating and promoting the
management-rule upgrade.

Three actual immutable PLTR requests carried only `marketObservationFollowup`.
A source replay reproduced a raw-delivery candidate even though its quote was
identical to the pending reasoning anchor. Smart delivery deferred that raw
candidate, but the monitor still scheduled its TypeDB follow-up. Raw delivery
and reasoning now carry separate admission flags; new smart movement transitions
explicitly retain follow-up. Review also found that an inherited cycle-local
candidate list could survive an empty detection pass. Detection now replaces
that list, including its empty state. Durable pending anchors, queued source
events, completion receipts and meaningful new observations remain intact. No
price threshold, news/filing admission or investment rule is changed.

`python_service/service.py reasoning-engine validate-current --symbols NVDA --limit 1`
requests a bounded independent pair from an already durable source snapshot.
Its event and both queue jobs are recorded atomically against the selected
delivery/candidate pair. Repeating the same subject/snapshot/pair is idempotent.
The request is non-coalescible, retains the original observation clock, and uses
normal native execution and exact input proof checks. It does not manufacture
a new quote or bypass a missing source/temporal/ABox dependency.

Comparison-only sources are fenced from both transport and AI even on the
delivery deployment. They cannot advance pending production quote anchors,
including completion-repair fallback reads. The existing queues retain actual
wait/execution times; a requested pair is not a passing comparison. Request one
pair at a time so validation does not flood customer work or obscure queue SLOs.

The isolated real-MySQL load rehearsal also exposed error 1213 during an
outcome save. That complete idempotent transaction now uses the existing
bounded deadlock policy. A real rollback rehearsal injects the failure after
the outcome insert, proves the retry leaves exactly one observation, and keeps
the original observation clock. Other errors and ambiguous commit outcomes
are not retried. Historical execution failures are retained; a genuinely new
runtime release receives its own immutable validation cohort.

The first rollout exposed a separate startup defect when a new deployment reused
an already verified static graph. Its authored manifest matched, so restoration
was correctly skipped, but startup then compared the native rule hash with an
empty expected fingerprint. Initial binding now captures the existing executable
readback, and the unchanged immutable preflight verifies it along with the TBox.
Missing or empty readbacks still fail closed; active and already-frozen releases
keep their recorded expected hashes. Reuse does not rewrite the authored artifact
or reseed the database.

The candidate control pointer and the explicitly configured candidate worker are
separate controls. After registration, bind `reasoningEngineV2DeploymentId`,
`reasoningEngineCandidateDeploymentId` and `reasoningEngineCandidateReleaseId`
to that candidate through the runtime settings store and reload the managed
supervisor. Check the worker's actual frozen release and warmed status before
requesting comparisons. A registered deployment alone does not prove that a
worker is consuming its queue.

V4 comparison keeps raw management differences and records a separate
`management-rule-migration-review-v1` receipt. It requires a content-addressed
declaration in the candidate artifact naming the exact baseline artifact,
original/updated rule hashes and expected response codes. Only additive
`management_response` fields in non-predictive guardrail rules qualify. Existing
conditions, action envelopes, derivations, claim meaning and every other rule
must remain unchanged; legacy non-predictive observation defaults are normalized
explicitly. Native response objectives, observed/target values and release
conditions must bind to the frozen authored contract and its numerical facts.

Review rechecks captured V6 inputs and compares all non-management decisions
again. Missing input, delivery leakage, changed market judgments or unverified
bindings remain blocking. The original comparison status and differences are
retained; readiness counts only fingerprint-bound explained policy differences
separately. Altered receipts and duplicate execution representations cannot use
one review to clear another raw failure. Matching `NO_ACTION` labels alone never
qualify a migration, and historical failures or validation clocks are unchanged.

The first r5 paired run exposed a remaining causal-input mismatch. Its complete
incoming and temporal manifests were identical, but native persisted macro,
portfolio and subject exposure fragments still differed. Narrow event routing
had correctly retained each database's prior shared context; matching incoming
facts alone therefore could not establish equivalent native inputs. The actual
comparison was recorded as ineligible and is retained.

Paired validation now declares `paired-complete-dependencies-v1` in its immutable
source purpose. A verified complete snapshot prepares full factual dependencies
before the normal target/shared manifest merge. It does not claim the narrow
field ownership of a new market event. Decision memory, statistical computation
and native rule targets remain restricted to the requested subject. Regular
events keep their existing field ownership and partial-input path. Durable event
compaction and request/audit context retain this purpose; mixed/ordinary or
unverified requests cannot enable it. Captured incoming **and actual persisted**
V6 scope proofs remain mandatory. This is a new executable input contract, not a
backfill of missing proofs, a rewritten old receipt or a reset validation clock.

The first complete-dependency native pair had equal incoming, temporal and
persisted inputs. Its migration review then exposed an encoding mismatch:
the immutable registry hashes canonical ASCII-escaped JSON, whereas the reviewer
had hashed unescaped Korean labels. Artifact verification now uses the registry's
existing public fingerprint contract. Raw rule and comparison fingerprints keep
their own contracts. Unicode fixtures reject both the wrong encoding contract
and modified frozen content. Historical rejected receipts remain unchanged;
the corrected executable receives a new release and fresh independent evidence.

The complete raw source still has single-subject computed evidence. Two actual
consecutive subjects fell back to a whole-manifest rewrite because unrelated
computed scopes were absent. Paired validation now retains the ordinary
incremental manifest purpose: omission is not a deletion event. Supplied shared
and target dependencies are refreshed from the complete snapshot, while unrelated
computed results retain their verified generations. Explicit full reconciliation
and ordinary source-deletion contracts remain unchanged. Regression coverage
reproduces the removed shared-link fallback, preserves the unrelated model and
quote, and verifies refreshed account, macro and requested-price fragments.

### Portfolio cutoff and complete subject omission (2026-10-20)

The composition candidate comparison exposed two further input differences:
portfolio risk rows were selected at each worker's execution time, and the
active graph retained six old subject evidence/valuation scopes absent from the
candidate. Matching market snapshots and temporal windows did not prove matching
native inputs. The failed paired receipts remain in the audit.

`paired-frozen-portfolio-dependencies-v2` captures the portfolio lifecycle at
request time with the exact market cutoff. Portfolio reads bound both observation
and last-write clocks: a mutable current row updated later is omitted because
the store has no historical revision of its previous contents. The secret-free
compressed receipt binds account, source snapshot, cutoff and content hash.
Durable ingress, batching, request compaction and graph assembly preserve and
verify it. Different receipts cannot share a batch, and missing or altered
receipts fail before graph writes. Repeated requests with identical contents
remain idempotent; a changed portfolio receipt is a different input. Independent
time-series reads and model execution are retained.

A verified paired source now declares `complete-target-snapshot`. The complete
raw source and the requested subject's computed evidence give absent **target**
scopes deletion meaning. This is not authority to delete omitted shared or
unrelated subject computations. The existing dependency checks block retirement
while retained references remain; partial input cannot claim this mode. Ordinary
incremental market events retain their existing omission semantics. Incoming and
persisted logical scope fingerprints must still match across deployments.
Regression coverage: `test_paired_portfolio_input`, `test_reasoning_logical_inputs`
and `test_projection_input_preflight`, including real isolated MySQL cutoff reads.

## Decision memory and host admission (2026-10-30)

The Nov 9 restart investigation found that `prepare_v2_launch`, introduced by
the composition split, called the default diagnostic initialization again.
Both delivery and candidate workers timed out reading terminal job history
before reaching their claim loops. The launch phase now explicitly requests
`include_diagnostics=False`, just as the outer CLI does. The launch regression
test makes historical diagnostics unavailable and verifies that the frozen
deployment's graph, feature and time-series bindings still reach execution.
Status, comparison and promotion continue to read their complete evidence;
this fix does not waive a failed execution or reset a validation window.

The same investigation found subject-case reads scanning roughly 27,000 rows
and sorting large frozen payloads. Account history, expired READY work and
deployment diagnostics now have indexes matching their equality filters and
requested time/ID ordering. The deployment index retains `created_at` for the
existing cutoff filter. These are non-unique physical indexes: the predicates,
limits, stored facts, source clocks and native lineage are unchanged. A real
MySQL regression installs them twice and verifies all case rows, account scope,
cutoff filtering and timestamp-tie ordering are preserved.

The Oct 30 investigation found a direct restart loop: the worker command called
`platform.initialize()` with historical queue/comparison diagnostics before
entering its claim loop. `summary()` read up to thousands of terminal jobs and
their result packets; its timeout killed startup, so the supervisor retried the
same scan. Every settled/idle/deferred execution also called the full summary
while still holding its graph-writer turn. Historical reporting had become an
execution dependency.

Worker commands now initialize immutable release/control state without those
diagnostics. The claim loop's `runtime_summary` reads only indexed pending state
for its deployment and retains queue age, source age and lane counts. It never
claims a successful history or P95 from a partial query; `historyIncluded` is
false. A telemetry exception is explicitly unavailable and cannot retry an
already-settled job. Candidate bootstrap evidence, status queries and promotion
continue to read the full release/cohort history. No promotion or source audit
gate is bypassed. This separation addresses restart and inter-job waiting, not
the duration of TypeDB rule execution itself.

Repeated historical decision audit reads and sustained host memory pressure
also amplified MySQL and native TypeDB work. A process heartbeat or a fast
isolated query does not establish that the full delivery path is healthy.

`investment_decision_projection_inputs` now holds the lossless input to the
bounded decision-memory ABox projection. Decision creation, observed outcomes
and legacy quarantine maintain it on the **same transaction** as the original
episode. Reads first select the bounded account/subject/time identities, then
join the projection by exact `source_updated_at` and format version. Only a
missing or stale projection reads the large audit. Historical outcomes still
use the original cutoff-aware hydration, and outcome observation still executes
synchronously. This is not a new investment evaluator, a TTL approximation of
history, or permission to skip calibration, audit or candidate validation.

Bounded maintenance backfills recent decisions first, skips locked source rows,
and removes orphan projections. Until it finishes, legacy fallback is correct
but slower. Private historical replay must compare the resulting ABox memory
fields, not merely labels or notification text.

Managed research, model review, historical replay, ontology lab, news analysis
and central AI share one background execution slot. Their next turn is deferred
under critical host memory pressure; queued work is not claimed, failed or
discarded. Recovery must remain clear for 30 seconds. An active turn finishes
and releases its file lock even on exception. The kernel releases locks on a
process crash. Manual commands and realtime collection, inference and delivery
are outside this admission gate. A supervised background worker can retire at
a completed-turn boundary after its 512 MiB memory budget; its supervisor defers
restarting it while critical pressure persists. Realtime workers use normal
process priority instead of the background priority.

On macOS the pressure probe reads the dispatch flags returned by
`kern.memorystatus_vm_pressure_level` (1/2/4), not the different internal enum.
See [Apple's sysctl implementation](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_memorystatus_notify.c).
Linux uses `MemAvailable / MemTotal`; an unsupported/failed probe is explicitly
unknown and does not turn into a zero-memory reading. Admission limits project
background concurrency but cannot reserve RAM against other applications or
preempt a job already running. Extended pressure can therefore delay research;
`background-capacity` logs distinguish that state from an empty queue.

The 10-second P95 target remains an acceptance criterion, not a consequence of
these changes. Report cold bootstrap, queue delay, native publication and actual
transport separately. Source-clock freshness and account/action safety gates
remain unchanged. A local read-model speedup alone must not be reported as a
successful end-to-end latency reduction.

The bounded historical check on 12 existing decision audits reproduced every
decision-memory projection field at hypothesis limits 1, 3 and 16. Serialized
input fell from 1,523,217 to 343,160 bytes (77.47%). Local decode/projection P95
was 4.099 ms versus 3.376 ms; this small CPU difference is **not** an explanation
for minutes of delay. The pending-only query on the active production deployment
took 81.461 ms while preserving seven pending jobs and their original queue and
source ages. It did not load terminal results. These measurements isolate the
changes and do not measure native rule execution or customer delivery.

### Startup data repair is not schema creation

The first production restart exposed a second execution dependency. Several
worker constructors concurrently executed the legacy `investment_flow_heads`
history INSERT (observed at 61 seconds), followed by an unbounded comparison
identity UPDATE in schema tuning. A client timeout could leave the server doing
that historical work while another startup repeated it.

Schema creation now performs DDL and small control-row seeds only. The original
legacy expressions remain available to bounded maintenance: decision flow heads
are restored by selected episode IDs; a missing current head is published only
after that subject's legacy heads are complete, using the original ranking.
Existing current decisions and receipt states remain authoritative through
INSERT IGNORE. Notification receipts use bounded missing job identities.
Comparison identity repair walks a persisted primary-key cursor, bounds JSON
work to that batch, and wraps to revisit rows inserted behind the cursor.
Notification list projections and external fact identities also run in finite
maintenance turns. No constructor performs these historical repairs.

`test_startup_history_separation` checks startup exclusion, partial-subject
repair, concurrent-authority preservation, full-batch rollback, receipt
idempotence and comparison cursor wrap against isolated MySQL. The first bounded
production decision-memory repair restored 25 rows in 1,744.717 ms without
changing the original decision audits. This is a repair measurement, not an
end-to-end alert timing result.

After recovery the first two actual jobs completed in 90,378 and 45,707 ms;
they had already accumulated more than an hour of queue debt. The first native
rule execution reported 7,242 ms, and a separate read-only performance profile
(with profiling instrumentation enabled) spent 8,901 ms reading/evaluating the
existing account history. One intervening
graph maintenance turn consumed 7,420 ms. These are measured residual costs,
not evidence that the 10-second target has been reached.

Ready delivery now receives at most two successful turns before background
graph maintenance runs again. A failed/unknown ready-queue probe, idle queue,
source wait or retry keeps repair immediately available. The graph writer is
still released between turns and candidate polling fairness is unchanged.
Historical scoring and native source/admissibility checks remain synchronous;
further removal from the live path requires an exact source-revision and
point-in-time report contract, not a stale TTL cache or skipped qualification.

### Prepared historical inputs before the expensive read

`outcomes/infrastructure/prepared_inputs.py` now owns a durable read model for
account performance and bounded subject calibration history. The account report
is shared by subject jobs and process restarts. A hit skips both historical SQL
payload reads and evaluation; the older content cache remains available on a
miss. This is synchronous preparation on the first use, not another worker or
a second investment-rule evaluator.

Reuse requires the same account, subject, requested limit, outcome limit,
minimum sample policy and prepared-input contract. It also requires an unchanged
committed history revision. Database triggers cover insert/update/delete of
outcomes, observed decision/observation episodes, compact calibration rows and
adopted qualification cases, including direct repair SQL and same-clock edits.
The revision commits or rolls back with the authoritative change. Pending-only
episode writes do not flush calibration. The revision is deliberately DB-wide
to cover legacy rows with inconsistent account metadata; values remain strictly
account/subject scoped. This can cause conservative extra misses across accounts.

A report may be shared across source timestamps only inside its proven
visibility interval. The next stored outcome clock and next qualification
assessment clock bound that interval separately: outcome SQL retains its
existing lexical timestamp semantics, while qualification uses parsed UTC
instants, including offsets and fractional seconds. A backwards cutoff reloads.
Archive counts and due/observed coverage are read afresh, so crossing an outcome
deadline cannot reuse an obsolete denominator. Quote/freshness/market-session
facts, rule releases, source packets and TypeDB action authority are unchanged.
The outer source-context cache also checks the outcome revision before reuse.

Readers check the revision again after a hit or cold preparation. A concurrent
commit prevents reuse/publication under the old revision. Cache failures fall
back to the authoritative loader; loader failures still propagate to the existing
caller policy. No failed read is stored as an empty successful history. Payloads
are capped at 4 MiB. Old entries are removed in at most 32-row batches on a cold
write; expiry is storage hygiene, never authorization to reuse stale data.
`outcomePreparedInputsEnabled=false` disables reuse for parity measurements.
Operational `decision_performance.done` progress reports hit/miss and history-read
status without adding telemetry to factual ABox inputs.

Schema bootstrap installs the small cache tables and 18 invalidation triggers
under a DB-local lock. Partial installation has no ready marker. Repairing a
missing trigger rotates the cache generation. Installation requires MySQL
TRIGGER permission; it does not backfill history. Change both the prepared
contract and trigger version when changing dependencies or their meaning.
Administrative TRUNCATE/drop/import operations must rebuild the cache contract
or clear prepared inputs; application retention uses transactional DELETE.

`test_prepared_outcome_inputs` covers persistent reuse before history reads,
account/subject/policy isolation, future and backwards cutoffs, fractional clocks,
qualification adoption/revocation, pending-vs-observed changes, direct correction,
delete/backfill, rollback, concurrent commits, cache corruption and schema repair.
`test_projection_input_ownership` preserves the factual execution golden and
checks same-source revision invalidation. Cold preparation and revision churn
still cost time. These read-model improvements do not establish queue/native/
transport latency or the 10-second end-to-end P95 target.

The production cold-read EXPLAIN also showed that selecting episode identities
used `idx_decision_outcomes_symbol_time` without covering `episode_id`, forcing
base-row access before calibration payload selection. The added
`idx_outcome_calibration_selection(account_id, symbol, observed_at, episode_id)`
lets that unchanged selection run from a covering index. Isolated MySQL EXPLAIN
checks the covering access; no selection limit, ordering or outcome meaning is
changed. This index reduces cold identity-read I/O independently of cache hits.

### Disk-blocked recovery remains a separate prerequisite

During the 2026-10-30 check, production TypeDB was stopped because free disk was
below its configured 12 GiB floor. A successfully replaced 16 GiB graph copy was
still within its 120-minute rollback period. Neither cache reuse nor a reduced
query time can restore inference while this storage guard blocks the server.

The restart exposed a second failure: TypeDB aborted because its checkpoint was
ahead of the durability log. This means low disk alone cannot justify deleting
a rollback store: it may be the remaining recoverable graph. Retired-store
cleanup therefore retains the existing healthy-graph requirement, as well as
rotation/maintenance locks, completed-cutover checks, path protections and the
configured retention period. A low-disk-only cleanup exception was withdrawn
after this live recovery evidence. The failed active store is preserved during
rollback; restoring a retained copy does not by itself prove runtime health.

A related startup wait treated an exited, unreaped child as alive because
`kill(pid, 0)` succeeds for a zombie. Startup now polls the owned child and
returns failure immediately after its exit. It does not wait for the full
readiness timeout or grant graph readiness. `test_typedb_service_manager`
checks both the zombie failure and retention while a low-disk graph is unready.

## Bounded calibration reads (2026-11-01)

Outcome history selects outcome-led episode identities first, then reads
compact decision metadata and outcomes in batches of at most 20 IDs. Original
audit JSON is read only for exact selected decisions whose compact projection
is absent, stale, or missing an individual field. The phases share a
repeatable-read, read-only snapshot; account scope, cutoff, original claims
and all outcomes of selected episodes remain intact. Tied episode selection
is deterministic by episode ID. Existing revision-checked prepared inputs
remain in use. Query errors propagate instead of becoming empty history, and
the transaction is rolled back before returning the connection to its pool.

## Dedicated temporal-history input (2026-11-02)

The broad `monitor_snapshot_history.projection_payload_json` had grown to about
5.7 MB per row as company knowledge and financial context improved. Loading up
to 96 rows, then rebuilding and discarding that company context for each temporal
window, remained on the critical path. Recent live input assembly took 140–240
seconds. Selecting only the required JSON branches at query time was also too
slow: a 96-row probe exceeded its 15-second SQL deadline. An index alone cannot
remove the repeated document decoding and shaping.

History writes now atomically store a separate `temporal_payload_json`, tagged
with `temporal-history-v1`. It retains every position/watchlist field, account
and portfolio state, observation clock, and the five research/quote groups used
by temporal concepts. It does not carry unrelated company-model documents.
Per-symbol temporal research reads compact those five groups directly instead
of building company knowledge and discarding it. The current snapshot, previous
snapshot, full source archive, and point-in-time replay projection are unchanged.

The independent reasoning assembler prefers `load_temporal_history`. Legacy or
unknown-version rows use their exact broad projection; a completely legacy
account retains the existing six-row raw fallback. DB/JSON failures propagate;
they do not become a successful empty history. No new cache, polling interval,
queue policy, investment threshold, or notification permission is introduced.
Input progress now separately records account selection, preflight, snapshot
read, previous-state copy, metadata copy, and temporal-history read timings.

Restart all managed writers onto the new code before preparing older rows:

```bash
python3 scripts/prepare-temporal-history.py --account <account-id> --limit 96
python3 scripts/prepare-temporal-history.py --account <account-id> --limit 96 --apply
```

Schema initialization only adds columns. Backfill is explicit, bounded to
1–500 rows, resumable, and reads one broad row at a time. It checks the original
projection hash before updating, so a concurrent correction/deletion wins.
Raw/replay payloads and original timestamps are never rewritten. Rollback to
old code can continue reading the original projection; before returning to the
new reader after old writers have run, invalidate/rebuild the prepared rows.

`test_temporal_history_projection` compares consumed temporal facts and every
persisted ABox entity/relation against the previous path. It also tests account
scope, order/limits, legacy fallback, invalid input, correction/rollback,
idempotent backfill and concurrent source changes. Existing source preparation,
snapshot replay and delivery regressions cover immutable lineage and duplicate
delivery. Component speedup is not evidence that queue waiting, TypeDB execution
or source-to-notification latency has disappeared; those require live timings
from the restarted revision.

Frozen-data check on 2026-11-02: the old live 96-row read exceeded its explicit
120-second SQL deadline; 91 complete rows were captured before interruption.
Across those exact rows, all 1,183 per-symbol temporal inputs matched, including
source clocks/quality and research facts (aggregate fact hash
`c050616edd8139a09cbf9ba82b257f42334c23394381799f86c8cda185989de9`).
The payload fell from 516,856,558 to 19,601,654 bytes. Offline decode/compaction
took 129,448 ms on the broad rows versus 327 ms decoding their prepared inputs.
These measurements exclude SQL/network and do not measure total alert latency.
Only counts, timing and a digest are recorded here; private source records are
not checked in.

The production rollout prepared 96 retained rows. Two direct reads, including
JSON decoding, took 458 and 443 ms. The first three completed live jobs after
restart recorded input assembly of 22,323, 3,722 and 2,296 ms, with temporal reads
of 17,897, 1,114 and 492 ms. Their complete execution times were 215,443, 88,183
and 74,111 ms. The preceding completed job spent 185,245 ms assembling input and
519,757 ms executing. These jobs have different sources and subjects; they are
operational observations, not a controlled speedup ratio or a P95 claim. Queue
debt and historical decision/performance preparation remain material. Successful
execution without a delivery event does not prove a customer alert was sent.

On the existing partitioned MySQL table, adding these columns required a table
rebuild; `ALGORITHM=INSTANT` was unavailable. The first startup timed out while
the server continued DDL, and retries queued behind its metadata lock. Rollout
was completed with one migration owner, managed history consumers stopped, and
bounded backfill before normal restart. Future deployments must allow for that
schema cost and check the server's in-flight DDL before retrying a timed-out
startup. The two added columns do not require a rebuild on subsequent restarts.
Input substage timings are flattened at the worker's scalar progress boundary,
so they remain visible during execution as well as in the final job receipt.

### Read-only preparation and shared physical endpoints (2026-11-10)

Live inference no longer observes past decision outcomes again for every symbol.
`MonitoringService.observe_investment_outcomes` already owns that work after the
source snapshot commits, including retries and durable follow-up transitions.
The projection reads committed decision/outcome memory at the original source
cutoff. Context reuse still checks the committed outcome revision before and
after reads; source clocks and qualification rules are unchanged. The v3
runtime-context cache contract excludes contexts from the former mutating path.

For releases with frozen TBox metadata, the independent engine prepares this
read-only MySQL context inside its existing released-writer input scope. It
retains the exact source snapshot. Before any TypeDB projection, the worker
reacquires the writer and rechecks the exact claim, deployment control and
execution readiness. The native stage reuses the context only if its exact
source/release/subject key and outcome revision still match. Expiry or a repair
causes a fresh authoritative read. Unfrozen TBox callers and paired validation
do not use the preparation path. `inputContextPreparationMs` is separate from
source assembly and retained-input writer wait.

The active-scope relation query now reads relation and endpoint storage IDs
without joining both endpoints' full JSON and metadata for every relation.
Already loaded node rows are reused; only distinct missing physical endpoint
IDs are fetched in bounded batches. Endpoint labels, original generations,
counter-evidence, source clocks and per-scope row counts remain intact. Missing
or conflicting endpoints cannot activate a candidate. The existing save timing
also publishes query/reference/fetched/reused endpoint counts as scalar stages.

Read-only before/after probes used the same native READ snapshot and immutable
active generations, without modifying the operational graph or sending alerts:

| Bounded native sample | Original query | Shared endpoint query | Equality |
| --- | ---: | ---: | --- |
| 8 scopes, 5 relations, four alternating reads | median 11,026.5 ms | median 1,079.9 ms | Every node, relation and endpoint row identical |
| 16 scopes, 332 relations, one read per plan | 28,706.5 ms | 2,830.1 ms | Every node, relation and endpoint row identical |

The larger sample retained 242 distinct endpoints for 664 references: 20 were
already loaded and 222 were fetched once. This proves a reduction in that read
stage, not a tenfold improvement of source-to-delivery latency. Existing queue
debt, changed-scope persistence, native inference and transport remain separate
costs and must be measured on newly claimed work after runtime restart.

The first new operational completion exposed an additional boundary: context
preparation was reused (`inputContextPreparationMs=20,869`, context cache hit,
2,742 ms under the writer), but active-scope reuse still took 26,767 ms across
14 queries. The earlier native comparison shared an outer READ snapshot;
production was opening a new READ transaction for each query. The active-scope
reader now owns one bounded 60-second native READ snapshot for all its queries.
It closes before candidate writes. An interrupted/expired capture fails closed
and the original durable request retries without substituting a newer source.

A second comparison called both readers directly, without an outer snapshot,
on 141 exact immutable scopes. It retained all 293 nodes, 544 relations and
349 endpoints: the original reader took 34,032.5 ms and the final reader took
2,116.7 ms. This includes the operational transaction lifetime rather than
only the query shape. The first post-restart execution before this final fix
completed with native/alignment proofs in 247 seconds, 943.6 seconds after its
source; it produced zero customer notification candidates. These are explicit
remaining latency measurements, not a claim that alert delivery is solved.

The pre-existing frozen v6 save oracle was also replayed from its original
`fb9db4df8a24` source. Committed preparation telemetry was its only difference
in the successful-save scenario. The oracle remains unchanged: its fixture
asserts the added preparation duration is zero at the frozen monotonic clock,
then removes only that operational field before hashing success/failure results.
The projection-audit regression separately checks nonzero preparation timing.

## 2026-11-10: remove unnecessary complete-source quality reconstruction

A later operational run spent 44,850 ms rebuilding its source graph after a
target-local quality endpoint disappeared. The missing quality scope and the
requested subject were the same stock. The bounded producer already assembled
that subject's factual and model inputs, but the planner treated every partial
portfolio image as unable to prove removal of a derived quality assertion.
It therefore rebuilt all account facts before applying the original target
patch. This was an input reconstruction cost, separate from TypeDB query time.

The producer now issues `target-source-quality-coverage-v1` after factual/model
assembly and scoped identity. Its checksum binds the actual assembled symbols,
original account/source snapshot, world and exact incoming scope-plan digest.
The planner validates that image before granting target-local quality assertion
replacement/removal authority. The overall input remains partial; the typed
ABox change set lists its individually complete source scopes. Final endpoint
inventories and changed-derived-assertion validation still apply before writes.
Full, legacy, altered, cross-world or cross-account packets gain no new
authority. Other subjects, shared scopes and episode catalogs retain their
existing conservative source boundary. Physical scope repairs that invalidate
the original image still use the complete-source recovery path.

`targetQualitySourceSymbolCount` identifies producer coverage in existing
runtime stages. Absence of `targetManifestRepairInputMs` shows that a run did
not enter the reconstruction helper; producer coverage alone is not evidence
that every possible repair was avoided.

A paired assembly used the exact historical source cutoff
`2026-11-10T06:34:38.336824Z`, one context recaptured at that cutoff, the same
frozen rule release and one captured active manifest. Model persistence used
memory stores; no operational graph, model records or notifications changed.

| Work on the same historical source | Bounded assembly | Complete assembly |
| --- | ---: | ---: |
| Graph assembly and scoped identity | 5,300 ms | 17,623 ms |
| Entities / relations | 347 / 522 | 2,240 / 3,628 |
| Selected scopes | 92 | 92 |
| Final scope plan and all written relation directives | Equal | Equal |

There were 189 descriptor differences confined to unselected `reuse-active`
relations: the full image describes facts outside the target, whereas the
bounded image retains their active metadata. None are written and the entire
final scope plan is equal. The captured active manifest had advanced since the
original run, so the legacy selector did not request a repair in this replay.
This comparison verifies equivalent target writes and the cost of the avoided
work; it does not reproduce the original 44.85 seconds or measure end-to-end
delivery improvement.

Fault regressions separately reproduce a required complete-source quality
repair, certify only its actually assembled target, and prove that the real
manifest coordinator no longer calls the complete-source builder. Uncertified
or truncated packets still request recovery. An isolated native TypeDB smoke
also writes the old and new images, verifies only one current quality relation
remains, and preserves the unrelated stock generation and historical manifest.
The existing source-world native checks cover nine scopes; the immutable and
current-state quality images each cover four more. Only the smoke's own
temporary database is deleted.

The current-state extension exposed a separate retained-scope lineage defect:
`scoped_abox_plan` discarded an explicit `logicalGenerationId`, causing the
next physical plan to label the old storage generation as its source generation.
Normalization now preserves that logical ID when present. Fresh/legacy source
rows without it retain the prior shape. Both logical and physical IDs of an
untouched subject must survive a later target patch; only the per-operation
`physicalGenerationChanged` flag legitimately changes from initial insertion
to reuse. The smoke selects physical mode after logical merging, matching the
production validate-manifest stage, and checks this boundary on native TypeDB.
The original v6 normalized-plan oracle remains unchanged: its fixture verifies
the explicit new logical ID against the source before removing only that field
for the legacy hash comparison. The round-trip and native regressions require
the new identity to survive normalization and a later physical reuse plan.

Validation for this change includes the quick gate, focused persistence/source/
queue/delivery tests and this native smoke. A separately attempted broad domain
ownership check reports 14 pre-existing semantic-review mismatches in unchanged
definitions (message constants, shared-world merge and an export list); those
review records were not rewritten to claim a full-suite pass.
The quick gate passed 1,044 Python unit tests plus its tooling/frontend and
isolated HTTP checks. The focused 27-module pass covered 409 tests; final
source-contract and logical-lineage checks passed 62 and 52 tests respectively
after their last relevant changes. The final native smoke passed all three
scenarios (nine shared-world scopes and two four-scope quality images).

Queue source ordering, source-to-claim waiting, stable-anchor relation rewrites
and native inference remain separate measured work. This change removes one
proven redundant stage; it does not establish that overall alert latency has
been resolved.

## 2026-11-10: exclude unused portfolio analytics from live rule inputs

A subsequent slow execution spent 63,786 ms loading/evaluating the account-wide
decision performance report. The outcomes owner already has a revision-fenced,
interval-valid prepared report; adding another TTL cache would neither remove
its cold aggregation nor preserve stronger semantics. The current frozen
delivery artifact has 128 enabled rules, none of which reads the report's
performance entities or relations. Its analytics are built and copied during
input preparation, then pruned from the persisted target ABox.

Incremental V2 input now uses `rule-bound-performance-context-v1` to exclude
this report only when the complete frozen RuleBox proves it unused. The plan
requires a release hash, consistent rule/condition counts, known condition
forms and nonconservative declared model dependencies. Report source kinds,
relations or model dependencies retain the authoritative report. Unknown,
unfrozen, wildcard or legacy inputs also retain it. Explicit report projection
can force inclusion; it cannot force exclusion of a required dependency.
No RuleBox thresholds, native queries, investment authority or active release
bindings change.

Subject-specific decision outcomes and hypothesis calibration remain mandatory
and follow the same account/symbol scope, original source cutoff and repair/
qualification revisions. The smaller context has a separate cache namespace
bound to its dependency fingerprint, including the post-read outcome revision
check. Paired/replay context overrides remain exact. Runtime stages record
`runtimeContextUnusedPortfolioPerformanceExcluded=1` when the receipt applies.

A paired historical assembly at `2026-11-10T06:34:38.336824Z` used the same
captured source/context, frozen RuleBox and memory-only model stores. Removing
the 3,275,046-byte report reduced serialized context from 10,986,039 to
7,711,280 bytes. Graph assembly measured 5,150 versus 3,739 ms. The entire
persisted graph was equal, including all 347 entities, 522 relations, source
lineage and identities; all 128 rule preflights and target scope contracts were
equal. This is a component comparison on paired inputs, not an end-to-end
latency guarantee or proof that worker memory growth is resolved.

Regressions also compare real isolated-MySQL subject outcomes and the complete
persisted graph, reject unused-report reads, verify correction invalidation and
cache hits, and restore report reads when an explicit setting or frozen rule
requires them. Report read APIs and their existing prepared-input coverage are
unchanged. Native writes, inference time, source-to-claim waiting and worker
lifetime remain separately measured costs.

The first three deployed executions completed native reasoning with matching
generations and the new exclusion receipt. Account report preparation measured
0 ms in the input progress trace. Processing still took 115, 75 and 172 seconds;
these are different turns, not a matched benchmark. The third turn used a source
collected after restart and took 255 seconds from source to completion, including
82 seconds before claiming. It also exposed a complete-source repair for
`macro:market` (29 seconds) and candidate construction (30 seconds). The macro
repair cannot inherit the target-quality certificate: a target-local inventory
does not prove completeness of shared market facts.

Candidate construction previously requested all position/watchlist/crypto
relation explanations before discarding unrequested subjects. V2 now passes its
immutable request symbols to the context reader, which filters before each
subject's explanation is built. The reader still receives the complete portfolio,
external signals, account context, inference evidence and counter-evidence;
only iteration over unrelated subjects is avoided. Empty selections and existing
callers retain the full view, including portfolio requests. The selected context
must exactly equal that subject's original full-view context under the same clock.

`V2 candidate timings` records the request ID, counts and milliseconds for relation
context, synthesis, scenario writes, event construction, insight packaging and
delivery cadence. It does not alter candidates, scenario history or cooldowns,
and avoids attributing an entire slow candidate turn to one unmeasured helper.
The subject-selection regression proves that the unrelated builder is not called
and that the input snapshot is unchanged. It does not claim to eliminate the
entire observed 30 seconds or establish an end-to-end latency bound.
