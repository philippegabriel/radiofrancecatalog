INSERT INTO runs (airflow_run_id, start_date, end_date, strategy_id)
VALUES (%s, %s, %s, %s) RETURNING id;
