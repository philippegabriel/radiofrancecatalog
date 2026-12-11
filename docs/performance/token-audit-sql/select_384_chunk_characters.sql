-- Compare actual stored token-bounded chunks with the old character target.
SELECT c.episode_id, c.strategy_id, c.chunk_no, ts.seq, ts.text
FROM semantic_chunk c
JOIN chunk_strategy s ON s.id = c.strategy_id
JOIN transcript_segment ts ON ts.episode_id = c.episode_id
 AND ts.seq BETWEEN c.start_seq AND c.end_seq
WHERE s.configuration->>'name' = 'segment-tokens'
  AND (s.configuration->>'max_tokens')::integer = 384
ORDER BY c.episode_id, c.strategy_id, c.chunk_no, ts.seq;
