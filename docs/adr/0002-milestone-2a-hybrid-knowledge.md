# ADR-0002 · Offline file indexing and hybrid search

**Proposed for Milestone 2A** · 2026-12-08 · Decision owner: AVE maintainer

## Context

A laptop can change files for hours before reconnecting. An owner searching from another device needs the latest *published* revision, a citation they can identify, and the source device’s current presence. A filesystem event, a completed HTTP upload and a searchable revision describe three different points in time. [Milestone 1 topology](0001-milestone-1-core-topology.md)

## Decision

Observe and parse owner-allowlisted files on each node. Compute dense passage embeddings and BM25 term weights there, then atomically record each changed revision and its outbound delta in local SQLite WAL. Send deltas over the existing authenticated tailnet HTTP route. A receipt probe lets a reconnecting node discover whether the hub already has its upload.

```mermaid
flowchart LR
    F[Allowlisted files] --> R[Scan, parse and embed]
    R --> N[(Node SQLite outbox)]
    N -->|Authenticated ordered deltas| H[Hub API]
    H -->|Accept durable work| P[(PostgreSQL)]
    P --> W[Projection worker]
    W -->|Stage revision points| Q[(Qdrant on hub-net)]
    W -->|Publish complete revision| P
    C[Owner client] -->|Search text and filters| H
    H -->|Read visible revisions and presence| P
    H -->|Dense and BM25 prefetch with RRF| Q
```

PostgreSQL owns enrollment, sync receipts and the published revision pointer for each device/path. Qdrant owns searchable chunk text, vectors and citation metadata. Use revision-specific point IDs. Write every new point before switching the pointer in one PostgreSQL transaction. A tombstone retires just that source path. A durable cleanup queue deletes retired points by revision. Both search branches filter to published revisions before ranking.

The hub embeds queries locally with the same versioned profile as the nodes. Search joins citations to the source’s current registry status and includes both file modification time and hub publication time. Presence never determines whether a revision is searchable. The retrieval surface is a Reader with no execution capability.

## Alternatives and consequences

| Choice considered | Consequence for this milestone |
|---|---|
| Query each node live | Avoids storing extracts centrally, but a sleeping source cannot supply evidence. The hub index permits offline-source search. |
| Upload raw files for hub parsing | Concentrates parser exposure and sends whole documents. Node extraction limits uploads to supported text, vectors and relative citations. These extracts still contain private data. |
| Overwrite Qdrant points in place | A restart between upserts and deletes can expose a mixture of revisions. Immutable revisions need temporary storage for two versions and a PostgreSQL manifest lookup per query. |
| Global content deduplication | Identical text on two devices can have different owners, paths and modification times. Reuse computation locally and retain independent citation identities per source. |

Owner-approved roots define the readable dataset. Temporary root loss preserves existing evidence, and confirmed deletion removes it after sync. Offline queries can therefore report an older version. Indexed text, SQLite sidecars, PostgreSQL staging and Qdrant storage share the owner’s private-data boundary. This milestone covers English text retrieval and bounded file snapshots.

## Acceptance

Interrupt an edit between upload and publication, restart both sides, and retry with a fresh request nonce. The old or new complete revision must be the only searchable one. Deleting one copy must preserve the citation for another device. A sleeping source must return the same indexed evidence with its updated status. The [implementation blueprint](../milestones/milestone-2a.md) defines the exact protocol and tests.
