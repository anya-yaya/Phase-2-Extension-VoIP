# User Schema Specification

This specification describes how the Phase 2 extension generates synthetic communication participants for the Enterprise and Customer Support scenarios. Each participant is a modeled caller or callee. The generator writes one row per participant to `users.csv`, and each session references that roster through `caller_id` and `callee_id`.

## Roster identity and v2 attendance

`users.csv` identifies people across attempts within one run. In `participants.json`, a human row has a session-specific `participant_id`, a `session_id`, a roster `user_id`, a session role and send/receive permissions. For example, a roster team lead can hold the session role `supervisor`. Streams reference participant IDs at both ends.

Attendance spans are half-open `[joined_at, left_at)` UTC intervals indexed from zero. A rejoin adds an interval to the same participant. Human talk spurts reference their attendance interval. An `MCU_BRIDGE` row has role `bridge`, null `user_id`, and attendance from MCU activation to call end. Human counts and co-attendance exclude it. Unanswered attempts retain their routed endpoints and have no connected attendance.

## Generation mechanism

1. The generator loads the selected scenario profile and the shared model rules. It validates the configured roles, population counts, and network pools, then initializes a dedicated roster RNG from the scenario seed.
2. It traverses the profile's `population` entries in configuration order and creates the specified number of users for each role. Each participant receives a run-local ID, a dialing address, an IP address, and role-based organizational and communication attributes. Seeded draws assign initial schedules, activity levels, behaviour profiles, and groups where applicable.
3. It samples the observation-active subset without replacement. Both extension profiles set `active_fraction` to 0.95, which selects 57 of 60 participants. The Enterprise extension assigns reporting relationships. The Customer Support extension assigns team membership, reporting relationships, and schedules for agents and customers.
4. It samples the participants who receive frequent-contact lists and selects distinct contacts for each list using the finalized communities.
5. It generates and validates call sessions, then exports the full participant roster, including users outside the observation-active subset. With the same ordered inputs and generator and Python versions, the seed reproduces the randomized roster.

The source is [voip/population.py](../voip/population.py). Scenario settings are in the [Enterprise profile](../config/extension/enterprise.json) and [Customer Support profile](../config/extension/customer-support.json). The [shared model](../config/model.json) defines category eligibility and the weights used during session generation.

## User attributes

| Attribute | CSV field and representation | Generation and use |
|---|---|---|
| User ID | `user_id`, text | Assigns a single sequence across all roles, starting at `USR-0001`. The number is padded to at least four digits. Both samples end at `USR-0060`. IDs restart every run. Use a run identifier with `user_id` when combining rosters. |
| User type | `user_type`, `internal` or `external` | Classifies `customer` and `external_contact` as external. Other supported roles are internal. This controls the IP pool, SIP domain, and organization assignment. |
| Phone number / extension | `extension`, text | Adds 2000 to the participant sequence number. For example, `USR-0042` receives `2042`. Both user types receive synthetic extensions. Public telephone numbers are outside the model. |
| SIP identifier | `sip_id`, text | Constructs a SIP URI for every participant from the lowercase user ID and the assigned domain, such as `sip:usr-0001@office.example`. Both SIP and H.323 session records reference the participant through `user_id`. |
| IP address | `ip_address`, IPv4 text | Takes the next usable host address from the user's type-specific subnet. Session exports copy the participant addresses into `caller_ip` and `callee_ip`. |
| Department / group | `department` and `community`, text | Internal participants have a department and a community. External participants have a blank department and a role-specific community. Customer Support uses numbered communities to group agents and leads within a single Support department. |
| Organization / domain | `organization` and `domain`, text | Internal users inherit the profile organization, `Enterprise` or `Service Desk`, and the domain `office.example`. External users take their group name as the organization and use `customers.example`. |
| Active hours | `active_hours_local`, JSON array of two integer hours | Normally samples uniformly from `[8, 17]`, `[9, 18]`, and `[10, 20]`. The Customer Support extension overrides agents and customers with scenario-specific windows. Availability includes the start hour and excludes the end hour. |
| Communication activity level | `activity_level`, `low`, `medium`, or `high` | Assigns levels with probabilities 25%, 55%, and 20%. During ordinary caller selection, eligible users receive relative weights of 1, 2, and 4, respectively. |
| Preferred communication categories | `preferred_categories`, JSON array of category names | Includes each category whose shared role rules or extension role mappings cover the user. In ordinary calls, the caller must qualify for the category and a callee who qualifies receives a 2× selection-weight multiplier within the selected relationship pool. |
| Frequent contacts list | `frequent_contacts`, JSON array of user IDs | Samples list owners without replacement and assigns up to four distinct contacts per owner in these profiles. The owner is excluded. A candidate in the same community gets weight 4 and any other candidate gets weight 1. Lists are directional and may include either user type. |
| Preferred active days | `active_days`, `weekdays`, `weekends`, or `both` | Initially draws with probabilities 75%, 5%, and 20% for most roles and 50%, 5%, and 45% for support agents. The Customer Support extension sets agents and customers to `both`. Weekdays are Monday through Friday. |
| User role | `role`, configured role name | Creates exactly the number of participants specified for each role. Roles control classification, category eligibility, group assignment, and applicable reporting or shift rules. |
| Communication behaviour profile | `behavior_profile`, `low`, `medium`, `high`, `burst`, or `periodic` | Assigns profiles with probabilities 15%, 40%, 15%, 15%, and 15%, respectively. This separate draw influences ordinary call pattern selection. |

