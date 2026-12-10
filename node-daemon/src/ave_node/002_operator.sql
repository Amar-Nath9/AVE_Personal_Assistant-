CREATE TABLE IF NOT EXISTS effects(
 effect_id TEXT PRIMARY KEY, digest TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('started','applied')),
 outcome TEXT CHECK(outcome IN ('applied','handed_off','accepted')),
 CHECK((state='applied')=(outcome IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS clipboard_counters(
 key_id TEXT PRIMARY KEY, sent INTEGER NOT NULL CHECK(sent>=0),
 received INTEGER NOT NULL CHECK(received>=0)
);
