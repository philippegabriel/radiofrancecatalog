SELECT r.model_id, r.strategy_id, m.configuration
FROM runs r JOIN run_shows rs ON rs.run_id=r.id
JOIN shows s ON s.id=rs.show_id
JOIN embedding_model m ON m.id=r.model_id
WHERE r.id=%s AND s.slug=%s;
