SELECT seq, start_time, end_time, text
FROM transcript_segment WHERE episode_id = %s ORDER BY seq;
