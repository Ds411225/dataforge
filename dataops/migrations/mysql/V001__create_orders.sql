CREATE TABLE orders (
  order_id        VARCHAR(16)   NOT NULL PRIMARY KEY,
  customer_id     VARCHAR(16)   NOT NULL,
  customer_email  VARCHAR(160)  NOT NULL,
  customer_name   VARCHAR(120)  NOT NULL,
  customer_phone  VARCHAR(32)   NULL,
  amount_brl      DECIMAL(12,2) NOT NULL,
  currency        CHAR(3)       NOT NULL,
  status          VARCHAR(16)   NOT NULL,
  created_at      DATETIME      NOT NULL,
  batch_id        VARCHAR(40)   NOT NULL,
  loaded_at       DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;
