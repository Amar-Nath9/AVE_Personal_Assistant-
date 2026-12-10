BEGIN;
CREATE TABLE vision_releases_used (
    turn_id uuid PRIMARY KEY,
    effect_id uuid NOT NULL UNIQUE REFERENCES job_steps(effect_id),
    expires_at timestamptz NOT NULL
);
REVOKE ALL ON vision_releases_used FROM PUBLIC;
GRANT INSERT, SELECT ON vision_releases_used TO ave_runtime;
COMMIT;
