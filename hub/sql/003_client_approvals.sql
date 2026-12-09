BEGIN;
ALTER TABLE devices DROP CONSTRAINT devices_scopes_check, ADD CONSTRAINT devices_scopes_check CHECK
  (scopes <@ ARRAY['node:heartbeat','node:connect','devices:read','sync:write','knowledge:read',
                   'client:chat','client:voice','approvals:write','approvals:preview']::text[]);
CREATE TABLE client_approvals (
  approval_id uuid PRIMARY KEY, job_id uuid UNIQUE NOT NULL, owner_login text NOT NULL,
  target_device_id uuid NOT NULL REFERENCES devices, approver_device_id uuid NOT NULL REFERENCES devices,
  action text NOT NULL CHECK(action='preview.script'),
  action_summary text NOT NULL CHECK(length(action_summary) BETWEEN 1 AND 160),
  action_sha256 char(64) NOT NULL CHECK(action_sha256 ~ '^[0-9a-f]{64}$'),
  risk_tier text NOT NULL CHECK(risk_tier='high'),
  created_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
  state text NOT NULL CHECK(state IN ('pending','approved','denied','expired')),
  decision_id uuid UNIQUE, decided_at timestamptz,
  CHECK(expires_at=created_at+interval '60 seconds'),
  CHECK((state IN ('approved','denied') AND decision_id IS NOT NULL AND decided_at IS NOT NULL)
     OR (state IN ('pending','expired') AND decision_id IS NULL AND decided_at IS NULL))
);
CREATE INDEX client_approvals_pending ON client_approvals(approver_device_id,state,expires_at);
CREATE INDEX client_approvals_due ON client_approvals(expires_at) WHERE state='pending';
ALTER TABLE audit_logs DROP CONSTRAINT audit_logs_event_check, ADD CONSTRAINT audit_logs_event_check CHECK
  (event IN ('heartbeat','ws.open','ws.close','presence.expire','sync.accept','knowledge.search',
             'approval.preview','approval.approve','approval.deny','approval.expire')),
  ADD COLUMN approval_id uuid REFERENCES client_approvals,
  ADD COLUMN action_sha256 char(64), ADD COLUMN decision_id uuid,
  ADD CONSTRAINT audit_approval_shape CHECK (
    (event NOT LIKE 'approval.%' AND approval_id IS NULL AND action_sha256 IS NULL AND decision_id IS NULL)
    OR (event LIKE 'approval.%' AND approval_id IS NOT NULL AND action_sha256 IS NOT NULL
        AND action_sha256 ~ '^[0-9a-f]{64}$'
        AND (decision_id IS NOT NULL) = (event IN ('approval.approve','approval.deny')))
  );
CREATE UNIQUE INDEX audit_approval_terminal ON audit_logs(approval_id)
  WHERE event IN ('approval.approve','approval.deny','approval.expire');
REVOKE ALL ON client_approvals FROM PUBLIC;
GRANT SELECT,INSERT,UPDATE(state,decision_id,decided_at) ON client_approvals TO ave_runtime;
COMMIT;
