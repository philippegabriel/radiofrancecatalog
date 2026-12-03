INSERT INTO embedding_set(episode_id,strategy_id,model_id,chunk_count,created_run_id)
SELECT cs.episode_id,cs.strategy_id,%s,cs.chunk_count,%s
FROM chunk_set cs JOIN run_episodes re ON re.episode_id=cs.episode_id
JOIN episodes e ON e.episode_id=cs.episode_id JOIN shows s ON s.id=e.show_id
JOIN runs r ON r.id=re.run_id AND r.model_id=%s AND r.strategy_id=cs.strategy_id
WHERE re.run_id=%s AND cs.episode_id=%s AND cs.strategy_id=%s AND s.slug=%s
  AND NOT EXISTS (SELECT 1 FROM embedding_set es JOIN embedding_model m ON m.id=es.model_id
    WHERE es.episode_id=cs.episode_id AND es.strategy_id=cs.strategy_id AND m.configuration @> %s::jsonb)
ON CONFLICT DO NOTHING RETURNING chunk_count;
