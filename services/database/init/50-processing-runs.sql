-- First-start setup and additive migration for episode-scoped processing runs.
-- The synthetic baseline records an assumed date, not historical provenance.
\connect radiofrance
BEGIN;
SET LOCAL ROLE radiofrance;

CREATE TABLE IF NOT EXISTS runs (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 started_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
 start_date date,
 end_date date,
 strategy_id integer REFERENCES chunk_strategy(id),
 model_id integer REFERENCES embedding_model(id),
 airflow_run_id text UNIQUE,
 run_kind text NOT NULL DEFAULT 'pipeline' CHECK (run_kind IN ('pipeline', 'baseline')),
 CHECK (start_date IS NULL OR end_date IS NULL OR start_date <= end_date)
);
CREATE UNIQUE INDEX IF NOT EXISTS runs_one_baseline_idx ON runs (run_kind) WHERE run_kind = 'baseline';

CREATE TABLE IF NOT EXISTS run_shows (
 run_id bigint NOT NULL REFERENCES runs(id),
 show_id integer NOT NULL REFERENCES shows(id),
 PRIMARY KEY (run_id, show_id)
);
CREATE TABLE IF NOT EXISTS run_episodes (
 run_id bigint NOT NULL REFERENCES runs(id),
 episode_id integer NOT NULL REFERENCES episodes(episode_id),
 PRIMARY KEY (run_id, episode_id)
);
CREATE INDEX IF NOT EXISTS run_episodes_episode_id_idx ON run_episodes (episode_id);

-- Nullable until the existing pipeline is migrated to supply real run IDs.
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS created_run_id bigint REFERENCES runs(id);
ALTER TABLE transcript ADD COLUMN IF NOT EXISTS checked_run_id bigint REFERENCES runs(id);
ALTER TABLE chunk_set ADD COLUMN IF NOT EXISTS created_run_id bigint REFERENCES runs(id);
ALTER TABLE embedding_set ADD COLUMN IF NOT EXISTS created_run_id bigint REFERENCES runs(id);
ALTER TABLE episode_embedding ADD COLUMN IF NOT EXISTS created_run_id bigint REFERENCES runs(id);

DO $$
DECLARE baseline_id bigint;
DECLARE timestamps_differ boolean;
BEGIN
 -- Refuse to discard timestamps if they contain information beyond the agreed baseline.
 IF EXISTS (SELECT 1 FROM information_schema.columns
            WHERE table_schema='public' AND table_name='transcript' AND column_name='checked_at') THEN
   EXECUTE 'SELECT EXISTS (SELECT 1 FROM public.transcript WHERE checked_at IS DISTINCT FROM $1)'
     INTO timestamps_differ USING '2026-11-01 00:00:00+00'::timestamptz;
   IF timestamps_differ THEN
     RAISE EXCEPTION 'Transcript check dates differ from the assumed baseline; preserve them before migrating';
   END IF;
 END IF;

 INSERT INTO runs(started_at, run_kind) VALUES ('2026-11-01 00:00:00+00', 'baseline')
   ON CONFLICT (run_kind) WHERE run_kind = 'baseline' DO NOTHING RETURNING id INTO baseline_id;
 IF baseline_id IS NOT NULL THEN
   -- These rows predate run tracking. Do not claim the baseline selected them.
   UPDATE episodes SET created_run_id = baseline_id WHERE created_run_id IS NULL;
   INSERT INTO transcript (episode_id, segment_count, checked_run_id)
     SELECT e.episode_id, 0, baseline_id FROM episodes e
     WHERE NOT EXISTS (SELECT 1 FROM transcript t WHERE t.episode_id = e.episode_id);
   UPDATE transcript SET checked_run_id = baseline_id WHERE checked_run_id IS NULL;
   UPDATE chunk_set SET created_run_id = baseline_id WHERE created_run_id IS NULL;
   UPDATE embedding_set SET created_run_id = baseline_id WHERE created_run_id IS NULL;
   UPDATE episode_embedding SET created_run_id = baseline_id WHERE created_run_id IS NULL;
 ELSIF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema='public' AND table_name='transcript' AND column_name='checked_at')
       AND EXISTS (SELECT 1 FROM transcript WHERE checked_run_id IS NULL) THEN
   RAISE EXCEPTION 'Transcript check dates have no matching run; preserve them before migrating';
 END IF;
END $$;

ALTER TABLE transcript DROP COLUMN IF EXISTS checked_at;
COMMIT;
