# Milestone 2A · Offline-resilient file indexing and hybrid search

**Proposed implementation contract** · Builds on [Milestone 1](milestone-1.md) and [ADR-0002](../adr/0002-milestone-2a-hybrid-knowledge.md). Success means a second enrolled device can search a sleeping laptop’s last published revision, see a citation, then see an offline edit or deletion exactly once after sync.

## Change map and dependencies

All paths are relative to the repository. Braces enumerate individual files. This is the planned implementation diff.

| Action | Paths | Responsibility |
|---|---|---|
| Update | `shared/src/ave_shared/models.py` | Extend Scope, claims cardinality and audit event literals. |
| Add | `shared/src/ave_shared/{knowledge.py,embedding.py,embedding-profile.json}` | Strict wire types, shared lazy encoder factory, versioned model/artifact manifest. |
| Update | `hub/{pyproject.toml,Dockerfile}`, `hub/src/ave_hub/{app.py,settings.py,enroll.py}` | Register router/worker, load read-only query models, inject async clients, extend operator scope choices. |
| Add | `hub/sql/002_knowledge.sql`, `hub/src/ave_hub/{knowledge_routes.py,sync_store.py,projection.py,search.py}` | Migration, thin routes, receipt/manifest transactions, Qdrant materialization and query. Reuse M1 auth, Store.authorized and Store.audit. |
| Update | `node-daemon/pyproject.toml`, `node-daemon/src/ave_node/{main.py,client.py}` | Opt-in index configuration, supervise workers alongside presence, reuse credential/header generation. |
| Add | `node-daemon/src/ave_node/{indexer.py,parsers.py,outbox.py,sync.py,001_index.sql}` | Watch/scan, text extraction and chunking, SQLite single writer, ordered HTTP sender. Ship SQL as package data. |
| Update | `compose.yaml`, `.env.example`, `uv.lock`, `evals/tests/conftest.py` | Model mount, Qdrant URL, lock and real-service fixtures. |
| Add | `evals/tests/{test_knowledge_models.py,test_indexer.py,test_outbox.py,test_sync.py,test_search.py,test_knowledge_deploy.py}` | Contract, failure-injection and deployment matrix below. |

Append these exact dependency specifiers to existing project dependencies. Use the root workspace lock with CPython 3.12; the same FastEmbed resolution must serve both roles.

| Package | Additions |
|---|---|
| ave-node | `watchdog>=6,<7`, `PyMuPDF>=1.26.7,<1.27`, `python-docx>=1.2,<2`, `fastembed>=0.7.3,<0.8` |
| ave-hub | `fastembed>=0.7.3,<0.8`, `qdrant-client>=1.15.1,<2` |
| ave-shared / ave-evals / root | No dependency additions. Shared contracts import without inference packages. Only encoder construction imports FastEmbed, provided by its two consumers. SQLite uses stdlib sqlite3. |

## Wire contracts

Inherit M1 Contract (strict JSON, extra forbidden), UUID and UTC Timestamp. Fields required unless a default appears. JSON arrays preserve order. All scalar floats must also be finite and float32-representable. SHA = lowercase hex SHA-256 (64 characters); Seq = int in [1, 2^63−1]; Base = int in [0, 2^63−1]. Profile = Literal["bge384-bm25-en-v1"]. Reject duplicate JSON object keys.

