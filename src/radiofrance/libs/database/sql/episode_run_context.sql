SELECT s.id, s.url, r.start_date, r.end_date, r.strategy_id, r.model_id,
       COALESCE((SELECT max(e.published_ts) FROM episodes e WHERE e.show_id=s.id), 0)
FROM runs r JOIN run_shows rs ON rs.run_id=r.id JOIN shows s ON s.id=rs.show_id
WHERE r.id=%s AND s.slug=%s;
