# ADR-0003 · Foreground Flutter client over Tailscale

**Status** Proposed · **Date** 2026-12-09 · **Owner** AVE maintainer

## Context

The phone needs to search indexed files while a source laptop sleeps, see which devices are reachable, and answer a time-limited approval while chat is still streaming. The hub already owns device identity, replay protection, presence, published revisions and citation provenance. [Presence topology](0001-milestone-1-core-topology.md) · [Knowledge topology](0002-milestone-2a-hybrid-knowledge.md)

## Decision

Ship an Android-first, foreground Flutter client in `mobile-app/`. An operator enrolls the phone and provisions its short-lived device token. Tailscale Serve supplies the verified login. The hub authenticates a dedicated client socket and streams local model output, source presence and approval state. Opening the client UI has no effect on the node heartbeat registry.

```mermaid
flowchart LR
    App[Flutter foreground UI] -->|WSS chat and snapshots| Serve[Tailscale Serve]
    App -->|HTTPS voice and decisions| Serve
    Serve --> Hub[FastAPI client gateway]
    Hub -->|enrollment, presence, approvals, audit| PG[(PostgreSQL)]
    Hub --> Reader[Knowledge Reader]
    Reader -->|published revisions and RRF| Index[(Qdrant)]
    Reader -->|bounded evidence| LLM[Local Ollama chat]
    Hub -->|bounded WAV note or reply| Speech[Optional local CPU speech worker]
```

Use finite HTTPS requests for recorded audio and approval decisions. A decision acquires a PostgreSQL approval-row lock independently of the chat stream. PostgreSQL time controls the 60-second deadline. The preview operation displays a fixed simulated action and records the decision. It has no execution capability.

## Alternatives and consequences

| Choice considered | Decision and consequence |
|---|---|
| Reuse the node heartbeat socket | A separate client socket preserves the meaning of online, sleeping and offline. A phone may view an offline laptop’s last published evidence. |
| Carry decisions and audio on the chat stream | Independent HTTPS requests let an owner decide during generation or socket recovery. A durable decision receipt resolves a lost HTTP response. |
| Load speech models when the hub starts | An optional voice dependency group and lazy local model loading keep presence, chat and core tests usable without speech assets. Recording introduces one upload delay per utterance. |
| Persist and resume every chat token | Keep conversation state in foreground memory for v0.1. Reconnect restores authoritative devices and approval cards. An interrupted answer remains visible with an explicit retry. |

Use the existing internal Ollama service as the first streaming generator. Local setup requires an operator-provisioned model. Retrieval and generation form a read-only path with no tools. This milestone targets push-to-talk notes. The Android overlay and background services belong to Milestone 4, and WebRTC duplex voice belongs to Milestone 5.

## Acceptance

Search from the phone, expand a citation from a sleeping node, record a note, and decide a preview card during a slow reply. Rotate the phone token and reconnect. The prior socket must close, and a repeated decision must produce exactly one durable terminal audit event. [Contracts and acceptance tests](../milestones/milestone-2b.md)
