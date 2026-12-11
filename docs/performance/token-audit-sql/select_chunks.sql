SELECT c.episode_id, c.strategy_id, c.chunk_no, c.start_seq, c.end_seq, s.slug
FROM semantic_chunk c
JOIN episodes e ON e.episode_id=c.episode_id
JOIN shows s ON s.id=e.show_id
ORDER BY c.episode_id, c.strategy_id, c.chunk_no;
