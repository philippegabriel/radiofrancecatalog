INSERT INTO transcript (episode_id, segment_count, checked_run_id)
SELECT re.episode_id, %s, re.run_id
FROM run_episodes re JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
WHERE re.run_id=%s AND re.episode_id=%s AND s.slug=%s
ON CONFLICT (episode_id) DO UPDATE
SET segment_count=EXCLUDED.segment_count, checked_run_id=EXCLUDED.checked_run_id
WHERE transcript.segment_count=0 AND transcript.checked_run_id IS NULL
RETURNING episode_id;
