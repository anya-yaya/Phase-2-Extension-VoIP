# Communication Category Specification

The Phase 2 VoIP generator uses a communication category to represent the purpose of a synthetic call attempt. The shared model defines five categories. Each scenario profile chooses which categories to enable and assigns relative occurrence weights. These are modeling assumptions for the synthetic dataset.

## How to read the category definitions

- **Participants** identifies eligible caller roles in the enabled extension profiles. Ordinary callees come from the selected relationship pool. An eligible callee who also lists the category receives twice the selection weight within that pool. Queued support calls use customer-to-agent routing.
- **Typical duration** is the model's base connected-duration range for answered calls. Enterprise uses a bounded Lomax draw, and Customer Support uses a bounded lognormal draw. The generator then applies a pattern multiplier and rounds to a codec packet interval, so final connected durations can fall outside the base range. Total elapsed duration also includes setup or queue wait and ringing.
- **Typical frequency** describes recurrence patterns and the category's relative prominence. The model does not assign a fixed number of attempts per day to a category. The pattern weights below can be adjusted at generation time by caller behaviour and time-of-day rules. Linked attempts and queued calls have their own pattern rules.
- **Typical time of day** is the category's local opening window, with the start included and the end excluded. Both examples use `Asia/Kolkata`. Scenario traffic weights, participant schedules, endpoint line capacity, and daily caps further constrain calls.

## Category definitions

| Category | Description | Typical participants | Base connected duration | Typical local time of day | Typical frequency and pattern |
|---|---|---|---|---|---|
| **Business** (`business`) | Work coordination, decisions, and discussions with partners. | Enterprise callers include the CEO, department managers, employees, and external contacts. Customer Support callers include the support manager and team leads. | 45–300 s | 09:00–18:00 | Most heavily weighted Enterprise category. Base patterns are routine 7 and periodic 3. A secondary category in Customer Support. |
| **Support** (`support`) | Customers request help and agents respond through the staffed queue. | Customers initiate queued calls and the queue routes them to on-shift support agents. | 60–420 s | The shared window is 08:00–20:00. Customer Support uses its staffing window of 08:00–22:00. | Most heavily weighted Customer Support category. The shared base patterns are routine 6 and burst 4. The queue labels peak-hour attempts as burst, other attempts as routine, and linked redials as retry. |
| **Administrative** (`administrative`) | Scheduling, approvals, and internal operational follow-ups. | Enterprise callers include the CEO, department managers, and employees. Customer Support callers include the support manager, team leads, and agents. | 20–150 s | 09:00–18:00 | Recurring coordination. Base patterns are periodic 7 and routine 3. It is the second-highest weighted category in Enterprise and ties business in Customer Support. |
| **Emergency** (`emergency`) | Urgent notifications and brief coordination about time-sensitive incidents. | Enterprise callers include the CEO, department managers, employees, and external contacts. | 10–90 s | The category is open 00:00–24:00. Actual sampling follows the Enterprise traffic schedule, which gives weight to hours 08:00 through 18:00. | Lowest Enterprise category weight, with a strong burst tendency. Base patterns are burst 9 and routine 1. |
| **Personal** (`personal`) | Informal conversations between participants. | Enterprise callers include employees and external contacts. | 30–360 s | 08:00–21:00 at the category level, subject to the shorter Enterprise traffic schedule. | Mainly occasional. Base patterns are occasional 9 and routine 1. |

## Relative occurrence probability

The `categories` object assigns the following base weights. Each profile's enabled weights sum to 100. When every enabled category is eligible, an initial category draw uses these values as percentages. Otherwise, the generator normalizes the remaining weights among categories open at that hour with eligible callers and, for queued support, eligible customers and an on-shift staffed agent at arrival. Realized shares vary with the traffic schedule, call history, routing, and seeded draws.

| Category | Enterprise weight | Customer Support weight |
|---|---:|---:|
| Business | 58 | 10 |
| Support | Disabled | 80 |
| Administrative | 25 | 10 |
| Emergency | 3 | Disabled |
| Personal | 14 | Disabled |

