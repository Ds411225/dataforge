CREATE TABLE orders_quarantine (
  id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  batch_id    VARCHAR(40)  NOT NULL,
  line_no     INT          NOT NULL,
  raw_record  JSON         NOT NULL,
  reasons     JSON         NOT NULL,
  quarantined_at DATETIME  NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY ix_quarantine_batch (batch_id)
) ENGINE=InnoDB;
