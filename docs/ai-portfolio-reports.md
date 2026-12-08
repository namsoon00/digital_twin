# Requested AI portfolio reports

Open `/ai-reports.html`, select an account and create a report. The page is also
linked from Central AI. Creation freezes the current saved holding/watchlist
universe, company evidence reports, independently reviewed observation narratives
and reviewed question answers. Every opinion retains its analysis clock, partial
answer status, missing requirements and source references. The generated clock is
not a new AI assessment. No model, provider, TypeDB run or recurring schedule is
started by this feature.

The report is an account-scoped reading artifact, not a new investment action or
change notification. Company sections reuse the existing source-bound company
report read model against one captured monitor snapshot. Observation-only drafts
are not promoted to reviewed opinions. Observation excerpts require their frozen
review proof and matching narrative digest; question answers require the admitted
assessment for the same account, symbol, world and original question contract.
Incomplete question answers remain incomplete. Historical source data does not
become a current quote or a current causal explanation when a report is created.

Read bounds are explicit: at most 100 subjects, 100 most recently updated question case identities per
subject, 20 opinion records, five reviewed answers and five open questions per
subject. Omitted counts and case-limit warnings appear in the report. Absence in
this window is not a claim that the entire historical archive has no answer.
Database errors fail the request instead of masquerading as missing evidence.

`ai_portfolio_reports` stores immutable, content-hashed snapshots separately from
worker-task retention. The request ID is unique per account. A retry or concurrent
request returns the first saved snapshot. GET requests do not initialize schema,
create reports or send messages. Reports are accessible only to local owners or
authenticated owners; shared viewers cannot read them. Report payloads contain
the projected evidence, not raw account snapshots or credentials.

New full AI analyses save a quality review in the report's completion transaction.
The review uses the frozen evidence, existing model-review results and the most
recent full analysis among the preceding 20 reports for the same account. It
checks cited filing periods and units, position weight, references to the impact
of reviewed research, changes in the reviewed comparison text and whether a
reviewed follow-up is present. Follow-up text still needs to be read to verify
its specific threshold and timing. The owner report page shows the checks.
There is no periodic audit, additional model call or audit notification.

Set `AI_PORTFOLIO_DAILY_REPORT_ACCOUNT_ID` in `.env.local` to opt one account
into scheduled full AI analysis. The central AI worker requests the current
Korea-local day's report once it is 09:05 KST or later and sends the summary and
full document through that account's customer route when ready. The account
and local date identify the request across restarts and retries. An ongoing
analysis defers the daily request, and missed earlier dates are skipped.
Provider, evidence and budget waits can delay completion and delivery.
An eligible report step for the scheduled account gets first access to the
shared central AI work queue. While it waits for a future retry, regular jobs
use the existing scheduler. The same task, call and token ceilings apply.

Newly started synthesis and its independent review use analysis input v4.
These stages retain the original cited metric names, periods, units and
reviewed research qualifications within the existing context budget. The
writer's citation IDs belong in the citation field. Trailing citations are
moved to that field only if all IDs were issued for that input and fit the
review limit. Already frozen synthesis inputs keep their recorded protocol.
Report summaries group unapproved synthesis sections and link to subject details.

Input v5 drafts a narrow alternative for each synthesis section alongside its
broader analysis. The same independent review approves each alternative or
broader claim under its own key. Publication uses the narrow version only
when it has independent approval and the broader analysis is unavailable.
The Telegram summary counts subject coverage, synthesis and limited findings
separately. No additional model step is scheduled for these alternatives.

The separate **고객 채널로 요약 받기** button requests customer delivery once per report.
The report row lock and notification outbox insertion commit together. The
`aiReport` type uses the selected account's notification bot and recipient, as
does the customer-facing `aiObservation` type. The research bot is reserved for
research progress, diagnostics and activity; legacy research subscriptions cannot
divert customer content there. This explicit owner request is independent of automatic-notice
subscriptions, novelty checks and quiet hours; it still respects notification
admission settings and does not modify the existing AI observation gate. Whole
qualified passages fit the short summary; omitted subjects remain in the web
report. The summary does not cut caveats to fit a character count.

The report screen distinguishes a request, pending work, failure and delivery.
Only an account-route receipt with verified destination, matching account/report/content hash
and matching rendered message hash is displayed as delivered. This confirms
Telegram server acceptance, not that the customer has read the message. Receipt status
survives outbox-job retention. The local report link is not advertised as a
phone-accessible public URL. The page offers browser printing/PDF saving, with
the source disclosures expanded for printing.

