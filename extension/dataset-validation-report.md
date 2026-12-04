# Validation report for the comparison dashboard

The tracked comparison uses two `phase1-18/v1` reference roots, `extension/sample/enterprise` and `extension/sample/customer-support`. Each manifest identifies its seed, run ID and file hashes. A clean checkout contains the checksummed flat samples. Published runs also have an immutable snapshot under `runs/<run_id>/`. [Enterprise manifest](sample/enterprise/manifest.json) · [Customer Support manifest](sample/customer-support/manifest.json)

The documented `phase2-conference/v2` comparison uses `generated/enterprise-conference` and `generated/customer-support-conference`. Selecting either root override writes a separate dashboard under `extension/dashboard/local/`. Its Dataset provenance panel identifies the exact pair loaded, including mixed-schema comparisons. [Build and verify each pairing](../README.md#verify-each-dashboard-pairing)

## Conference release qualification

The v2.0.0 qualification used both full conference profiles with `--media-trace` in temporary roots. Each run contained 600 primary attempts. Both profiles were repeated with their supplied seeds. Snapshot and flat-file checksums reconciled; deterministic files matched and trace content matched after normalizing the per-publication run ID.

| Conference profile | Seed | Admitted conferences | Trace bytes per run | Peak generator working set |
|---|---:|---:|---:|---:|
| Enterprise | 142 | 53 | 2,066,330,971 | 70.1 MiB |
| Customer Support | 183 | 37 | 3,208,973,312 | 93.2 MiB |

All four schema pairings passed dashboard build, bundle check and browser interaction checks. The traced v2/v2 bundle was 2,524,921 bytes with a peak builder working set of 79.5 MiB on the qualification host. Root pytest reported 33 passed and one Windows skip for POSIX file modes. The following tables describe the frozen two-party attempt projection and its original sampler and graph audits.

## Two-party run inputs and evidence

The reference runs recorded generator version 2.1 and used the [Enterprise profile](../config/extension/enterprise.json) (seed 142), [Customer Support profile](../config/extension/customer-support.json) (seed 183), and [shared model](../config/model.json). Both simulate 5–11 January 2026 in Asia/Kolkata. Each reproduced the dashboard bundle’s roster, sessions, and context. The checks compared all session CSV values against the typed JSON values and verified one matching context row per session. These figures describe those inputs and generator version. The rerun also verified that the five exports match their manifest checksums, that repair restores an altered flat export from its snapshot, and that the fresh bundle passes `build_data.py --check`.

## Structural and export results

| Check | Enterprise | Customer Support |
|---|---:|---:|
| Structural status | Passed | Passed |
| Roster rows | 60 | 60 |
| Observation-active users | 57 | 57 |
| Session rows or objects in each format | 600 | 600 |
| Matching context rows | 600 | 600 |
| Session schema and values match across CSV and JSON | 600 of 600 | 600 of 600 |
| Observed average outgoing attempts per roster user per day | 1.43 | 1.43 |
| Highest observed outgoing count for one user on one local day | 7 | 10 |
| Attempts with early media | 104 | 72 |
| Non-answered attempts with early media | 8 | 42 |

The generator checked roster IPs and references, session timing, packet and media arithmetic, parent links, queue consistency, category eligibility, line reservations, and daily caps before export. The export reconciliation independently compared every serialized session field, including CSV blanks corresponding to JSON nulls, and checked session-to-context IDs.

| Outcome | Enterprise | Customer Support |
|---|---:|---:|
| Answered | 531 | 534 |
| Busy | 24 | 10 |
| No answer | 28 | 9 |
| Rejected | 9 | 1 |
| Failed | 5 | 3 |
| Canceled | 3 | 43 |

Customer Support recorded **520 offered queue attempts**, **477 served**, **43 abandoned**, and **40 linked redials**. The share served within 20 seconds of arrival was **87.69% of offered attempts**. A served attempt meets the target when queue wait plus ring time is at most 20 seconds.

## Statistical review

The two untraced v1 reference reports contain the following configured-versus-observed decisions. Inconclusive means the cohort had fewer observations than the metric requires. The sampler diagnostics in the next table use a separate review rule.

| Reference slot | Configured pass | Inconclusive | Configured review |
|---|---:|---:|---:|
| Enterprise | 42 | 36 | 0 |
| Customer Support | 36 | 28 | 0 |

| Audited distribution | Enterprise options reviewed | Customer Support options reviewed |
|---|---:|---:|
| Roster activity level | 3 | 3 |
| Ordinary caller activity level | 3 | 3 |
| Initial category | 4 | 3 |
| Ordinary relationship pool | 7 | 6 |
| Signaling protocol | 2 | 2 |
| Media protocol | 2 | 2 |
| Codec | 5 | 4 |
| Ordinary call outcome | 6 | 6 |
| **Total comparisons** | 32 | 29 |
| **Outside review band** | 0 | 0 |

The roster Low / Medium / High expected counts were **15 / 33 / 12**. Enterprise observed **14 / 30 / 16**, and Customer Support observed **18 / 30 / 12**. The other expected counts account for the eligible choices and weights at each draw. Queue outcomes are summarized separately because staffing and patience determine them. A run with no flags meets the generator's descriptive review rule. This result does not establish calibration against real traffic.

## Network review

| Metric | Enterprise | Customer Support |
|---|---:|---:|
| Connected components | 4 | 4 |
| Component sizes | 57, 1, 1, 1 | 57, 1, 1, 1 |
| Assigned communities | 9 | 8 |
| Inferred community sizes | 57, 1, 1, 1 | 57, 1, 1, 1 |
| Average degree | 8.87 | 11.17 |
| Degree-zero users | 3 | 3 |
| Internal–external call share | 17.67% | 88.50% |
| Repeat attempt share | 55.67% | 44.17% |
| Configured vs. inferred community pair agreement | 21.24% | 20.40% |
| Within-community call share | 59.50% | 4.00% |
| Between-community call share | 40.50% | 96.00% |
| Within-community edge density | 47.37% | 5.98% |
| Between-community edge density | 10.25% | 21.07% |
| Configured community modularity | 0.2484 | -0.0999 |
| Frequent-contact realization | 42.19% | 16.15% |

The full named community counts and degree histograms are in the linked JSON reports. Call shares count attempts. Edge densities count distinct unordered pairs relative to possible roster pairs. Every network review entry reported `no_configured_target`, so no network acceptance decision was made. The Customer Support result reflects a graph dominated by customer-to-agent attempts, while Enterprise generated a larger share of traffic within its assigned communities.

## Checklist result

Both v1 reference runs passed structural and export checks. The eight sampler diagnostic groups produced zero review flags. The configured checks retained 36 inconclusive Enterprise cohorts and 28 inconclusive Customer Support cohorts. Graph metrics had no configured thresholds. [Dataset Validation Specification and checklist](dataset-validation-specification.md)
