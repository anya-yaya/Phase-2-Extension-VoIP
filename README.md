# Phase 2 synthetic VoIP dataset generator

This framework generates synthetic VoIP call-attempt metadata for an Enterprise Environment and a Customer Support Centre. Seeded rules model participant behaviour, traffic and queueing. Optional packet traces provide directional media timing for analysis. The implementation uses statistical sampling and produces metadata suitable for downstream AI work.

**Release v2.0.0** supports the frozen two-party `phase1-18/v1` contract and the opt-in `phase2-conference/v2` contract with `audio_mcu/v1` topology. Manifests record `generator_version` as `2.1`. Use `schema_version` to choose the reader.

## Setup and generation

Use Python 3.11 or newer from the project root to generate datasets, build the dashboard bundle, and run the tests. To view an existing bundle, open it in a modern browser with JavaScript and Canvas support. The Python tools use the standard library and the browser code uses built-in APIs, so generation and dashboard viewing require no third-party packages. The release test command requires pytest. The workspace has no `requirements.txt`, `pyproject.toml`, or `package.json`. On Windows, run `python --version` to check the interpreter. On systems that expose it as `python3`, use that command in the examples.

| Location | Purpose |
|---|---|
| `generate.py`, `voip/` | CLI entry point, generator, validation, publication, and trace modules |
| `config/`, `config/extension/` | Shared model, four two-party profiles, and two opt-in conference profiles |
| `generated/` | Local baseline or ad hoc outputs, ignored by Git |
| `extension/sample/` | Published Enterprise and Customer Support extension runs used by the dashboard |
| `extension/dashboard/` | Snapshot builder, embedded data, HTML, CSS, and chart scripts |
| `extension/*.md`, `tests/` | Technical specifications and pipeline regression tests |

### Repository layout

```text
generate.py
voip/                         # CLI, generation, validation and publication
config/
  model.json
  enterprise.json
  customer-support.json
  extension/
    enterprise.json
    customer-support.json
    enterprise-conference.json
    customer-support-conference.json
extension/
  sample/                     # Default Enterprise and Customer Support dashboard roots
  dashboard/                  # build_data.py, data.js, app.js, index.html, style.css
tests/
  test_pipeline.py
pytest.ini
```

The following commands generate, validate, and publish both baseline datasets.

```powershell
python generate.py --config config/enterprise.json --output generated/enterprise
python generate.py --config config/customer-support.json --output generated/customer-support
```

Each supplied profile generates 60 users and 600 call attempts over 5–11 January 2026 in Asia/Kolkata. The baseline profiles set a fixed total. The extension profiles derive the same target from their average daily outgoing setting. The seed in each profile makes that run reproducible with the same ordered inputs and generator and Python versions. The shared `config/model.json` supplies category, behavior, compatibility, and packetization rules. Use `--model` to select another rule file.

| CLI option | Effect |
|---|---|
| `--output <directory>` | Required. Selects the destination for generation or repair. Use a dedicated directory for each scenario. |
| `--config <profile.json>` | Selects the scenario. Defaults to the baseline Enterprise profile. |
| `--model <model.json>` | Selects the shared model. Defaults to `config/model.json`. |
| `--media-trace` | Adds a directional packet trace to a generation run. |
| `--repair-exports` | Restores the current run's flat exports. This mode uses the published snapshot and cannot be combined with `--media-trace`. |

For profile settings and custom model constraints, see the [configuration specification](extension/configuration-schema-specification.md).

| File | Contents |
|---|---|
| `users.csv` | Synthetic participants and contact preferences |
| `sessions.csv` | Exact Phase 1 header order and 18 fields |
| `sessions.json` | Same records with JSON booleans, integers and nulls |
| `session_context.csv` | Category, pattern, relationship, optional parent attempt and prior pair count |
| `validation.json` | Structural result, conditional distribution checks and graph diagnostics |
| `manifest.json` | Current run ID, scenario ID, schema and generator versions, input hashes, and output checksums |
| `media_trace.jsonl` | Optional simulated RTP events and receiver summaries |

Each call attempt gets a sequential `session_id` starting at `VOIP-000001`. The counter restarts with every generation run. Join session and context records by `session_id` within the same run, and resolve any `parent_session_id` in that run. When combining exports, use the `run_id` from each publication manifest and use `(run_id, session_id)` as the key. A parent reference then resolves to `(run_id, parent_session_id)`.

The `session_id` is a protocol-independent dataset key. If SIP traces are added, use a separate `sip_call_id` for trace correlation. The baseline outputs are under `generated/`. The extension dashboard uses the published runs under `extension/sample/`.

This prototype generates session metadata. SIP/H.323, RTP/SRTP, packet counts and encryption are modeled. WAV paths are placeholders for later audio generation.

## Additional generation examples

