"""Create a small linked episode fixture in an explicitly supplied test database."""

import psycopg2


def insert_sample_episode(dsn: str) -> None:
    """Insert one episode, transcript, chunk and embedding in the disposable database."""
    with psycopg2.connect(dsn) as connection, connection.cursor() as cursor:
        cursor.execute("INSERT INTO shows(slug,url) VALUES ('mecaniques-du-journalisme', %s) ON CONFLICT(slug) DO NOTHING",
            ('https://www.radiofrance.fr/franceculture/podcasts/mecaniques-du-journalisme',))
        cursor.execute("INSERT INTO episode_identity(source_uuid,source_suffix) VALUES (%s,5) RETURNING id",
            ('11111111-1111-4111-8111-111111111111',))
        episode = cursor.fetchone()[0]
        cursor.execute("INSERT INTO episodes(episode_id,show_id,published_ts,title,description) "
            "VALUES (%s,(SELECT id FROM shows WHERE slug='mecaniques-du-journalisme'),1790856000,'Texte français.','description')", (episode,))
        cursor.execute('INSERT INTO transcript(episode_id,segment_count) VALUES (%s,1)', (episode,))
        cursor.execute("INSERT INTO transcript_segment(episode_id,seq,start_time,end_time,text) VALUES (%s,0,0,1,'Texte français.')", (episode,))
        cursor.execute("INSERT INTO chunk_strategy(configuration) VALUES ('{}') RETURNING id")
        strategy = cursor.fetchone()[0]
        cursor.execute('INSERT INTO chunk_set(episode_id,strategy_id,chunk_count) VALUES (%s,%s,1)', (episode, strategy))
        cursor.execute('INSERT INTO semantic_chunk(episode_id,strategy_id,chunk_no,start_seq,end_seq,start_time,end_time) VALUES (%s,%s,0,0,0,0,1)', (episode, strategy))
        cursor.execute('INSERT INTO embedding_model(configuration) VALUES (%s::jsonb) RETURNING id', ('{"dimensions": 256}',))
        model = cursor.fetchone()[0]
        cursor.execute('INSERT INTO embedding_set(episode_id,strategy_id,model_id,chunk_count) VALUES (%s,%s,%s,1)', (episode, strategy, model))
        cursor.execute('INSERT INTO chunk_embedding(episode_id,strategy_id,model_id,chunk_no,embedding) VALUES (%s,%s,%s,0,%s::vector)',
            (episode, strategy, model, '[' + ','.join(['1'] + ['0'] * 255) + ']'))
