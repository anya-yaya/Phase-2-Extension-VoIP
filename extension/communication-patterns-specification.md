# Communication Pattern Specification

This specification describes how the Phase 2 VoIP generator models call frequency, duration, timing, interactions, and outcomes in the Enterprise and Customer Support Center extension scenarios. The category describes the purpose of the attempt. The pattern describes its recurrence, timing, or link to an earlier attempt. Both are recorded in `session_context.csv`.

## Behaviour by communication category

| Category | Base pattern weights | Base connected duration | Behaviour in the extension profiles |
|---|---|---:|---|
| Business | Routine 7, periodic 3 | 45–300 s | Routine work coordination and recurring check-ins. Enabled in both scenarios. |
| Support | Routine 6, burst 4 | 60–420 s | Customer-to-agent demand. The Customer Support queue assigns routine outside peak hours, burst during peak hours, and retry for linked redials. |
| Administrative | Periodic 7, routine 3 | 20–150 s | Recurring scheduling, approvals, and operational coordination. Enabled in both scenarios. |
| Emergency | Burst 9, routine 1 | 10–90 s | Urgent coordination with a strong burst preference. Enabled in Enterprise. |
| Personal | Occasional 9, routine 1 | 30–360 s | Informal conversations with an occasional pattern preference. Enabled in Enterprise. |

For new ordinary calls, the generator multiplies the category's base pattern weights by the caller's behaviour-profile adjustments and by applicable time-of-day factors, then draws a pattern from the resulting weights. This only adjusts patterns present in the category. A linked ordinary follow-up inherits the parent's category and uses `return` or `retry`.

| Caller behaviour profile | Assignment probability | Ordinary pattern multiplier |
|---|---:|---|
| Low | 15% | Occasional ×3 |
| Medium | 40% | Routine ×2 |
| High | 15% | Routine ×2 and burst ×1.4 |
| Burst | 15% | Burst ×3 |
| Periodic | 15% | Periodic ×3 |

## Call frequency

The generator assigns a communication activity level with the same probabilities across roles. This is a separate draw from the behaviour profile.

| Activity level | Assignment probability | Base weight for selecting a new ordinary caller |
|---|---:|---:|
| Very low | Unimplemented | — |
| Low | 25% | 1 |
| Medium | 55% | 2 |
| High | 20% | 4 |

The generator multiplies the base caller weight by the scenario's role weight. Availability, category eligibility, daily outgoing caps, and routing affect observed counts. Queue and history paths have their own caller-selection rules. Both extension scenarios target 600 attempts across 60 roster users and seven days, or about 1.43 outgoing attempts per roster user per day. Individual users can place more, fewer, or zero calls.

## Duration characteristics

Short, medium, and long are possible analytical labels. The generator stores numeric durations and provides no built-in thresholds or assignments for those labels. Each answered call receives a base connected duration from its category range using a bounded Lomax draw in Enterprise or a bounded lognormal draw in Customer Support.

| Assigned pattern | Connected-duration multiplier |
|---|---:|
| Routine | 1.00 |
| Periodic | 0.80 |
| Burst | 0.65 |
| Occasional | 1.25 |
| Return | 0.80 |
| Retry | 0.75 |

The generator scales the base draw by the pattern multiplier and rounds to a whole codec packet interval. The final connected duration can fall outside the base category range. Total elapsed duration includes setup or queue wait, ringing, and connected time. Unanswered calls have zero connected duration and can still carry SIP early media. For duration analysis, derive connected time by subtracting `early_media_duration_ms` in the context record from `media_duration_ms` in the session record.

## Temporal characteristics

Both extension scenarios schedule calls in `Asia/Kolkata`. Opening windows include the start and exclude the end. Normal participation also requires matching active days and hours, observation-active status, an available endpoint line, and remaining daily outgoing allowance for the caller.

| Characteristic | Definition and implementation |
|---|---|
| Business hours only | A category is eligible within a defined workday window. Business and Administrative use 09:00–18:00 local time. Other categories have their own windows. |
| Evening activity | Attempts can start after the main workday. Enterprise gives positive sampling weight through the 18:00 hour. Customer Support gives positive weight through the 21:00 hour, with agents on a late shift from 14:00–22:00. |
| Weekend activity | Both scenarios permit Saturday and Sunday calls. Enterprise uses day weights of 0.12 and 0.08 for Saturday and Sunday. Customer Support uses 0.55 and 0.40, and schedules agents and customers on both weekdays and weekends. |
| Uniform distribution | Each possible start has equal probability within a defined window. The default within-hour draw is uniform by second across the first 55 minutes. The profiles weight hours and days, and Enterprise has additional burst and periodic placement rules. |
| Hour-of-day distribution | `hour_weights` sets relative traffic by local hour. The sampler multiplies the hour weight by the day weight and the sum of the weights of categories open at that hour. Omitted hours have zero weight. |
| Day-of-week distribution | `day_weights` assigns one multiplier per day, Monday through Sunday. It scales every eligible hour of that day. Enterprise reduces weekend activity more sharply than Customer Support. |
| Burst communication events | A concentration of calls in a short interval. In Enterprise, a sampled 10:00 or 15:00 hour has a 65% chance of placing the attempt from 5:00 through 10:59 minutes past the hour. Customer Support uses uniform within-hour placement and labels peak-hour queue attempts burst, except linked redials. |
| Periodic communication events | Activity concentrated around recurring times. Both profiles configure the 09:00 and 16:00 hours as periodic. In Enterprise, sampled starts in those hours have a 65% chance of falling in the first two minutes after minute 0, 15, 30, or 45. The generator has no fixed recurring schedule for specific participants or pairs. |
| Response-call behaviour | An earlier answered ordinary call can trigger a return with caller and callee reversed. Both profiles use `return_probability: 0.22` for a qualifying history candidate. The earlier call must have ended, its start must be within the previous hour, and the participants and category must satisfy the return eligibility checks. |
| Escalation behaviour | An ordinary busy, no-answer, or failed call can trigger a linked retry with the same endpoints. Both profiles use `retry_probability: 0.35` for a qualifying history candidate and the same one-hour start-time window. Customer Support can redial after abandonment with `redial_probability: 0.5` within 90 minutes and may reach a different agent. Ordinary retries use the primary history rules. In v2 a supervisor can join a served queue call after answer under the same session ID. |

