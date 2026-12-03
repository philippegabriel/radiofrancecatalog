SELECT s.slug, s.url, s.enabled
FROM run_shows AS rs JOIN shows AS s ON s.id = rs.show_id
WHERE rs.run_id = %s ORDER BY s.slug;
