# Milestone 1 · Authenticated device presence

**Design target.** A single-owner hub lists enrolled machines with live presence over a private tailnet. Deliver the four endpoints below. Message and approval models reserve future contracts. No execution, file sync, chat, token-minting or approval route ships in this slice. See [ADR-0001](../adr/0001-milestone-1-core-topology.md).

## Target file tree

Future implementation paths, relative to the repository root. Braces enumerate individual files. Existing project instructions, documentation and skill files are outside this tree.

```text
pyproject.toml                  # virtual uv workspace, shared test settings
uv.lock
compose.yaml
shared/pyproject.toml
shared/src/ave_shared/{__init__.py,models.py}
hub/{pyproject.toml,Dockerfile}
hub/sql/001_init.sql
hub/src/ave_hub/{__init__.py,app.py,settings.py,auth.py,store.py,presence.py,routes.py,enroll.py}
node-daemon/pyproject.toml
node-daemon/src/ave_node/{__init__.py,client.py,main.py}
evals/pyproject.toml
evals/tests/{conftest.py,test_models.py,test_auth.py,test_http.py,test_ws.py,test_store.py,test_deploy.py}
mobile-app/.gitkeep
browser-extension/.gitkeep
```

## Workspace and dependency ownership

Root TOML: `[tool.uv.workspace] members=["shared","hub","node-daemon","evals"]`. Set `[tool.pytest.ini_options] testpaths=["evals/tests"]`, `asyncio_mode="auto"`. Use uv-managed CPython 3.12 for CI and images. All members have version `0.1.0`, `requires-python=">=3.12,<3.13"` for this release. Lock resolved transitives once with uv and install with `uv sync --locked --all-packages`.

| Member / distribution | Exact project.dependencies declaration |
|---|---|
| shared / ave-shared | `["pydantic>=2.10,<3"]` |
| hub / ave-hub | `["ave-shared","fastapi>=0.115,<1","uvicorn[standard]>=0.30,<1","asyncpg>=0.30,<1","PyJWT[crypto]>=2.10,<3"]` |
| node-daemon / ave-node | `["ave-shared","httpx>=0.28,<1","websockets>=15,<16"]` |
| evals / ave-evals | `["ave-shared","ave-hub","ave-node","pytest>=8,<9","pytest-asyncio>=1,<2","httpx>=0.28,<1","asgi-lifespan>=2,<3","websockets>=15,<16","asyncpg>=0.30,<1","PyJWT[crypto]>=2.10,<3"]` |

