# Protocol and Codec Assignment Specification

The Phase 2 generator assigns signaling, media, and codec metadata to synthetic VoIP call attempts. The selected scenario supplies the base usage weights. The shared model supplies category multipliers, compatible combinations, and codec packet intervals. The generator models these assignments without negotiating a live call or capturing signaling packets.

## Protocol assignment rules

The supported signaling protocols are Session Initiation Protocol (**SIP**) and **H.323**. The supported media protocols are Real-time Transport Protocol (**RTP**) and Secure Real-time Transport Protocol (**SRTP**).

1. **Select signaling for every attempt.** Start with the profile's `signaling` weights and multiply by the selected category's signaling adjustments. Draw from the positive adjusted weights. The session's `signaling_protocol` records the draw. The `signaling_available` flag is false because the generator does not produce signaling traces.
2. **Determine whether to assign media.** All answered calls carry modeled connected media. SIP attempts can also carry early media if the configured probability draw succeeds and a compatible codec can be assigned. For ordinary calls, the early-media window is the ringing time. For queued support calls, it is the queue wait. In either case the window is capped by `early_media.max_duration_ms`.
3. **Select the media protocol.** Start with the profile's `media` weights and retain combinations allowed by the selected signaling protocol that have at least one enabled, eligible codec. Draw from the remaining positive weights. Either RTP or SRTP can be selected with SIP in these profiles. H.323 media uses RTP.
4. **Record encryption status.** SRTP is marked `encrypted` and RTP is marked `unencrypted`. Attempts without modeled media have null media and codec values in JSON, blank fields in CSV, and an encryption status of `not_applicable`.

## Codec assignment rules

The generator uses an **environment-specific weighted distribution**. It starts with the codec weights in the scenario's `codecs` map, applies the call category's codec multipliers, and keeps the positive options listed for the selected signaling and media combination. For early-media-only attempts, an eligible codec must fit at least one full packet interval in the available window. If no compatible option fits, the attempt carries no modeled media.

The probability of choosing a codec is its adjusted weight divided by the total adjusted weight of the eligible codecs. A **uniform distribution** results when all eligible adjusted weights are equal. There is no separate uniform mode, and equal base weights can yield unequal adjusted weights after category multipliers. A zero or omitted profile weight disables the option for that scenario.

The selected codec's packet interval controls connected-duration rounding and packet-count estimation. In the current profiles, all enabled codecs use a modeled **20 ms** interval. Connected media counts both directions, and SIP early media is modeled as one-way. Early and connected media share the assigned protocol and codec when both occur on the same attempt.

## Distribution rules

### Protocol popularity and environment preferences

| Selection | Option | Enterprise base weight | Customer Support base weight |
|---|---|---:|---:|
| Signaling | SIP | 80 | 96 |
| Signaling | H.323 | 20 | 4 |
| Media | RTP | 58 | 72 |
| Media | SRTP | 42 | 28 |

Both environments favor SIP, with a stronger SIP preference in Customer Support. Enterprise gives SRTP more base weight than Customer Support. These are conditional selection inputs. Signaling is drawn on every attempt, while the media weights apply only when assigning media and after compatibility filtering. For example, every H.323 attempt with media uses RTP in the current model.

### Codec popularity and environment preferences

| Codec | Identifier | Enterprise base weight | Customer Support base weight |
|---|---|---:|---:|
| G.711 μ-law | `PCMU` | 32 | 35 |
| G.711 A-law | `PCMA` | 18 | 25 |
| Opus | `OPUS` | 25 | 30 |
| G.722 | `G722` | 18 | Disabled |
| G.729 | `G729` | 7 | 10 |

PCMU has the highest base weight in both environments. Customer Support gives PCMA and Opus more base weight than Enterprise and omits G.722. The shared model also defines packet intervals for some codecs outside the current compatibility lists. An interval entry alone does not make a codec eligible.

### Category adjustments

| Category | Signaling weight multiplier | Codec weight multiplier |
|---|---|---|
| Business | H.323 ×1.3 | G.722 ×1.5 |
| Support | SIP ×1.3 | PCMU ×1.4, PCMA ×1.3 |
| Administrative | Base weights | PCMA ×1.2 |
| Emergency | SIP ×1.3 | PCMU ×1.2 |
| Personal | Base weights | Opus ×1.4 |

Multipliers apply only to options enabled in the scenario. The category leaves media weights at the scenario baseline. Each draw normalizes its eligible weights, so base weights do not guarantee final export shares.

For example, Enterprise Business has an effective H.323 probability of **24.53%**, calculated as 26 ÷ (80 + 26) after multiplying the H.323 weight by 1.3. If a Customer Support Administrative call selects H.323 and carries media, it uses RTP. The codec weights are PCMU 35, PCMA 30, and G.729 10 after compatibility filtering and the PCMA adjustment. PCMA therefore has a **40%** conditional probability for that combination.

