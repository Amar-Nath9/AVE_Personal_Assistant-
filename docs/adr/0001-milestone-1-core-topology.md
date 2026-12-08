# ADR-0001 · Milestone 1 core topology

**Status** Proposed for implementation · **Date** 2026-12-08 · **Decision owner** AVE maintainer

## Context

Before AVE can route work to a laptop, the hub must know which device is connected, who may see it, and when its last observation became stale. A dropped socket can mean a sleeping laptop, a network partition, or a process restart. Only an explicit device report establishes sleep.

## Decision

Run one FastAPI process on the hub behind Tailscale Serve. Pre-enrolled devices authenticate with short-lived signed JWTs and connect outward. PostgreSQL is the authority for enrollment, presence, replay protection and audit history. Each WebSocket gets a connection ID so an old disconnect cannot mark a reconnected device offline.

```mermaid
flowchart LR
    Node[Node daemon] -->|HTTPS or WSS on tailnet| Serve[Tailscale Serve]
    Owner[Owner client] -->|HTTPS on tailnet| Serve
    Serve -->|host loopback 8000| Edge[edge-net bridge]
    Edge --> Hub[FastAPI hub]
    Hub -->|asyncpg transaction| PG[(PostgreSQL 16)]
    subgraph hub-net [Internal Compose bridge]
        Hub
        PG
        Q[Qdrant]
        O[Ollama]
    end
```

Only the hub joins edge-net so Docker Desktop can publish the loopback port. PostgreSQL, Qdrant and Ollama attach exclusively to internal hub-net and publish no ports. Temporary enrollment containers join hub-net. Docker Desktop Engine 27.0.3 suppresses host port publication when the hub joins only an internal bridge. Qdrant and Ollama are internal services reserved for later retrieval and inference work. This milestone proves identity and presence without downloading weights or indexing personal files. Ollama is included here because the requested deployment topology names it. Selection and benchmarking of the eventual inference runtime are separate decisions.

## Alternatives and consequences

- **Direct inbound node APIs** would let a client call a device directly. Outbound node connections give this milestone one ingress, one audit authority and one device registry.
- **In-memory presence and replay state** simplify a prototype but lose nonce history at restart. PostgreSQL supports atomic claims and state changes. Its failure makes authenticated operations unavailable.
- **Multiple hub workers** would require shared socket ownership and coordination. A single worker keeps the socket registry local. Database connection IDs still fence delayed callbacks. Restart recovery takes at most one presence expiry interval plus a sweep.
- **Tagged clients** do not receive the required Serve user-login header. Use user-owned client devices in this milestone. The hub may be tagged. A future workload identity flow requires a separate decision. [Serve identity headers](https://tailscale.com/docs/features/tailscale-serve)

## Acceptance

A real node connects through private HTTPS, becomes visible to its owner and transitions offline after disconnect. Concurrent duplicate requests commit at most once. A reconnect survives cleanup of the previous socket. The [implementation blueprint](../milestones/milestone-1.md) defines the wire protocol, transactions and test oracle.