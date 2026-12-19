-- Hourly prediction dispersion foundation (UP): five valid-prediction fields
-- on hourly_stats plus their consistency constraint. Valid = lead 0..180
-- minutes; NULL means not recorded, never 0. Additive and idempotent; applied
-- manually by the db-migrate workflow.
ALTER TABLE hourly_stats
    ADD COLUMN IF NOT EXISTS valid_samples INT,
    ADD COLUMN IF NOT EXISTS min_lead_minutes DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS stddev_lead_minutes DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS p50_lead_minutes DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS p90_lead_minutes DOUBLE PRECISION;

-- NOT VALID: historical rows are never checked or rejected; new writes are.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'hourly_stats_dispersion_check'
          AND conrelid = 'hourly_stats'::regclass
    ) THEN
        ALTER TABLE hourly_stats ADD CONSTRAINT hourly_stats_dispersion_check CHECK (
            valid_samples IS NULL
            OR (valid_samples = 0
                AND min_lead_minutes IS NULL AND stddev_lead_minutes IS NULL
                AND p50_lead_minutes IS NULL AND p90_lead_minutes IS NULL)
            OR (valid_samples > 0
                AND min_lead_minutes IS NOT NULL
                AND p50_lead_minutes IS NOT NULL
                AND p90_lead_minutes IS NOT NULL
                AND min_lead_minutes BETWEEN 0 AND 180
                AND p50_lead_minutes BETWEEN 0 AND 180
                AND p90_lead_minutes BETWEEN 0 AND 180
                AND min_lead_minutes <= p50_lead_minutes
                AND p50_lead_minutes <= p90_lead_minutes
                AND (stddev_lead_minutes IS NULL OR stddev_lead_minutes >= 0))
        ) NOT VALID;
    END IF;
END
$$;
