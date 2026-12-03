SELECT t.segment_count, ts.seq, ts.start_time, ts.end_time, ts.speaker, ts.text
FROM run_episodes re JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
JOIN transcript t ON t.episode_id=re.episode_id
LEFT JOIN transcript_segment ts ON ts.episode_id=t.episode_id
WHERE re.run_id=%s AND re.episode_id=%s AND s.slug=%s
ORDER BY ts.seq;
