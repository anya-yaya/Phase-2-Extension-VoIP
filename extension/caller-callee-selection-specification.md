# Caller–Callee Selection Specification

The Phase 2 extension selects one caller and one callee per call attempt. It uses ordinary relationship-based selection, linked follow-ups, or Customer Support queue routing. This specification covers the current Enterprise and Customer Support profiles.

## Participant selection

1. **Determine availability.** At the sampled local start time, the generator checks each participant's observation-active flag, active days, and active hours. Ordinary endpoints need a free line at arrival and throughout the sampled attempt. Use of a line may end exactly when a future reservation begins. A caller must also be below the daily outgoing cap for their role. A callee can receive a call after reaching their outgoing cap. If fewer than two participants are normally available and Emergency is enabled, the generator can consider observation-active participants outside their normal schedules for Emergency calls.
2. **Select a category.** The generator draws from enabled categories that are open and have an eligible caller. Queued Support also requires an eligible customer and a staffed agent roster at arrival. An agent may become available after the customer joins the queue. Role-based category assignments govern ordinary caller eligibility.
3. **Select the endpoints.** The chosen category can trigger queue routing. Otherwise, a qualifying prior call can supply endpoints for a return or retry. For a new ordinary call, eligible callers are drawn using their activity weight (low 1, medium 2, high 4) multiplied by their configured role weight.
4. **Choose a relationship pool for a new ordinary call.** The generator excludes the caller from available callee candidates and builds the pools below. It draws among nonempty pools with positive configured weights. A candidate can appear in multiple pools.
5. **Choose a callee within that pool.** Each candidate's weight is the product of the repeat-pair factor, category preference factor, and hierarchy factor. The category factor is 2 when the candidate lists the call category and 1 otherwise. Both profiles use a repeat factor of `1.4 ** min(prior_pair_calls, 5)`, with prior attempts counted in either direction. Enterprise applies a hierarchy factor of 3.75 for upward direct reporting, 3 for downward direct reporting, 1.5 for senior peers, 0.8 for other cross-community internal pairs, and 1 otherwise. Customer Support uses a hierarchy factor of 1 in ordinary selection.

The conditional pool probability is its weight divided by the sum of weights of all eligible pools. Each profile's configured weights sum to 100, so a weight would equal a percentage only if all its weighted pools were eligible. Within a pool, the conditional probability of a candidate is their weight divided by the sum of candidate weights. A pair can be reached through more than one pool. Queue calls and linked follow-ups use separate rules, so the pool probabilities apply to new ordinary calls.

## Relationship types and selection probabilities

| Relationship | When candidates qualify | Enterprise weight | Customer Support weight | Frequency mechanism |
|---|---|---:|---:|---|
| Frequent contacts (`frequent`) | The available callee is on the caller's directed frequent-contact list. | 21 | 18 | In both profiles, 48 of 60 users receive four contacts. Lists persist within the run, and prior attempts reinforce the pair. |
| Team members / department-based (`team`) | Caller and callee share a nonempty department. | 26 | 25 | Rewards recurring within-department coordination. In Customer Support this can span numbered teams because all internal users share the Support department. |
| Manager–employee (`manager_employee`) | A direct reports-to link in either direction, or a same-department pair consisting of a legacy `manager` role and a different role. | 24 | 27 | Direct reporting pairs can recur, with additional hierarchy weighting in Enterprise. |
| Customer–support agent (`customer_support`) | The endpoints have customer and support-agent roles. An ordinary call can go in either direction. Queued Support calls always go from customer to agent and explicitly receive this relationship label. | Disabled | 17 for ordinary selection | Queue demand and staffing drive much of its frequency. A linked redial can reach a different agent. |
| Internal–external (`external`) | The candidate has the opposite user type. | 10 | Disabled as a pool | Enterprise can select this pool in either direction. Customer Support still has cross-type calls through queue routing and other pools. |
| Same community (`community`) | Caller and callee share a community, such as a department, a numbered support team, or an external customer community. | 3 | 8 | A dedicated pool favours same-community calls. Same-community contacts also have four times the selection weight during frequent-contact list construction. |
| Cross-department (`cross_department`) | Both endpoints have nonempty and different departments. | 12 | 3, but the current pool is always empty | Enables coordination across departments. The Customer Support roster has only one internal department, so this pool is skipped. |
| Random contacts (`random`) | Any available participant other than the caller. | 4 | 2 | Can produce first-time, one-time, or repeat pairs. The ordinary candidate weighting rules still apply. |

## Typical frequency and duration by relationship

The generator sets no fixed daily or weekly rate for individual relationship types. Their frequency depends on role mix, schedules, eligible pools, history, and queue demand. Duration comes from the call category and assigned pattern, rather than the relationship label. For example, base connected duration is 45–300 seconds for Business and 60–420 seconds for Support. The generator then applies a pattern multiplier and rounds to a codec packet interval.

