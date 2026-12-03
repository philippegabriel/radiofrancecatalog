INSERT INTO run_episodes (run_id, episode_id) VALUES (%s, %s) ON CONFLICT DO NOTHING;
