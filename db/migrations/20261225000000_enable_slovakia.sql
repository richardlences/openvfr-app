-- migrate:up

-- Enable Slovakia (LZBB FIR) in the country registry so self-hosted deployments
-- serving Slovakia's generated sk-* tiles offer it in GET /api/countries.
INSERT INTO countries (code, enabled, enabled_at, tiles_ready_at)
VALUES ('sk', TRUE, now(), now())
ON CONFLICT (code) DO UPDATE SET
  enabled        = TRUE,
  enabled_at     = COALESCE(countries.enabled_at, now()),
  tiles_ready_at = COALESCE(countries.tiles_ready_at, now()),
  updated_at     = now();

-- migrate:down

DELETE FROM countries WHERE code = 'sk';
