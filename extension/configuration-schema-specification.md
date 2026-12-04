# Configuration Schema Specification

The dataset generator reads a **scenario profile** and a **shared model**, both JSON objects. The scenario controls the observation window, population, workload, and weighted preferences for one environment. The shared model defines category behaviour, call patterns, codec packet intervals, and protocol compatibility. This specification describes the configuration accepted by the current Python generator.

## Runnable example files

| File | Purpose |
|---|---|
| [Enterprise profile](../config/extension/enterprise.json) | Models a department hierarchy and partner calls. Uses seed 142. |
| [Customer Support profile](../config/extension/customer-support.json) | Models support teams, shifts, and an inbound queue. Uses seed 183. |
| [Enterprise conference profile](../config/extension/enterprise-conference.json) | Adds MCU meetings to the Enterprise primary schedule, seed 142. |
| [Customer Support conference profile](../config/extension/customer-support-conference.json) | Adds supervisor barge-in to the Support primary schedule, seed 183. |
| [Shared model](../config/model.json) | Supplies the default rules for both profiles. |
| [Generator](../generate.py) | Loads and validates the configuration and writes the dataset. |

Run from the project root with Python 3.11 or newer. `--config` selects the scenario profile and defaults to the baseline Enterprise profile. `--model` selects a complete shared model and defaults to `config/model.json`. `--output` selects the export directory.

```powershell
python generate.py --config config/extension/enterprise.json --output extension/sample/enterprise
python generate.py --config config/extension/customer-support.json --output extension/sample/customer-support
```

## Scenario profile

Fields below are required unless marked optional or conditional. A weight is a relative selection weight, and a probability is a value between 0 and 1. JSON object keys are strings, including local hour and degree keys. The loader normalizes zero-padded ASCII decimal hour keys in `hour_weights` and `queue.staffing` before scheduling and calculating the profile hash. Use one key per hour. A map containing both `"8"` and `"08"` is rejected.

### Observation, population, and dataset size

| Field | Type and constraints | Effect |
|---|---|---|
| `scenario_id` | Stable nonempty string. Explicit in all supplied profiles, optional for legacy inputs. | Owns the publication destination. Dashboard slots require `enterprise` (hierarchy) and `customer-support` (queue). Baseline profiles have separate IDs prefixed with `baseline-`. |
| `org` | Nonempty string | Name of the internal organization and scenario label in the validation report. |
| `seed` | Integer, floating-point number, or string. The supplied profiles use integers. | Seeds the stage-specific random streams. Each publication receives a new run ID. The same ordered inputs and generator and Python versions reproduce the session data. |
| `start_date` | ISO calendar date string, such as `2026-01-05` | First local date in the observation window. |
| `days` | Positive integer | Number of observation days. |
| `timezone` | `UTC` or `Asia/Kolkata` | Determines local schedules and daily cap boundaries. Session timestamps are exported in UTC. Both examples use `Asia/Kolkata`. |
| `population` | Role-to-count object. Supported role names and nonnegative integer counts, totaling at least two. | Defines exact participant counts. Enterprise has 50 internal and 10 external users. Customer Support has 25 internal and 35 external users. |
| `sessions` | Positive integer, required when `avg_daily_outgoing` is omitted | Fixed target for call attempts. |
| `avg_daily_outgoing` | Finite positive number, required when `sessions` is omitted | Target outgoing attempts per roster user per day. The generator rounds average × roster size × observation days to a whole attempt using ties-to-even rounding. The result must be at least one. |
| `active_fraction` | Number in (0, 1] | Sets the size of the seeded observation-active subset. |
| `line_capacity` | Optional positive integer, default 1 | Concurrent line reservations per endpoint, shared across ordinary and queue routing. |
| `max_daily_outgoing` | Positive integer | Default outgoing attempt cap per caller and local calendar day. Returns, retries, and redials count toward the cap. |
| `max_daily_outgoing_by_role` | Optional role-to-positive-integer object | Overrides the default cap for listed population roles. |
| `outgoing_role_weights` | Optional role-to-finite-positive-number object | Multiplies activity weights for new ordinary caller selection. Omitted roles use multiplier 1. |
| `network` | Object with `internal` and `external` IPv4 CIDR strings | Assigns users to separate address pools by type. Subnets must be disjoint and inside the documentation ranges accepted by the generator. |

Exactly one size field is allowed. The example profiles use `avg_daily_outgoing: 1.4285714286`, which yields 600 attempts over seven days with 60 roster users. The generator rejects excessive targets under the theoretical daily caps and reports generation failure if the sampled schedule cannot reach the target.

