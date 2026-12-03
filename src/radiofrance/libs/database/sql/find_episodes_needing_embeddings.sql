SELECT cs.episode_id
FROM run_episodes re
JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
JOIN chunk_set cs ON cs.episode_id=e.episode_id AND cs.strategy_id=%s
WHERE re.run_id=%s AND s.slug=%s AND cs.episode_id>%s
  AND NOT EXISTS (
    SELECT 1 FROM embedding_set es JOIN embedding_model m ON m.id=es.model_id
    WHERE es.episode_id=cs.episode_id AND es.strategy_id=cs.strategy_id
      AND m.configuration @> %s::jsonb
  )
ORDER BY cs.episode_id LIMIT %s;
