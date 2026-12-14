# Notification Presentation Contract

The notification module owns templates and delivery, not investment analysis.
TypeDB and AI own the upstream facts, interpretation and final action. A missing
decision does not mean HOLD. Writing prose with AI does not grant action authority.

## Final rule evidence

Every new rule-based notification type must set `context.ruleEvidenceRequired`
to true and include the frozen `relationChangeEvidence.customerEvents` used for
that delivery. The shared renderer checks such packets independently of the
message type or layout. Each triggering rule must be identifiable alongside its
criterion, observed comparison and result; a threshold crossing or a released
restriction is not a buy/sell decision. Never fill a missing witness from a
different rule, a different account, or a newer quote.

The renderer supplements incomplete text before transport and records
`finalRuleEvidenceQuality`. A partial record identifies unavailable comparisons;
a missing required packet or mismatched scope must not produce an actionable
explanation. Archived replays and partial delivery retries keep their original
bytes. Price-only and operational messages without rules need no rule packet.

## Price and relationship message roles (2026-10-27)

- Price changes carry `price-current-snapshot-v1`: an allowlisted, frozen copy of
  the position that triggered the event, with current quote, holding P/L, investor
  flows, executions/order book, volume pace and moving-average distances. Each
  source retains its own observation time and missing/unsupported status. The
  final transport renders this copy, even when a saved template is brief.
- The headline of a cumulative quote alert shows the selected quote's price
  and daily change. The alert reason shows the price change since the stored
  notification anchor and includes that quote's timestamp when preserved.
- Relationship changes carry `relation-notice-focus-v1`: selected changed rules,
  their original measurements, before/after values and thresholds, the saved
  combined judgment and continuing restrictions. Unchanged market data remains
  in the detail document; price/P&L in the short message is reference context.
- An unchanged restriction is shown under “계속 적용되는 조건”, separately from
  the rule that caused delivery. Two rules using the same measurement retain
  their distinct thresholds. A model rule's own confirmation inputs remain
  attached to that rule; unrelated rule inputs do not become delivery causes.
- Rendering performs no market fetch, AI call or investment inference. Triggers,
  cooldowns and successful-receipt baselines are unchanged. Old jobs without a
  current-data snapshot use their existing body. Partial deliveries and explicit
  original replays preserve the already-sent text.

## Input

`NotificationRequest.from_dict` accepts a small envelope plus free text. Optional
fields enrich presentation but are not a completeness checklist. Unknown envelope
fields survive in `extensions`, and unknown content fields remain in the stored
`notificationContent` object. A missing event ID is traceable by the generated
request/job ID; when a source event exists, preserve its identity and dedupe key.

```python
from digital_twin.domain.notification.request import NotificationRequest
from digital_twin.infrastructure.notification.ingress import enqueue_request

request = NotificationRequest.from_dict({
    "accountId": "account-id",
    "kind": "news",
    "subject": {"symbol": "MSTR", "name": "Strategy"},
    "body": "The upstream news service supplies the verified summary here.",
    "trace": {"sourceEventId": "news-event-id"},
    "dedupeKey": "news-event-id:account-id",
    "content": {
        "links": [{"label": "Original article", "url": "https://example.com/article"}],
    },
})
accepted = enqueue_request(request)
```

`accepted` means durable queue admission, not external delivery. Inspect the job's
delivery attempt and terminal state to confirm the channel result. The queue is
still MySQL, with existing leases, retries, duplicate checks and worker polling;
this change does not introduce Kafka or claim exactly-once external delivery.

Optional content supports `summary`, `body`, `sections` (`title`, `lines`) and
`links` (`label`, `url`). One meaningful sentence is sufficient. Body text is
escaped when used as structured content; link URLs are not shortened or sliced.
Empty blocks are omitted. Exact repeated bullet rows are removed, but links with
different URLs remain distinct even if their visible labels are identical.

## Customer Kinds

| Kind | Customer Heading | Default Policy Type |
| --- | --- | --- |
| `price-change` | 📊 시세 변화 | `marketObservation` |
| `relation-change` | 🔗 관계 변화 | `investmentInsight` |
| `ai-interpretation` | 🧠 AI 해석 | `investmentInsight` |
| `investment-decision` | 🧭 투자 판단 | `investmentInsight` |
| `news` | 📰 뉴스·공시 | `newsDigest` |
| `account-change` | 💼 계좌 변화 | `portfolioActivityObservation` |
| `holdings` | 📋 보유 현황 | `portfolioHoldingsSnapshot` |
| `calendar` | 🗓️ 투자 일정 | `investmentCalendarReminder` |
| `operations` | ⚙️ 운영 상태 | Explicit operational type, or `notification` |
| `report` | 📦 개발·검토 보고 | Explicit report type, or `workHandoff` |
| Unknown | 🔔 알림 | `notification` |

