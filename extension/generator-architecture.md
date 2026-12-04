# High-Level Generator Architecture

The Enterprise and Customer Support scenarios share one Python entry point, `generate.py`. A scenario profile sets the population, workload, and operating rules. A shared model supplies category behavior, protocol compatibility, and codec packet intervals. The generator builds the roster and call attempts in memory, validates them, and writes the dataset and diagnostics. The optional dashboard is a separate consumer of the extension sample exports.

## Architecture diagram

```mermaid
flowchart TD
    PROFILE["Scenario profile"] --> CONFIG["Load and validate configuration"]
    MODEL["Shared model"] --> CONFIG
    CONFIG --> USERS["Generate participant roster"]
    CONFIG --> SLOTS["Sample and sort candidate start times"]
    CONFIG --> SELECT["Select category, endpoints, and pattern"]
    USERS --> SELECT
    SLOTS --> SELECT
    STATE["Run state<br/>History, pair counts, daily caps, line reservations, queue availability"] --> SELECT
    SELECT --> RECORD["Build session and context records"]
    RECORD -->|"Reserve lines and update state for an accepted attempt"| STATE
    RECORD --> VALIDATE["Validate the completed roster, sessions, and context"]
    USERS --> VALIDATE
    VALIDATE --> REPORT["Compute run diagnostics"]
    REPORT --> MODE{"Conference enabled?"}
    MODE -->|"v2"| OVERLAY["Replay primary calendar and admit attendees"]
    OVERLAY --> MCU["Build attendance, speech and direct or MCU stream segments"]
    MCU --> GATE["Validate sessions, participants and streams"]
    MODE -->|"v1"| GATE
    GATE --> EXPORT["Publish verified run snapshot and refresh flat exports"]
    DEST["Output directory"] --> EXPORT
    EXPORT -. "Verified v1 or v2 snapshots" .-> DASH["Validate and embed extension snapshots"]
    GATE -. "Optional trace" .-> TRACE["Stage packets and reconcile receiver statistics"]
    TRACE --> EXPORT
```

## Components and interactions

The CLI in [voip/cli.py](../voip/cli.py) orchestrates the stages. [Configuration](../voip/config.py) loads typed run inputs. [Population](../voip/population.py) builds the roster. The [scheduler](../voip/scheduler.py) owns endpoint reservations, queue state, daily caps, and recent history. A routing decision supplies endpoints and context to the [session builder](../voip/session.py). [Domain records](../voip/domain.py) define the export field order and named random streams. [Validation](../voip/validation.py) checks sessions and computes diagnostics. [Publication](../voip/publication.py) stages exports, invokes the optional [trace writer](../voip/trace.py), and commits the manifest before refreshing flat files under a lock. The same module verifies scenario ownership and restores flat files from a committed snapshot in repair mode.


| Component | Inputs | Responsibility and output |
|---|---|---|
| Configuration loader and validator | Scenario profile selected by `--config` and shared model selected by `--model`. | Validates population, target size, time settings, weights, address pools, and enabled protocol combinations. The profile seed initializes randomized generation. |
| Participant generator | Population, role rules, network pools, and seeded random state. | Builds participant IDs, addresses, schedules, preferences, contacts, and applicable reporting relationships. The roster feeds selection, validation, and export. |
| Traffic scheduler | Observation period, session target, local time zone, traffic weights, and category opening hours. | Merges sorted primary and bounded spare arrivals. A spare is used only when earlier arrivals left a shortfall. |
| Session selection and routing | Candidate start, roster availability, category and relationship weights, and run state. | Chooses the category, caller, callee, and pattern. It can select a new ordinary pair, reuse endpoints from a return or retry, or route a Customer Support call through the queue. |
| Session and context builder | Selected participants, category, pattern, and applicable parent or queue information. | Assigns signaling, outcome, and compatible media and codec. Calculates end time, durations, and packet counts. Stores a placeholder WAV path for answered attempts and a matching context row. |
| Run state | Previously generated attempts and queue service results. | Tracks caller usage by local day, unordered pair counts, prior attempts, and customer and agent availability. Later attempts read this state to enforce caps, weight repeat pairs, link follow-ups, and assign queue calls. |
| Dataset validator | Completed roster, session records, matching context, and configuration. | Checks target row counts and roster role counts, then validates identifiers, roster IPs, elapsed time, media and packets, parent links, line reservations, queue timing, and role-specific caps. An error stops the run before export. |
| Diagnostics and exporter | Validated datasets, recorded selection probabilities, and `--output` directory. | Computes distribution diagnostics, network measures, optional review bounds, and workload results. Community pair agreement and density denominators use grouped counts without enumerating roster pairs. Writes the roster, sessions, context, and validation report. Sampler and graph flags are descriptive. A failed configured-versus-observed threshold blocks publication. |
| Optional dashboard data builder | Extension sample rosters, session JSON, context CSV, and the published manifests containing peak hours and time zone. | Verifies the default sample roots or either CLI-selected scenario root by identity, schema version, checksums, and record joins, then writes the tracked v1/v1 bundle or an isolated viewer in `extension/dashboard/local/` for root overrides. |

The per-attempt feedback loop runs inside the generation step. An attempt can consume a caller's daily allowance, increase a pair's selection weight, become a parent for a return or retry, or change when a queue agent is available. Validation and export run after the full dataset is built.

## Inputs and outputs

| Interface | Files or parameters |
|---|---|
| Scenario input | Baseline profiles in `config/` or [Enterprise](../config/extension/enterprise.json) and [Customer Support](../config/extension/customer-support.json) extension profiles |
| Conference profiles | `config/extension/enterprise-conference.json` and `config/extension/customer-support-conference.json` select `audio_mcu/v1` |
| Authoritative v2 data | `sessions_v2.json`, `participants.json`, `media_streams.json` and `conference_decisions.json` alongside the legacy attempt projection |
| Shared rules | [Default model](../config/model.json) or a replacement selected with `--model` |
| Output destination | Directory supplied by `--output` |
| Participant output | `users.csv` |
| Session outputs | `sessions.csv` and `sessions.json`, with the same 18 fields |
| Session context | `session_context.csv`, joined to sessions by `session_id` within the same run |
| Diagnostics | `validation.json`, including structural status and statistical and network review results |
| Publication metadata | `manifest.json` and `runs/<run_id>/` in the selected output directory |
| Optional packet events and receiver statistics | `media_trace.jsonl` with `--media-trace` |
| Optional visualization output | `extension/dashboard/data.js`, built separately from the sample exports |

[Generator](../generate.py), [Dashboard data builder](dashboard/build_data.py), [Configuration Schema Specification](configuration-schema-specification.md), [Session Generation Workflow](session-generation-workflow.md), [Dataset Validation Specification](dataset-validation-specification.md)
