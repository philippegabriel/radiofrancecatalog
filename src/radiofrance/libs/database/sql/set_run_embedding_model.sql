UPDATE runs SET model_id=%s WHERE id=%s AND (model_id IS NULL OR model_id=%s)
RETURNING strategy_id;
