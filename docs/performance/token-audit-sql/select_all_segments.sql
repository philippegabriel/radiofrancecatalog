-- A full scan: no character-length filter or chunk-strategy restriction.
SELECT episode_id, seq, text
FROM transcript_segment;
