SELECT e.episode_id, s.slug, t.segment_count, max(c.token_count) AS maximum_segment_tokens
FROM transcript_segment_token_count c
JOIN episodes e ON e.episode_id = c.episode_id
JOIN shows s ON s.id = e.show_id
JOIN transcript t ON t.episode_id = e.episode_id
WHERE c.model_id = %s AND c.token_count > 384
GROUP BY e.episode_id, s.slug, t.segment_count
ORDER BY e.episode_id;
