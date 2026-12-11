SELECT chunk_no, start_seq, end_seq FROM semantic_chunk
WHERE episode_id = %s AND strategy_id = %s ORDER BY chunk_no;
