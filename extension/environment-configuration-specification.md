# Environment Configuration Specification

The Phase 2 extension generates synthetic VoIP participant and call-attempt records for two environments. Enterprise models communication within and across departments and with external partners. Customer Support Center models a staffed inbound queue alongside ordinary internal communication. Both environments support the frozen two-party schema and the opt-in MCU schema.

## Configuration design

The scenario JSON supplies the observation window, population, traffic weights, call limits, outcome weights, and protocol and codec preferences. The shared model JSON supplies category eligibility and opening hours, call-pattern and duration bounds, category multipliers, and signaling/media/codec compatibility. The generator contains participant assignment rules and the hierarchy and queue implementations. A profile can tune those implementations with the options described below.

| File | Purpose |
|---|---|
| [Enterprise example](../config/extension/enterprise.json) | Runnable Enterprise profile, seed 142 |
| [Customer Support Center example](../config/extension/customer-support.json) | Runnable Service Desk profile, seed 183 |
| [Enterprise conference profile](../config/extension/enterprise-conference.json) | Adds MCU meetings to the Enterprise primary schedule, seed 142. |
| [Customer Support conference profile](../config/extension/customer-support-conference.json) | Adds supervisor barge-in to the Support primary schedule, seed 183. |
| [Shared model](../config/model.json) | Default category rules, compatibility, and codec packet intervals |
| [Generator](../generate.py) | Loads and validates configuration, builds users and calls, validates records, and exports the dataset |
| [User Schema Specification](user-schema-specification.md) | Participant field definitions and roster assignment rules |

Run from the project root with Python 3.11 or newer. Use `--config` to select the scenario, `--model` to override the shared model if needed, and `--output` to select the destination.

```powershell
python generate.py --config config/extension/enterprise.json --output extension/sample/enterprise
python generate.py --config config/extension/customer-support.json --output extension/sample/customer-support
```

Each run publishes `users.csv`, `sessions.csv`, `sessions.json`, `session_context.csv`, and `validation.json` under its manifest-selected snapshot. Use dedicated destinations for the two scenarios. The extension IDs are `enterprise` and `customer-support`, while the baseline IDs have a `baseline-` prefix. Session IDs restart each run. Join context to sessions within the same run, and use the manifest’s run identifier when combining datasets. These exports describe modeled call attempts and media metadata.

## Conference mode by environment