The export also contains `active_in_observation`, written as the literal `true` or `false` in CSV to mark the subset eligible to participate, and `reports_to_user_id`, which contains a supervisor's run-local ID or a blank value in the extension rosters. Normal availability requires the observation flag, a matching active day, and a time inside the active window. The scheduler also tracks line occupancy separately from roster availability. The validator checks the roster's role counts against `population` and each user's ID against the roster key. The session generator can use observation-active participants outside normal availability for emergency calls when fewer than two are normally available and emergency calling is enabled.

## User population characteristics

The counts below describe the version 2.1 reference [Enterprise roster](sample/enterprise/users.csv) and [Customer Support roster](sample/customer-support/users.csv). Counts include all roster members. Assignment probabilities describe the model and can yield different observed counts with another seed.

### Population, roles, departments, and communities

| Characteristic | Enterprise | Customer Support |
|---|---|---|
| Total users | 60 | 60 |
| Observation-active users | 57 (95%) | 57 (95%) |
| Internal users | 50 (83.3%) | 25 (41.7%) |
| External users | 10 (16.7%) | 35 (58.3%) |
| Roles | CEO 1, department manager 5, employee 44, external contact 10 | Support manager 1, team lead 4, support agent 20, customer 35 |
| Departments | Executive 1, Engineering 10, Operations 10, IT 10, Finance 10, Administration 9, blank 10 | Support 25, blank 35 |
| Internal communities | Executive 1, Engineering 10, Operations 10, IT 10, Finance 10, Administration 9 | Support 1, Support teams 1–4 with 6 each |
| External communities | Partner North 3, Partner South 4, Partner West 3 | Customer North 11, Customer South 10, Customer West 14 |

Enterprise distributes managers and employees in separate round-robin passes over Engineering, Operations, IT, Finance, and Administration. Employees report to their department manager, and department managers report to the CEO. Customer Support creates one numbered community per lead, then assigns agents to leads in round-robin order. Each lead reports to the support manager. External users receive a seeded random group from the options for their role.

### Identifier ranges and IP allocation

| Profile | Internal user IDs | External user IDs | Internal host addresses | External host addresses |
|---|---|---|---|---|
| Enterprise | `USR-0001`–`USR-0050` | `USR-0051`–`USR-0060` | `192.0.2.1`–`192.0.2.50` | `198.51.100.1`–`198.51.100.10` |
| Customer Support | `USR-0001`–`USR-0025` | `USR-0026`–`USR-0060` | `192.0.2.1`–`192.0.2.25` | `198.51.100.1`–`198.51.100.35` |

Both profiles configure `192.0.2.0/24` for internal users and `198.51.100.0/24` for external users. The generator requires non-overlapping IPv4 subnets within the RFC 5737 documentation ranges and validates address uniqueness within a run. Each pool advances independently, starting at its first usable host. An exhausted pool raises an error identifying the user type.

### Activity and behaviour distributions

