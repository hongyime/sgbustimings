CREATE TABLE IF NOT EXISTS stops (
    stop_id TEXT PRIMARY KEY,
    name TEXT,
    lat DOUBLE PRECISION,
    lng DOUBLE PRECISION,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS services (
    service_no TEXT PRIMARY KEY,
    origin TEXT,
    destination TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS arrivals (
    id BIGSERIAL PRIMARY KEY,
    snapshot_ts TIMESTAMPTZ NOT NULL,
    stop_id TEXT NOT NULL REFERENCES stops(stop_id),
    service_no TEXT NOT NULL REFERENCES services(service_no),
    seq INT NOT NULL,
    eta TIMESTAMPTZ NOT NULL,
    vehicle_type TEXT,
    load TEXT
);

CREATE INDEX IF NOT EXISTS arrivals_stop_time_idx ON arrivals (stop_id, snapshot_ts DESC);
CREATE INDEX IF NOT EXISTS arrivals_service_time_idx ON arrivals (service_no, snapshot_ts DESC);
CREATE INDEX IF NOT EXISTS arrivals_stop_service_time_idx ON arrivals (stop_id, service_no, snapshot_ts DESC);

CREATE TABLE IF NOT EXISTS hourly_stats (
    stop_id TEXT NOT NULL REFERENCES stops(stop_id),
    service_no TEXT NOT NULL REFERENCES services(service_no),
    hour TIMESTAMPTZ NOT NULL,
    samples INT NOT NULL,
    avg_lead_minutes DOUBLE PRECISION NOT NULL,
    max_lead_minutes DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (stop_id, service_no, hour)
);
