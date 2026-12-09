# ADR-0004 · Model routing, privacy and durable tool execution

**Status** Proposed for Milestone 3 · **Date** 2026-12-09 · **Owner** AVE maintainer

## Context

A phone can lose its socket after requesting work, after approving an email, or just as the mail provider accepts it. PostgreSQL already records device enrollment, nonces, published knowledge revisions and 60-second approval decisions. The current chat path streams local Ollama output. Its only approval action is an inert preview. [Private hub](0001-milestone-1-core-topology.md) · [Knowledge publication](0002-milestone-2a-hybrid-knowledge.md) · [Foreground client](0003-milestone-2b-flutter-client.md)

## Decision

Resolve exact commands locally. Use Ollama for private questions, evidence extraction and planning. Permit a cloud model to compare or synthesize explicitly released material only after local redaction, owner consent and a policy check at the egress boundary. Keep the replacement map in memory for one turn. Cloud output is answer text only. Every displayed citation retains its local revision and presence checks.

```mermaid
flowchart LR
    Phone[Foreground client] -->|Tailnet| Hub[Authenticated hub]
    Hub --> Fast[Exact command handler]
    Hub --> Router[Privacy router]
    Index[Qdrant and app results] --> Reader[Local read-only Reader]
    Reader -->|Typed facts with provenance| Router
    Router --> Local[Ollama on hub-net]
    Router -->|Eligible synthesis| Vault[Scrub and hold turn vault]
    Vault -->|Redacted HTTPS over edge-net| Cloud[Configured cloud model]
    Cloud -->|Text only| Vault
    Hub -->|Explicit job intent| Actor[Local Actor]
    Reader -->|Bounded facts| Actor
    Actor --> Gate[Validate action and owner authority]
    Gate --> DB[(PostgreSQL jobs and step receipts)]
    Phone -->|Independent HTTPS decision| DBGate[Hub approval handler]
    DBGate --> DB
    DB --> Worker[Leased hub worker]
    Worker --> Gate2[Recheck policy and approval]
    Gate2 --> Apps[Allowlisted app MCPs]
    Apps -->|Untrusted results| Reader
    DB -->|Replay terminal notices via hub| Phone
```

Separate **privacy** (whether data may leave the private deployment) from **action policy** (which actions require review). Both default to STRICT. Neither permits banking, payments, transfers, brokerage trading or credential export. An approval binds one target and one canonical action. The dispatch gate and provisioned executor both verify the operation. A network-capable model, dynamic plugin catalog or generic command runner would defeat this boundary.

Jobs live independently of a socket. Persist the immutable plan, execution intent, step receipts and terminal state. Keep provider calls outside database transactions. A connector must support durable idempotency or authoritative reconciliation for effects. If its outcome cannot be established, surface that uncertainty and stop retries. Replay completion notifications until the submitting device acknowledges them.

## Alternatives and consequences

| Alternative considered | Decision and consequence |
|---|---|
| Always use a frontier model with redaction | Known commands need no inference. Sensitivity detection can miss PII, so private evidence stays local by default and redaction alone never grants release. |
| Give one model the question, raw documents and tools | Separate Reader and Actor interfaces exclude tool credentials from evidence processing. A typed proposal still needs authority from the original user intent. |
| Run work inside the client socket task | A PostgreSQL worker adds leases and receipts but lets the phone disconnect during multi-step work. Ambiguous provider outcomes remain visible to the owner. |
| Extend all v1 frames in place | Existing Dart validators enforce closed unions. Negotiate the extension, retain the original fixtures and keep preview jobs isolated from executable jobs. |

## Acceptance

Prove zero cloud calls in STRICT, zero dispatches for hard-blocked intents in either action mode, and zero duplicate effects after an approval retry or worker crash. Demonstrate two independently approved steps and delivery of a terminal notice after a phone reconnect. The [implementation contract, migration and test matrix](../milestones/milestone-3.md) define the required evidence. Kotlin services and overlays, desktop GUI automation and duplex voice remain later milestones.
