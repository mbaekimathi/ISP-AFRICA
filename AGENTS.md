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

## Sub-accounts

`pppoe_subscribers.phone` is only scoped per ISP account (`client_id`) — the
same customer can hold accounts under different ISPs, and a phone repeated
inside one account makes the new record a sub-account: `parent_id` points at
the primary subscriber. `context_for` builds `phoneOwners` (phone → root
owner) and `validate_pppoe_provisioning` emits a warning + `parentId` instead
of a 409; `edit_subscriber` re-links `parent_id` when the phone changes.
`usernames`, `serials`, static IPs, and routed prefixes stay globally unique.

## Onboarding

Technician submits provision the PPPoE account immediately — `create_onboarding`
(`POST /api/client/onboardings`) and the ticket `onboard` action both call
`pppoe_store.register_subscriber`. Staff never collect money at install: both
endpoints ignore `initialPayment` / `mpesaReference` and provision the account
unpaid, so it stays `pending_activation` (restricted group) and the
`accountCreated` SMS carries the `{link}` pay-to-activate URL. Payment lands at
activation — the dispatcher's `activate` dialog takes `amount` + optional
`mpesaReference` and hands them to `pppoe_store.renew`, which prorates the
amount into whole days (`pppoe_service.days_purchased` against price ×
`cycleDays`), writes the invoice + payment, opens the session, and texts the
`accountActivated` welcome with the expiry. An empty `amount` only closes the
ticket when the account is already live (client paid via the link) or the
package costs nothing — `onboarding_package_free` is the only zero-payment go-
live. Admin flows (`/pppoe/register`, client import, edit subscriber) still
record `initialPayment` normally.
Startup (`ensure_schema`) runs `provision_pending_onboardings` to create the
missing `pppoe_subscribers` row for submitted tickets filed before
provisioning-at-submit — without it those clients never reach `/clients`.

## Date adjustments

`POST /api/pppoe/subscribers/:id/adjust` (`pppoe_store.adjust_days`) shifts a
subscription's `next_due_date`/`expiry_date` by ±days with no invoice or
payment — goodwill/corrections, surfaced as the "Adjust dates" tab in the
Record payment dialog on the customer transactions page. It replays the
sweep's transitions immediately (active↔expired, suspended→paid on revive,
pending→overdue), re-plans RADIUS + CoA only when surf access flips, logs a
`pppoe_events` "adjust" row, and texts the client through the `accessAdjusted`
client-notification key (toggle + template under Notification settings).

## Tunnel health

`tunnel_status` / `isp_mikrotik_health_events` ("Management tunnel" → the
MIKROTIK DOWN notification) are only written through `_probe_failed()`: a
device goes down after `ISP_TUNNEL_DOWN_AFTER` (default 3) failed probes
spanning `ISP_TUNNEL_DOWN_SECONDS` (default 120). Single live-read failures
and the every-10s list poll (`probe_mikrotik_tunnels`, TCP connect to
`tunnel_ip:8728`, `ISP_TUNNEL_LIST_PROBE_TIMEOUT` default 2.0s) feed the
counter but never alert on their own. `_record_tunnel_down/_up` own the
status flag + event insert/close; mid-session socket drops surface as
`RouterError("The management session was interrupted.")` — never as a dead
tunnel. On the MikroTik, the `isp-centric-watch` scheduler (2 min) only
bounces the WG peer when `last-handshake` is stale (>4 min) AND ping to the
server tunnel IP fails. The source lives in two places that must stay in
sync: `winboxScript.ts` (WinBox paste) and `routeros_api.watchdog_source()`
— `reconcile_device` pushes it via `ensure_tunnel_watchdog` at most every
`ISP_WATCHDOG_REFRESH_SECONDS` (default 1800), so onboarded routers pick up
watchdog updates without a re-paste.

## Performance

`GET /api/client/system` is the client-scoped twin of `GET /api/director/system`
— both reuse `system_snapshot()` (host CPU/memory/disk/DB/API/uplink + persisted
`isp_system_health_events` drops), but the client version swaps the global
`active_session_summary` for `client_session_summary` (that account's sign-ins +
its live PPPoE subscribers only — never the staff `people` list). The
`/account/settings` page (`AccountSettingsPage.tsx`) polls it every 8s and reads
each router's `/api/mikrotiks/:id/live` in a staggered round-robin (~45s/device,
2 in flight) plus `/health?range=days` for the 7-day downtime bars. Shared
metric UI (`MetricCard`, `Sparkline`, tone helpers, `HealthDrop`) lives in
`components/performance/MetricCard.tsx`, also used by the director
`SystemPerformancePage`.

## Communications

`/account/settings/isp-communications` is the status page (per-channel API
status + `isp_communication_dispatches` delivery log); `/sms|whatsapp|email`
are the settings forms. Log every send through
`api.log_communication_dispatch(cursor, client_id, channel, source, recipient,
subject, detail, outcome)` — it feeds `GET /api/communications/status`. The
company status page (`/company-settings/communications`, endpoint
`GET /api/employee/company/communications/status`) shows the company gateways
plus every dispatch logged with `source='company'`.
