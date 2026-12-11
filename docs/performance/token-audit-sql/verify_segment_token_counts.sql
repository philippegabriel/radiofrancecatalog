SELECT count(*), max(token_count), count(*) FILTER (WHERE token_count > 384)
FROM transcript_segment_token_count WHERE model_id = %s;
