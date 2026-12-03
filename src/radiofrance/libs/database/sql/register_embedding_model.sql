INSERT INTO embedding_model(configuration) VALUES (%s::jsonb)
ON CONFLICT (configuration) DO UPDATE SET configuration=EXCLUDED.configuration
RETURNING id;