The table provides concrete reference values for every relationship type from the version 2.1 extension reference runs. **Frequency** is attempts per distinct unordered communicating pair carrying that relationship label over seven days. **Duration** is the median connected time of answered attempts, excluding early media. A pair can contribute to multiple labels. Counts measure the recorded labels, which can be inherited by follow-ups or assigned directly by the queue.

| Relationship | Enterprise attempts | Enterprise attempts per pair | Enterprise median connected seconds | Customer Support attempts | Customer Support attempts per pair | Customer Support median connected seconds |
|---|---:|---:|---:|---:|---:|---:|
| Frequent contacts | 119 | 2.02 | 62.45 | 12 | 1.33 | 118.01 |
| Team members | 178 | 2.31 | 62.56 | 33 | 1.32 | 94.08 |
| Manager–employee | 100 | 3.03 | 67.66 | 28 | 2.15 | 97.60 |
| Customer–support agent | 0 | — | — | 524 | 1.79 | 135.28 |
| Internal–external | 67 | 1.37 | 65.67 | 0 | — | — |
| Same community | 23 | 1.44 | 63.06 | 2 | 2.00 | 115.67 |
| Cross-department | 77 | 1.26 | 72.98 | 0 | — | — |
| Random contacts | 36 | 1.33 | 65.94 | 1 | 1.00 | 129.92 |

A zero means the relationship label did not occur in that run. Inbound queue attempts carry the `customer_support` relationship even when the endpoints are of different user types. These are sample observations rather than configured rates or duration targets.

## Linked follow-ups and queue routing

- **Return.** A qualifying prior answered ordinary call can produce a linked attempt with its endpoints reversed. The new caller must satisfy the outgoing availability and category checks. Both profiles set `return_probability` to 0.22 for qualifying history candidates.
- **Ordinary retry.** A qualifying prior busy, no-answer, or failed call can produce an attempt with the same endpoints. Both profiles set `retry_probability` to 0.35 for qualifying history candidates. Ordinary follow-ups inherit the parent's category and relationship and record its ID in `parent_session_id`.
- **Queued support.** The queue selects an available customer who is below their outgoing cap. It rotates the on-shift agent list by local date, takes the configured staffing count for the hour, and looks for an available agent before caller patience expires. If waiting crosses an hour boundary, it checks the new staffed roster. Served reservations include ringing, conversation, and wrap-up. The queue can continue to use an earlier staffed booking after a shift ends, while a later service start must use the roster staffed at that time. The callee field identifies the routing destination even when the customer abandons before ringing. An eligible abandoned attempt can produce a linked redial with the same customer and potentially a different agent.

## Example communication relationship scenarios

1. **Enterprise reporting and department overlap.** Administration employee `USR-0016` reports directly to department manager `USR-0006`. When both are available, the manager can be selected from the team, manager–employee, community, or random pool. On a Business call from the employee with two prior attempts between the pair, the manager's candidate weight is 14.7 from a repeat factor of 1.96, a category factor of 2, and an upward hierarchy factor of 3.75. The final probability also depends on the other candidates in the drawn pool.
2. **Enterprise cross-department and partner calls.** An Engineering user can reach a Finance user through the cross-department pool, or an external partner through the external pool. If only the cross-department, external, and random pools are eligible for a draw, the cross-department probability is 12 ÷ (12 + 10 + 4), about 46.2%. The external probability in that draw is about 38.5%.
3. **Customer Support team coordination and queue service.** A lead making an ordinary Administrative call can reach an agent from another numbered team through the team pool, since both belong to Support. The community pool instead limits that call to the lead's numbered community. For a queued Support call, a customer's destination comes from staffing and agent availability. If the customer abandons and later redials, the follow-up can reach another agent and still carry the `customer_support` label.

## Additional attendees in v2

The routed pair and its history are fixed before conference admission. The scheduler replays all primary reservations, including queued customers and served-agent wrap-up, then processes eligible answers by answer time and session ID. Enterprise ranks distinct internal invitees by reporting link, department and other internal membership. Proposed attendance must fit the invitee’s shifts and available lines.

On a served Support offer, the agent’s team lead is tried first, then the support manager if eligible. An admitted supervisor can send and receive. If the call is too short or no candidate fits, the pair continues alone. Inspect `conference_decisions.json` for candidate timings and rejection reasons and `participants.json` for actual attendance.

## Export fields and sources

Use `caller_id` and `callee_id` from the session export to join to the run's user roster. The context export records `relationship`, `prior_pair_calls`, and `parent_session_id`, plus reporting direction and queue fields where applicable. The recorded relationship is the selected or assigned label for the attempt. Other relationships may also apply to the same pair.

- [Generator and relationship rules](../voip/scheduler.py)
- [Enterprise profile](../config/extension/enterprise.json)
- [Customer Support profile](../config/extension/customer-support.json)
- [Shared model](../config/model.json)
- [Communication Category Specification](communication-category-specification.md)
- [Communication Pattern Specification](communication-patterns-specification.md)
