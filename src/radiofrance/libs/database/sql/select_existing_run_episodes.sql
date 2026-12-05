INSERT INTO run_episodes (run_id, episode_id)
SELECT r.id, e.episode_id
FROM runs r
JOIN run_shows rs ON rs.run_id=r.id
JOIN shows s ON s.id=rs.show_id
JOIN episodes e ON e.show_id=s.id
LEFT JOIN transcript t ON t.episode_id=e.episode_id
LEFT JOIN embedding_model model ON model.id=r.model_id
WHERE r.id=%s AND s.slug=%s
  AND (%s::bigint IS NULL OR e.published_ts >= %s)
  AND (%s::bigint IS NULL OR e.published_ts < %s)
  AND (
    r.start_date IS NOT NULL OR r.end_date IS NOT NULL OR r.model_id IS NULL
    OR t.episode_id IS NULL
    OR (t.segment_count=0 AND t.checked_run_id IS NULL)
    OR (t.segment_count > 0 AND NOT EXISTS (
      SELECT 1 FROM embedding_set es JOIN embedding_model em ON em.id=es.model_id
      WHERE es.episode_id=e.episode_id AND es.strategy_id=r.strategy_id
        AND em.configuration @> model.configuration))
    OR (e.description ~ '[^[:space:]]' AND NOT EXISTS (
      SELECT 1 FROM episode_embedding ee JOIN embedding_model em ON em.id=ee.model_id
      WHERE ee.episode_id=e.episode_id
        AND em.configuration @> (model.configuration - 'document_prefix')
        AND em.configuration->>'document_template'='title: {title} | text: {description}'
        AND ee.source_title IS NOT DISTINCT FROM e.title
        AND ee.source_description IS NOT DISTINCT FROM e.description))
  )
ON CONFLICT DO NOTHING;