| Type in ave_shared.knowledge | Exact fields |
|---|---|
| SparseWeights | indices: list[int], values: list[float]; same length 0..1024, ascending unique uint32 indices, positive weights. |
| ChunkUpsert | device_id: UUID, chunk_sha256: SHA, text: str (1..512 Unicode code points), dense: list[float] (384, nonzero norm), bm25: SparseWeights. Hub verifies SHA over exact UTF-8 text. |
| FileTombstone | device_id: UUID, path: PathKey, file_sha256: SHA (last locally indexed raw bytes). |
| SyncDeltaBatch | kind: Literal["delta"], device_id: UUID, seq: Seq, base_seq: Base, path: PathKey, profile: Profile, file_sha256: SHA, modified_at: Timestamp, manifest: list[SHA] (0..512 ordered chunk occurrences), chunks: list[ChunkUpsert] (0..512 unique hashes), tombstone: FileTombstone or null. |
| SyncDeltaProbe | kind: Literal["probe"], device_id: UUID, seq: Seq, body_sha256: SHA. Same route, small read of a durable receipt. |
| SyncDeltaAck | device_id: UUID, seq: Seq, body_sha256: SHA, state: Literal["missing","queued","applied"], synced_at: Timestamp or null (non-null exactly when applied). |
| KnowledgeSearchRequest | query: str (1..512 nonblank code points), limit: int = 10 [1..50], device_id: UUID or null = null, path_prefix: PathKey or null = null, modified_from: Timestamp or null = null, modified_before: Timestamp or null = null. If both dates exist require from < before. |
| KnowledgeHit | point_id: UUID, device_id: UUID, path: PathKey, revision: Seq, file_sha256: SHA, chunk_sha256: SHA, chunk_index: int [0..511], text: str [1..512], modified_at: Timestamp, synced_at: Timestamp, source_status: DeviceStatus, profile: Profile, score: float. |
| KnowledgeSearchResponse | hits: list[KnowledgeHit] (0..requested limit, ordered). Empty result = {"hits":[]}. |

- PathKey is NFC, 1..1024 UTF-8 bytes, first segment a configured root alias matching `[a-z][a-z0-9_-]{0,31}`. File paths require a child; prefixes may be alias-only. Case-sensitive, "/" separators, no trailing slash, traversal, empty/dot segments, NUL/control characters, backslash, colon, Win32 reserved names or trailing dots/spaces. Reject normalization collisions per root. Never send OS-absolute paths.
- seq increases per device for every enqueued file change, beginning at 1. base_seq names the previous queued/published revision of **this path**, or 0 initially. Receipt identity = (device_id,seq,SHA-256 of exact uncompressed HTTP delta bytes). Persist the serialized bytes once. Probe hashes are not request nonces.
- For a live snapshot, file_sha256 hashes the original bytes, modified_at is their filesystem mtime, and manifest includes repeated occurrences. Supply one ChunkUpsert for each distinct digest absent from that path’s immediately preceding live manifest. All record device IDs must equal the envelope and JWT subject. Reject extra, missing or duplicate chunks. A valid empty document has empty arrays and null tombstone.
- For deletion require a live base, matching path, device and previous file hash in both envelope and tombstone, empty arrays and the last known mtime. Re-creation uses the tombstone seq as base and supplies all content. A rename produces independent old-path deletion and new-path snapshot.

## Node observation and offline queue

