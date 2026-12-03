INSERT INTO chunk_set (episode_id, strategy_id, chunk_count, created_run_id)
SELECT %s, %s, %s, %s
FROM run_episodes AS re
JOIN transcript AS t ON t.episode_id = re.episode_id
WHERE re.run_id = %s AND re.episode_id = %s AND t.segment_count > 0
ON CONFLICT (episode_id, strategy_id) DO NOTHING
RETURNING episode_id;