### Traffic, patterns, and relationships

| Field | Type and constraints | Effect |
|---|---|---|
| `peak_hours` | Array of integer local hours from 0 to 23 | Identifies peak hours for fallback traffic weighting and queued burst labels. |
| `off_peak_weight`, `weekend_weight` | Probabilities used as multipliers | Scale nonpeak hours and weekend days when explicit hourly weights are absent. |
| `hour_weights` | Optional nonempty object of local-hour keys and finite nonnegative weights | Enables explicit weighting. Unlisted hours receive zero weight. |
| `day_weights` | Required with `hour_weights`. Seven finite nonnegative numbers with positive total. | Multiplies traffic by day, Monday through Sunday. |
| `burst_hours`, `periodic_hours` | Arrays of integer local hours from 0 to 23 | Adjust ordinary pattern weights. In nonqueue profiles they also influence within-hour timestamp placement. |
| `relationships` | Relationship-to-weight object | Weights nonempty eligible pools for ordinary callee selection. The queue assigns its relationship label directly. |
| `frequent_fraction` | Probability | Controls the proportion of the roster sampled to receive frequent-contact lists. |
| `frequent_contacts` | Nonnegative integer count | Sets the maximum contacts per list, subject to available roster members. |
| `repeat_pair_weight` | Finite number at least 1 | Multiplies an ordinary candidate's weight by this value raised to the number of prior attempts in either direction, capped at five in the exponent. |
| `return_probability`, `retry_probability` | Probabilities | Control follow-up draws when ordinary history contains a qualifying prior attempt. |

Supported relationship keys are `frequent`, `team`, `manager_employee`, `customer_support`, `external`, `community`, `cross_department`, and `random`. Pools are defined in Python. The shared model controls the base communication patterns for each category, and the scenario controls the time and history settings that affect their use.

### Categories, outcomes, signaling, media, and codecs

| Field | Type and allowed keys | Effect |
|---|---|---|
| `categories` | Category-to-weight object. Keys must exist in the shared model. | Enables and weights categories among eligible choices. The supplied model defines business, support, administrative, emergency, and personal. |
| `outcomes` | Outcome-to-weight object. Keys are `answered`, `busy`, `no_answer`, `rejected`, `failed`, and `canceled`. | Sets the baseline ordinary outcome draw. Queue routing determines queued outcomes. |
| `signaling` | Signaling-to-weight object. Keys must exist in model compatibility. | Sets baseline signaling weights. The supplied model supports SIP and H.323. |
| `media` | Media-to-weight object accepting RTP and SRTP. | Weights compatible media options when media is modeled. |
| `codecs` | Codec-to-weight object. Keys must have packet intervals in the shared model. | Weights compatible codecs. Media and signaling compatibility apply in addition to the profile weights. |

These maps and the relationship map require recognized keys, finite nonnegative weights, and a positive total. An omitted or zero-weight option is disabled. The generator normalizes weights among the options eligible for each draw. Category multipliers apply where the shared model specifies them. Every enabled signaling protocol needs a compatible media and codec combination. For each enabled category that can produce an answered call, this check also applies after category multipliers. A queue profile must enable Answered and Canceled. When queued Support is enabled, it also requires a positive `customer_support` relationship weight.

### Optional scenario blocks

