SELECT r.strategy_id, cs.configuration
FROM runs r JOIN run_shows rs ON rs.run_id=r.id
JOIN shows s ON s.id=rs.show_id
JOIN chunk_strategy cs ON cs.id=r.strategy_id
WHERE r.id=%s AND s.slug=%s;
