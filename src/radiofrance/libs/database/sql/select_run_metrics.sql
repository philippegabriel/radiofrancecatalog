WITH selected AS (
 SELECT e.episode_id, e.title, e.description, t.segment_count, cs.chunk_count,
        r.id AS run_id, r.model_id, cs.strategy_id, m.configuration AS model_configuration,
        e.created_run_id AS episode_run_id, t.checked_run_id, cs.created_run_id AS chunk_run_id,
        estimate.chunk_count AS estimated_chunks
 FROM runs r JOIN run_episodes re ON re.run_id=r.id
 JOIN episodes e ON e.episode_id=re.episode_id JOIN shows s ON s.id=e.show_id
 LEFT JOIN transcript t ON t.episode_id=e.episode_id
 LEFT JOIN chunk_set cs ON cs.episode_id=e.episode_id
 LEFT JOIN embedding_model m ON m.id=r.model_id
 LEFT JOIN chunk_strategy strategy ON strategy.id=r.strategy_id
 LEFT JOIN LATERAL (
   SELECT GREATEST(1, ceil(sum(length(btrim(ts.text)) + 1)::numeric /
          NULLIF(CASE WHEN strategy.configuration->>'version'='2'
            AND strategy.configuration->>'name'='segment-tokens'
          THEN (strategy.configuration->>'max_tokens')::integer * 3
          ELSE (strategy.configuration->>'target_size')::integer END, 0)))::bigint AS chunk_count
   FROM transcript_segment ts
   WHERE cs.episode_id IS NULL AND t.segment_count>0 AND ts.episode_id=e.episode_id
     AND btrim(ts.text)<>''
 ) estimate ON cs.episode_id IS NULL AND t.segment_count>0
 WHERE r.id=%s AND s.slug=%s
), totals AS (
 SELECT selected.*,
        embedded.chunk_count AS embedded_chunks, embedded.created_run_id AS embedding_run_id,
        description.created_run_id AS description_run_id, description.episode_id AS description_episode_id
 FROM selected
 LEFT JOIN LATERAL (
   SELECT es.chunk_count, es.created_run_id FROM embedding_set es
   JOIN embedding_model em ON em.id=es.model_id
   WHERE es.episode_id=selected.episode_id AND es.strategy_id=selected.strategy_id
     AND em.configuration @> selected.model_configuration
   ORDER BY (es.created_run_id=selected.run_id) DESC NULLS LAST, es.model_id LIMIT 1
 ) embedded ON TRUE
 LEFT JOIN LATERAL (
   SELECT ee.episode_id, ee.created_run_id FROM episode_embedding ee
   JOIN embedding_model em ON em.id=ee.model_id
   WHERE ee.episode_id=selected.episode_id
     AND em.configuration @> (selected.model_configuration - 'document_prefix')
     AND em.configuration->>'document_template'='title: {title} | text: {description}'
     AND ee.source_title IS NOT DISTINCT FROM selected.title
     AND ee.source_description IS NOT DISTINCT FROM selected.description
   ORDER BY (ee.created_run_id=selected.run_id) DESC NULLS LAST, ee.model_id LIMIT 1
 ) description ON TRUE
)
SELECT count(*)::bigint,
       count(*) FILTER (WHERE segment_count>0)::bigint,
       COALESCE(sum(chunk_count), 0)::bigint,
       COALESCE(sum(embedded_chunks), 0)::bigint,
       COALESCE(sum(embedded_chunks) FILTER (WHERE embedding_run_id=run_id), 0)::bigint,
       count(description_episode_id)::bigint,
       count(*) FILTER (WHERE description_run_id=run_id)::bigint,
       count(*) FILTER (WHERE description ~ '[^[:space:]]')::bigint,
       COALESCE(bool_or(model_id IS NOT NULL), false),
       count(*) FILTER (WHERE episode_run_id=run_id)::bigint,
       count(*) FILTER (WHERE segment_count>0 OR checked_run_id IS NOT NULL)::bigint,
       count(*) FILTER (WHERE checked_run_id=run_id)::bigint,
       COALESCE(sum(chunk_count) FILTER (WHERE chunk_run_id=run_id), 0)::bigint,
       COALESCE(sum(COALESCE(chunk_count, estimated_chunks)), 0)::bigint,
       count(*) FILTER (WHERE segment_count>0 AND chunk_count IS NULL)::bigint
FROM totals;
