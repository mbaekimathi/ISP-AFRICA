# ISP CENTRIC — working notes

## Verify

- Backend tests: `cd database && python -m unittest discover -p "test_*.py"`
  - `test_smoke.py` hits a live API on 127.0.0.1:8765 and fails when the
    seeded login (`ISP_SEED_PASSWORD`, default `000000`) does not match the
    running database — environmental, not a regression.
- Frontend: `cd frontend && npm run build` (`tsc --noEmit && vite build`);
  `frontend/dist` is the served bundle and is gitignored.

## Rate limits

Every client speed is a MikroTik `rx/tx` string produced by
`pppoe_service.burst_limit()` — PPPoE via `Mikrotik-Rate-Limit`
(`radgroupreply` + CoA), hotspot via user-profile `rate-limit`. Packages opt
into a 2× burst (`burst_enabled`/`burst_time_seconds` on `isp_packages` and
`company_packages`); FUP throttle tiers stay flat. New package fields need
columns on both tables, entries in `ISP_PACKAGE_COLUMNS` /
`COMPANY_PACKAGE_COLUMNS` and `HOTSPOT_LIMIT_COLUMNS`, the
`SHOW COLUMNS` migration loops in `api.py`, `clean_package_fields`, both
`public_*_package` mappers, and every package INSERT/UPDATE.
