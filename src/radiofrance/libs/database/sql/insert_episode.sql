INSERT INTO episodes (episode_id, show_id, published_iso, published_ts, title, description,
                      web_url, podcast_title, podcast_url, player_url, created_run_id)
VALUES (%s, %s, NULLIF(%s, '')::timestamptz, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (episode_id) DO UPDATE SET episode_id=EXCLUDED.episode_id
WHERE episodes.show_id=EXCLUDED.show_id
RETURNING episode_id;