For ordinary pattern selection, burst and periodic weights receive ×4 during their respective configured hours and ×0.35 outside them. The assigned pattern and the start-time placement are separate. Ordinary follow-up selection examines up to 40 recent attempts and skips attempts already linked to a parent or already used as a parent. Follow-ups record the previous attempt in `parent_session_id`.

## Interaction characteristics

| Characteristic | Definition and implementation |
|---|---|
| Frequent repeat interactions | Two participants communicate repeatedly. Both profiles give 48 of 60 users four distinct frequent contacts. When ordinary call selection chooses the frequent pool, it considers the caller's available listed contacts. Prior attempts also increase an eligible pair's selection weight. |
| Occasional interactions | Participants communicate sporadically. `occasional` is a pattern label favoured by Personal calls. It sets no pair-level frequency limit. |
| One-time interactions | A pair has exactly one attempt in the observation window. This is an observed result that can arise from any eligible relationship pool. The model assigns no one-time label or quota. |
| Repeat caller–callee probability | The probability of selecting a previous contact again. Within the chosen ordinary relationship pool, the pair receives a multiplier of `1.4 ** min(prior_pair_calls, 5)`. Both directions count toward one pair. The multiplier reaches about 5.38 after five prior attempts. The actual probability depends on the other eligible candidates and their weights. |
| Contact persistence | A relationship continues to influence calls over time. Frequent-contact lists remain fixed during a run, and prior pair counts accumulate without time decay. Runs have independent contact history. |
| Community-based communication | Participants are more likely to select contacts from their own group. During contact-list generation, same-community candidates get four times the weight of other candidates. Ordinary call generation can also select a same-community pool. The separate team pool matches by department, which can include multiple communities in Customer Support. |

## Call outcome characteristics

The scenario assigns ordinary-call baseline weights. Each set below totals 100. The selected category can change those weights before normalization. Ordinary pattern labels do not directly change the outcome probabilities.

| Outcome | Enterprise baseline | Customer Support baseline | Modeled behaviour |
|---|---:|---:|---|
| Answered | 86% | 74% | The call connects and can qualify as the parent of a return. |
| Busy | 4% | 10% | The attempt ends during setup without ringing and can qualify for a retry. |
| No answer | 5% | 10% | The endpoint rings for 15–30 seconds without connecting and can qualify for a retry. |
| Rejected | 2% | 3% | The attempt ends after modeled ringing without connecting. |
| Failed | 2% | 2% | The attempt ends during setup without ringing and can qualify for a retry. |
| Canceled | 1% | 1% | Included in normalization as the sixth ordinary outcome. The queue also uses this outcome for abandonment. |

Business and Administrative multiply the Answered weight by 1.1. Emergency multiplies Answered by 3 and No answer by 0.2. Personal multiplies No answer by 1.7. The shared Support category multiplies Busy by 1.5 and No answer by 1.4 when ordinary outcome selection applies. Rejected and Failed retain their base weights before normalization. For example, Enterprise Business has an effective Answered probability of 94.6 ÷ 108.6, or 87.11%.

Queued Support calls use agent availability and sampled caller patience. An agent becoming available before patience expires produces an answered attempt. A wait that reaches or exceeds patience produces a canceled attempt marked abandoned. Busy, No answer, Rejected, and Failed are unavailable on the queue path. The [Communication Category Specification](communication-category-specification.md) lists the effective ordinary outcome probabilities by scenario and category.

## Measuring behaviour in the exports

Join sessions and context by `session_id` within each run. Use local start times for hour and day distributions, group attempts by both endpoint IDs without regard to direction for pair frequencies, and use `parent_session_id` to identify linked returns and retries. A timestamp histogram measures clustering among accepted attempts. The scheduler processes spare candidates when earlier arrivals leave a shortfall and rejects attempts that conflict with an existing line reservation. A count of pattern labels measures assigned behaviour. Queue status and parent links can distinguish abandonment and redials from ordinary retries.

## Attendance and speech patterns

In a realized Enterprise meeting, an additional human can arrive late, depart early and rejoin once. Follow the same `participant_id` across its attendance intervals. Human speech alternates with silence independently on the session timeline, allowing concurrent talkers. From the first additional human’s join until call end, the bridge sends one mixed downlink per active receiver, excluding that receiver’s own speech. These intervals describe activity within the existing attempt.

## Configuration sources

- [Shared category and pattern rules](../config/model.json)
- [Enterprise extension profile](../config/extension/enterprise.json)
- [Customer Support extension profile](../config/extension/customer-support.json)
- [Traffic and follow-up scheduling](../voip/scheduler.py) and [connected-duration sampling](../voip/session.py)
- [Environment Configuration Specification](environment-configuration-specification.md)
