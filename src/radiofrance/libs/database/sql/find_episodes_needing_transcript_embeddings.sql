SELECT cs.episode_id, cs.strategy_id, strategy.configuration
FROM run_episodes re
JOIN chunk_set cs ON cs.episode_id = re.episode_id
JOIN episodes e ON e.episode_id = cs.episode_id
JOIN shows s ON s.id = e.show_id
JOIN chunk_strategy strategy ON strategy.id = cs.strategy_id
JOIN runs r ON r.id = re.run_id
JOIN embedding_model model ON model.id = r.model_id
WHERE re.run_id = %s AND s.slug = %s AND cs.episode_id > %s
 AND NOT EXISTS (
   SELECT 1 FROM embedding_set es JOIN embedding_model em ON em.id = es.model_id
   WHERE es.episode_id = cs.episode_id AND es.strategy_id = cs.strategy_id
     AND em.configuration @> model.configuration
 )
ORDER BY cs.episode_id LIMIT %s;
