# ADR 0005 · Milestone 4 universal operator

**Status** Proposed for review. See the [implementation contract and release gates](../milestones/milestone-4.md).

## Context

The phone already submits jobs and approves actions. To operate in the other direction it needs its own enrolled executor, live OS permissions and an effective local stop control. On desktop, knowing a node is online does not establish which tab, window or recipient the user authorized. The design builds on [core topology](0001-milestone-1-core-topology.md), [knowledge](0002-milestone-2a-hybrid-knowledge.md), [the Flutter client](0003-milestone-2b-flutter-client.md) and [router policy](0004-milestone-3-router-policy.md).

## Decision

| Boundary | Decision and consequence |
|---|---|
| Transport | A user-started Android foreground service and the desktop daemon each initiate an authenticated execution socket to the tailnet Hub. Keep the Flutter client session independent. Enroll the phone's execution role separately so pausing or revoking it leaves chat usable. |
| Authority | Route device operations through the M3 job ledger. Bind effects to target, exact arguments, current resource identity and deadline. All outbound messages require a separate 60-second card per recipient. TRUSTED_AUTO adds recipient/content allowlists. Read results enter the untrusted Reader path. |
| Android | The dot is an optional launcher for existing text and voice-note UI. OS grants, per-capability opt-in, local stop state and Hub authorization must all permit an operation. SMS and WhatsApp use an explicit composer handoff; the user confirms the send on the phone. |
| Desktop | Use a dedicated Chromium context, origin and control catalogs, and a user-selected active tab. Initial native GUI fallback supports one approved control in a verified foreground Windows application. A browser failure alone grants no authority to click elsewhere. |
| Data | Resolve contacts on their source. Relay explicitly selected clipboard phrases as end-to-end ciphertext. Inspect a single user-selected window per turn. Cloud vision requires a separately previewed, redacted image and an exact one-use release. |
| Compatibility | Negotiate the new protocol. Preserve existing v1 contracts, database rows, enrollment and offline knowledge search. Live device effects require a connected, authorized executor. |

## Alternatives and consequences

A second scheduler would duplicate the approval and recovery state for a single effect. A generic remote-input endpoint would make recipient, origin and field restrictions difficult to verify after approval. An Activity-owned executor would stop when Flutter's Activity is destroyed. The selected design keeps one durable effect ledger and delegates local permission checks to the platform that owns the resource.

A composer handoff can establish that a draft opened, but only a connector receipt can establish provider acceptance. Protected windows, missing permission grants and unavailable models disable the affected operation. A finite clipboard phrase catalog sacrifices free-form transfer because arbitrary passwords cannot reliably be identified by pattern. Desktop GUI support starts on the project's Windows host. Duplex WebRTC voice and barge-in remain a Milestone 5 decision.
