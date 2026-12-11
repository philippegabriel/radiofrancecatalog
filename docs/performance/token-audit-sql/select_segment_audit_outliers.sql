SELECT e.episode_id, s.slug, e.title, e.published_iso, e.web_url
FROM episodes e JOIN shows s ON s.id = e.show_id
WHERE e.episode_id = ANY(%s);