1. Add `--index-config FILE` (TOML): required `device_id`, `state_dir`, `model_dir`, `[roots]` alias-to-absolute-directory map, optional `ignore=[]` (case-sensitive Python fnmatchcase patterns on full PathKey). Absent config or existing --once preserves M1 operation. Reject overlapping roots, alias reassignment, credential/cache/state paths inside roots. Operator explicitly opts into read-only indexing. Keep state, WAL/SHM and model files owner-private.
2. Start recursive watchdog Observer before scanning, buffer dirty paths during enumeration. Coalesce for 500 ms, reconcile both ends of moves; rescan subtree on directory events. Full rehash on startup, every 300 s and after queue overflow/observer restart. Use one indexing writer. Revalidate containment on the opened regular-file handle, exclude symlinks, reparse points and multiply linked files. Discard and requeue if identity, size or mtime changes during read.
3. Exclude any segment .git, .venv, node_modules, __pycache__, any dotfile, *.pem, *.key and configured ignores before reading. A successful complete traversal can tombstone previously indexed paths now absent or excluded. On inaccessible/unmounted roots or partial enumeration, retain prior records and retry. Pin root filesystem identity; replacement media requires explicit reconfiguration. An explicitly removed alias withdraws its stored live entries. Verify absence under the same mounted root before acting on a delete event.
4. Accept extensions case-insensitively: .pdf via PyMuPDF page.get_text("text",sort=True) in page order; .docx via python-docx main-body paragraphs and top-level tables in document order (cells tab-separated, rows newline-separated); .md, .txt, .py, .js, .ts, .tsx, .java, .kt, .go, .rs, .c, .h, .cpp, .cs, .sh, .ps1 via strict UTF-8-sig. Join document blocks/pages with LF. No OCR, macros, external relationships or code execution. [PyMuPDF concurrency](https://pymupdf.readthedocs.io/en/latest/recipes-multiprocessing.html)
5. Normalize CRLF/CR to LF and Unicode to NFC; reject NUL, strip no whitespace. Start at code point zero, take 512 code points per chunk with stride 448; stop after the first slice reaching EOF. Empty text yields zero chunks. Hash each exact slice; repeated text retains all ordinals but stores one point per distinct digest in a file revision.
6. Proposed bounds: 16 MiB raw input, 32 MiB expanded DOCX, 512 chunks/file, one parser subprocess with 30 s deadline, one CPU embedding worker. Check ZIP declared and streamed sizes. On unsupported/encrypted/malformed/over-limit content or unstable read, never publish a partial or fake deletion; retain prior revision and record a local reason. A periodic scan retries. Pass bounded file bytes to the parser process. Give it no device token, network client or action interface. Run parsing, hashing, SQLite and inference off the heartbeat event loop.
7. Profile binds BAAI/bge-small-en-v1.5 (384, cosine, CPU ONNX) and FastEmbed Qdrant/bm25 (English lexical weights). Use passage_embed for documents, query_embed for queries, use the locked FastEmbed defaults for both encoders and record them in the profile. Sort sparse index/value pairs together. Sparse documents/queries may be empty. Pin artifact revisions and file hashes in embedding-profile.json during Phase 1; verify preprovisioned local assets before inference, disable runtime downloads. Any encoder/chunker change gets a new profile/collection and full reindex. [FastEmbed retrieval](https://qdrant.github.io/fastembed/qdrant/Retrieval_with_FastEmbed/) · [Model registry](https://qdrant.tech/documentation/embeddings/fastembed/)

### SQLite 001_index.sql

Run once per node under user_version=1 with journal_mode=WAL, synchronous=FULL, busy_timeout=5000. One private DB per enrollment. All columns below are required except where SQL permits NULL. Use compact JSON UTF-8 for manifests and payload bytes for the queue.

```sql
CREATE TABLE identity(device_id TEXT PRIMARY KEY, next_seq INTEGER NOT NULL CHECK(next_seq>=1)) STRICT;
CREATE TABLE roots(alias TEXT PRIMARY KEY, local_path TEXT NOT NULL, fs_identity TEXT NOT NULL) STRICT;
CREATE TABLE files(path TEXT PRIMARY KEY, seq INTEGER NOT NULL, raw_sha TEXT NOT NULL,
  mtime TEXT NOT NULL, live INTEGER NOT NULL CHECK(live IN (0,1)), manifest TEXT NOT NULL) STRICT;
CREATE TABLE embeddings(profile TEXT NOT NULL, sha TEXT NOT NULL, encoded BLOB NOT NULL,
  PRIMARY KEY(profile,sha)) STRICT;
CREATE TABLE outbox(seq INTEGER PRIMARY KEY, sha TEXT NOT NULL, body BLOB NOT NULL) STRICT;
```

- Initialize identity once with enrollment and next_seq=1; refuse a different device on reopen. For one stable snapshot, compare (live,hash,mtime) to files; unchanged means zero work. Reuse embeddings by (profile,chunk hash). In one BEGIN IMMEDIATE transaction update cache, files, outbox and next_seq; rollback all on failure. Cache contains encoded vectors only and is capped at 256 MiB; evict oldest SQLite rowid entries after immutable outbox bytes commit. Keep per-path last seq across deletion.
- One sender serves the lowest seq. Probe first after process start, reconnect, timeout or uncertain ACK; upload bytes only on missing. Poll queued with backoff; discard only on applied matching all three identity fields in a SQLite transaction. Use M1 fresh headers and reread token every call. On 401 await refreshed credentials, 403 suspend sender, 409 replay retry with fresh nonce; sequence/content conflict stops with diagnostic. Retry transport/503 using 1,2,4,8,16,30 s plus M1 jitter. Presence and local indexing continue.
- At 512 MiB queued bytes, pause enqueueing before the transaction would exceed budget. Preserve every committed item, mark for full reconciliation and resume below budget; on disk-full roll back and rescan after recovery. Changes observed during backpressure converge to the latest surviving filesystem state. After state loss, use a new enrollment and revoke the lost identity; never restart seq=1 against an existing hub cursor.

## Hub persistence and ingestion

Apply hub/sql/002_knowledge.sql as migration owner after 001 to fresh and existing PG16 databases. Extend both named M1 CHECKs without granting enrolled devices additional scopes. Extend DeviceClaims.scopes max_length to 5; require unique scopes. Add sync:write and knowledge:read to enrollment CLI choices. Elevating an existing device requires an operator DB scope update and fresh token.

```sql
BEGIN;
ALTER TABLE devices DROP CONSTRAINT devices_scopes_check, ADD CONSTRAINT devices_scopes_check
  CHECK(scopes <@ ARRAY['node:heartbeat','node:connect','devices:read','sync:write','knowledge:read']::text[]);
ALTER TABLE audit_logs DROP CONSTRAINT audit_logs_event_check, ADD CONSTRAINT audit_logs_event_check
  CHECK(event IN ('heartbeat','ws.open','ws.close','presence.expire','sync.accept','knowledge.search'));
CREATE TABLE sync_cursor(device_id uuid PRIMARY KEY REFERENCES devices, seq bigint NOT NULL CHECK(seq>0),
  body_sha bytea NOT NULL CHECK(octet_length(body_sha)=32), synced_at timestamptz NOT NULL);
CREATE TABLE sync_pending(device_id uuid PRIMARY KEY REFERENCES devices, seq bigint NOT NULL CHECK(seq>0),
  body_sha bytea NOT NULL CHECK(octet_length(body_sha)=32), body bytea NOT NULL);
CREATE TABLE knowledge_files(device_id uuid REFERENCES devices, path text, seq bigint NOT NULL,
  version_id uuid UNIQUE NOT NULL, live boolean NOT NULL, file_sha text NOT NULL, modified_at timestamptz NOT NULL,
  synced_at timestamptz NOT NULL, manifest text[] NOT NULL, PRIMARY KEY(device_id,path));
CREATE TABLE knowledge_gc(version_id uuid PRIMARY KEY, device_id uuid NOT NULL REFERENCES devices);
REVOKE ALL ON sync_cursor,sync_pending,knowledge_files,knowledge_gc FROM PUBLIC;
GRANT SELECT,INSERT,UPDATE ON sync_cursor,knowledge_files TO ave_runtime;
GRANT SELECT,INSERT,DELETE ON sync_pending,knowledge_gc TO ave_runtime;
COMMIT;
```

- Both POST routes require exactly one Tailscale-User-Login, Authorization: Bearer, X-Request-Nonce and X-Request-Timestamp. Reuse M1 Ed25519 issuer/audience, short TTL, ±30 s window, owner/enrollment and shared nonce table. Authorize scope in token **and** DB. Enforce streaming uncompressed JSON limits (sync 16 MiB; probe/search 8 KiB). Reject non-identity Content-Encoding (415). Keep tokens, paths, texts, queries, vectors and payloads out of logs; audit only existing typed metadata.
- POST /v1/sync/deltas accepts SyncDeltaBatch or SyncDeltaProbe under sync:write. Within Store.authorized lock the device, validate envelope ownership, version/base, manifest difference and hash rules against knowledge_files. First seq is 1; only cursor+1 can enter the single pending slot. Insert pending bytes, nonce and sync.accept audit atomically. Return 202 queued after durable commit. Keep inference and Qdrant I/O outside this transaction.
- Evaluate retry identity before base checks: exact cursor match → 200 applied with original publication time; exact pending match → 202 queued; fresh probe for the next absent seq → 200 missing. Other digest for known seq, old seq, gap or wrong base → 409 sequence_conflict. For probes and duplicates commit the fresh nonce without another acceptance audit. One in-flight item per node makes the latest receipt sufficient. M1 status/error envelope otherwise applies (401 unauthenticated, 403 forbidden, 409 replay, 413 too_large, 422 invalid_body, 503 unavailable).
- Run one cancellable projection worker in the single hub process. Iterate pending devices in rotating UUID order, one bounded attempt per device before revisiting failures. Read immutable pending and current manifest, recover unchanged chunk text/vectors by exact IDs from the base Qdrant revision, stage new revision points in groups of 32 with wait=true. For a tombstone or empty file stage zero points. Never advance on partial completion or missing base points. Retry with capped backoff, preserve pending bytes across restart.
- In one short PG transaction, lock the device and recheck owner, revocation, sync:write and exact pending identity/base. Upsert knowledge_files (tombstones retained), advance cursor, enqueue former live version for GC, remove pending. Use one DB clock value for both synced_at fields. Durable acceptance authorizes completion beyond JWT expiry; revocation/scope withdrawal pauses pending work and leaves the cursor unchanged. Check eligibility before staging on each attempt and again before publication. If reauthorized, resume from the same immutable bytes; staged points stay invisible until publication. Search excludes revoked sources.
- GC deletes by conjunction of device_id and exact retired version_id with wait=true; clear the PG GC row after success. Idempotent after a lost response. Never delete by path alone. A delayed replay cannot overwrite a later version. Deployment backs up PG and Qdrant consistently; a missing Qdrant collection with established PG manifests is an availability error requiring restore/reindex.

## Qdrant and search

- Activate the existing digest-pinned qdrant service on internal hub-net with qdrant_data and zero published ports. Set hub-api AVE_QDRANT_URL=http://qdrant:6333 and depends_on.qdrant.condition=service_started. Bind `${AVE_MODEL_DIR:-../models}:/models:ro` and set AVE_MODEL_DIR=/models inside hub-api. Keep UID 10001, the read-only root, PG/key secrets and hub-only edge-net loopback. Validate model readability in the built image. Knowledge startup retries independently; M1 /health and presence remain PG-only.
- Create collection ave_knowledge_v1 once: one shard, dense named "dense" (384, Cosine), sparse named "bm25" (modifier IDF). Verify existing schema at startup; mismatch → knowledge unavailable. Index device_id, path, path_parts and version_id as keyword; modified_at as datetime. path_parts contains all cumulative segment prefixes, including alias and full path. Keyword equality on this array implements directory-boundary prefix matching. [Qdrant payload types](https://qdrant.tech/documentation/concepts/payload/) · [Sparse IDF](https://qdrant.tech/documentation/manage-data/indexing/#idf-modifier)
- version_id = UUIDv5(namespace=device_id, name=decimal(seq)); point_id = UUIDv5(namespace=version_id, name=chunk_sha256). Payload exactly {device_id,path,path_parts,version_id,revision,file_sha256,chunk_sha256,chunk_index,text,modified_at,profile}; chunk_index is the first manifest ordinal for that digest. Repetitions collapse within one source, distinct paths/devices remain separate citations.
- POST /v1/knowledge/search requires knowledge:read. A device filter may select any non-revoked device of the authenticated owner, including a sleeping/offline source. Explicit unknown/foreign/revoked target → 403 forbidden. Get current live versions by joining knowledge_files to devices on device_id with owner login and revoked=false. Apply optional device, component-path prefix (exact or prefix plus literal "/") and half-open mtime range to bound that manifest lookup. Parameterize SQL and treat "%" and "_" literally.
- Encode query off the event loop. For query_points use two Prefetch legs (using="dense"/"bm25", depth=4×limit each) and FusionQuery(fusion=RRF), final limit=request.limit, with_payload=true, with_vectors=false. Apply identical must filters to each leg and final query: authorized version_id MatchAny, permitted device IDs, optional path_parts MatchValue and DatetimeRange(gte=from,lt=before). If sparse query is empty run just dense prefetch with RRF. Empty visible set returns [] without a Qdrant call. [Server-side RRF](https://qdrant.tech/documentation/search/hybrid-queries/)
- For M2A bound visible revisions per search to 4096 (fetch 4097, return 422 filter_required if exceeded). Before returning, recheck caller freshness/authorization, all hit versions, ownership and source status in PG; retry query once on a changed manifest, then 503 on continued churn. Use M1 authorized once for nonce + audit on successful response; perform earlier read-only auth, scope and existing-nonce checks before inference or querying. In the final transaction take shared row locks on hit sources and manifest rows in stable device/path order; on serialization failure or deadlock retry within the same one-retry budget. Never hold a device row lock across inference/Qdrant I/O. Derive synced_at/status from PG; preserve Qdrant rank order. Cite text literally as untrusted Reader evidence. A search never contacts the source or dispatches an action.

## Implementation order and acceptance matrix

1. **Contracts and migration.** Write failing model/auth/DDL tests first. Lock dependencies, record encoder artifacts, verify offline import/encode and the pinned Qdrant API. Migrate a populated M1 DB and preserve existing grants/scopes.
2. **Node reader.** Write scanner/parser/cache/outbox tests; implement one-root reconciliation, then watcher, moves, multiple roots, recovery and independent heartbeat.
3. **Ordered sync.** Write HTTP and crash-window tests; implement durable receipt, sender, version projection, publication and exact-version GC. Prove replay after restarting both processes.
4. **Search.** Write filter/ranking/offline tests with real Qdrant. Add shared query encoders, owner checks, RRF and typed citations; exercise old and new revisions concurrently.
5. **Deploy and verify.** Wire Compose/model mount and run the complete suite. At each phase handoff record passing/failing cases and next action. Release evidence must distinguish local fixtures from an actual tailnet round trip.

Bracketed values are pytest parameters. Use temporary real SQLite files, disposable PG16 (existing AVE_TEST_ADMIN_DSN) with both migrations, real pinned Qdrant on a private test network (AVE_TEST_QDRANT_URL, unique collection per test; run service tests from that network), two enrolled devices for one owner, a foreign login, ephemeral signing keys and a controlled clock. Use deterministic vectors for rank oracles and a separate offline real-model smoke test.

| Test file · exact cases | Acceptance oracle |
|---|---|
| test_knowledge_models · test_delta[valid,empty,tombstone,extra,wrong_hash,wrong_dim,nan,unsorted_sparse,duplicate_chunks], test_request[bad_prefix,naive_time,reversed_range,limit] | Valid wire round trips; invalid inputs rejected before acceptance. |
| test_indexer · test_parse[pdf,docx_table,md,txt,py,ts,bad_utf8,encrypted,oversize], test_chunk[empty,512,513,repeated,nfc,crlf], test_embedding_cache | Golden normalized text/ordinals/hashes; one encoding per unique digest/profile. |
| test_indexer · test_reconcile[startup,watch_move,overflow,missed_event,root_missing,partial_scan,ignore_added,root_removed,symlink,junction,hardlink,changed_during_read] | Only allowed stable files queued; missing root retains evidence; confirmed exclusions retire old path. Run OS-specific cases on matching host. |
| test_outbox · test_atomic_queue[rollback,disk_full,reopen,offline_edit_delete], test_sender[lost_202,lost_applied,token_rotation,backpressure], test_identity_mismatch | No seq gaps or lost committed edits; fresh probe avoids redundant body upload; FIFO survives restart; wrong enrollment rejected. |
| test_sync · test_scope[bad_jwt,stale_timestamp,replayed_nonce,claim_missing,db_missing,wrong_owner,wrong_device,nested_wrong_device,revoked], test_sequence[duplicate,conflict,gap,wrong_base,race] | 401 for JWT/time, 409 replay/conflict/gap/base, 403 for authorization; concurrent identical operations create one durable acceptance. |
| test_sync · test_project[crash_mid_upsert,crash_before_publish,crash_after_publish,crash_mid_gc,revoke_pending], test_tombstone[duplicate,recreate,same_path_other_device,shorter_edit] | Search sees complete published version only. Recovery converges; retired points disappear, other source remains. |
| test_search · test_rrf[lexical_semantic_agree,empty_sparse], test_filters[device,alias,prefix_boundary,literal_wildcard,from_inclusive,before_exclusive,combined,too_broad], test_search_auth[claim,db,foreign,revoked,nonce] | Seed A/B/C with dense rank A>B>C and sparse C>B (A absent); C wins default RRF. Assert both prefetch filters, rank and stored citation; empty sparse remains searchable. |
| test_search · test_source[online,sleeping,offline,revoked], test_visibility[staged,retired,concurrent_publish], test_reader_inert, test_qdrant_outage | Same text/hash and sync time for all three active enrollment states; revocation hides source; no action dispatch; outage gives 503 and presence remains available. |
| test_knowledge_deploy · test_private_topology, test_model_cache_offline, test_tailnet_edit_sleep_search_delete | Verify networks/ports, actual CPU models with outbound network disabled, two-device tailnet search and deletion after reconnect. |

Run `uv sync --locked --all-packages`, `uv run pytest -v -m "not deployment"`, `docker compose config -q`, then `uv run pytest -v -m deployment` on the private deployment. Integration acceptance requires actual PG/Qdrant responses; record any unavailable deployment checks as pending.
