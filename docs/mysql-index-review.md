# MySQL index review (2026-12-20)

The review separates query shape, index selection, and storage pressure. It
does not infer unused indexes from their names or from one EXPLAIN plan.

## Measured baseline (read-only production inspection)

| Table | Estimated rows | Data MiB | Secondary index MiB |
| --- | ---: | ---: | ---: |
| ontology_reasoning_rule_runs | 2,014,259 | 1,959.5 | 2,518.8 |
| ontology_reasoning_run_stages | 3,503,560 | 1,812.0 | 1,658.9 |
| notification_delivery_attempts | 44,607 | 219.3 | 29.8 |

The InnoDB buffer pool was 2 GiB. At the inspection time, row-lock waits and
pending InnoDB reads/writes were zero. Earlier receipt and diagnostic queries
had timed out (3024); that does not establish index deficiency as the sole
cause. Storage was already above its configured operating limit.

* Delivery-time scans use `(status, completed_at, attempt_id)`; the job join
  uses its primary key. Reasoning completion scans use
  `(deployment_id, completed_at)` as a covering range scan. Retain these.
* The prior relation receipt lookup used the delivery-time index with a
  residual JSON predicate, estimating 20,950 delivered index entries on a
  missing scope. The new virtual-column index narrows by exact relation
  snapshot account, symbol and world before applying the original complete
  JSON equality checks. Prefix collisions fail those original checks;
  legacy receipts do not require a new subject/message-type field. The
  index is optional and never installed by store constructors or worker
  startup. The first attempt through automatic schema tuning caused competing
  DDL and metadata-lock waits; those operations were cancelled. The new
  explicit migration uses a database-scoped advisory lock, a two-second
  metadata-lock timeout and `ALGORITHM=INPLACE, LOCK=NONE`; it cannot silently
  fall back to copying the table. Workers cache the presence of the index and
  retain the original lookup when it is absent. Restart readers after a
  successful migration, or after removing the optional columns/index.
* Rule runtime summary now reads only the seven input columns needed by its
  existing aggregation. In a single bounded production read of 500 rows,
  full projection took 948 ms and serialized to 506,716 bytes; narrow
  projection took 35 ms and serialized to 105,099 bytes. These are individual
  samples, influenced by cache warming, not a latency distribution.
* Global quote freshness diagnostics scan a covering index of roughly 13,531
  rows; the application normally supplies provider and account. Adding a new
  global index for a small monitoring read is not justified yet.
* Account-only trace reads filter by account after scanning the latest-time
  index. A new account/time index on multi-million-row tables would incur
  substantial write and disk cost; measure the real scoped read workload
  before adding one.

## Remaining index retirement and resource tuning

The application account cannot read
`performance_schema.table_io_waits_summary_by_index_usage`. Do not turn this
permission failure into a claim that an index is unused. A DBA with read
access should collect per-index reads/writes and statement digest timings
over representative market and maintenance cycles. Include FK/unique/key
requirements, explicit index hints, schema installation and historical
queries when assessing removal. Evaluate candidates one at a time with an
invisible index and comparable plans where supported, then measure query
latency, insert throughput, write amplification and disk impact before
retirement. No large history index is removed by this change. Buffer-pool
changes require host memory-headroom measurements; do not increase memory
unconditionally on the shared machine. Coordinate physical reclamation
with the separate storage maintenance procedure.

## Explicit installation

Only a designated operator should run the migration, after checking that no
physical compaction or other schema migration is active and there is sufficient
disk headroom. The default invocation prints its plan without changing the DB.

```sh
PYTHONPATH=python_service python3 -m digital_twin.infrastructure.mysql_relation_receipt_index
PYTHONPATH=python_service python3 -m digital_twin.infrastructure.mysql_relation_receipt_index --apply
```

An unsuccessful or interrupted operation must be inspected before retrying;
do not start concurrent copies. Existing receipt data is not rewritten by
the application and the original JSON identity checks remain mandatory.

Production follow-up: the explicit online attempt returned 1205 after about
2.2 seconds, rather than accumulating lock waiters. The index was not present
afterwards; no migration remains active. Both legacy and indexed paths passed
the isolated MySQL comparison, including prefix collision, failed receipt,
excluded job and different scope cases. Schedule installation after the
current storage maintenance work, with competing database writers quiesced.

On 2026-12-20 at 18:48 KST, the owner requested completing the remaining
installation. No active DDL or queries were observed before the retry. The
explicit migration completed in 19.9 seconds; its index was visible with
all six expected columns and no metadata-lock waiters were observed during
the operation. Read-only production checks confirmed:

* The optimizer selected `idx_notification_delivery_relation_scope` for
  both a real MSTR scope and an intentionally missing scope.
* The real scope returned exactly the same receipt and full snapshot JSON
  as the legacy query. Single timings were 217.6 ms indexed and 145.0 ms
  legacy; the order and cache make these unsuitable for declaring a speedup
  on a recent, present receipt.
* For an intentionally missing scope the estimated index scan fell from
  roughly 20,950 entries to one. The indexed query returned no rows in
  0.81 ms; the legacy query exceeded its 2.5-second server execution limit
  (3024, observed 2,651 ms). This addresses the expensive absence lookup
  without changing its successful or empty result semantics.
* No active metadata lock or reasoning queue backlog remained immediately
  after validation. Historical index retirement and buffer pool tuning are
  still gated on measured workload and memory headroom.

The project-managed application processes were restarted successfully at
18:50 KST, with MySQL, TypeDB and the share tunnel preserved. The subsequent
service status reported all expected workers running; a read-only call to
the actual `MySQLNotificationJobStore` confirmed optional index detection,
matching complete receipt identity, and an empty result for a missing
scope. The reasoning queue had zero pending, running and retrying entries
at the post-restart check. This verifies the read path and process startup;
it does not claim new investor-facing alert delivery.
