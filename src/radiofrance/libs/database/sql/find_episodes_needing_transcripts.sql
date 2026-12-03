SELECT re.episode_id, ei.external_id
FROM run_episodes re
JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
JOIN episode_identity_external ei ON ei.id=e.episode_id
LEFT JOIN transcript t ON t.episode_id=e.episode_id
WHERE re.run_id=%s AND s.slug=%s AND re.episode_id>%s
  AND (t.episode_id IS NULL OR (t.segment_count=0 AND t.checked_run_id IS NULL))
ORDER BY re.episode_id
LIMIT %s;
