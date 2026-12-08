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
