# Phase 2 synthetic VoIP dataset generator

This framework generates synthetic VoIP call-attempt metadata for an Enterprise Environment and a Customer Support Centre. Seeded rules model participant behaviour, traffic and queueing. Optional packet traces provide directional media timing for analysis. The implementation uses statistical sampling and produces metadata suitable for downstream AI work.

## Setup and generation

Use Python 3.11 or newer from the project root to generate datasets, build the dashboard bundle, and run the tests. To view an existing bundle, open it in a modern browser with JavaScript and Canvas support. The Python tools use the standard library and the browser code uses built-in APIs, so setup requires no package installation. The workspace has no `requirements.txt`, `pyproject.toml`, or `package.json`. On Windows, run `python --version` to check the interpreter. On systems that expose it as `python3`, use that command in the examples.

| Location | Purpose |
|---|---|
| `generate.py`, `voip/` | CLI entry point, generator, validation, publication, and trace modules |
| `config/`, `config/extension/` | Shared model and baseline profiles, plus the two extended scenario profiles |
| `generated/` | Local baseline or ad hoc outputs, ignored by Git |
| `extension/sample/` | Published Enterprise and Customer Support extension runs used by the dashboard |
| `extension/dashboard/` | Snapshot builder, embedded data, HTML, CSS, and chart scripts |
| `extension/*.md`, `tests/` | Technical specifications and pipeline regression tests |

The following commands generate, validate, and publish both baseline datasets.

```powershell
python generate.py --config config/enterprise.json --output generated/enterprise
python generate.py --config config/customer-support.json --output generated/customer-support
```

The supplied profiles each generate 60 users and 600 call attempts. All four profiles model 5–11 January 2026 in Asia/Kolkata. The baseline profiles set a fixed total. The extension profiles derive the same target from their average daily outgoing setting. The seed in each profile makes that run reproducible with the same ordered inputs and generator and Python versions. The shared `config/model.json` supplies category, behavior, compatibility, and packetization rules. Use `--model` to select another rule file.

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

## Published runs

Each generation invocation validates the dataset, stages the files, and publishes a new
`runs/<run_id>/` snapshot. The top-level `manifest.json` identifies the current
snapshot and records its checksums, scenario ID, seed, generator and schema versions, Python version, peak hours, timezone, and hashes of the effective profile and parsed model in input key order. Hour keys are normalized before the profile is hashed. Read
the manifest once, then open files under its run ID for a consistent multi-file
read during concurrent publication. Published snapshots accumulate until archived.

The generator commits the manifest before refreshing the five compatibility exports.
If that refresh is interrupted, restore the flat files from the current snapshot
with the same output path. The repair verifies the snapshot checksums and keeps
the current run ID.

```powershell
python -B generate.py --output extension/sample/customer-support --repair-exports
```

New exports and dashboard bundles inherit permissions from their publication
directory on Windows and respect the producer's umask on POSIX.

The four supplied profiles have distinct `scenario_id` values. An output directory with a published manifest belongs to that scenario. Reuse it for later runs of the same scenario or choose a new directory for another scenario. The two dashboard sample paths also check the expected extension ID on first publication. The dashboard builder checks each snapshot’s identity before embedding it. For older manifests, the publisher and builder recover the identity from the checksummed validation report.

Generator 2.1 uses named random streams for roster construction, arrivals,
routing, queueing, duration, and media. Repeating a profile with the same input
order, generator version, and Python version reproduces the dataset. Each
publication receives its own run ID. An endpoint has one line by default.
Set the optional positive integer `line_capacity` to model multi-line endpoints.
The queue reserves its agent from the start of ringing through wrap-up and
checks staffing at the start of ringing. Another call can use the line before
that reservation if it finishes in time. A call accepted on shift may finish
after the shift ends.

## Optional directional media traces

Add `--media-trace` to a generation command to publish `media_trace.jsonl`.
The sidecar emits one JSON object per nominal RTP packet, then a receiver
summary for each phase and direction. Times are Unix epoch milliseconds.
Each phase uses a separate simulated stream. The sender clock, payload type,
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

Run `python -B -m unittest discover -s tests -v` for regression checks, including
a small end-to-end trace. The [extension guide](extension/README.md) contains
the comparison dashboard build commands.

## Comparison dashboard

To open the bundled comparison from PowerShell, run `Start-Process .\extension\dashboard\index.html`. To refresh it after editing a profile, run the following from the project root, then reload the page.

```powershell
python -B generate.py --config config/extension/enterprise.json --output extension/sample/enterprise
python -B generate.py --config config/extension/customer-support.json --output extension/sample/customer-support
python -B extension/dashboard/build_data.py
python -B extension/dashboard/build_data.py --check
```

The builder checks the two extension snapshots before embedding them. `--check` verifies the existing bundle without writing it. Open `extension/dashboard/index.html` directly in a browser on other platforms. Baseline generation publishes to separate output directories. See the [architecture](extension/generator-architecture.md), [schema and validation rules](extension/dataset-validation-specification.md), and [release notes](CHANGELOG.md).
