SELECT re.episode_id
FROM run_episodes AS re
JOIN transcript AS t ON t.episode_id = re.episode_id
WHERE re.run_id = %s AND t.segment_count > 0 AND re.episode_id > %s
  AND NOT EXISTS (
    SELECT 1 FROM chunk_set AS cs
    WHERE cs.episode_id = re.episode_id AND cs.strategy_id = %s
  )
ORDER BY re.episode_id
LIMIT %s;
