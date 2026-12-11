INSERT INTO transcript_segment_token_count (episode_id, seq, model_id, token_count)
SELECT %s, (counts.ordinality - 1)::integer, %s, counts.token_count
FROM unnest(%s::integer[]) WITH ORDINALITY AS counts(token_count, ordinality)
ON CONFLICT (episode_id, seq, model_id) DO NOTHING;