## Compatibility matrix

| Signaling | Media | Codecs allowed by the shared model | Modeled encryption |
|---|---|---|---|
| SIP | RTP | PCMU, PCMA, Opus, G.722, G.729 | `unencrypted` |
| SIP | SRTP | PCMU, PCMA, Opus, G.722, G.729 | `encrypted` |
| H.323 | RTP | PCMU, PCMA, G.722, G.729 | `unencrypted` |
| H.323 | SRTP | Unsupported in this model | — |

- **Codec eligibility.** A codec must appear in the compatibility list for the selected pair and have a positive scenario weight. Opus is available only with SIP under this model. G.722 is compatible with three combinations but is enabled only in Enterprise.
- **Configuration validation.** Every signaling protocol with a positive weight must have at least one compatible media protocol and codec with positive scenario weights. Preflight also checks effective options after category multipliers for every reachable answered-call signaling choice, including served queue calls. Packet intervals must be positive integers.
- **Early-media compatibility.** Only SIP is eligible for modeled early media. On an early-media-only attempt, the packet interval must fit within the available early-media window. A SIP attempt can therefore have a signaling assignment and no media assignment.

## Directional traces and receiver statistics

For `phase1-18/v1` with `--media-trace`, [the trace writer](../voip/trace.py) emits JSON Lines for each session with media. Each event carries `schema_version` (1), `run_id`, `session_id`, `phase`, and `direction`. Early media travels from callee to caller. Connected media yields two streams. Each stream has a modeled SSRC and independent initial sequence number and RTP timestamp.

| Event kind | Fields and interpretation |
|---|---|
| `rtp` | `ssrc`, `payload_type`, `clock_hz`, wrapping 16-bit `sequence` and 32-bit `timestamp`, Unix epoch `send_ms` and nullable `arrival_ms`, and Boolean `lost` and `late_discard`. Events are emitted in send order within each stream. |
| `receiver_summary` | `ssrc`, `sent`, `received`, `network_lost`, `reordered`, and `late_discarded`. The four RTCP-style fields are `rtcp_extended_highest_sequence`, `rtcp_cumulative_lost`, `rtcp_fraction_lost` (units of 1/256), and `rtcp_jitter_ticks` (RTP clock ticks). They are null when no packet arrives. A stream with 100% simulated loss still reports its sent count and total network losses. |

A two-state loss model transitions once per packet. Received packets get a fixed delay plus uniform variation, rounded to milliseconds and clamped at zero. Arrival after the playout deadline counts as a late discard and still contributes to receiver statistics. Jitter uses successive transit-time differences in arrival order. Network loss counts every dropped packet. RTCP-style loss counts missing packets between the lowest and highest extended sequence positions received over one reporting interval. This span can exclude drops before the first received sequence or after the last. Divide `rtcp_jitter_ticks` by the stream's `clock_hz` to obtain seconds. Packets that arrive out of order still count toward that span. These are modeled metadata events. There are no wire packets, audio payloads, or RTCP control messages.

## MCU stream segments and trace version 2

Early media stays direct. Connected media uses the original pair until `mcu_start_time`. From that instant, each active human has an uplink to the bridge and a downlink carrying a mix that excludes the receiver’s own speech. Codec negotiation respects signaling, media compatibility and per-role codec weights. Uplink and downlink network profiles can differ. A rejoin creates new stream IDs and SSRCs. Each segment contributes `floor(segment_duration_ms / ptime_ms)` sent packets.

V2 events carry integer `schema_version=2`, `run_id`, `session_id` and `stream_id`. Join to `media_streams.json` for path kind, phase, sender and receiver. RTP events include `talker_participant_ids` from scheduled speech intervals. New MCU downlink events carry `talker_basis="scheduled_source_activity"`. The list excludes the receiver and describes scheduled speech even when an uplink is lost or arrives late. Audible post-impairment mixer output is unmeasured. Earlier v2 events use the same convention. Both trace validators enforce the configured transit-delay range after rounding and clipping at zero. Before publication the v2 validator checks sequence and timestamp progression with wraparound, send times, mix membership and receiver counters. Received plus network-lost equals sent. Terminal jitter in ms is `receiver_jitter_ticks * 1000 / clock_hz`; a receiver with no arrivals has null jitter. Untraced streams retain sent counts and null receiver measurements. MOS is reported as `unavailable (no quality model configured)`.

## Configuration sources

- [Enterprise protocol and codec weights](../config/extension/enterprise.json)
- [Customer Support protocol and codec weights](../config/extension/customer-support.json)
- [Shared compatibility, category multipliers, and packet intervals](../config/model.json)
- [Media eligibility and validation](../voip/config.py)
- [Communication Category Specification](communication-category-specification.md)