For each local dependency declare `[tool.uv.sources] <distribution>={workspace=true}` in its consuming member. First three packages use `[build-system] requires=["hatchling>=1.25,<2"]`, backend `hatchling.build`, wheel packages `["src/<matching_import_name>"]`. Evals is virtual (`[tool.uv] package=false`). Keep SQL in the image under /app/hub/sql. Qdrant, LLM and MCP client packages enter the lock when their first feature uses them. [uv workspaces](https://docs.astral.sh/uv/concepts/projects/workspaces/)

## Shared schema and serialization

All object models use strict Pydantic v2 JSON validation, extra fields forbidden. Validate raw JSON at ingress, including decoded JWT claims reserialized as JSON. Reject implicit scalar coercion. UUID fields serialize as lowercase hyphenated strings. Times are UTC RFC3339 strings with a timezone, except JWT/header Unix seconds. Fields below are required unless a default is shown.

| Type | Exact fields or values |
|---|---|
| DeviceOS (string enum) | windows, linux, macos, android, ios |
| DeviceStatus (string enum) | online, sleeping, offline |
| NodeCapabilities | cpu_cores: int [1,4096], memory_bytes: int [1,2^63-1], tools: list[str] (0..64 unique names matching `^[a-z][a-z0-9_.-]{0,63}$`) |
| NodeHeartbeat | device_id: UUID, os: DeviceOS, status: DeviceStatus (only online or sleeping on input), capabilities: NodeCapabilities |
| DeviceClaims | iss: Literal["ave-hub"], aud: Literal["ave-api"], sub: UUID (enrollment ID), login: str, scopes: list[Literal["node:heartbeat","node:connect","devices:read"]], iat: int, nbf: int, exp: int, jti: UUID |
| UnifiedMessage | message_id: UUID, session_id: UUID, source_device_id: UUID, sent_at: AwareDatetime, text: str [1,8192 characters] |
| ApprovalCallback | approval_id: UUID, job_id: UUID, target_device_id: UUID, approver_device_id: UUID, decision: Literal["approve","deny"], action_sha256: str (64 lowercase hex), decided_at: AwareDatetime |
| AuditRecord | audit_id: UUID, recorded_at: AwareDatetime, request_id: UUID, device_id: UUID, event: Literal["heartbeat","ws.open","ws.close","presence.expire"], status: DeviceStatus |
| DeviceView (response) | device_id: UUID, name: str, os: DeviceOS, status: DeviceStatus, last_seen_at: AwareDatetime or null, capabilities: NodeCapabilities or null |

## PostgreSQL 16 · exact contents of hub/sql/001_init.sql

Run once as migration owner in a fresh database. Before applying the SQL, provision ave_runtime separately as a non-owner LOGIN with no elevated roles or inherited owner privileges. Keep migration credentials off the API container. Use bound parameters, one asyncpg pool per process, and UTC timestamptz values.

```sql
BEGIN;
CREATE TABLE devices (
  device_id uuid PRIMARY KEY,
  login text NOT NULL CHECK (length(login) BETWEEN 1 AND 254),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
  os text NOT NULL CHECK (os IN ('windows','linux','macos','android','ios')),
  scopes text[] NOT NULL CHECK (scopes <@ ARRAY['node:heartbeat','node:connect','devices:read']::text[]),
  revoked boolean NOT NULL DEFAULT false,
  status text NOT NULL DEFAULT 'offline' CHECK (status IN ('online','sleeping','offline')),
  last_seen_at timestamptz,
  capabilities jsonb CHECK (jsonb_typeof(capabilities)='object'),
  connection_id uuid,
  UNIQUE (login,name)
);
CREATE INDEX devices_presence_idx ON devices(last_seen_at) WHERE status <> 'offline';
CREATE TABLE audit_logs (
  audit_id uuid PRIMARY KEY,
  recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  request_id uuid NOT NULL,
  device_id uuid NOT NULL REFERENCES devices(device_id),
  event text NOT NULL CHECK (event IN ('heartbeat','ws.open','ws.close','presence.expire')),
  status text NOT NULL CHECK (status IN ('online','sleeping','offline'))
);
CREATE INDEX audit_device_time_idx ON audit_logs(device_id,recorded_at DESC);
CREATE INDEX audit_request_idx ON audit_logs(request_id);
CREATE FUNCTION reject_audit_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'audit_logs is append-only'; END; $$;
CREATE TRIGGER audit_no_change BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_logs
FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_change();
CREATE TABLE request_nonces (
  device_id uuid NOT NULL REFERENCES devices(device_id), nonce uuid NOT NULL,
  expires_at timestamptz NOT NULL, PRIMARY KEY (device_id,nonce)
);
CREATE INDEX request_nonces_expiry_idx ON request_nonces(expires_at);
REVOKE ALL ON devices,audit_logs,request_nonces FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO ave_runtime;
GRANT SELECT, UPDATE(status,last_seen_at,capabilities,connection_id) ON devices TO ave_runtime;
GRANT SELECT, INSERT ON audit_logs TO ave_runtime;
GRANT SELECT, INSERT, DELETE ON request_nonces TO ave_runtime;
COMMIT;
```

Append-only protects against runtime mutations. The database administrator retains control. The local enrollment CLI writes devices using operator credentials and signs tokens with a separately held Ed25519 private key. Deliver tokens through an owner-controlled secure file. Hub receives only the public verification key. Nodes reread the token file before reconnecting or retrying HTTP.

## Authentication, replay and state

- Serve terminates tailnet HTTPS/WSS, strips client-supplied identity headers and injects Tailscale-User-Login. Require one configured owner login, exact ASCII match against enrollment and claims. Deploy on a trusted single-user host. Local processes and Compose peers can reach the backend, so a valid JWT is always required. Tagged callers without a login header fail closed.
- Every protected HTTP request and WS upgrade requires exactly one each of Tailscale-User-Login, Authorization (Bearer JWT), X-Request-Nonce (random UUIDv4), X-Request-Timestamp (decimal UTC epoch seconds). No credentials in URLs. Pin EdDSA/public key, iss and aud. Require nbf=iat, iat <= now < exp, 0 < exp-iat <= 900s. Require active enrollment and requested scope in both claim and database. Revoke by setting revoked=true.
- Reject header age outside +/-30 seconds. Atomically INSERT nonce per device ON CONFLICT DO NOTHING; conflict = replay. Expire at request timestamp + 31 seconds. Sweep expired rows using database time. HTTP and WS share the table. Commit successful nonce claim with the action and audit row, before returning success. Failed validation has no side effects.
- WS heartbeat envelope is exactly {nonce: UUIDv4, timestamp: int, heartbeat: NodeHeartbeat}. Reuse handshake identity and repeat timestamp, replay, enrollment, scope and token expiry checks per frame. Close at exp even if idle. Reject binary frames and frames over 16 KiB. Use server clock for presence. Never log headers, tokens, message text or arbitrary client payloads.

## API and presence semantics

| Surface | Contract |
|---|---|
| GET /health | Public through same private route. SELECT 1 with 1s timeout. 200 {"status":"ok"} or 503 {"status":"unavailable"}. Exclude model and vector store from readiness. |
| POST /v1/nodes/heartbeat | Requires node:heartbeat. JSON NodeHeartbeat, max 16 KiB. Device ID and OS must match enrollment. Commit capabilities, DB receipt time, status and heartbeat audit. Return 200 DeviceView. Reject HTTP heartbeat with 409 while a socket owns the device. |
| WS /v1/nodes/ws | Requires node:connect and node:heartbeat. Authenticate before accept. Under device row lock, install fresh connection_id, mark online, stamp last_seen_at and append ws.open. Send {"type":"ready","connection_id":"<uuid>"} after commit. On heartbeat send {"type":"ack","status":"online or sleeping"} with actual enum value after commit. |
| GET /v1/devices | Requires devices:read. Return 200 {"devices":[DeviceView,...]} for active enrolled devices of this owner, ordered by name then device_id, including offline devices. Consume nonce even for an empty result. |

- Error body {"error":"<code>"}. Map 401 unauthenticated (missing/duplicate auth headers, invalid token, stale/malformed timestamp/nonce), 403 forbidden (owner, enrollment, scope or identity mismatch), 409 replay or active_socket, 413 too_large, 422 invalid_body, 503 unavailable. Deny failed WS upgrades with matching HTTP status using ASGI denial responses. After accept use 1008 for auth/replay/stale connection, 1003 for binary, 1007 for invalid JSON/schema, 1009 for oversize, 1011 for storage failure.
- Clients heartbeat immediately and every 15s. Lock the device row for every mutation. A newer WS supersedes its predecessor. Old frames must match connection_id and old close callbacks update only their own ID. Commit disconnect as offline immediately, except preserve explicit sleeping until expiry. Clear connection_id and append ws.close only for the current socket.
- Run one sweeper every 5s. Recheck under lock: at age >=45s mark online offline; at age >=300s mark sleeping offline. Clear connection_id, append one presence.expire and close any owned socket. On revocation close the live connection at next sweep. Disconnected clients retry with exponential delays 1,2,4,8,16,30s capped plus up to 1s jitter. Discard expired tokens and await replacement. After restart age out orphan IDs by the same rules.
- Use fresh server UUIDs for audit_id and each internal event request_id; use the request nonce as request_id for successful authenticated calls/frames that emit audit. Presence transitions and audit INSERT share a transaction. Check expiry/revocation under the transaction lock before mutation.

## Compose deployment contract

Use two Compose bridges. Internal hub-net carries PostgreSQL, Qdrant, Ollama, hub-api and temporary enrollment containers. Non-internal edge-net carries only hub-api so Docker Desktop 27.0.3 publishes its loopback port. Named volumes survive service restarts. Qdrant and Ollama use immutable digests in compose.yaml.

| Service | Image/build and storage | Network and startup |
|---|---|---|
| postgres | postgres:16-alpine; pgdata:/var/lib/postgresql/data | 5432 internal; POSTGRES_DB=ave, POSTGRES_PASSWORD_FILE via secret; pg_isready -U postgres -d ave every 5s, timeout 3s, retries 12 |
| qdrant | qdrant/qdrant at release-tested digest; qdrant_data:/qdrant/storage | 6333/6334 internal, zero published ports |
| ollama | ollama/ollama at release-tested digest; ollama_data:/root/.ollama | 11434 internal, zero published ports; start empty |
| hub-api | Build context repo root, hub/Dockerfile; locked uv environment, non-root user, read-only root, tmpfs /tmp | Join hub-net and edge-net. Only publish 127.0.0.1:8000:8000; uvicorn ave_hub.app:create_app --factory --host 0.0.0.0 --port 8000 --workers 1; depends on healthy postgres |

Host Serve maps private HTTPS 443 to http://127.0.0.1:8000. Apply tailnet grants for owner access. Bootstrap DB role/schema before starting hub-api; mount runtime DSN and public key read-only as secrets. Verify actual loopback publication on the deployment engine. Keep LAN/public access closed. [Compose network semantics](https://docs.docker.com/reference/compose-file/networks/)

## Ordered delivery and pytest matrix

1. **Phase 1 · Contracts.** Create workspace, strict JSON schemas, clean-install lock and fixtures. Pass model tests.
2. **Phase 2 · Storage.** Provision the runtime role on disposable PG16, apply DDL as owner, then seed owner and devices. Pass storage tests using the runtime connection.
3. **Phase 3 · HTTP.** Build create_app with injected clock, auth dependency, pool lifespan and transactional services. Pass HTTP and auth tests.
4. **Phase 4 · Stream.** Implement node client, socket fencing, jittered reconnect, expiry timers and cancellable sweeper. Pass WS tests.
5. **Phase 5 · Private deployment.** Bring up four services, verify Serve and private reachability, revoke a test node, restart hub, run full matrix. Record image digests, locked versions and results at handoff.

Run `uv run --package ave-evals pytest -q evals/tests -m "not deployment"` on each change. Run `uv run --package ave-evals pytest -q evals/tests -m deployment` against the Compose host plus an authorized tailnet client. Register marker deployment in root pytest settings. Use disposable PostgreSQL 16, ephemeral Ed25519 keys, fake UTC time and two independent sockets. Use real Uvicorn for upgrade denial codes and a new pool/process for restart tests.

| Pytest file and exact case names (parametrize bracketed cases) | Expected result |
|---|---|
| test_models.py · test_valid_json[DeviceOS,DeviceStatus,NodeCapabilities,NodeHeartbeat,DeviceClaims,UnifiedMessage,ApprovalCallback,AuditRecord,DeviceView], test_strict_boundary[unknown_field,coerced_int,naive_time,bad_digest,offline_heartbeat,duplicate_tool] | Valid wire forms round-trip; invalid inputs fail before storage. |
| test_auth.py · test_bad_auth[missing_header,duplicate_header,bad_signature,wrong_alg,iss,aud,expired,future_iat,ttl,missing_claim,malformed_nonce,stale_timestamp,future_timestamp] | 401; no committed write. Separate test_timestamp_window[-31,-30,+30,+31] expects 401,200,200,401 with fresh nonces. |
| test_auth.py · test_identity_denied[owner,unregistered,revoked,claim_scope,db_scope,body_device,body_os], test_nonce_race[http_http,http_ws,after_restart] | 403 on identity cases; one accepted nonce, duplicate gets 409, including across process restart. |
| test_http.py · test_health[ready,db_down], test_heartbeat[online,sleeping,oversize,bad_json,active_socket], test_list_devices | 200/503 health; heartbeat 200/200/413/422/409; listing sorted, active, owner-filtered; timestamps and capabilities match committed values. |
| test_ws.py · test_upgrade[ok,bad_jwt,replay], test_frame[ok,binary,oversize,bad_json,stale_ts,duplicate_nonce,wrong_device], test_expiry[idle_expired,revoked] | 101/401/409 before frames; ack or specified close code; expiry and revocation stop subsequent frames. |
| test_ws.py · test_disconnect[clean,transport_loss,sleep_then_close], test_reconnect[old_close,old_frame], test_sweep[44,45,299,300,repeat,restart] | Current connection clears once; sleep survives close; old socket cannot mutate replacement; online/sleep deadlines trigger exactly one expiry audit. |
| test_store.py · test_audit_append_only[update,delete,truncate], test_rollback_on_audit_failure, test_nonce_cleanup | Runtime mutation denied; failed transaction leaves original presence and no consumed nonce; unexpired nonce retained. |
| test_deploy.py · test_private_ports, test_real_node_round_trip, test_hub_restart_recovery | Check both bridges, service membership, image pins and the single loopback publication; real Serve-authenticated connection and heartbeat appear in owner listing; orphaned connection ages offline. |

Handoff after each phase: record commands, observed results, remaining failures and next phase in the external engineering notes. These are planned acceptance tests; implementation evidence begins in Phase 1.