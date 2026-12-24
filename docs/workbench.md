# Biflok admin workbench

The workbench's features now live in the console's **Monitoring** section and **Memory › Audit**; see [console.md](console.md) for where each one is. This page keeps the feature inventory and the API contracts. Its requests use the Biflok admin session. Bridge inspection reads the server's in-memory snapshots. Routing evaluation uses deterministic local routers and policy evaluation uses in-memory providers.

## 50 improvements

| Area | Features |
| --- | --- |
| Trace investigation | **1** Filter by input source. **2** Filter by successful or failed turns. **3** Set a minimum latency. **4** Limit to a time window. **5** Find a turn by UUID. **6** Page through matching history. **7** Inspect stored spans for a trace. **8** Open a trace by its URL. **9** Export a filtered trace page to CSV. **10** Download one trace with spans as JSON. |
| Memory maintenance | **11** Browse people and their active and forgotten counts. **12** Scope the view to one person. **13** Filter by category. **14** Search memory text. **15** Set a minimum importance score. **16** Page through matching memories. **17** Inspect forgotten memories. **18** Restore a forgotten memory. **19** Correct memory content. **20** Reclassify a memory. **21** Adjust its importance. **22** Inspect its event history. |
| Queue operations | **23** Filter by notification status. **24** Find jobs due from a given time. **25** Find jobs due before a given time. **26** Isolate overdue pending jobs. **27** Isolate future pending jobs. **28** Preview a cancellation batch. **29** Cancel a confirmed batch of your own pending jobs. **30** Export the filtered queue page to CSV. **31** Measure inbox delivery delay per owner. |
| Bridge inspection | **32** List connected bridges and their entity counts in the admin session. **33** Inspect a selected snapshot. **34** Filter entities by domain. **35** Filter by area. **36** Search entity IDs or cached state values. |
| Analytics | **37** See p99 turn latency. **38** See mean and maximum latency. **39** See daily volume, failures and latency in UTC. **40** Break down the results by input source. **41** Inspect failure outcome counts. **42** See p95 first-token latency with sample coverage. **43** Count turns that used model fallback. |
| Evaluation | **44** Run a batch of routing fixtures. **45** Compare an unsaved draft with the active routing revision and count regressions. **46** Measure fixture latency per case. **47** Run a batch of tool-policy fixtures with a decision and write summary. **48** Download the evaluation as JSON without submitted utterance text. |
| Status | **49** Inspect the deployed release and Alembic revision. **50** Inspect trace retention, active routing revision, tool-loop state, configured-tool count and tool registration error count in one report. |

## Contracts

Lists and CSV downloads return bounded pages. **Monitoring → Turns** applies the source filter before
paging the retained log. **Conversation lab → Standing task runs** preselects the `agent` source.
The Workbench trace export also accepts Matrix and background sources. The trace exports contain stored trace metadata, including spans in the single-trace JSON. The jobs CSV contains scheduled messages and requires an administrator session. CSV cells that could be interpreted as spreadsheet formulas are escaped.

Memory edits and restores use the exact last-seen timestamp. Refresh the list after a stale-write conflict. An edit that changes text drops the prior embedding so recall cannot use a vector for obsolete content. History events carry the action and record ID.

Batch cancellation accepts up to 50 explicit IDs. Preview reports which IDs are eligible at the time of the request. Confirmation rechecks ownership and pending state under database locks and invalidates outstanding claims. Jobs already delivered or canceled remain in history.

The evaluation panels accept up to 30 synthetic cases per run. Optional draft comparison leaves the saved routing revision intact. Use the existing offline replay runner for private household labels and classifier-based parity.

## Verification

Run the backend suite against disposable PostgreSQL at Alembic head. The workbench tests cover authorization, filters, scoped edits and restores, cancellation, cached snapshots, diagnostics and fixture evaluation. The existing policy replay still gates unexpected fixture writes. Use the frontend production build and check the seven panels at desktop and mobile widths.
