BEGIN;
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ave_issuer') THEN
        CREATE ROLE ave_issuer NOLOGIN;
    END IF;
END $$;

ALTER TABLE devices ADD COLUMN revoked_at timestamptz;
UPDATE devices SET revoked_at=clock_timestamp() WHERE revoked;
ALTER TABLE devices ADD CONSTRAINT devices_revocation_consistent CHECK (revoked=(revoked_at IS NOT NULL));

CREATE FUNCTION keep_device_revocation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='UPDATE' AND OLD.revoked THEN
        IF NOT NEW.revoked OR NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
            RAISE EXCEPTION 'Device revocation is immutable';
        END IF;
    ELSIF NEW.revoked OR NEW.revoked_at IS NOT NULL THEN
        NEW.revoked := true;
        NEW.revoked_at := coalesce(NEW.revoked_at, clock_timestamp());
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER sync_device_revocation BEFORE INSERT OR UPDATE ON devices
FOR EACH ROW EXECUTE FUNCTION keep_device_revocation();

CREATE TABLE device_keys (
    device_id uuid PRIMARY KEY REFERENCES devices,
    key_id uuid NOT NULL UNIQUE,
    role text NOT NULL CHECK (role IN ('client','node')),
    public_key bytea NOT NULL UNIQUE CHECK (octet_length(public_key)=32),
    scope_cap text[] NOT NULL,
    paired_at timestamptz NOT NULL
);
CREATE TABLE pair_invites (
    invite_id uuid PRIMARY KEY,
    device_id uuid NOT NULL REFERENCES devices,
    role text NOT NULL CHECK (role IN ('client','node')),
    secret_hash char(64) NOT NULL UNIQUE CHECK (secret_hash ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL,
    consumed_at timestamptz
);
CREATE UNIQUE INDEX pair_invite_outstanding ON pair_invites(device_id) WHERE consumed_at IS NULL;

ALTER TABLE audit_logs DROP CONSTRAINT audit_logs_event_check, ADD CONSTRAINT audit_logs_event_check
CHECK (event IN ('heartbeat','ws.open','ws.close','presence.expire','sync.accept','knowledge.search',
 'approval.preview','approval.approve','approval.deny','approval.expire','approval.request','policy.change',
 'policy.block','job.submit','job.reserve','job.finish','auth.pair','auth.refresh','auth.revoke'));

CREATE FUNCTION lock_issuer_device(id uuid)
RETURNS TABLE(login text, scopes text[], revoked boolean, status text)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT d.login, d.scopes, d.revoked, d.status
    FROM public.devices AS d WHERE d.device_id=id FOR UPDATE
$$;
REVOKE ALL ON FUNCTION lock_issuer_device(uuid) FROM PUBLIC;
REVOKE ALL ON device_keys, pair_invites FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO ave_issuer;
GRANT EXECUTE ON FUNCTION lock_issuer_device(uuid) TO ave_issuer;
GRANT SELECT, INSERT ON device_keys TO ave_issuer;
GRANT SELECT, UPDATE(consumed_at) ON pair_invites TO ave_issuer;
GRANT SELECT, INSERT ON request_nonces TO ave_issuer;
GRANT INSERT ON audit_logs TO ave_issuer;
GRANT SELECT(device_id) ON device_keys TO ave_runtime;

CREATE FUNCTION audit_device_revocation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    UPDATE public.pair_invites SET consumed_at=NEW.revoked_at
      WHERE device_id=NEW.device_id AND consumed_at IS NULL;
    INSERT INTO public.audit_logs(audit_id,request_id,device_id,event,status)
      VALUES(gen_random_uuid(),gen_random_uuid(),NEW.device_id,'auth.revoke',NEW.status);
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION audit_device_revocation() FROM PUBLIC;
CREATE TRIGGER audit_device_revoked AFTER UPDATE ON devices
FOR EACH ROW WHEN (NOT OLD.revoked AND NEW.revoked)
EXECUTE FUNCTION audit_device_revocation();

CREATE FUNCTION prune_pair_invites() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    DELETE FROM public.pair_invites WHERE expires_at < clock_timestamp()-interval '1 day'
$$;
REVOKE ALL ON FUNCTION prune_pair_invites() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION prune_pair_invites() TO ave_issuer;
COMMIT;
