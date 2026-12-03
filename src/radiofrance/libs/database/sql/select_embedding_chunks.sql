SELECT cs.chunk_count, c.chunk_no, c.start_seq, c.end_seq, ts.seq, ts.text
FROM run_episodes re
JOIN episodes e ON e.episode_id=re.episode_id
JOIN shows s ON s.id=e.show_id
JOIN chunk_set cs ON cs.episode_id=e.episode_id AND cs.strategy_id=%s
LEFT JOIN semantic_chunk c ON c.episode_id=cs.episode_id AND c.strategy_id=cs.strategy_id
LEFT JOIN transcript_segment ts ON ts.episode_id=c.episode_id AND ts.seq BETWEEN c.start_seq AND c.end_seq
WHERE re.run_id=%s AND re.episode_id=%s AND s.slug=%s
ORDER BY c.chunk_no, ts.seq;
