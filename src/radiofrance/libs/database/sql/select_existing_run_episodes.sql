INSERT INTO run_episodes (run_id, episode_id)
SELECT r.id, e.episode_id
FROM runs r
JOIN run_shows rs ON rs.run_id=r.id
JOIN shows s ON s.id=rs.show_id
JOIN episodes e ON e.show_id=s.id
LEFT JOIN transcript t ON t.episode_id=e.episode_id
WHERE r.id=%s AND s.slug=%s
  AND (%s::bigint IS NULL OR e.published_ts >= %s)
  AND (%s::bigint IS NULL OR e.published_ts < %s)
  AND (
    r.start_date IS NOT NULL OR r.end_date IS NOT NULL OR r.model_id IS NULL
    OR t.episode_id IS NULL
    OR (t.segment_count > 0 AND NOT EXISTS (
      SELECT 1 FROM embedding_set es WHERE es.episode_id=e.episode_id
        AND es.strategy_id=r.strategy_id AND es.model_id=r.model_id))
    OR (e.description ~ '[^[:space:]]' AND NOT EXISTS (
      SELECT 1 FROM episode_embedding ee WHERE ee.episode_id=e.episode_id AND ee.model_id=r.model_id))
  )
ON CONFLICT DO NOTHING;