Supply the existing `messageType` when preserving a particular operational rule.
Explicit `messageType` is never renamed. Notification purpose is metadata, not a
new investment rule. Stocks, holdings, watchlists and crypto are subject context,
not competing notification purposes.

The heading is `icon kind · subject`. Web list labels, type filters, detail labels
and delivered messages use the same catalog. The response exposes `notificationKind`,
`notificationKindLabel`, and `notificationKindIcon`; `messageType` still identifies
the existing admin rule and cadence policy. Existing rule-level statistics remain
rule-level statistics, rather than being silently relabeled as per-kind counts.
The lightweight web list projects only classification fields from the stored
context, including legacy metadata paths. It does not fetch full graph traces or
reconstruct an investment decision merely to display a type label and preview.
The kind selector filters the currently loaded page and is labeled accordingly.
It must not send a kind such as `ai-interpretation` as the legacy `messageType`
query parameter; doing so would hide valid history after the next refresh.

Legacy `investmentInsight` is resolved from its publication mode and saved action.
Reference-only or NO_ACTION results cannot be labeled as investment decisions.
An AI narrative needs upstream AI-writer provenance to use the AI label. Raw
`marketObservation` alerts use `price-change`; TypeDB relation analyses use
`relation-change`, including analyses triggered by price, profit/loss or crypto
thresholds. The heading identifies the analysis category, not proof that a new
causal relationship was discovered. When the saved comparison is unchanged or
non-material, the body states that the relation was maintained or only its
context changed. Missing relation context does not establish an analysis.

## Validation And Delivery

- Missing optional fields: omit their sections and retain the available body.
- Unknown content fields/kinds: retain the data; use the generic presentation.
- Broken optional template: record a presentation warning and use the source body.
- Missing previous price: do not invent a zero baseline or price-change amount.
- No holding: do not show the provider's placeholder zero as a holding return.
- Missing AI result: do not call an AI model or manufacture an action in rendering.
- Missing explanation fields: record a partial explanation, not a delivery veto.
- Contradictory claimed action transition: keep the semantic safety check.
- Unknown recipient account: fail explicitly; never route to another account.
- Empty content: reject with an explicit reason rather than send an empty heading.

Rendering does not bypass upstream investment eligibility or delivery policy.
Optional-format recovery does not authorize unverified trade advice, enable muted
types, disable quiet hours, or reset cooldowns. Existing state fingerprints,
similarity history, source event IDs and dedupe keys are unchanged. Replays marked
`notificationReplayPreserveOriginal` keep their original bodies and envelopes.

## Price observation and delivery records

The price section uses the selected quote's price, source, source clock and
daily return as one observation. A conflicting or absent daily return is
unavailable. The cumulative move is displayed alongside its own prices and
anchor clock. New cumulative and Smart Price comparisons require a common
currency, source, trading date, trading session and price basis. On an
incompatible basis or an official effective share change, collect a new anchor.
Ordinary daily prices and corporate-action announcements cannot establish a
cross-session comparison while corporate-action coverage is incomplete.

An Outbox registration advances the comparison anchor and controls duplicate
admission. Successful delivery is recorded by a verified receipt for the same
account and channel. On restart a verified receipt finalizes the stored message
without a new send. A partially delivered Telegram message resumes from the
saved checkpoint, using the frozen body. Telegram acceptance before any
checkpoint or receipt was durably saved remains ambiguous. Stored v1 snapshots
and original replays retain their saved presentation.

## Maintenance

Own kind names/icons in `domain/notification/presentation.py` and formatting in
`application/notification/presentation.py`. Domain-specific producers supply the
actual news summary, relation change, decision or operational diagnosis. They must
not make the template layer fetch or re-infer missing facts. Account snapshots are
scoped to the requested account, including the upstream legacy enrichment adapter.

Contract tests cover each kind, free and structured input, unknown optional data,
template failure recovery, actionless AI narratives, unmodified cooldown identity,
account isolation, and queue-to-channel completion. No test needs live brokerage,
AI, TypeDB or Telegram credentials.