The dashboard instructions below use untraced v1 samples and traced v2 snapshots. To generate traced v1 or untraced v2, use dedicated roots.

```powershell
python -B generate.py --config config/extension/enterprise.json --output generated/enterprise-v1-traced --media-trace
python -B generate.py --config config/extension/customer-support.json --output generated/customer-support-v1-traced --media-trace
python -B generate.py --config config/extension/enterprise-conference.json --output generated/enterprise-conference-untraced
python -B generate.py --config config/extension/customer-support-conference.json --output generated/customer-support-conference-untraced
```

## Published runs

Each generation invocation validates the dataset, stages the files, and publishes a new
`runs/<run_id>/` snapshot. The top-level `manifest.json` identifies the current
snapshot and records its checksums, scenario ID, seed, generator and schema versions, Python version, peak hours, timezone, and hashes of the effective profile and parsed model in input key order. Hour keys are normalized before the profile is hashed. Read
the manifest once, then open files under its run ID for a consistent multi-file
read during concurrent publication. Published snapshots accumulate until archived.

The generator commits the manifest before refreshing the flat exports.
If that refresh is interrupted, restore the flat files from the current snapshot
with the same output path. The repair verifies the snapshot checksums and keeps
the current run ID.

```powershell
python -B generate.py --output extension/sample/customer-support --repair-exports
```

New exports and dashboard bundles inherit permissions from their publication
directory on Windows and respect the producer's umask on POSIX.

Each output directory belongs to a scenario ID and schema family. The Enterprise v1 and v2 profiles share the Enterprise scenario ID and require separate output directories. The same applies to Customer Support. The dashboard verifies scenario identity and snapshot checksums before embedding either version.

Generator 2.1 uses named random streams for roster construction, arrivals,
routing, queueing, duration, and media. Repeating a profile with the same input
order, generator version, and Python version reproduces the dataset. Each
publication receives its own run ID. An endpoint has one line by default.
Set the optional positive integer `line_capacity` to model multi-line endpoints.
The queue reserves its agent from the start of ringing through wrap-up and
checks staffing at the start of ringing. Another call can use the line before
that reservation if it finishes in time. A call accepted on shift may finish
after the shift ends.


## Conference profiles and v2 exports

For the record schemas, admission rules, RTP accounting, validation thresholds, and verification commands, see the [multi-party architecture and enforcement reference](extension/MULTIPARTY_ARCHITECTURE_AND_ENFORCEMENT.md).

The Enterprise conference profile invites additional humans from the hierarchy. Customer Support can admit a supervisor after an agent answers a served offer. Both profiles apply attendance to the completed primary schedule. For the same seed, the exported attempt projection, routed endpoints, queue waits, retries and time-to-answer match the corresponding two-party run.

Generate both conference datasets in dedicated output roots. Include `--media-trace` to measure path delivery and receiver jitter. A full traced run writes several gigabytes, including an immutable snapshot and a flat copy.

```powershell
python -B generate.py --config config/extension/enterprise-conference.json --output generated/enterprise-conference --media-trace
python -B generate.py --config config/extension/customer-support-conference.json --output generated/customer-support-conference --media-trace
```

The `phase2-conference/v2` manifest identifies the authoritative session table and retains the `phase1-18/v1` attempt projection used by the volume and queue charts.

| Additional artifact | Contents |
|---|---|
| `sessions_v2.json` | One row per attempt with session kind, answer and MCU switch times, attendance counts and sent packets |
| `participants.json` | Human and MCU bridge roles, half-open attendance intervals, rejoins and human speech spurts |
| `media_streams.json` | Directed direct, MCU uplink and MCU downlink segments with codec, network profile, packet counts and optional receiver measurements |
| `conference_decisions.json` | One decision per eligible attempt with selection, candidate timing, admissions and rejection reasons |

Validation runs at three levels before publication. The **session** checks reconcile the frozen attempt projection, queue parity, answer time, unique and peak human attendance, topology transition and packet totals. **Participant** checks replay line reservations and enforce role, shift, attendance and rejoin constraints. **Stream** checks reconcile segment coverage, compatible codecs and packetization. With tracing enabled they also check RTP progression, scheduled mix-minus-self talker identities, receiver counts, loss and jitter. The `configured_vs_observed` section gives denominators, sample sizes and thresholds. The report labels MOS `unavailable (no quality model configured)`.


## Optional directional media traces

Add `--media-trace` to a generation command to publish `media_trace.jsonl`.
The sidecar emits one JSON object per nominal RTP packet, then a receiver
summary for each v1 phase and direction or each v2 stream segment. Packet send and arrival times are Unix epoch milliseconds. The sender clock, payload type,
and frame duration come from `rtp_formats` in the model. Extend that table
when enabling additional codecs for tracing. Traces can be much larger than
session exports.

