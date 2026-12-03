SELECT 1
FROM run_episodes AS re
JOIN transcript AS t ON t.episode_id = re.episode_id
JOIN chunk_set AS cs ON cs.episode_id = re.episode_id
WHERE re.run_id = %s AND re.episode_id = %s AND cs.strategy_id = %s
  AND t.segment_count > 0;