Enterprise adds hierarchy-weighted invitees to selected answered calls. Customer Support tests supervisor availability after a served offer has been answered. A busy lead can fall back to the manager. The overlay preserves queue waits, redials, abandonments and time-to-answer for the same seed. Select a fresh output root when switching schema family. See the [configuration defaults](configuration-schema-specification.md#conference-settings).

## Observation period

`start_date` is the first local calendar day, `days` is the observation length, and `timezone` defines local scheduling and outgoing cap boundaries. Both examples run for **seven days**, from **5 January 2026 at 00:00** through the end of **11 January 2026**, in **Asia/Kolkata**. The observation window ends at midnight on 12 January. The seed controls randomized assignments and draws, enabling repeatable results with the same input order and generator and Python versions.

## Communication scale

| Parameter | Implementation | Values in both examples |
|---|---|---|
| Number of users | The generator sums the exact role counts in `population`. | 60 roster users |
| Number of communication sessions | Specify either a fixed `sessions` count or `avg_daily_outgoing`. In average mode, the generator rounds average × roster size × days to a whole attempt, using ties-to-even rounding. | 600 call attempts from the average setting |
| Average calls per user per day | `avg_daily_outgoing` targets outgoing attempts across the full roster and observation window. It includes users and days with zero attempts. `outgoing_role_weights` multiplies the activity weight when selecting new ordinary callers. | Target 1.4285714286, achieved 600 ÷ (60 × 7) ≈ 1.43 |
| Maximum calls per user per day | `max_daily_outgoing` sets the default cap. `max_daily_outgoing_by_role` overrides it per role. The caller's local start date determines the counter. Returns, retries, and redials count toward the cap. Incoming attempts do not consume it. | Default 12, with overrides listed in each profile below |
| Percentage of active users | `active_fraction` determines the size of a seeded sample of observation-active participants, drawn without replacement. Active hours and days further govern normal availability. | 95%, or 57 of 60 eligible users |
| Frequent callers per user | `frequent_fraction` selects list owners, and `frequent_contacts` controls the size of each outgoing contact list. Contacts are unique within a list. Same-community candidates have four times the selection weight of other candidates. There is no separate incoming frequent-caller quota. | 48 users receive 4 contacts each, averaging 3.2 contacts across all roster users |
| Frequency between specific user pairs | `repeat_pair_weight` reinforces prior calls in either direction. Ordinary callee selection multiplies the candidate's weight by `repeat_pair_weight ** min(prior_pair_calls, 5)`. Pair frequencies emerge from selection. The context records each prior pair count. | Weight 1.4, with a maximum repeat multiplier of about 5.38 |

The generator checks that the requested total fits the theoretical capacity under the observation-active roster and applicable caps. A run can also fail if the primary arrivals and bounded spare arrivals cannot accommodate the total. The `outgoing_call_scale` section of a fresh validation report provides the target and achieved averages, overall observed maximum, and per-role totals, averages, effective caps, and observed maxima.

## Traffic distribution

The extension profiles sample local start hours using **hour weight × day weight × the sum of the weights of categories open at that hour**. A missing hour has zero weight. Shared endpoint line capacity (default one), participant schedules, caller caps, and category and queue rules then govern whether a call can proceed. For profiles without explicit hour weights, the generator uses peak versus off-peak and weekday versus weekend fallback weights.

| Setting | Enterprise | Customer Support Center |
|---|---|---|
| Peak hours | 10:00–12:00 and 14:00–16:00 | Same hours |
| Peak hour weights at 10, 11, 14, and 15 | 1.25, 1.10, 1.15, 1.05 | 1.35, 1.20, 1.22, 1.12 |
| Off-peak hours and weights | 08:00 0.35, 09:00 0.80, 12:00 0.55, 13:00 0.65, 16:00 0.80, 17:00 0.45, 18:00 0.16 | 08:00 0.15, 09:00 0.65, 12:00 0.75, 13:00 0.95, 16:00 0.93, 17:00 0.82, 18:00 0.65, 19:00 0.40, 20:00 0.25, 21:00 0.12 |
| Weekday weights, Monday through Friday | 1.00, 1.04, 1.03, 0.98, 0.79 | 1.15, 1.00, 0.99, 1.00, 0.95 |
| Weekend weights, Saturday and Sunday | 0.12, 0.08 | 0.55, 0.40 |
| Burst periods | At 10:00 and 15:00, a 65% draw clusters starts between minute 5:00 and 10:59 of the selected hour. | The queue profile spreads starts across the first 55 minutes of each sampled hour. Queued attempts are labeled burst during peak hours, routine otherwise, and retry for linked redials. |

Both profiles set `burst_hours` to 10 and 15 and `periodic_hours` to 9 and 16. For ordinary pattern selection, the generator multiplies burst and periodic weights by 4 in their respective configured hours and by 0.35 elsewhere. This pattern assignment is separate from timestamp placement.

## Call outcome distribution

The `outcomes` object defines ordinary-call baseline weights. Each set below sums to 100. The effective probability divides the category-adjusted weight by the sum of all adjusted weights. For example, Enterprise business calls multiply the answered weight by 1.1, so the effective answered probability is 94.6 ÷ 108.6 ≈ 87.1%. The shared model also boosts busy and no answer for ordinary support-category calls where applicable, boosts answered and reduces no answer for emergency calls, and boosts no answer for personal calls.

| Outcome | Enterprise base | Customer Support Center base | Modeled result |
|---|---:|---:|---|
| Answered | 86% | 74% | The call connects. |
| Busy | 4% | 10% | The attempt ends during setup without ringing. |
| No answer | 5% | 10% | The endpoint rings for 15–30 modeled seconds without a connection. |
| Rejected | 2% | 3% | The attempt ends after modeled ringing without a connection. |
| Failed | 2% | 2% | The attempt ends during setup without ringing. |
| Canceled | 1% | 1% | An ordinary weighted outcome and the label for queue abandonment. |

Queued support calls are answered when an agent becomes available before the sampled caller patience expires. They are canceled as abandoned when the wait reaches that patience. The queue rechecks the staffed roster when a wait crosses an hour boundary and reserves a served agent from ringing through wrap-up. An ordinary call can finish before a future queue booking. Staffing, shared line capacity, workload, wrap-up, and patience therefore determine the queue's realized outcome distribution.

## Organizational structure and network

Enterprise uses a **department-based hierarchy**. Customer Support Center uses a **team-based hierarchy within one Support department**. The `population` counts define the roster size and role mix. Enterprise's `hierarchy` object enables reporting links and controls relationship weights. Customer Support's `queue` object enables shift and team assignment and controls service operations. External participants sit outside both internal reporting hierarchies.

| User segment | Configured subnet | Usable host range | Enterprise example | Customer Support Center example |
|---|---|---|---|---|
| Internal | `192.0.2.0/24` | `192.0.2.1`–`192.0.2.254` | `192.0.2.1`–`192.0.2.50` | `192.0.2.1`–`192.0.2.25` |
| External | `198.51.100.0/24` | `198.51.100.1`–`198.51.100.254` | `198.51.100.1`–`198.51.100.10` | `198.51.100.1`–`198.51.100.35` |

The `network` object configures separate, non-overlapping IPv4 documentation subnets. The generator allocates the next usable host from the appropriate pool based on user type and checks address uniqueness within the run. All departments and teams share their scenario's internal pool. The segmentation is logical and allows cross-segment calls. Routing, firewalls, NAT, and signaling or media intermediaries are outside this endpoint-address model.

## Protocol and codec distribution

The `signaling`, `media`, and `codecs` objects configure usage weights. The generator selects signaling for every attempt. When a call carries modeled media, it selects a compatible media protocol and then a compatible codec. Answered calls have connected media, and SIP attempts can also have early media when configured.

| Parameter | Enterprise weights | Customer Support Center weights |
|---|---|---|
| Signaling | SIP 80, H.323 20 | SIP 96, H.323 4 |
| Media | RTP 58, SRTP 42 | RTP 72, SRTP 28 |
| Codecs | PCMU 32, PCMA 18, Opus 25, G.722 18, G.729 7 | PCMU 35, PCMA 25, Opus 30, G.729 10 |

The shared model allows RTP and SRTP under SIP and RTP under H.323. Opus is limited to SIP. PCMU, PCMA, G.722, and G.729 are compatible with all three modeled combinations. G.722 is omitted from the Customer Support profile. Business calls multiply H.323 and G.722 weights by 1.3 and 1.5, respectively. Support boosts SIP ×1.3, PCMU ×1.4, and PCMA ×1.3. Administrative boosts PCMA ×1.2, emergency boosts SIP ×1.3 and PCMU ×1.2, and personal boosts Opus ×1.4. These adjustments apply where the profile enables the category and option. Selection weights are normalized among eligible candidates. The five enabled codecs have a modeled 20 ms packet interval.

## Scenario profiles

### Enterprise Environment

- **Population and roles.** The CEO in Executive oversees five department managers, who supervise 44 employees in Engineering, Operations, IT, Finance, and Administration. The 50 internal participants communicate with 10 external contacts in partner communities.
- **Communication scale.** The profile targets 600 attempts at about 1.43 outgoing attempts per roster user per day. Managers have ordinary caller weight 1.25, employees 1, and the CEO and external contacts 0.75. The daily cap is 8 for the CEO and external contacts and 12 for managers and employees.
- **Communication categories and patterns.** Business 58, administrative 25, emergency 3, and personal 14 are the category weights. Same-department, reporting-line, and frequent-contact interactions are favored. Repeat calls, return calls, retries, and cross-department and partner communication are represented. A category-bounded Lomax duration model provides a mixture of short and longer calls.
- **Traffic behaviour.** Daytime traffic has morning and afternoon peaks, intra-hour burst clustering, and sharply reduced weekends. Ordinary participant windows are drawn from 08:00–17:00, 09:00–18:00, and 10:00–20:00. The configured hourly traffic weights govern when starts are sampled.
- **Outcomes, protocols, and codecs.** The Enterprise column in the distribution tables gives the full weights. The profile favors answered calls and SIP, retains H.323 for some attempts, and includes G.722 among five enabled codecs. SIP ringback early media has a configured probability of 0.25 when the ringing window allows it.
- **Example use cases.** Compare intra- and cross-department communication, analyze reporting-line and partner interactions, identify repeat pairs and bursts, or profile codec use by call category.

### Customer Support Center

- **Population and roles.** One support manager oversees four leads, each with five agents. The 25 internal users share the Support department. The 35 customers are external and belong to customer communities.
- **Communication scale.** The profile targets 600 attempts at about 1.43 outgoing attempts per roster user per day. Ordinary caller weights are 0.75 for the manager, 1.25 for leads, and 1 for agents and customers. Daily caps are 8 for the manager and agents, 10 for leads, and 12 for customers.
- **Communication categories and patterns.** Support 80, business 10, and administrative 10 are the category weights. Customers initiate queued support calls. The generator uses the configured one or two agent positions per staffed hour, applies 25 seconds of agent wrap-up after served calls, and can link redials to abandoned attempts. Ordinary business and administrative calls coexist with queue traffic. Connected durations use a category-bounded lognormal model.
- **Traffic behaviour.** Customers are available 08:00–22:00 on all days. Agents alternate between 08:00–16:00 and 14:00–22:00 and also work both day types in the model. The profile has the same peak hours as Enterprise, extends traffic into the evening, and preserves more weekend demand.
- **Outcomes, protocols, and codecs.** The Customer Support column in the distribution tables gives the full ordinary-call weights. Queue wait and caller patience determine support outcomes. Signaling strongly favors SIP, and four codecs are enabled. SIP early-media settings use 0.25 for eligible ordinary ringback and 0.8 for an eligible queue announcement during a positive wait.
- **Example use cases.** Evaluate wait times, abandonment, redial rates, and the share served within the configured 20-second target. Compare workloads by shift, vary staffing or wrap-up to study modeled effects, and analyze protocol use across ordinary and queued calls.

The common exports support comparisons of traffic, categories, outcomes, and protocol or codec usage across environments. Session context supports scenario-specific analyses such as reporting relationships and queue behavior. The weights are synthetic modeling assumptions. New environments can reuse supported roles. New role definitions or routing policies require Python changes as well as a scenario profile.
