BEGIN;
ALTER TABLE devices DROP CONSTRAINT devices_scopes_check,
  ADD CONSTRAINT devices_scopes_check CHECK (scopes <@ ARRAY[
    'node:heartbeat','node:connect','devices:read','sync:write','knowledge:read','client:chat','client:voice',
    'approvals:write','approvals:preview','jobs:read','jobs:write','policy:read','policy:write',
    'node:execute','clipboard:read','clipboard:write']::text[]);
ALTER TABLE agent_jobs ADD COLUMN contract_version smallint NOT NULL DEFAULT 1 CHECK(contract_version IN (1,2));
DO $$
DECLARE old_name name;
BEGIN
  SELECT c.conname INTO STRICT old_name FROM pg_constraint c
    WHERE c.conrelid='client_approvals'::regclass AND c.contype='c'
      AND (SELECT array_agg(a.attname::text ORDER BY a.attname)
           FROM pg_attribute a WHERE a.attrelid=c.conrelid AND a.attnum=ANY(c.conkey))
           = ARRAY['action','step_no']::text[];
  EXECUTE format('ALTER TABLE client_approvals DROP CONSTRAINT %I',old_name);
END $$;
ALTER TABLE client_approvals ADD CONSTRAINT client_approvals_step_action CHECK (
  (action='preview.script' AND step_no IS NULL) OR
  (step_no IS NOT NULL AND action IN ('calendar.update','email.send','tasks.complete','node.run_script',
   'message.send','accessibility.act','browser.click','browser.fill','desktop.click','desktop.type')));
COMMIT;
