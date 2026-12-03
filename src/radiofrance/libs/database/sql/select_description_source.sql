SELECT e.title, e.description
FROM run_episodes re JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
WHERE re.run_id=%s AND e.episode_id=%s AND s.slug=%s
FOR UPDATE OF e;
