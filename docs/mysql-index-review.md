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
  index is installed by the existing operational schema tuning process.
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
