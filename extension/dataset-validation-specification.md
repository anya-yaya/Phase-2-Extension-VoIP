# Dataset Validation Specification

The generator validates configuration before creating users and validates the in-memory roster, sessions, and context before export. A structural error stops the run. Configured-versus-observed checks enforce acceptance thresholds. Sampler-choice and graph-range diagnostics are descriptive. This specification covers the Enterprise and Customer Support extension profiles. See the [fresh validation report](dataset-validation-report.md) for observed results.

## Enforced validation rules

| Stage | Rule |
|---|---|
| Required inputs | Preflight checks the profile and model objects, required keys, duration-model parameters, category bounds, and model references before roster generation. |
| Observation and traffic | The start date must parse and the timezone must be `UTC` or `Asia/Kolkata`. Days must be a positive integer. Configured peak, burst, and periodic hours must be integers from 0 to 23. Explicit traffic weights must have valid hourly keys. The loader normalizes zero padding and rejects duplicate normalized hours. Explicit weights require seven finite, nonnegative day weights with a positive day total. |
| Population and volume | Roles must be supported, counts must be nonnegative integers, and the roster must contain at least two users. Exactly one of `sessions` and `avg_daily_outgoing` is required. The resolved session target must be finite and positive. A fixed session count must be a positive integer. |
| Selection and limits | Category, relationship, outcome, signaling, media, and codec maps require recognized keys, finite nonnegative weights, and positive totals. Default and role-specific caps are positive integers. Caller-role weights are finite and positive. Both role maps refer to configured roles. Repeat-pair weight is finite and at least 1. Active fraction is in (0, 1]. Contact fraction, callback and retry probabilities, and fallback traffic weights are in [0, 1]. Contact count is a nonnegative integer. |
| Addressing and compatibility | Internal and external pools must be disjoint IPv4 subnets inside documentation address blocks. Every enabled signaling protocol needs an enabled compatible media and codec combination. Preflight also checks category-adjusted options for reachable answered calls, including queue service. |
| Scenario requirements | Enterprise hierarchy requires one CEO and one manager per modeled department. Queue configuration requires one manager and at least one lead, agent, and customer. Answered and Canceled must be enabled. Staffing entries require positive integer counts for hours 08 through 21. Queue redial probability is in [0, 1], patience parameters and time targets are positive, and wrap-up is nonnegative. Early-media probabilities are in [0, 1] and the duration cap is a positive integer. |
| Generation feasibility | Address pools must have sufficient hosts. The target must fit the theoretical observation-active capacity under outgoing caps. There must be a positively weighted start hour and a positive option for each weighted draw. A routed support call needs an on-shift agent. Duration generation must use a supported model and return an in-range base draw. Generation must reach the requested count, and each attempt must end within the observation window. |
| Graph review configuration | Range keys must be supported. Bounds must be ordered and inclusive. Shares and densities use [0, 1], modularity uses [−1, 1], and degree and count bounds depend on roster size. Community and histogram count bounds must be integers. |

The field matrices below specify the record-level rules. Sequencing, schedule eligibility, and other construction rules are identified as generation rules where the validator does not independently recompute them.

Validation checks the roster role counts against the configured population and requires exactly the target number of session and context rows. It recomputes reporting relations from the roster, enforces category-specific signaling, outcome and codec eligibility where applicable, and checks that queue status and wait fields agree with the route. Queued support requires the `customer_support` relationship.

Validation replays reservations using the configured line capacity. Ordinary calls reserve both endpoints from start to end. A queued caller reserves a line for the attempt. Served agents reserve a line from ringing through wrap-up. Abandoned attempts reserve no agent line. The validator also checks customer availability across queue attempts.

