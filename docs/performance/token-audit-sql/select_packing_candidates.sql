-- Deterministic, balanced sampling of complete transcripts, excluding stress cases.
WITH oversized AS MATERIALIZED (
 SELECT DISTINCT episode_id FROM transcript_segment_token_count
 WHERE model_id = %s AND token_count > 384
), eligible AS (
 SELECT e.episode_id, s.slug AS show, t.segment_count,
        ntile(4) OVER (PARTITION BY s.slug ORDER BY t.segment_count, e.episode_id) AS quartile
 FROM episodes e JOIN shows s ON s.id = e.show_id
 JOIN transcript t ON t.episode_id = e.episode_id
 WHERE t.segment_count > 0
   AND NOT EXISTS (SELECT 1 FROM oversized o WHERE o.episode_id = e.episode_id)
), ranked AS (
 SELECT *, row_number() OVER (
   PARTITION BY show, quartile ORDER BY md5(episode_id::text), episode_id) AS sample_rank
 FROM eligible
)
SELECT episode_id, show, segment_count, quartile
FROM ranked ORDER BY sample_rank, quartile, show
LIMIT 600;
