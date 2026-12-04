# Session Generation Workflow

A session record represents one synthetic VoIP call attempt. Answered, unanswered, failed, and abandoned attempts each receive their own record. Returns, retries, and queue redials receive new session IDs and reference the earlier attempt through the context export.

## 1. Initialize the environment and generate users

1. **Generate the environment.** The generator loads the scenario selected by `--config` and the shared rules from `config/model.json`, or the model supplied through `--model`. It validates the configuration and initializes named random streams from the scenario seed. The profile controls the observation period, traffic weights, session target, role counts, network pools, and enabled outcomes and protocols. Both extension profiles target 600 attempts from 60 users over seven days.
2. **Generate users.** The generator creates the exact counts in `population`, assigning run-local user IDs, type, IP address, schedules, activity level, behaviour profile, preferred categories, and frequent contacts. It samples the observation-active roster and assigns reporting links or support teams and shifts where configured.
3. **Sample start timestamps.** The generator draws candidate local start times using hourly and day-of-week traffic weights and the sum of the weights of open categories. It selects a within-hour offset and merges primary and spare arrivals chronologically, using spares to fill earlier shortfalls. The local date governs the daily outgoing cap.

See the [Environment Configuration Specification](environment-configuration-specification.md) and [User Schema Specification](user-schema-specification.md).

## 2. Select category, participants, and pattern

For each candidate start, the generator finds available participants. The observation-active flag and local schedules normally determine availability. Ordinary endpoints need a free line. The caller must be below the effective outgoing cap. The generator draws an initial category from enabled categories that are open and have an eligible caller. It uses one of the following paths.

| Path | Caller | Callee | Category and pattern |
|---|---|---|---|
| New ordinary call | Draw from eligible callers using activity weight multiplied by role weight. | Select a nonempty relationship pool, then draw a candidate using prior-pair, category-preference, and hierarchy weights. Exclude the caller. | Use the initial category. Draw a pattern from its weights, adjusted by caller behaviour and time of day. |
| Ordinary return | Use the callee from a qualifying earlier answered attempt. | Use the earlier caller. | Inherit the earlier category and relationship. Assign `return`. |
| Ordinary retry | Reuse the caller of a qualifying earlier busy, no-answer, or failed attempt. | Reuse the earlier callee. | Inherit the earlier category and relationship. Assign `retry`. |
| Customer Support queue | Choose an eligible available customer, or select one with a qualifying abandoned attempt for a linked redial. | Check the staffed roster at arrival and at each hourly boundary before the patience deadline. Reserve a served agent from ringing through wrap-up. | Use `support` and relationship `customer_support`. Assign `burst` during peak hours, `routine` at other hours, or `retry` for a linked redial. |

The generator consults recent history before selecting endpoints for a new ordinary call. A linked follow-up uses the earlier attempt's ID as `parent_session_id`. A queue redial retains the customer and can route to a different agent. An abandoned attempt still records its modeled routing destination. See the [Caller–Callee Selection Specification](caller-callee-selection-specification.md) and [Communication Pattern Specification](communication-patterns-specification.md).

## 3. Assign signaling, determine outcome, and generate media

1. **Assign the session ID and signaling protocol.** The ID is sequential, starting at `VOIP-000001` in each run. With the supplied model, every attempt draws SIP or H.323 using the scenario signaling weights adjusted by category. `signaling_available` is false because the generator produces metadata without a signaling trace.
2. **Determine the call outcome.** Ordinary calls draw from the scenario's outcome weights after category adjustment. Queued calls use the result determined during routing. They are answered when an agent becomes available before the caller's sampled patience expires and canceled as abandoned otherwise.
3. **Model setup, ringing, and the early-media window.** Ordinary attempts receive 300–900 ms of setup. Busy and failed attempts have zero ring time. No-answer attempts ring for 15–30 seconds, and other ringing ordinary outcomes use 300–6,500 ms. For a queued attempt, modeled queue wait and queue ring time replace the ordinary setup and ring values. SIP can carry early media during ringing or queue wait according to the profile probability and duration limit.
4. **Apply protocol consistency rules and assign media and codec.** For answered or eligible early-media attempts, choose a media protocol compatible with signaling and with at least one eligible codec. SIP allows RTP or SRTP. H.323 uses RTP under the shared model. Draw an enabled compatible codec from category-adjusted weights. Early-media-only attempts require room for at least one full codec interval. SRTP records `encrypted`, RTP records `unencrypted`, and attempts without modeled media record `not_applicable` with empty media and codec fields.
5. **Generate connected duration and packet count.** For an answered call, draw a base duration from the category range, apply the pattern multiplier, and round to whole codec intervals, with at least one interval. Count two packets per connected interval to model both directions. Early media is one-way, so it counts one packet per complete interval in its window. The exported `packet_count` is the sum of connected and early packets. The exported `media_duration_ms` is the sum of connected and early media durations.
6. **Generate the end timestamp and WAV reference.** Compute `duration_ms` as setup or queue wait plus ringing plus connected duration. Early media overlaps setup or ringing and adds no elapsed time. Compute `end_time` as start plus `duration_ms`, then export both timestamps in UTC. Answered attempts receive a placeholder path such as `audio/VOIP-000001.wav`. Other attempts have an empty WAV reference, including attempts that carry early media only. The generator creates no audio files.

