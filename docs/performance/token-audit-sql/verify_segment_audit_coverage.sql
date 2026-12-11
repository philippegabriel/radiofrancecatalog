SELECT (SELECT count(*) FROM transcript_segment) AS source_segments,
       count(*) AS measured_segments,
       max(token_count) AS maximum,
       count(*) FILTER (WHERE token_count > 384) AS above_384,
       count(*) FILTER (WHERE token_count > 512) AS above_512,
       pg_total_relation_size('transcript_segment_token_count') AS storage_bytes
FROM transcript_segment_token_count
WHERE model_id = %s;
