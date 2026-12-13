BEGIN;
CREATE TABLE policy_mode (
 owner_login text PRIMARY KEY, action_mode text NOT NULL CHECK(action_mode IN ('STRICT','TRUSTED_AUTO')),
 privacy_mode text NOT NULL CHECK(privacy_mode IN ('STRICT','ALLOW_CLOUD')), version bigint NOT NULL CHECK(version>=0));
CREATE TABLE agent_jobs (
 job_id uuid PRIMARY KEY, owner_login text NOT NULL, requester uuid NOT NULL REFERENCES devices,
 target uuid NOT NULL REFERENCES devices, request_id uuid NOT NULL, request_hash char(64) NOT NULL CHECK(request_hash ~ '^[0-9a-f]{64}$'),
 plan jsonb NOT NULL CHECK(jsonb_typeof(plan)='array' AND jsonb_array_length(plan) BETWEEN 1 AND 8),
 intent text NOT NULL CHECK(length(intent) BETWEEN 1 AND 512), granted_scopes text[] NOT NULL, authorized_until timestamptz NOT NULL,
 state text NOT NULL CHECK(state IN ('queued','running','awaiting_approval','completed','failed','cancelled')),
 step smallint NOT NULL DEFAULT 0 CHECK(step BETWEEN 0 AND jsonb_array_length(plan)), error text CHECK(error IN ('policy_blocked','forbidden','unavailable','expired','denied','effect_unknown','cancelled','invalid_plan')),
 lease_id uuid, lease_until timestamptz, updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 acknowledged_at timestamptz, UNIQUE(requester,request_id), CHECK((lease_id IS NULL)=(lease_until IS NULL)),
 CHECK((state='running')=(lease_id IS NOT NULL)), CHECK((state IN ('failed','cancelled'))=(error IS NOT NULL)), CHECK(acknowledged_at IS NULL OR state IN ('completed','failed','cancelled')));
CREATE INDEX agent_jobs_work ON agent_jobs(state,lease_until,updated_at) WHERE state IN ('queued','running');
CREATE INDEX agent_jobs_notice ON agent_jobs(requester,updated_at,job_id) WHERE acknowledged_at IS NULL;
CREATE TABLE job_steps (
 job_id uuid NOT NULL REFERENCES agent_jobs, step_no smallint NOT NULL CHECK(step_no BETWEEN 0 AND 7),
 effect_id uuid NOT NULL UNIQUE, digest char(64) NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'),
 phase text NOT NULL CHECK(phase IN ('ready','reserved','applied')), receipt_id text, summary varchar(256),
 PRIMARY KEY(job_id,step_no), CHECK((phase='applied')=(receipt_id IS NOT NULL)), CHECK((phase='applied')=(summary IS NOT NULL)));
ALTER TABLE client_approvals DROP CONSTRAINT client_approvals_job_id_key, DROP CONSTRAINT client_approvals_action_check,
 ADD COLUMN step_no smallint, ADD FOREIGN KEY(job_id,step_no) REFERENCES job_steps(job_id,step_no),
 ADD CHECK ((action='preview.script' AND step_no IS NULL) OR
 (action IN ('calendar.update','email.send','tasks.complete','node.run_script') AND step_no IS NOT NULL));
CREATE UNIQUE INDEX client_approval_step ON client_approvals(job_id,step_no) NULLS NOT DISTINCT;
ALTER TABLE devices DROP CONSTRAINT devices_scopes_check, ADD CHECK (scopes <@ ARRAY[
 'node:heartbeat','node:connect','devices:read','sync:write','knowledge:read','client:chat','client:voice',
 'approvals:write','approvals:preview','jobs:read','jobs:write','policy:read','policy:write']::text[]);
ALTER TABLE audit_logs DROP CONSTRAINT audit_logs_event_check, ADD CHECK (event IN
 ('heartbeat','ws.open','ws.close','presence.expire','sync.accept','knowledge.search','approval.preview','approval.approve',
 'approval.deny','approval.expire','approval.request','policy.change','policy.block','job.submit','job.reserve','job.finish')),
 ADD COLUMN job_ref uuid REFERENCES agent_jobs, ADD COLUMN job_step smallint CHECK(job_step BETWEEN 0 AND 7);
REVOKE ALL ON policy_mode,agent_jobs,job_steps FROM PUBLIC;
GRANT SELECT,INSERT,UPDATE(action_mode,privacy_mode,version) ON policy_mode TO ave_runtime;
GRANT SELECT,INSERT,UPDATE(state,step,error,lease_id,lease_until,updated_at,acknowledged_at) ON agent_jobs TO ave_runtime;
GRANT SELECT,INSERT,UPDATE(phase,receipt_id,summary) ON job_steps TO ave_runtime;
CREATE UNIQUE INDEX audit_job_finish ON audit_logs(job_ref) WHERE event='job.finish';
COMMIT;
