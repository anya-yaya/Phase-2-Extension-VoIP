# Changelog

## v2.0.0 — Conference support

- Added opt-in MCU conferencing for Enterprise meetings and post-answer Customer Support supervisor barge-in. Both use the frozen primary roster, routing and queue schedule.
- Added versioned session, participant, stream and admission-decision tables, schema-bound output roots, repair support and staged per-stream RTP reconciliation.
- Added a mixed-version comparison dashboard with attendance, escalation and receiver QoS panels. The default v1 bundle retains its original wire format.
- Qualified all four dashboard pairings and repeated both full traced profiles with their supplied seeds. See the [qualification results](extension/dataset-validation-report.md#conference-release-qualification).

The following entries describe the generator lineage. The manifest writer continues to identify itself as generator `2.1`.

## Generator 2.1

### Follow-up reliability and dashboard changes

- Assign stable scenario IDs to the four shipped profiles. Enforce scenario ownership during publication and dashboard build. Older snapshots can be identified from checksummed diagnostics.
- Validate required configuration fields, duration parameters, model references, and effective media choices before generation. Normalize zero-padded traffic and staffing hour keys and reject aliases for the same hour in one map.
- Verify roster role counts, target row counts, context labels, and category-specific eligibility. Check line reservations over full intervals so calls may finish before a future queue booking.
- Commit the snapshot manifest before refreshing compatibility exports. Add `--repair-exports` for interrupted refreshes. Published files follow NTFS inheritance on Windows and the process umask on POSIX.
- Derive RTCP-style loss from the observed extended sequence span and bound trace timing and clock arithmetic.
- Validate dashboard schema and joins before bundling, retain each scenario's network threshold while filtering, and compute graph pair statistics from community counts.

### Initial modular pipeline

- Validate category-adjusted media choices before generating answered calls, including queue service. Check packet intervals and category multipliers.
- Share line reservations across ordinary and queued calls. Process bounded spare arrivals chronologically and recheck staffing while callers wait.
- Publish checksummed snapshots with distinct run IDs. Keep flat CSV and JSON exports for existing readers. The comparison dashboard builds and verifies its bundle from the two extension manifests.
- Move configuration, population, routing, session construction, validation, and publication into the `voip/` package. Preserve the `generate.py` entry point and the Phase 1 session schema. Named random streams and capacity-aware scheduling change seeded results from earlier versions.
- Add optional directional packet events and receiver summaries with `--media-trace`. Correct the queue wait median for even-sized samples.

See the [generation guide](README.md) and [validation report](extension/dataset-validation-report.md).
