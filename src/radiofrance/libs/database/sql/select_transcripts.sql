SELECT 1 FROM run_episodes re
JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
JOIN transcript t ON t.episode_id=e.episode_id
WHERE re.run_id=%s AND re.episode_id=%s AND s.slug=%s
  AND (t.segment_count>0 OR t.checked_run_id IS NOT NULL);
