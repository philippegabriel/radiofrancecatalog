SELECT e.episode_id, e.title, e.description
FROM run_episodes re JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
WHERE re.run_id=%s AND s.slug=%s AND e.episode_id>%s
  AND e.description ~ '[^[:space:]]'
  AND NOT EXISTS (
    SELECT 1 FROM episode_embedding ee JOIN embedding_model m ON m.id=ee.model_id
    WHERE ee.episode_id=e.episode_id AND m.configuration @> %s::jsonb
      AND ee.source_title IS NOT DISTINCT FROM e.title
      AND ee.source_description IS NOT DISTINCT FROM e.description
  )
ORDER BY e.episode_id LIMIT %s;
