CREATE TABLE lineage (
  batch_id      VARCHAR(40) PRIMARY KEY,
  source_file   TEXT        NOT NULL,
  source_sha256 CHAR(64)    NOT NULL,
  contract      TEXT        NOT NULL,
  upstream      TEXT        NOT NULL,
  published_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
