SELECT r.model_id, t.segment_count
FROM runs r JOIN run_episodes re ON re.run_id=r.id
JOIN transcript t ON t.episode_id=re.episode_id
WHERE r.id=%s AND re.episode_id=%s AND r.strategy_id=%s AND r.model_id IS NOT NULL;
