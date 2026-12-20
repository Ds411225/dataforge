CREATE TABLE pipeline_runs (
  batch_id     VARCHAR(40) PRIMARY KEY,
  source_sha256 CHAR(64)   NOT NULL,
  status       VARCHAR(20) NOT NULL,
  rows_in      INT NOT NULL,
  rows_loaded  INT NOT NULL,
  rows_quarantined INT NOT NULL,
  finished_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;
