INSERT INTO episode_embedding (episode_id,model_id,source_title,source_description,embedding,created_run_id)
SELECT e.episode_id,%s,e.title,e.description,%s::vector,%s
FROM run_episodes re JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
WHERE re.run_id=%s AND e.episode_id=%s AND s.slug=%s
  AND e.title IS NOT DISTINCT FROM %s AND e.description IS NOT DISTINCT FROM %s
ON CONFLICT (episode_id,model_id) DO UPDATE
SET source_title=EXCLUDED.source_title, source_description=EXCLUDED.source_description,
    embedding=EXCLUDED.embedding, created_run_id=EXCLUDED.created_run_id, updated_at=clock_timestamp()
RETURNING episode_id;
