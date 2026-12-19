-- Hourly prediction dispersion foundation (DOWN): operator-only reversal.
-- DESTRUCTIVE: drops the named consistency constraint and only the five columns
-- added by the UP migration, with their values; no other hourly_stats column or
-- row is touched. Idempotent. GitHub Actions never runs this file - apply it by
-- hand, e.g.
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/migrations/2026-12-19-hourly-dispersion.down.sql
ALTER TABLE hourly_stats
    DROP CONSTRAINT IF EXISTS hourly_stats_dispersion_check;
ALTER TABLE hourly_stats
    DROP COLUMN IF EXISTS valid_samples,
    DROP COLUMN IF EXISTS min_lead_minutes,
    DROP COLUMN IF EXISTS stddev_lead_minutes,
    DROP COLUMN IF EXISTS p50_lead_minutes,
    DROP COLUMN IF EXISTS p90_lead_minutes;