| Activity level | Assignment probability | Ordinary caller weight | Enterprise | Customer Support |
|---|---:|---:|---:|---:|
| Low | 25% | 1 | 14 | 18 |
| Medium | 55% | 2 | 30 | 30 |
| High | 20% | 4 | 16 | 12 |

| Behaviour profile | Assignment probability | Ordinary pattern multiplier | Enterprise | Customer Support |
|---|---:|---|---:|---:|
| Low | 15% | Occasional ×3 | 11 | 12 |
| Medium | 40% | Routine ×2 | 21 | 22 |
| High | 15% | Routine ×2, burst ×1.4 | 9 | 6 |
| Burst | 15% | Burst ×3 | 10 | 9 |
| Periodic | 15% | Periodic ×3 | 9 | 11 |

The activity weight applies after availability, category eligibility, and the daily outgoing-call cap determine who can place an ordinary call. Behaviour multipliers act on the category's pattern weights. Burst and periodic also receive a ×4 multiplier during their respective configured hours and ×0.35 outside those hours. Queued support calls use queue routing and label linked redials as retry, other peak-hour attempts as burst, and other attempts as routine.

### Frequent-contact coverage and averages

| Metric | Enterprise | Customer Support |
|---|---:|---:|
| Users with a frequent-contact list | 48 (80%) | 48 (80%) |
| Total directed contact entries | 192 | 192 |
| Average contacts across all 60 users | 3.2 | 3.2 |
| Average contacts among users with a list | 4.0 | 4.0 |

Both profiles set `frequent_fraction` to 0.8 and `frequent_contacts` to 4. The generator rounds the product of the population and the fraction to select list owners. It draws each owner's contacts without replacement and caps the list at the number of other users in the roster. During ordinary session generation, available contacts from the caller's list form the frequent relationship pool.

### Internal and external communication preferences

For ordinary calls, the generator chooses among relationship pools with available candidates. In Enterprise, the team, manager–employee, and frequent pools have weights 26, 24, and 21. The external pool, which contains candidates of the opposite user type, has weight 10. Pools can overlap, so the weight of the external pool alone does not determine the share of cross-type calls. In Customer Support, queue routing sends customer support calls to agents, while other calls can use ordinary relationship selection.

| Direction | Enterprise call attempts | Customer Support call attempts |
|---|---:|---:|
| Internal → internal | 487 (81.2%) | 69 (11.5%) |
| Internal → external | 64 (10.7%) | 11 (1.8%) |
| External → internal | 42 (7.0%) | 520 (86.7%) |
| External → external | 7 (1.2%) | 0 (0.0%) |

Direction counts use all 600 call attempts per scenario and join the caller and callee IDs to their roster types. [Enterprise sessions](sample/enterprise/sessions.json), [Customer Support sessions](sample/customer-support/sessions.json)

### Active hours and days

Both profiles use `Asia/Kolkata`. In Customer Support, the generator alternates agents between 08:00–16:00 and 14:00–22:00 in roster order and assigns customers 08:00–22:00. The manager and leads retain their initial draws.

| Active hours (local) | Enterprise | Customer Support |
|---|---:|---:|
| 08:00–17:00 | 23 | 1 |
| 09:00–18:00 | 15 | 3 |
| 10:00–20:00 | 22 | 1 |
| 08:00–16:00 | 0 | 10 |
| 14:00–22:00 | 0 | 10 |
| 08:00–22:00 | 0 | 35 |

| Active days | Enterprise | Customer Support |
|---|---:|---:|
| Weekdays only | 45 | 5 |
| Weekends only | 3 | 0 |
| Weekdays and weekends | 12 | 55 |

### Preferred communication categories

Each count is the number of users whose roster lists the category. A user can appear in multiple rows. The profile separately determines which categories can generate calls. Enterprise enables business, administrative, emergency, and personal. Customer Support enables support, business, and administrative.

| Category | Enterprise internal (50) | Enterprise external (10) | Customer Support internal (25) | Customer Support external (35) |
|---|---:|---:|---:|---:|
| Business | 50 | 10 | 5 | 0 |
| Administrative | 50 | 0 | 25 | 0 |
| Emergency | 50 | 10 | 20 | 35 |
| Personal | 44 | 10 | 20 | 35 |
| Support | 0 | 0 | 20 | 35 |