See the [Communication Category Specification](communication-category-specification.md) and [Protocol and Codec Assignment Specification](protocol-codec-assignment-specification.md).

## 4. Generate history context and store records in memory

Each attempt has a corresponding context record with `session_id`, `category`, `pattern`, `relationship`, `parent_session_id`, and `prior_pair_calls`. The prior count is captured before incrementing the counter for the current attempt and includes both directions of the pair. The extension adds reporting relation, queue wait and disposition where applicable, and early-media duration and packet count.

The scheduler checks the observation end and verifies line capacity for each endpoint over the full reservation interval before committing state. An ordinary call can use a line before a future queue reservation if it finishes by the reservation's start. A conflict rejects the candidate start. The generator then updates queue state for accepted attempts and appends their session and context to in-memory collections. It increments the caller's local-day outgoing counter and the unordered pair counter, then saves the attempt in history for later selection. Generation raises an error if the completed attempt count differs from the scenario target.

## 5. Apply the optional conference overlay

After validating the primary schedule, v2 replays its occupied lines and visits eligible answered calls in chronological answer order. Admission draws use stable keys derived from the seed, session, user and purpose. Each eligible attempt gets a decision. Admitted humans add attendance to the existing session ID. The first additional join switches connected media from the direct pair to the MCU through call end. A rejoin starts new stream segments and SSRCs.

## 6. Validate records and export the dataset

The generator validates the assembled datasets before writing files. It checks the target session and context counts, roster role counts, session field order, unique session IDs, matching context IDs, participant references and IPs, timestamps and elapsed duration, and local-day caps and line occupancy. It also checks that protocol, codec, encryption, and packet counts agree, early media fits its window, answered calls have connected media and a WAV reference, parent links refer to earlier attempts with the expected endpoints, and queue timing and disposition are consistent.

| Output | Stored records |
|---|---|
| `users.csv` | Participant roster, including users outside the observation-active subset. |
| `sessions.csv` | One row per attempt. The Phase 1 field order is preserved. Missing values are blank. |
| `sessions.json` | The same session records as JSON objects, preserving booleans, integers, and nulls. |
| `session_context.csv` | One matching context row per attempt, including history and extension fields. |
| `validation.json` | Structural result and run-level diagnostics, including distributions and outgoing-call scale. |
| `manifest.json` | Scenario and run identity, build metadata, and output checksums. |
| `media_trace.jsonl` | Optional per-direction RTP events and receiver statistics with `--media-trace`. |

V2 also stages the authoritative session, participant, stream and decision tables. Publication stages all schema-required exports and optional `media_trace.jsonl`, creates a checksummed snapshot in `runs/<run_id>/`, and commits the root `manifest.json` under a lock before refreshing the flat files. Use the manifest-selected snapshot for multi-file reads. Each established destination belongs to its scenario and schema family. If an interrupted refresh leaves flat files incomplete, use `python -B generate.py --output <directory> --repair-exports`. Repair verifies the existing snapshot and restores its flat files without publishing a new run.

The attempt projection shared by both modes has these 18 fields in export order.

```text
session_id,caller_id,callee_id,caller_ip,callee_ip,start_time,end_time,
duration_ms,media_duration_ms,ring_duration_ms,signaling_protocol,
signaling_available,media_protocol,codec,call_outcome,
media_encryption_status,packet_count,wav_file_ref
```

Join sessions and context on `session_id`, and join caller and callee IDs to `user_id`, within the same run. When combining runs, include the manifest’s run identifier in join keys. The [generator](../generate.py) implements this workflow.
