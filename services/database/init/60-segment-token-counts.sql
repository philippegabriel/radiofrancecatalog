-- Additive migration, also safe to apply to an existing application database.
\connect radiofrance
SET ROLE radiofrance;
BEGIN;
CREATE TABLE IF NOT EXISTS transcript_segment_token_count (
 episode_id integer NOT NULL,
 seq integer NOT NULL,
 model_id integer NOT NULL REFERENCES embedding_model(id),
 token_count integer NOT NULL CHECK (token_count > 0),
 PRIMARY KEY (episode_id, seq, model_id),
 FOREIGN KEY (episode_id, seq) REFERENCES transcript_segment(episode_id, seq) ON DELETE CASCADE
);
COMMENT ON TABLE transcript_segment_token_count IS
 'Derived standalone segment lengths, qualified by the frozen embedding_model configuration. Populated by the chunking stage or a historical audit.';
COMMENT ON COLUMN transcript_segment_token_count.token_count IS
 'Exact tokens for document_prefix + stripped segment text, including special tokens, with padding and truncation disabled. Do not sum these to measure a combined chunk.';
COMMIT;
RESET ROLE;
