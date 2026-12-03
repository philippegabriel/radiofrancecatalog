SELECT ee.model_id FROM episode_embedding ee JOIN embedding_model m ON m.id=ee.model_id
WHERE ee.episode_id=%s AND m.configuration @> %s::jsonb
ORDER BY ee.model_id LIMIT 1;
