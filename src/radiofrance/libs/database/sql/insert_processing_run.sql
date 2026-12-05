INSERT INTO runs (airflow_run_id, start_date, end_date, strategy_id, model_id)
VALUES (%s, %s, %s, %s, %s) RETURNING id;
