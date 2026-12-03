INSERT INTO run_shows (run_id, show_id) SELECT %s, id FROM shows WHERE slug = %s;
