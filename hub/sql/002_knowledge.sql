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