`validation.json` reports checks on in-memory records. Publication records SHA-256 hashes for the serialized outputs in the manifest. The dashboard build checks scenario identity and manifest schema version, compares the root and snapshot manifests, and verifies the required files and listed checksums. It also checks the required chart fields, unique IDs, and the one-to-one session-to-context join and both endpoint references. The [trace schema](protocol-codec-assignment-specification.md#directional-traces-and-receiver-statistics) describes the optional packet sidecar. The CLI checks the staged trace before committing a snapshot.

## Traceability matrix

### Session export

This matrix describes the frozen attempt projection in both schema families.

The CSV and JSON session exports have the same 18 fields in fixed order. Each row must pair with exactly one context row in the same position with the same ID. The JSON export preserves native values, including nulls represented by blanks in CSV.

| Field | Source of generation | Dependencies | Enforced validation |
|---|---|---|---|
| `session_id` | Sequential run-local identifier | Attempt order | Unique within the run and matches context ID. |
| `caller_id` | Ordinary selection, history, or queue routing | Roster, availability, category, activity and role weights, daily cap, history | Existing observation-active user, distinct from callee, within effective outgoing cap by local start date. Follow-up and queue rules apply. |
| `callee_id` | Relationship pool, history, or queue routing | Roster, prior-pair and category weights, hierarchy, or agent state | Existing observation-active user, distinct from caller. Follow-up and queue rules apply. |
| `caller_ip` | Copied from roster | Caller ID | Equals caller's roster IP. |
| `callee_ip` | Copied from roster | Callee ID | Equals callee's roster IP. |
| `start_time` | Sampled local timestamp, serialized in UTC | Observation window, traffic, category hours, within-hour placement | Canonical generator UTC format. Inside the observation window and strictly before end. |
| `end_time` | Start plus elapsed duration | Start time and duration | Canonical generator UTC format. Strictly after start and at or before the observation end. |
| `duration_ms` | Setup or queue wait plus ringing and connected duration | Outcome, ring time, connected time, queue wait | Positive integer equal to end minus start in milliseconds. Ringing plus connected time cannot exceed it. Queue arithmetic must reconcile exactly. |
| `media_duration_ms` | Connected duration plus early media | Outcome, category duration, pattern, codec interval, early window | Nonnegative integer. Connected portion is positive exactly when answered. Both portions must align to codec intervals when media is present. |
| `ring_duration_ms` | Outcome-specific draw or queue ring time | Outcome and routing | Nonnegative integer. Ringing plus connected time cannot exceed elapsed time. Zero for abandonment. Ordinary ringing ranges are generation rules. |
| `signaling_protocol` | Category-adjusted scenario draw | Signaling weights and category | Enabled protocol. Media and codec must be compatible when present. |
| `signaling_available` | Constant false | Metadata export convention | Must be false. |
| `media_protocol` | Weighted draw where media is modeled | Signaling compatibility, enabled media and eligible codecs | Enabled and compatible when media is present. Null otherwise. |
| `codec` | Compatible weighted draw | Signaling, media protocol, category adjustments, and early window | Enabled, compatible, and has a defined packet interval when media is present. Null otherwise. |
| `call_outcome` | Category-adjusted draw or queue outcome | Scenario weights, category, or agent availability and patience | Enabled outcome, consistent with media, WAV reference, and applicable queue or follow-up rules. |
| `media_encryption_status` | Derived text label | Media protocol and presence | SRTP requires `encrypted`. RTP requires `unencrypted`. No media requires `not_applicable`. |
| `packet_count` | Early and connected packet estimates summed | Codec interval, connected duration, and early duration | Nonnegative integer. Exactly one packet per early interval plus two per connected interval. Zero when media is absent. |
| `wav_file_ref` | Placeholder for answered attempts | Outcome and session ID | Exactly `audio/<session_id>.wav` for answered calls and null otherwise. The validator checks the reference string. |

Non-answered calls have zero connected duration. A non-answered SIP attempt can carry early packets. Compute connected duration as total media duration minus early-media duration. Early media overlaps ringing or queue wait and adds no elapsed time.

### User roster

| Field | Source of generation | Dependencies | Enforced validation |
|---|---|---|---|
| `user_id` | Sequential run-local participant ID | Profile role order and sequence | Must equal the roster key. Referenced IDs must resolve within the roster. |
| `user_type` | Internal or external role classification | Role | Selects the subnet used in IP validation. |
| `extension` | Participant number plus 2000, stored as text | Participant sequence | Assigned during generation. |
| `sip_id` | SIP URI assembled from the lowercase ID and domain | User ID and domain | Assigned during generation. |
| `ip_address` | Next usable address in the user-type pool | Network settings and user type | Unique and within the correct subnet. Network and broadcast addresses are excluded. |
| `department` | Assigned role group or blank for external users | Role, user type, scenario grouping | Assigned during generation. |
| `organization` | Profile organization for internal users or group for external users | User type, profile organization, group | Assigned during generation. |
| `domain` | Domain chosen by user type | User type | Assigned during generation. |
| `community` | Role group or scenario-specific team | Role, group, queue team assignment | Assigned during generation. Used for graph diagnostics. |
| `active_hours_local` | Seeded schedule draw or shift override | Role and scenario | Applied during selection. The queue validator also verifies a served agent is on the staffed roster at service start. |
| `activity_level` | Seeded weighted draw | Low 25%, medium 55%, high 20% | Compared against roster activity expectations as a statistical diagnostic. |
| `preferred_categories` | Role-to-category mappings | Shared and extension role rules | Used during selection. No independent roster-list check. |
| `frequent_contacts` | Seeded sampling without replacement | Contact fraction, list size, community, roster | IDs must exist, be distinct, and exclude the owner. |
| `active_days` | Seeded draw or scenario schedule override | Role and scenario | Applied during selection. No independent session-level day check. |
| `role` | Entry in the configured role population | Scenario population | Roster role counts must match the configured population. Queue endpoint role pairing is checked. |
| `behavior_profile` | Seeded weighted draw | Built-in profile weights | Used in ordinary pattern selection. No independent roster audit. |
| `active_in_observation` | Seeded roster sample | Active fraction and roster size | Both session endpoints must be marked active. |
| `reports_to_user_id` | Scenario reporting assignment | Role, department, team | Supervisor must exist. Reporting chains cannot repeat a user or contain cycles. |

### Session context

| Field | Source of generation | Dependencies | Enforced validation |
|---|---|---|---|
| `session_id` | Copied from session | Corresponding attempt | Equal to the session ID. Both tables must contain exactly the configured target number of attempts. |
| `category` | Eligible weighted draw, inherited category, or queue category | Scenario, opening hours, caller eligibility, history | Must be enabled. |
| `pattern` | Category draw, follow-up label, or queue-assigned label | Caller behaviour, timing, history, queue path | Must exist in the model. Exactly return and retry patterns require parents. |
| `relationship` | Selected pool, inherited label, or queue label | Relationship weights, roster, history or queue routing | Must be enabled. Queued Support must use `customer_support`. |
| `parent_session_id` | Linked earlier attempt | Pattern, endpoints, earlier outcome and timing | Parent must precede the child and finish by its start. A return reverses an answered parent's endpoints. Ordinary retries retain endpoints of a busy, no-answer, or failed parent. Queue redials retain the caller of a canceled parent. |
| `prior_pair_calls` | Counter before the current attempt | Earlier attempts in either direction | Must equal the recomputed prior pair count. |
| `reporting_relation` | Derived from hierarchy, user type, or community | Roster attributes for both endpoints | Must equal the relation recomputed from both endpoints where the context carries reporting metadata. Supervisor links are validated separately. |
| `queue_wait_ms` | Calculated during queue routing | Agent availability and caller patience | Nonnegative integer for queued calls. Null or absent for ordinary calls. Wait plus ringing plus connected time must equal elapsed time. |
| `queue_status` | Served or abandoned disposition | Agent availability and patience | Required for Support calls in a queue-enabled profile. Must be `served` or `abandoned`, with a customer caller and support-agent callee. Ordinary calls use null or omit the field according to the profile. Served requires Answered. Abandoned requires Canceled and zero ringing. Customer queue calls must not overlap, and the agent must finish service and wrap-up before another served call starts service. |
| `early_media_duration_ms` | Eligible media window rounded down to whole intervals | SIP, enabled probability, ringing or queue wait, configured maximum, codec interval | Nonnegative integer no greater than media duration. Positive early media requires SIP and must fit the applicable window and maximum. |
| `early_media_packet_count` | One packet per early-media interval | Early duration and codec interval | Nonnegative integer no greater than total packets and consistent with interval arithmetic. |

`validation.json` contains run-level results derived from the generated records and recorded selection probabilities. Its statistical and network fields are governed by the review rules below.

## Generation assumptions

A rule can have multiple origins. Protocol-derived rules explain technical semantics, behaviour-derived rules represent communication workflows, configuration-derived rules are read from JSON, and synthetic assumptions are modeling or export choices.

| Major rule | Classification and basis |
|---|---|
| Observation, seed, scale and caps | **Configuration-derived** settings. Rounding an average-derived target and counting caps by local start date are **synthetic assumptions**. |
| Population, hierarchy and teams | **Behaviour-derived** organizational structures with **configuration-derived** counts. Exact grouping and round-robin assignment are **synthetic assumptions**. |
| IDs, extensions, SIP and IPs | SIP URI syntax and documentation address ranges are **protocol-derived**. Subnet choices are **configuration-derived**. Sequential IDs, dialing offset, domains, and one address per participant are **synthetic assumptions**. |
| Availability and traffic | Business hours, shifts, weekend effects and bursts are **behaviour-derived**. Profile weights and active fraction are **configuration-derived**. The fixed active subset and within-hour placement are **synthetic assumptions**. |
| Callers, callees and patterns | Role, contact, community and reporting preferences are **behaviour-derived**. Profile role, category, pattern and relationship weights are **configuration-derived**. Built-in assignment probabilities and pair weight ceilings are **synthetic assumptions**. |
| Returns, retries and queue operations | Follow-ups, staffing, waiting and abandonment are **behaviour-derived**. Probabilities, windows, staffing and patience parameters are **configuration-derived**. History limits, routing rotation and precise decision rules are **synthetic assumptions**. |
| Outcomes and durations | Ordinary outcome weights, duration parameters and category bounds are **configuration-derived**. Duration distribution families are **behaviour-derived** through the project research review. Exact distributions, setup, and ringing are **synthetic assumptions**. |
| Signaling, media and codecs | Protocol meanings are **protocol-derived** and usage weights are **configuration-derived**. The generator's restricted compatibility matrix and blanket SRTP encryption label are **synthetic assumptions** for modeled sessions. |
| Early media and packet counts | The possibility of pre-answer SIP media is **protocol-derived**. Probabilities, limits and codec intervals are **configuration-derived**. One-way early media, two-way connected media, and fixed-interval packet estimates are **synthetic assumptions**. |
| Export and review rules | Session IDs, UTC format, WAV placeholders, schema, and statistical review bands are **synthetic assumptions**. Optional graph review bounds are **configuration-derived**. |

## Three-level conference validation

| Level | Evidence and enforced checks |
|---|---|
| Session | Validate the primary v1 projection first. Compare the post-overlay primary ledger to offered arrivals and original attempts, including waits and retries. Verify answer time, unique humans, peak simultaneous humans, first MCU join, topology coverage and total sent packets. |
| Participant | Resolve humans to the roster and streams to same-session endpoints. Replay primary and additional reservations. Check shifts, supervisor eligibility and permissions, positive rejoin gaps and disjoint half-open attendance. Exclude the bridge from human counts. |
| Stream | Reconcile directed segments with attendance and topology, codec, clock, packet interval and network profile. With tracing, independently check staged packets and terminal summaries, including timestamp progression, mix-minus-self, loss, late discards, reordering and receiver jitter. |

## Configured versus observed

Each `configured_vs_observed` entry includes `observed`, `expected`, `acceptance_range`, `unit`, `denominator`, `cohort`, `sample_size`, `minimum_sample_size` and `status`. A `review` result blocks publication. An `insufficient_sample` result leaves that statistical comparison inconclusive. Structural checks still run on every applicable record.

Both modes check category and outcome mix, connected duration statistics, offered and accepted arrival gaps, and queue service level where applicable. Connected duration bounds account for eligible patterns and packet rounding. The Support service-level denominator includes abandoned offers; the numerator counts served offers whose wait plus ring time meets the configured window.

V2 adds selection share, requested size bins, proposed and realized attendance behaviour, supervisor admissions and join delay, speech overlap and exact primary-schedule parity across all attempts. Queue parity is inapplicable for zero queue offers. The supervisor delay reference conditions the configured uniform delay on shift coverage, line availability and minimum attendance before admission. Traced v2 reports loss and terminal receiver jitter by path kind and network profile. MOS is `unavailable (no quality model configured)`.

## Sampler-choice diagnostics

The generator compares eight sets of draws against their conditional expectations. They cover roster activity, newly selected ordinary caller activity, initial category, ordinary relationship pool, signaling, media, codec, and ordinary outcome. Expected counts sum the actual probability at each audited draw, taking eligibility, category changes, and compatibility into account. A review flag is raised when the absolute difference exceeds the larger of **three counts** and **three estimated standard deviations**. Roster activity uses the 25% / 55% / 20% assignment weights over the entire roster. Queue outcomes receive a service summary. Distribution reviews are diagnostic.

## Network validation

The call graph includes every roster user and one undirected edge per distinct pair with at least one attempt. Reported measures include connected components, assigned and inferred community sizes, average degree and degree histogram, cross-type call share, repeat-call share, community pair agreement, within- and between-community attempt shares and edge densities, configured community modularity, and frequent-contact realization.

An optional `graph_review_ranges` profile object provides inclusive bounds for scalar metrics, named assigned communities, and degree bins. A missing target reports `no_configured_target`. A monitored metric without a denominator reports `undefined`. Otherwise the status is `within_range` or `outside_range`. Frequent-contact realization measures the share of directed contact entries whose pair communicated at least once within the run. Density uses distinct pairs as its numerator and possible roster pairs as its denominator. The analyzer derives pair totals from configured community sizes and counts intersections with inferred communities to compute agreement.

## Validation checklist

- [ ] Record the scenario, seed, model, observation period, output location, and expected roster and session counts.
- [ ] Confirm that the generator completed and `structural_status` is `passed`.
- [ ] Check roster size, active population, unique usable IPs, contact references, and reporting chains.
- [ ] Compare CSV and JSON session schemas, row counts, field values, and null representation.
- [ ] Join every session to its context and both endpoints within the same run.
- [ ] Reconcile elapsed time, early and connected media, packet counts, outcome, and WAV references.
- [ ] Review parent links, queue timing and disposition, and local-day caps.
- [ ] Review configured-versus-observed sample sizes and bounds, the separate sampler audit, and queue service results.
- [ ] For v2, reconcile authoritative attendance and stream totals. For traced runs, verify staged receiver measurements and manifest checksums.
- [ ] Review network metrics and record the status of any configured bounds.
- [ ] Store the report alongside the immutable run outputs for later comparison.

[Dataset validator and diagnostics](../voip/validation.py), [Shared model](../config/model.json), [Extension configuration guide](README.md), [Research and standards traceability](research-findings.html#standards-traceability)
