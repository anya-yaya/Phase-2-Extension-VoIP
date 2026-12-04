# Phase 2 extension

Open [Synthetic VoIP Explorer](dashboard/index.html) from the project folder. The [research and implementation report](research-findings.html) provides background on the scenario assumptions. The dashboard uses local data and does not need a web server. Its filters update all charts. Change the graph’s minimum pair count to show more or fewer connections, and use an attempt chart’s **Save PNG** button to export it separately.

Run these commands from the directory containing `generate.py` with Python 3.11 or newer.

```powershell
python generate.py --config config/extension/enterprise.json --output extension/sample/enterprise
python generate.py --config config/extension/customer-support.json --output extension/sample/customer-support
python extension/dashboard/build_data.py
python extension/dashboard/build_data.py --check
Start-Process .\extension\dashboard\index.html
```

To view the existing bundle, run only the final command. Regenerate a scenario when its inputs change and rebuild the bundle before refreshing the browser.

Each supplied extension profile writes 60 users and 600 call attempts. The manifest in each `sample/` scenario directory identifies the current snapshot under `runs/<run_id>/`. Read the roster, sessions, context, and validation report from that snapshot. The root files are compatibility copies. See the [export recovery command](../README.md#published-runs) if a refresh is interrupted.

### Configuring outgoing call volume

Set either `sessions` for a fixed call-attempt count or `avg_daily_outgoing` for a scenario-wide average. The generator calculates the target as `round(avg_daily_outgoing × roster size × observation days)`. It rounds to the nearest whole attempt, with ties rounded to the nearest even integer. The denominator includes users and days with zero attempts. Both extension profiles specify an average of 1.4285714286, which rounds to 600 attempts with 60 users over seven days.

`outgoing_role_weights` multiplies the existing activity weight when selecting a new ordinary caller. Roles omitted from the mapping use weight 1. A role weight affects selection among eligible callers and does not set a quota. Queue routing and selection of callers from session history follow their existing rules.

`max_daily_outgoing` sets the default cap for each caller on each local calendar day. `max_daily_outgoing_by_role` overrides it for the listed roles. Every outgoing attempt counts, including returns, retries, and queue redials. Incoming attempts do not use the recipient's cap.

The supplied role weights and cap overrides are modeling assumptions. Enterprise gives department managers more selection weight to reflect coordination work and gives the CEO and external contacts lower caps. Customer Support gives leads more weight for ordinary calls and uses lower outgoing caps for the manager, leads, and agents. Customers keep the default cap for inbound queue demand.

The `outgoing_call_scale` section in a newly generated `validation.json` reports the requested average, session target, achieved average, and observed daily maximum. Its `by_role` section reports each role's outgoing attempts, average per roster member per day, effective cap, and observed maximum. The generator reports an error if the target exceeds the observation-active capacity under the caps or if chronological primary and spare arrivals cannot accommodate the target.

### Reviewing statistical distributions

In a newly generated `validation.json`, `distribution_diagnostics.roster_activity` compares the full roster's assigned activity levels with the generator's 25% low, 55% medium, and 20% high assignment probabilities. This is separate from `caller_activity`, which covers new ordinary caller draws. Signaling, media, codec, and ordinary outcome comparisons use the actual probabilities at each draw after category adjustments and eligibility filtering. Queue outcomes are summarized under `queue`. The comparison flags a count for review when it differs from the conditional expectation by more than three estimated standard deviations, with a minimum review band of three counts.

To review network metrics against scenario-specific bounds, add a `graph_review_ranges` object to the profile JSON. Bounds are inclusive `[minimum, maximum]`. The following partial set of bounds is illustrative.

```json
{
  "graph_review_ranges": {
    "cross_type_call_share": [0.15, 0.35],
    "intra_community_edge_density": [0.1, 0.6],
    "inter_community_edge_density": [0.01, 0.25],
    "connected_components": [1, 8],
    "average_degree": [4, 12],
    "configured_community_modularity": [-0.1, 0.5],
    "community_sizes": {"Engineering": [9, 11]},
    "degree_histogram": {"0": [0, 6]}
  }
}
```

- `cross_type_call_share` divides attempts between internal and external users, in either direction, by all attempts.
- `intra_community_edge_density` divides distinct communicating pairs within communities by all possible within-community pairs in the full roster.
- `inter_community_edge_density` uses the corresponding cross-community pairs. Both densities treat pairs as unordered and count each pair once.
- `connected_components` counts connected groups, including isolated users. Bounds use integers from 1 to the roster size.
- `average_degree` averages the number of distinct partners across all roster users. Bounds run from 0 to roster size minus one.
- `repeat_call_share` is the share of attempts beyond the first attempt for each unordered pair.
- `community_pair_agreement` is the share of roster pairs for which the configured and inferred community memberships agree on whether the users belong together.
- `intra_community_call_share` and `inter_community_call_share` divide within-community or between-community attempts by all attempts.
- `configured_community_modularity` measures the modularity of roster communities on the unweighted call graph. Bounds use a −1 to 1 scale.
- `frequent_contact_realization` is the share of configured directed contact links whose pair had at least one attempt, in either direction, during the run. It measures contact use within the run.
- `community_sizes` accepts per-name integer count bounds for assigned roster communities. `degree_histogram` accepts per-degree integer count bounds, with degree keys written as strings such as `"0"`. Use counts from 0 to the roster size. A configured community or bin that does not occur has an observed count of zero. Inferred community sizes are reported separately.

Shares, densities, agreement, and contact realization use 0–1 bounds. The `graph_review` report gives the observed value, configured range, and status for each metric and each named community or degree bin. Status is `within_range`, `outside_range`, or `no_configured_target`. If a target is configured for a metric that has no denominator, such as a density with no possible pairs or contact realization with no configured contacts, the value is null and the status is `undefined`. Review flags do not fail generation. The supplied profiles leave review ranges unset.

Each call attempt gets a sequential `session_id` starting at `VOIP-000001`. The counter restarts with every generation run, including reruns of the same scenario. Join context to session records by `session_id` within a single run. A retry, return call, or queue redial gets its own `session_id`, and its `parent_session_id` references an earlier attempt in the same run.

When combining exports, read each publication’s `run_id` from its manifest and use `(run_id, session_id)` as the key. Resolve parent references with `(run_id, parent_session_id)`. The `session_id` is a protocol-independent dataset key. If SIP traces are added, use a separate `sip_call_id` for trace correlation.

The attempt projection preserves the Phase 1 schema in both modes. The roster export includes reporting links. Context adds reporting direction and, for queued support calls, queue wait and disposition. For an abandoned attempt, `callee_id` identifies the modeled routing destination. Queue wait precedes endpoint ringing. A redial links to a prior abandoned attempt and may route to another agent.

### Participant identifiers and dialing addresses

| Field | Format and generation rule |
|---|---|
| `user_id` | `USR-` followed by a sequential number padded to at least four digits, starting at `USR-0001` in each run. |
| `extension` | Synthetic dialing number stored as text. Add 2000 to the participant number, so `USR-0042` gets `2042`. The generator assigns extensions to both internal and external participants. Public telephone numbers are outside the model. |
| `sip_id` | SIP URI in the form `sip:<lowercase user_id>@<domain>`. Internal participants use `office.example`. Customers and external contacts use `customers.example`. |

In both SIP and H.323 session records, `caller_id` and `callee_id` reference `user_id` in the same run’s `users.csv`. Look up either dialing address there.

The prototype generates session metadata. Signaling and media encryption are modeled, and WAV paths are placeholders.

Both extension profiles model one-way SIP early media. The `early_media` settings control the probability of in-band ringback for non-queued calls, the probability of an announcement during a positive queue wait, and the maximum early-media duration in milliseconds. The actual duration fits inside the ringing or queue-wait window and is rounded down to whole codec packet intervals.

The session fields `media_duration_ms` and `packet_count` include early and connected media. Subtract `early_media_duration_ms` and `early_media_packet_count` from the matching context row to obtain connected-media totals. Early media overlaps ringing or queue wait, so it adds no elapsed time to `duration_ms`. See the [session and context validation tables](dataset-validation-specification.md#traceability-matrix) for field rules by outcome.

### Conference datasets

Generate `config/extension/enterprise-conference.json` and `config/extension/customer-support-conference.json` in separate v2 output roots. Use either dashboard root override to compare one conference run with the default sample in the other slot. The [root guide](../README.md#verify-each-dashboard-pairing) gives the build and check commands for every pairing.

### Using the dashboard

Select one scenario or compare both. Routed endpoint role filters on the original caller or callee. Participant role filters on attending humans by roster or session role. Category and outcome still apply to the entire attempt. Hours use the scenario’s local timezone. Summary medians use total elapsed attempt duration. Role and department counts include both endpoints. Network edges group calls between unordered participant pairs. Hover over a bar or node for details. The graph threshold applies to the selected scenario’s filtered pair counts.

| Attendance and media panel | How to read it |
|---|---|
| Conference size | Each realized conference contributes once to its distinct-human size bin. A rejoin counts once. |
| Peak concurrent attendees | Compares distinct humans with the maximum simultaneously present, excluding the bridge. |
| Join, leave, and speech timeline | Select an answered session. Lanes show attendance, gaps, speech and a separate bridge lane. Markers use seconds from attempt start. |
| Supervisor escalations | Counts eligible served offers, selections, admissions and rejections. Admission share uses eligible offers. Supervisor delay starts at answer and queue time-to-answer starts at entry. |
| Receiver QoS | Filter by receiver, path, codec and network. Loss is lost divided by sent packets. Median and p90 jitter use one terminal measurement in ms per stream with receptions. |
| Co-attendance graph | Undirected human pairs with positive overlap, weighted by shared seconds or distinct shared conferences. |
| Media-flow graph | Directed sender-to-receiver segments weighted by sent packets or active stream seconds. The MCU node groups bridges within each scenario. QUEUE_ANNOUNCEMENT groups automated media sent during queue waits. |

The dashboard remembers each scenario’s network threshold as you change filters or switch views during the same page visit.

The default view reads `dashboard/data.js`. A build with either root override writes its bundle and viewer under `dashboard/local/`. Open `dashboard/local/index.html` for that comparison. Dataset provenance identifies both runs and summarizes their validation reports. Rebuild it after publishing either extension sample, then refresh the page. The builder checks each scenario identity, schema version, required filenames and checksums, dashboard columns, unique IDs, and joins between users, sessions, and context. It reads peak hours and timezone from the verified manifest. Use the scenario, file, and record ID in a build error to find the affected input. `--check` verifies the inputs and compares the expected bundle with the existing file. V2 receiver measurements come from stream summaries reconciled against the optional [trace export](protocol-codec-assignment-specification.md#directional-traces-and-receiver-statistics).