Optional scenario settings in `trace_network` are `delay_ms` (default 25),
`jitter_ms` (uniform variation up to this magnitude in either direction, default 0),
`burst_start_probability` (0), `burst_end_probability` (1), and
`playout_delay_ms` (100). Timing settings allow 0 to 3,600,000 ms each. The
combined maximum delay and jitter must fit in 32-bit RTP ticks at the codec's
clock rate. Transition probabilities apply at each packet.
Packets reaching the receiver after the playout deadline count as received
in the receiver summary and separately as late discards. Receiver summaries derive jitter in RTP clock ticks and count missing packets within the observed sequence span. The packet
records and summary statistics are synthetic metadata. WAV references remain
placeholders.

Run the release tests from the workspace root. `pytest.ini` sets `testpaths = tests` so discovery stays within the suite.

```powershell
pytest
```

## Comparison dashboard

For chart formulas, filter denominators, provenance, and worked comparisons, see the [dashboard guide](extension/DASHBOARD_GUIDE.md).

To open the bundled comparison from PowerShell, run `Start-Process .\extension\dashboard\index.html`. To refresh it after editing a profile, run the following from the project root, then reload the page.

```powershell
python -B generate.py --config config/extension/enterprise.json --output extension/sample/enterprise
python -B generate.py --config config/extension/customer-support.json --output extension/sample/customer-support
python -B extension/dashboard/build_data.py
python -B extension/dashboard/build_data.py --check
```


To view the conference runs, build and verify the bundle using the same roots both times.

```powershell
python -B extension/dashboard/build_data.py --enterprise-root generated/enterprise-conference --customer-support-root generated/customer-support-conference
python -B extension/dashboard/build_data.py --enterprise-root generated/enterprise-conference --customer-support-root generated/customer-support-conference --check
Start-Process .\extension\dashboard\local\index.html
```

### Verify each dashboard pairing

Use the two v1 sample roots and the traced v2 roots generated above. Any explicit root writes a standalone comparison to the Git-ignored `extension/dashboard/local/` directory. Run its matching check and open `local/index.html` to view that pairing. The Dataset provenance panel shows each slot’s schema, run ID, seed, trace status, structural result and statistical decision counts.

```powershell
# Enterprise v1 / Customer Support v1
python -B extension/dashboard/build_data.py --enterprise-root extension/sample/enterprise --customer-support-root extension/sample/customer-support
python -B extension/dashboard/build_data.py --enterprise-root extension/sample/enterprise --customer-support-root extension/sample/customer-support --check

# Enterprise v1 / Customer Support v2
python -B extension/dashboard/build_data.py --enterprise-root extension/sample/enterprise --customer-support-root generated/customer-support-conference
python -B extension/dashboard/build_data.py --enterprise-root extension/sample/enterprise --customer-support-root generated/customer-support-conference --check

# Enterprise v2 / Customer Support v1
python -B extension/dashboard/build_data.py --enterprise-root generated/enterprise-conference --customer-support-root extension/sample/customer-support
python -B extension/dashboard/build_data.py --enterprise-root generated/enterprise-conference --customer-support-root extension/sample/customer-support --check

# Enterprise v2 / Customer Support v2
python -B extension/dashboard/build_data.py --enterprise-root generated/enterprise-conference --customer-support-root generated/customer-support-conference
python -B extension/dashboard/build_data.py --enterprise-root generated/enterprise-conference --customer-support-root generated/customer-support-conference --check
```

Either flag can be used independently. Omitting a flag selects that slot’s existing `extension/sample/` snapshot. This supports v1/v1, v1/v2, v2/v1 and v2/v2. Running the builder again with no flags restores the default bundle.

**Call attempts** counts each session ID once, including unanswered attempts. Routed endpoint role matches the caller or callee. Participant role matches a human who actually attended, by roster role or session role. **Attendance and media** shows conference size, peak concurrency, meeting timelines, supervisor admissions, receiver QoS and two weighted graphs. Co-attendance uses positive overlap between humans. Media flow uses directed stream segments, with separate nodes for the MCU and automated queue announcements. The queue clock starts at queue entry and the supervisor delay clock starts at answer.

For v1, the dashboard derives two attendance intervals per answered call from connected media time after subtracting early media. Per-path QoS and speech overlays are unavailable. Untraced v2 provides sent counts and stream durations. Traced v2 adds packet-weighted loss and stream-level terminal jitter percentiles. The builder hashes the trace for integrity and embeds stream summaries. Dense speech intervals use 96 occupancy bins per interval. Packet events stay in the published trace.


The builder checks the two extension snapshots before embedding them. `--check` verifies the existing bundle without writing it. Open `extension/dashboard/index.html` directly in a browser on other platforms. Baseline generation publishes to separate output directories. See the [architecture](extension/generator-architecture.md), [schema and validation rules](extension/dataset-validation-specification.md), and [release notes](CHANGELOG.md).
