# ADR 0006 · Private duplex voice and evaluation benchmarks

**Proposed for Milestone 5 · 2026-12-10 · Owner: AVE maintainer**

## Context

A voice note finishes recording before AVE answers. In a live conversation the microphone must stay open while the assistant speaks, and a user who interrupts must be able to trust that stale audio and unfinished commands will stop. The existing Hub already owns authentication, published evidence, cloud release, approvals and effect receipts. [Core topology](0001-milestone-1-core-topology.md) · [Knowledge publication](0002-milestone-2a-hybrid-knowledge.md) · [Mobile client](0003-milestone-2b-flutter-client.md) · [Privacy router](0004-milestone-3-router-policy.md) · [Operator](0005-milestone-4-universal-operator.md)

## Decision

Use an opt-in, two-participant LiveKit room and a local Pipecat speech worker. The foreground Flutter client obtains its room grant from the existing Hub over authenticated Tailscale Serve. LiveKit signaling uses a private HTTPS/WSS endpoint. ICE carries encrypted audio separately over a tailnet interface. A Tailscale sidecar gives the media server a reachable private address on Docker Desktop without publishing host media ports. Room admission, authorization expiry and terminal cleanup belong to the Hub. The speech worker holds a participant grant and has no database, tool or cloud credentials. [LiveKit ports](https://docs.livekit.io/transport/self-hosting/ports-firewall/) · [Tailscale container networking](https://tailscale.com/docs/features/containers/docker)

```mermaid
flowchart LR
    Phone[Foreground Flutter client] -->|Session and approvals via private Serve| Hub[AVE Hub]
    Phone -->|Signaling via media Serve| SFU[LiveKit]
    Phone <-->|Tailnet ICE and SRTP| SFU
    SFU <-->|Internal audio and control| Worker[Pipecat with local STT and TTS]
    Worker <-->|Session-bound Unix socket| Hub
    Hub --> Router[Privacy router and read-only retrieval]
    Hub --> Jobs[Policy, approvals and durable jobs]
    Hub --> Metrics[Content-free OpenTelemetry]
```

The phone detects speech locally and mutes the current reply immediately. The worker fences that response, flushes media and cancels generation. Each answer uses its own track identity. A delayed audio packet cannot restart an interrupted answer. A final transcript can initiate the existing reviewed job flow. A spoken “yes” has no approval authority. Barge-in cancels conversational output only; a submitted job retains its own explicit cancel path.

Keep call state and raw speech in memory. A disconnect ends the call and a retry establishes a fresh room. This trades seamless media resumption for a clear recording boundary. Completed jobs and approval receipts remain durable in PostgreSQL. Room-token expiry covers admission only, so the Hub also watches device authorization and actively closes rooms. [LiveKit token semantics](https://docs.livekit.io/frontends/reference/tokens-grants/)

## Live audio refinement

The duplex worker loads Whisper and Kokoro into separate local child processes before opening its private socket. Bounded binary requests carry only an utterance or a reply segment. Cancellation kills and joins the affected child before another turn can use it. A later request rewarms that model.

During active reply audio and its echo tail, an authenticated phone VAD interruption authorizes cutting playback. The worker retains candidate PCM and can independently interrupt in quiet playback gaps. The stronger local onset threshold and a quiet-frame background estimate suppress fan noise. A reflected reply cannot grant tool or approval authority.

## Alternatives and consequences

| Alternative | Decision consequence |
|---|---|
| Extend the finite voice-note upload or carry PCM over the chat socket | Keep voice notes for intermittent connections. WebRTC supplies simultaneous capture/playout, jitter buffering and acoustic echo cancellation for the live session. |
| Put routing, tools and cloud keys inside the voice pipeline | A narrow speech worker reuses the same Hub checks as text and removes a second authority for effects. Another process and explicit cancellation acknowledgements add integration work. |
| Measure only elapsed pytest time | A fixed corpus, virtual clock and captured provider transport make regressions reproducible. Separate phone measurements establish experienced delay and private ICE connectivity on real hardware. |

## Acceptance

On the private Motorola-to-Hub route, interrupt a spoken answer, hear the new answer without an old audio tail, and observe one terminal outcome per turn. Exercise an approval through the existing card and verify blocked actions produce zero effects. Inspect candidate pairs and APK metadata. Publish all three retrieval baselines, latency distributions, local offload, cloud token counts and privacy/policy gate results with their sample sizes. [Contracts, thresholds and release gates](../milestones/milestone-5.md)
