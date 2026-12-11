-- Apply after restoring the clean database. Never remove duplicate artefacts here.
\connect radiofrance
SET ROLE radiofrance;
BEGIN;
ALTER TABLE chunk_set ADD CONSTRAINT chunk_set_episode_id_key UNIQUE (episode_id);
COMMIT;
RESET ROLE;
