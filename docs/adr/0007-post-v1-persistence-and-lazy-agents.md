# ADR 0007 · Persistent device identity and on-demand agents

**Proposed for owner review · 14 December 2026** · Baseline [ADR 0006](0006-milestone-5-duplex-voice-evals.md) · [Contracts and release gates](../milestones/post-v1-roadmap.md)

## Context

AVE v1.0.0 can answer over private WebRTC, recover a disconnected job and search a sleeping computer’s published files. Its availability depends on a manually provisioned short-lived credential, a foreground approval UI, and a running Windows stack. A fresh access token alone cannot restore an expired job grant. Retries alone cannot keep an Android process alive.

The Motorola passed a speakerphone listening check with a fan running. One measured phone reply started after 4.836 seconds. Three worker starts ranged from 2.670 to 17.357 seconds. Exact status requests bypass Ollama. These observations justify instrumenting speech and playback independently before changing the model. [Release measurements](../milestones/milestone-5-verification.md)

## Decision

Keep a single Hub process on an always-on Ubuntu host. PostgreSQL owns device bindings, grants, approval deadlines, published versions and job receipts. Tailscale Serve remains the private ingress. Keep the desktop as an independently sleeping executor. Ship reliability before introducing scheduled authority.

```mermaid
flowchart TD
  Client[Flutter and background alert service] -->|Client identity| Gate[Private Serve and FastAPI]
  Nodes[Android executor and desktop daemon] -->|Distinct node identities| Gate
  Gate -->|Pair and refresh only| Signer[Constrained local issuer]
  Signer --> DB[(PostgreSQL)]
  Gate --> Router[Exact intents and skill selection]
  Gate -->|Decisions| DB
  DB -->|Pending card references| Client
  Sources[Private event sources] --> Inbox[Durable inbox and rule matcher]
  Inbox -->|Bound templates| Policy[Layer 7 and existing jobs]
  Router --> Reader[Read-only Reader]
  Reader -->|Typed evidence| Actor[Turn-scoped Actor]
  Actor --> Policy
  Policy --> DB
  Policy -->|Revalidate at effect| Tools[Scoped MCP or enrolled node]
  Tools -->|Untrusted results| Reader
```

Arrows denote logical flow. The Hub relays alerts over a client-initiated socket. External inputs enter through authenticated private adapters. The database has no client-facing listener.

### v1.1 · Keep identity available and effects bounded

- Pair once per role with an operator-issued, single-use invitation. Bind a device public key to its existing enrollment. Renew 900-second JWTs using signed fresh requests. Isolate online issuance in a Unix-socket service with a dedicated key, constrained database access and no arbitrary signing RPC. Preserve the offline issuer for migration.
- Give the phone a user-started, alert-only service independent of the executor and microphone. Wake the review UI on tap. A stopped service, revoked phone or lost network can still miss a card. Expiry always wins.
- Start the Hub and node services independently. Measure availability per dependency. Make backup restoration and revocation after restore release gates. Keep speech hot and skills cold. Optimize the path to the first useful spoken clause and preserve the right to interrupt.

### v1.2 · Load only the capability needed

- Match trusted owner commands or preconfigured event predicates against a local catalog. Load precisely one versioned skill per turn. Give the Actor only intersected schemas and validated action bounds. Reuse the existing job ledger and connector receipts.
- Treat schedules as expiring owner delegations. A source can report a fact, never confer authority. Persist matched work before dispatch. Idle agents hold no model session, socket or credentials.
- Store owner-edited facts and compact completed-turn summaries separately from file knowledge. Keep PostgreSQL authoritative and Qdrant rebuildable. Readers recheck ownership, revision, provenance and expiry before reuse.

## Alternatives and decisions requiring approval

| Proposed default | Alternative and trade-off |
|---|---|
| Dedicated online issuer and offline recovery key | Manual token rotation keeps all signing offline but breaks unattended renewal. Online signing adds a protected service and key rotation duties. |
| Keystore-backed wrapped Ed25519 seed where native signing is unavailable | Requiring non-exportable Ed25519 everywhere may exclude supported phones. Wrapped signing briefly exposes seed bytes inside the native process. |
| Opt-in foreground alerts, tap to unlock and review | A permanent notification costs battery. Third-party push adds external infrastructure. Delivery during Android force-stop or loss of connectivity cannot be guaranteed. |
| Ubuntu host, resident small model and measured GPU escalation | Leaving the Windows PC as Hub ties availability to sleep and updates. Permanent residency consumes memory. Defer hardware purchases until profiling. |
| Seven-day explicit automation grants and opt-in memory | Requiring a foreground request for every run reduces unattended authority. Persistent recall adds deletion, retention and encrypted backup obligations. |

## Consequences

One host remains a failure domain. During outages nodes queue changes locally, approvals expire, and voice calls end. Never silently replay effects or reopen a microphone. Move the Hub before enabling schedules. Enable each new facility separately and retain the last compatible read path during rollout. Review the choices above before implementation.

Platform references · [Android Keystore](https://developer.android.com/privacy-and-security/keystore) · [Secure storage](https://pub.dev/packages/flutter_secure_storage) · [Foreground service types](https://developer.android.com/develop/background-work/services/fgs/service-types) · [Ollama model residency](https://docs.ollama.com/faq)
