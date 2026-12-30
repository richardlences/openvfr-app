-- migrate:up

-- Enable Austria (LOVV FIR) in the country registry so self-hosted deployments
-- serving Austria's generated at-* tiles offer it in GET /api/countries.
INSERT INTO countries (code, enabled, enabled_at, tiles_ready_at)
VALUES ('at', TRUE, now(), now())
ON CONFLICT (code) DO UPDATE SET
  enabled        = TRUE,
  enabled_at     = COALESCE(countries.enabled_at, now()),
  tiles_ready_at = COALESCE(countries.tiles_ready_at, now()),
  updated_at     = now();

-- migrate:down

DELETE FROM countries WHERE code = 'at';