For example, when only Business and Administrative are eligible in Enterprise, their initial selection probabilities are approximately 69.88% and 30.12%, from weights 58 and 25. Return calls and retries can inherit the category of a previous attempt under the generator's history rules.

## Typical call outcome distribution

For ordinary calls, the generator multiplies scenario outcome weights by the selected category's adjustments, then normalizes across all six outcomes. Business and Administrative boost Answered by ×1.1. Emergency boosts Answered by ×3 and reduces No answer by ×0.2. Personal boosts No answer by ×1.7. The table gives effective per-attempt probabilities, rounded to two decimal places.

| Profile and category | Answered | Busy | No answer | Rejected | Failed | Canceled |
|---|---:|---:|---:|---:|---:|---:|
| Enterprise Business | 87.11% | 3.68% | 4.60% | 1.84% | 1.84% | 0.92% |
| Enterprise Administrative | 87.11% | 3.68% | 4.60% | 1.84% | 1.84% | 0.92% |
| Enterprise Emergency | 96.27% | 1.49% | 0.37% | 0.75% | 0.75% | 0.37% |
| Enterprise Personal | 83.09% | 3.86% | 8.21% | 1.93% | 1.93% | 0.97% |
| Customer Support Business | 75.79% | 9.31% | 9.31% | 2.79% | 1.86% | 0.93% |
| Customer Support Administrative | 75.79% | 9.31% | 9.31% | 2.79% | 1.86% | 0.93% |
| Customer Support queued Support | Wait is shorter than sampled patience | 0% | 0% | 0% | 0% | Wait reaches or exceeds sampled patience |

For queued Support, staffing, agent workload, wrap-up time, and sampled caller patience determine the answered and canceled shares. Canceled queue calls are marked abandoned. The shared Support category boosts Busy by ×1.5 and No answer by ×1.4 when ordinary weighted outcome selection applies. The Customer Support extension routes its Support category through the queue.

## Typical protocol and codec preferences

Enterprise starts with signaling weights SIP 80 and H.323 20, and media weights RTP 58 and SRTP 42. Customer Support starts with SIP 96 and H.323 4, and RTP 72 and SRTP 28. The category adjustments below multiply the enabled signaling and codec weights.

| Category | Signaling preference | Codec preference |
|---|---|---|
| Business | H.323 weight ×1.3 | G.722 weight ×1.5. Enterprise enables G.722. |
| Support | SIP weight ×1.3 | PCMU weight ×1.4 and PCMA weight ×1.3. |
| Administrative | Scenario base signaling weights | PCMA weight ×1.2. |
| Emergency | SIP weight ×1.3 | PCMU weight ×1.2. |
| Personal | Scenario base signaling weights | Opus weight ×1.4. |

| Codec | Enterprise base weight | Customer Support base weight |
|---|---:|---:|
| PCMU | 32 | 35 |
| PCMA | 18 | 25 |
| Opus | 25 | 30 |
| G.722 | 18 | Disabled |
| G.729 | 7 | 10 |

The category leaves media weights at the scenario baseline. The shared compatibility rules allow RTP or SRTP with SIP and RTP with H.323. Opus is SIP-only. The generator filters by the selected signaling and media combination, then draws from the remaining category-adjusted codec weights. Preflight rejects enabled categories with reachable answered calls that lack a compatible media and codec choice for a reachable signaling protocol. Every attempt has a modeled signaling protocol. Media and codec fields apply to answered calls and can also apply to SIP attempts with early media.

## Category and conference eligibility

Category describes the routed attempt in both export modes. The supplied Enterprise conference profile considers answered `business` and `administrative` attempts. Customer Support considers answered, served queue attempts. A successful overlay sets `session_kind` to `enterprise_meeting` or `support_barge_in` in `sessions_v2.json`. The category, outcome, and attempt count remain those of the primary schedule. Count category frequency from one context row per session ID.

## Configuration sources

- [Shared category and compatibility rules](../config/model.json)
- [Enterprise extension profile](../config/extension/enterprise.json)
- [Customer Support extension profile](../config/extension/customer-support.json)
- [Category selection](../voip/scheduler.py) and [outcome and media draws](../voip/session.py)
- [Environment Configuration Specification](environment-configuration-specification.md)
