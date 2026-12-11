-- Fixture and run IDs are bound as quoted psql variables.
BEGIN;
CREATE TEMP TABLE expected_episode ON COMMIT DROP AS
SELECT episode_id, segment_count FROM jsonb_to_recordset(:'fixture'::jsonb->'episodes')
 AS e(episode_id text, segment_count integer);
CREATE TEMP TABLE expected_run ON COMMIT DROP AS
SELECT id, airflow_run_id FROM runs WHERE airflow_run_id IN (:'first_run', :'restart_run');
DO $$ BEGIN
 IF (SELECT count(*) FROM expected_episode) <> 2 OR (SELECT count(*) FROM episodes) <> 2
    OR (SELECT count(*) FROM expected_run) <> 2
    OR EXISTS (SELECT 1 FROM expected_run r WHERE (SELECT count(*) FROM run_episodes re WHERE re.run_id=r.id) <> 2) THEN
   RAISE EXCEPTION 'Expected two episodes selected in both pipeline runs';
 END IF;
 IF EXISTS (
  SELECT 1 FROM expected_episode e
  LEFT JOIN episode_identity_external i ON i.external_id=e.episode_id
  LEFT JOIN episodes_external r ON r.episode_id=i.id
  LEFT JOIN transcript t ON t.episode_id=i.id
  WHERE r.show IS DISTINCT FROM 'le-cours-de-l-histoire'
     OR t.segment_count IS DISTINCT FROM e.segment_count
     OR (SELECT count(*) FROM transcript_segment s WHERE s.episode_id=i.id) <> e.segment_count
     OR NOT EXISTS (SELECT 1 FROM chunk_embedding c WHERE c.episode_id=i.id)
 ) THEN RAISE EXCEPTION 'Missing/changed selected episode or transcript, or episode without embeddings'; END IF;
 IF EXISTS (
  SELECT 1 FROM expected_run er JOIN runs r ON r.id=er.id
  JOIN run_episodes re ON re.run_id=r.id
  JOIN transcript_segment ts ON ts.episode_id=re.episode_id
  LEFT JOIN transcript_segment_token_count tc
    ON tc.episode_id=ts.episode_id AND tc.seq=ts.seq AND tc.model_id=r.model_id
  WHERE tc.token_count IS NULL
 ) THEN RAISE EXCEPTION 'Missing segment token counts for the run model'; END IF;
 IF (SELECT count(*) FROM chunk_embedding) <> (SELECT count(*) FROM semantic_chunk)
    OR EXISTS (SELECT 1 FROM chunk_embedding WHERE vector_dims(embedding) <> 256 OR abs(vector_norm(embedding)-1)>0.0001)
    OR EXISTS (SELECT 1 FROM chunk_set WHERE chunk_count <= 0) THEN
   RAISE EXCEPTION 'Invalid chunk/embedding counts, dimensions or normalization';
 END IF;
 IF EXISTS (
    SELECT FROM episodes e WHERE e.description ~ '[^[:space:]]' AND NOT EXISTS (
      SELECT FROM episode_embedding v JOIN embedding_model m ON m.id=v.model_id
      WHERE v.episode_id=e.episode_id
        AND m.configuration->>'document_template' = 'title: {title} | text: {description}'
        AND v.source_title IS NOT DISTINCT FROM e.title
        AND v.source_description IS NOT DISTINCT FROM e.description
        AND vector_dims(v.embedding)=256 AND abs(vector_norm(v.embedding)-1)<0.0001
    )
 ) THEN RAISE EXCEPTION 'Missing or stale episode-description embeddings'; END IF;
 IF EXISTS (SELECT FROM expected_run r WHERE r.airflow_run_id LIKE '%__restart' AND (
      EXISTS (SELECT FROM episodes e WHERE e.created_run_id=r.id)
      OR EXISTS (SELECT FROM transcript t WHERE t.checked_run_id=r.id)
      OR EXISTS (SELECT FROM chunk_set c WHERE c.created_run_id=r.id)
      OR EXISTS (SELECT FROM embedding_set es WHERE es.created_run_id=r.id)
      OR EXISTS (SELECT FROM episode_embedding ee WHERE ee.created_run_id=r.id))) THEN
   RAISE EXCEPTION 'Restart unexpectedly regenerated previously committed work';
 END IF;
END $$;
SELECT (SELECT count(*) FROM episodes) AS episodes,
 (SELECT count(*) FROM transcript_segment) AS segments,
 (SELECT count(*) FROM chunk_embedding) AS embeddings,
 (SELECT count(*) FROM episode_embedding) AS description_embeddings;
ROLLBACK;
