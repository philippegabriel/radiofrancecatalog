SELECT e.episode_id, e.title, e.description, s.slug
FROM episodes e JOIN shows s ON s.id=e.show_id
WHERE btrim(coalesce(e.description, '')) <> ''
ORDER BY e.episode_id;
