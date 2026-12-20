CREATE TABLE daily_revenue (
  day          DATE          NOT NULL,
  currency     CHAR(3)       NOT NULL,
  status       VARCHAR(16)   NOT NULL,
  orders       INTEGER       NOT NULL,
  amount_brl   NUMERIC(14,2) NOT NULL,
  source_batch VARCHAR(40)   NOT NULL,
  updated_at   TIMESTAMPTZ   NOT NULL DEFAULT now(),
  PRIMARY KEY (day, currency, status)
);