| Block | Structure and effect |
|---|---|
| `hierarchy` | Finite nonnegative multipliers `direct`, `upward`, `senior_peer`, and `cross_branch` used in ordinary callee selection. Enables Enterprise reporting assignments and requires one CEO and one manager per modeled department. |
| `queue` | `staffing` maps hour keys from 08 to 21 to positive integer staffing counts. `patience_median_seconds`, `patience_sigma`, `service_target_seconds`, and `redial_window_minutes` must be positive. `wrap_up_seconds` must be nonnegative. `redial_probability` is a probability. Requires one manager and at least one team lead, support agent, and customer. |
| `duration_model` | Object with `kind` and distribution parameters. `lomax` uses positive `shape` and `scale_seconds`. `lognormal` uses positive `median_seconds` and nonnegative log-scale `sigma`. Parameters must be finite. The generator tries up to 200 lognormal draws to obtain a value inside the category range and falls back to a conditional quantile draw if those attempts miss. With this block omitted, the generator draws whole seconds uniformly from the category bounds. |
| `early_media` | `ringback_probability`, `queue_announcement_probability`, and positive integer `max_duration_ms`. Enables modeled SIP early media within ringing or queue wait. |
| `graph_review_ranges` | Optional graph metric bounds, including nested named community and degree-bin bounds. Used for report review rather than session generation. See the [extension guide](README.md#reviewing-statistical-distributions) for metrics and allowed ranges. |

### Optional packet trace configuration

With `--media-trace`, the scenario may supply `trace_network`. Accepted fields are `delay_ms` (25), `jitter_ms` (0), `playout_delay_ms` (100), `burst_start_probability` (0), and `burst_end_probability` (1). Timing values must be finite and between 0 and 3,600,000 milliseconds. Probabilities must be between 0 and 1. The trace writer rejects unknown fields and checks that delay plus jitter fits the unsigned 32-bit RTP tick range at each used clock rate.

## Conference settings

Omitting `conference` or setting `enabled` to false selects v1. Both supplied conference profiles set `conference.enabled` to true and inherit the effective defaults below. Preflight checks the topology, probabilities, ordered integer ranges, role weights, compatible RTP formats and network profile references.

| Key under `conference` | Default and meaning |
|---|---|
| `topology`, `min_attendance_ms` | `audio_mcu`, 1,000 ms minimum per additional attendance interval |
| `enterprise.eligible_categories`, `selection_probability`, `human_count_range` (under `enterprise`) | Business and administrative answers, 0.15 selection probability, 3–6 requested humans including the routed pair |
| `enterprise.invitee_weights` | Reporting line 4, same department 2, other internal 1 |
| `enterprise.late_join_probability`, `early_leave_probability`, `rejoin_probability` | 0.30, 0.20 and 0.10. Join and departure offsets default to 5–30 s, rejoin gaps to 2–10 s. Range fields are in ms. |
| `support.selection_probability`, `support.join_after_answer_ms_range`, `support.supervisor_roles` | 0.10, [5000, 30000], team lead then support manager |
| `speech.talk_ms_range`, `speech.silence_ms_range` | [400, 2400] and [300, 1800] |
| `media.codec_weights_by_role`, `media.network_profiles`, `media.network_profile_by_role` | Optional roster-role codec weights, named impairment profiles, and per-role uplink/downlink profile IDs. Unassigned paths use `default`. |
| `quality.mos_model_id` | Null. The current implementation supports no MOS model. |

## Shared model

| Field | Structure and use |
|---|---|
| `categories` | Category name to definition. Each definition contains `seconds` as the lower and upper base connected-duration bounds, `hours` as the inclusive start and exclusive end in local hours, `roles` as an eligible-role list, and `patterns` as an ordinary pattern weight map. It also contains the `outcome`, `signaling`, and `codecs` multiplier maps. An empty multiplier map leaves the scenario weights unchanged. |
| `activity` | Activity level to ordinary caller-selection weight. The shipped model uses low 1, medium 2, and high 4. |
| `behavior` | User behaviour profile to pattern multiplier map. Profile keys correspond to low, medium, high, burst, and periodic. |
| `patterns` | Pattern name to connected-duration multiplier. The supplied model includes routine, periodic, burst, occasional, return, and retry. Category pattern keys must resolve here. |
| `rtp_formats` | Required for codecs actually used in traces. Each format sets integer `clock_hz` from 1 to 4,294,967,295, integer `payload_type` from 0 to 127, and finite positive `frame_ms`. A packet must span whole frames and a whole number of RTP clock ticks. |
| `codec_packet_ms` | Codec to a positive integer packet interval in milliseconds. Used to round connected and early-media durations and estimate packet counts. |
| `compatibility` | Signaling protocol to media protocol to a list of compatible codec names. Codec names must resolve to interval entries. The shipped combinations are SIP/RTP, SIP/SRTP, and H.323/RTP. |

Keep shared-model references consistent when supplying a replacement model. The Python preflight checks required objects, field types, duration and hour bounds, pattern and codec references, weights, and effective media combinations. Category hour bounds are integer values in [0, 24] with an exclusive end. Duration bounds are ordered, nonnegative values and must be integers when using the uniform default. Schedule feasibility also depends on the generated roster and candidate arrivals.

## Settings fixed by the implementation

Role definitions, participant ID and extension formats, the default roster activity and behaviour assignment probabilities, shift and community assignment, relationship-pool membership rules, and within-hour placement algorithms live in Python. The scenario and model JSON can tune the values listed above. Adding a new role or replacing a routing mechanism requires generator changes.

See the [Environment Configuration Specification](environment-configuration-specification.md) for the operating differences between the two examples, and the [Dataset Validation Specification](dataset-validation-specification.md) for validation and review rules.