A completed legacy report delivered only through the research bot is shown as
`other-channel`. An explicit send creates one deterministic customer job under
the report lock and records `previousDeliveryJobId`. The frozen report, original
job and original receipt are preserved. GET never schedules this correction;
pending or partially delivered jobs are never reset to another destination.
Repeated or concurrent sends reuse the customer job.

API: owner-only `GET /api/ai-reports/accounts`, `GET /api/ai-reports?accountId=…`,
`POST /api/ai-reports` with `accountId` and a stable `requestId`,
`GET /api/ai-reports/{id}?accountId=…`,
`GET /api/ai-reports/{id}/delivery?accountId=…`, and
`POST /api/ai-reports/{id}/send` with `accountId`.

Validation covers partial/future/wrong-scope evidence, frozen request retries,
viewer denial, customer/research routing, concurrent sends, transactional rollback,
explicit historical-route correction with the original receipt retained,
receipt verification and escaped HTML. Production verification uses an actual
requested report and its transport receipt, not a forced investment observation.

Daily analyses follow one original research question on a holding. Selection
continues the previous daily question in the same world and contract while it
is open. A waiting question can yield to another with newly available original
material and an eligible retry. Initial selection prefers a question cited by the last report on the largest
holding with an eligible question. Source capture and prior report lookup
remain account-scoped and bounded. The selected case is checked against the
cached original material before admission to the existing research queue.
A report request cannot reset the research attempt ceiling, source wait or
retry clock. A pending planner can take the question first without creating
another task. Collection, source assessment and independent review keep their
existing authority. The report does not wait for a live provider or assume a
completed search has answered the question.

The report records the original case and contract, last reviewed answer and
source citations, missing item, resolution since the previous daily report,
and any strengthening, weakening or withdrawal recorded by the question review.
A review update alone does not establish that a new document was read. When
hashes of cited documents are unavailable the document comparison is unmeasured.
Only an identical reviewed answer set and identical cited research records may
carry forward a previously approved research paragraph. Its original report
ID is retained, and that paragraph is left out of the day's writer and review
requests. Financial, market and portfolio dimensions still receive review.
Previously frozen reports and manual requests keep their existing behavior.

Synthesis v6 issues a contiguous set of integer citation numbers in the writer
input. The structured output limits references to that range. Original source
identities remain in the frozen evidence and the independent review. Newly
created reports also index up to three independently reviewed company-level
business or valuation findings with financial or valuation evidence. The
customer summary includes their original text and remaining qualifications,
even when account-wide conclusions are withheld. These examples do not qualify
an account-wide conclusion. This rendering applies to new reports only.

For newly prepared compact cited batches, recent financial candidates are
ordered by report period. Within a period, preference goes to a statement with
official metrics traceable to a document ID or source URL. When the statement
exceeds the remaining per-company byte budget, the reader keeps whole metrics
with their period basis, source and comparison details. Operating income and
cash flow take priority in a shortened excerpt. Attributable unrealized
crypto gains or losses included in operating income can be cited separately.
The writer and reviewer receive the period-comparability instruction on these
batches. Report coverage preserves the checkpoint reader's known wait reason
when graph evidence is unavailable.

The tracked holding question now carries its original completion criterion,
evidence tasks, source-linked confirmed statements and each outstanding
requirement into the daily report. Telegram shows a confirmed statement, its
source, the dated opinion and the next check. The full HTML and owner page
link each confirmed statement to its own sources and show the remaining
steps. Legacy partial answers retain their original qualifications. The
completion audit counts traceable statements and gaps with a next action.

All newly admitted source jobs for a reviewed partial question carry its
outstanding requirements, with essential items first. The original-document
reader uses the reviewer's table, note or period instruction when selecting
passages. The original question and completion criterion stay attached to
the collection. The existing attempt, material and route gates still govern
admission. A review that depends entirely on future publications records
the materials already available and waits for changed evidence. Pending
explorations resume from their frozen collection contract.

When the public macro world has no published generation, the checkpoint
producer can retain the independently verified subject inventory. Daily
reports can read that inventory and disclose the macro coverage gap in
their summary and full views. A partial checkpoint does not emit the
ready event or wake ordinary observation consumers.
