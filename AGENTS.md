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

## Director client controls

`/director/:code/dashboard` (`IspClientsPage`) can suspend, edit, or delete an
ISP client account — `POST /api/director/clients/{status,update,delete}`, all
behind `require_reviewer`. `isp_clients.status` is `pending|approved|suspended`;
suspend kills every `isp_sessions` row + open `isp_staff_signins` and `login`
rejects owner and staff sign-ins (reactivate goes back through `approve_client`
so a client_code + default packages always exist). `update_client_account` is
`update_profile` for a target id — a password change signs the account out.
`delete_client_account` is a hard cascade: CoA-disconnects live sessions, then
wipes `CLIENT_DATA_TABLES` (every client_id table) plus the non-client_id
stores — `pppoe_subscriptions`/`radcheck`/`radreply`/`radusergroup`/`radacct` by
subscriber, `radacct` also by router tunnel IP, per-package `radgroupreply`
(`pppoe-<package_id>`), `nas`/`isp_radius_nas`/`hotspot_limit_state` by router,
`hotspot_events` by purchase, `settlement_batch_entries` by batch — then removes
the id from `company_packages.availability_clients` and republishes WireGuard
peers. `gateway_callback_events` stays (global dedupe log, no client key).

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

## Fault tickets

`POST /api/client/onboardings/new` with `kind='fault'` takes either a registered
subscriber (`faultClientId` — validated against `pppoe_subscribers` and the form
shows their name/phone/location/package/speed from `/api/pppoe/subscribers`, so
`public_row` exports `buildingName`/`houseNumber`) or an unregistered "new
client" whose first/last/phone/building/house land on the `isp_onboardings`
columns only — never `pppoe_subscribers`. Both paths snapshot the client's
contact onto the ticket row (`first_name`/`last_name`/`phone`/`building_name`/
`house_number`/`package_name`), and `_ticket_notify_recipient` falls back to
that snapshot when there is no linked subscriber so the `technicianAssigned`
SMS still reaches unregistered clients. Both paths also take `scheduledDate`
("Date to be done" in the dialog — defaults to today server-side and in the
form) into `isp_onboardings.scheduled_date`, surfaced as `scheduledDate` on
`public_onboarding` and the tickets report.

## Ticket approval

Tickets filed by non-dispatcher staff (`opened_by` is an
`isp_client_employees` row whose role is not `isp-customercare`/`isp-manager`
— technicians and unroled staff) carry `isp_onboardings.needs_approval = 1` and
stay `pendingApproval` until an approver (owner, manager, or customercare)
posts `POST /api/client/onboardings/:id/approve` (`change_onboarding`), which
stamps `approved_by`/`approved_at` and texts the filer a `ticketUpdated`
"approved". While pending the ticket shows in the New queue with an "Awaiting
approval" badge but `claim`, `reassign`, and `onboard` all 409 — the first
client SMS (`technicianAssigned`, `accountCreated`, …) can't fire. `close` is
still allowed so approvers can kill bogus filings; `_notify_ticket_closed` is
skipped for never-approved tickets since the client was never told about them.
`POST /api/client/onboardings` (the technician `/onboard` page) stores the
provisioning fields on a `status='new'` ticket instead of provisioning —
approving it runs `provision_ticket_account` (shared with `create_onboarding`
and the `onboard` action), which is when the `accountCreated` pay-link SMS
goes out, and moves the ticket to `pending_activation`.

## Ticket edits

`POST /api/client/onboardings/:id/update` (`change_onboarding`, "update" action)
edits any ticket that is not `completed`/`cancelled` — surfaced as the Edit
dialog on `/tickets` (`ClientTicketsPage`, also reachable from the details
sheet). Owner + dispatch roles edit any open ticket; other staff only tickets
they filed (`staff_id`) or hold (`assigned_to`), gated in the UI by
`canEditTicket(overview, myStaffId, row)`. Fault tickets take `faultDetails`,
`scheduledDate`, and either `faultClientId` (re-snapshots the subscriber's
contact + package onto the row, same as filing) or empty + manual contact
fields for an unregistered client. Onboarding tickets take the
`clean_ticket_details` contact fields plus `package_name`/`scheduled_date`;
`pppoe_*`, `router_id`, `package_id`, `serial`, `wifi_*` stay editable only
while the account is unprovisioned (`new`/`onboarding`) — at
`pending_activation` they belong to the subscriber record and are frozen.
Edits update the ticket row only (it's a snapshot — the linked subscriber is
untouched) and send no SMS.

## Manual ticket close

`POST /api/client/onboardings/:id/close` (`change_onboarding`, dispatcher roles
+ owner only) closes any open ticket (`new`/`onboarding`/`pending_activation`)
without running the provisioning/activation flow. The dialog on `/tickets`
requires an `outcome` — `successful` → `status='completed'`, `failed` →
`status='cancelled'` (previously unused enum value) — and an optional `reason`
for failed closes lands on `isp_onboardings.close_reason` (`closeReason` on
`public_onboarding` + the tickets report). The client is texted through the
`ticketResolved`/`ticketFailed` client-notification keys (toggle + template
under Notification settings, `ticket_resolved`/`ticket_failed` columns on
`isp_client_notification_settings`); `notify_ticket_client` reaches the fault
subscriber or the ticket's captured phone via `_ticket_notify_recipient`, and
staff get a `ticketUpdated` "closed" SMS through `notify_ticket_status`.

## Ticket allocation

The Allocate/Reallocate select on `/tickets` (`ClientTicketsPage`, owner +
customercare/manager view) is fed by `GET /api/client/technicians`, which lists
`active` AND `pending` `isp_client_employees` (pending tagged in the option
label — they can't sign in until approved, but the ticket waits in their
queue). `POST /api/client/onboardings/:id/reassign` accepts the same statuses;
an empty `assignedTo` releases the ticket back to `new` (the "Return to new
queue" option). `notify_staff` skips the assignment SMS for non-active staff.

## Ticket SMS detail

Every ticket SMS — client (`technicianAssigned`, `ticketResolved`,
`ticketFailed`) and employee (`ticketAssigned`, `ticketUpdated`) — is filled
from `pppoe_notify.ticket_sms_values(row)`, which exposes `{ticket}`,
`{client}`, `{phone}`, `{location}` (building + house), `{request}` (fault
details or "new installation — {package}"), `{package}`, `{date}`/`{visit}`
(scheduled visit), and `{details}` (a pre-composed "Phone: … Location: …
Request: … Visit: …" block). The default templates use them so staff get the
client's contact, site, and job reason in one text; `ticketFailed`'s `{reason}`
stays the close reason. `notify_subscriber_staff` adds `{contact}`
(client + phone) and `subscriber_message_values` adds `{location}`/`{where}`
(" at …"), so `clientOnline`/`clientCannotSurf`/`clientExpired` and
`accountCreated`/`accountActivated` can carry the client's site too —
`_subscriber_billing_row` selects `building_name`/`house_number` for that.
Frontend placeholder lists + defaults live in `notificationMessages.ts` and
must mirror `ISP_CLIENT_NOTIFICATION_DEFAULT_MESSAGES` /
`ISP_EMPLOYEE_NOTIFICATION_DEFAULT_MESSAGES`.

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

## Mass disconnect

`detect_mass_disconnects` runs inside `radius_sweep_loop` (every
`ISP_RADIUS_SWEEP_SECONDS`, default 60) and clusters `radacct` stops per ISP
account: a burst anchored at its first stop absorbs every stop within
`mass_disconnect_minutes`, and ≥ `mass_disconnect_count` distinct
`pppoe_username`s writes one deduped `gateway_notifications` row (kind
`massDisconnect`, deterministic `uuid5` id — repeat sweeps UPDATE the count
instead of re-alerting). Stops the system caused (`superseded`, `admin-reset`,
`nas-request`, `host-request`, `session-timeout`, `idle-timeout`, `user-error`,
`callback`, `port-preempted`) are ignored so expiry sweeps, staff kicks, and
re-dials can't fire a false outage. Settings live on
`isp_notification_settings` (`mass_disconnect` toggle + `mass_disconnect_count`
2–500 + `mass_disconnect_minutes` 1–60) under the "me" audience on
`/account/settings/isp-notifications/settings`, transported as
`notificationOptions.massDisconnect.{count,windowMinutes}` on `/api/notifications`.
`gateway_feed_items` passes a notice's `kind` through when it matches a known
notification key, so the alert files under Clients — unknown kinds stay
`gateway`/Billing.

## Employee notifications

The "Notify employees when" audience on
`account/settings/isp-notifications/settings` texts ISP staff
(`isp_client_employees.phone`) through the account SMS gateway — keys in
`ISP_EMPLOYEE_NOTIFICATION_TOGGLES` / `ISP_EMPLOYEE_NOTIFICATION_DEFAULT_MESSAGES`
(`api.py`), `isp_employee_notification_settings` per (client, role) — the
settings page has a role sub-picker (`clientStaffRoles`) and
`employeeNotifications` on `/api/notifications` is keyed by role; staff with
no role row get the defaults (all on). `employee_pref_enabled` in
`pppoe_notify` gates on the recipient's role. Templates under
`audience='employee'` in `isp_notification_messages`. Senders live in
`pppoe_notify`: `notify_staff` (one employee), `notify_ticket_status`
(filer + assignee minus the actor), `notify_subscriber_transition`
(`SUBSCRIBER_STATUS_EVENTS`: active→`clientOnline`, expired→`clientExpired`,
suspended/disconnected/cancelled→`clientCannotSurf`). "Their client" is
`pppoe_subscribers.staff_id` — set by `_claim_subscriber_staff`
(`COALESCE`, first claimer wins) wherever a ticket provisions a subscriber;
`set_status`/`activate` take `announce=False` to stay silent during the
startup `provision_pending_onboardings` repair.

## Staff welcome

`create_client_staff` (`POST /api/client/staff`) accepts an optional `role` —
picking one in the Add-employee dialog creates the row `active` directly (no
approval step); a blank keeps `pending` and the role is still chosen on
approve. Either way `pppoe_notify.notify_employee_welcome` fires the
`employeeWelcome` event at registration (the only time the plaintext
password exists) on all three channels — `send_client_sms` +
`send_client_whatsapp` to the phone and `send_client_email` to the address —
each logged to `isp_communication_dispatches`. The message carries
`{company}` (`isp_company_settings.company_name`, owner-name fallback),
`{role}` (label or "a team member"), `{loginCode}`/`{password}`, `{link}`
(`{request_public_base}/{dashboardCode}/hr`), and `{approval}` (pending-only
sign-in note).

## Communications

`/account/settings/isp-communications` is the status page (per-channel API
status + `isp_communication_dispatches` delivery log); `/sms|whatsapp|email`
are the settings forms. Log every send through
`api.log_communication_dispatch(cursor, client_id, channel, source, recipient,
subject, detail, outcome)` — it feeds `GET /api/communications/status`. The
company status page (`/company-settings/communications`, endpoint
`GET /api/employee/company/communications/status`) shows the company gateways
plus every dispatch logged with `source='company'`.

## Sales console

`/sales/:code/dashboard` renders `SalesDashboardPage` (wired in
`EmployeeDashboardPage` for `employee.role === 'sales'`; other non-director
roles still get the bare header). It is read-only — `require_company_employee`
lets any approved employee GET the company endpoints but `write=True` needs
director/supervisor/it-support, so the page only reads
`/api/employee/company/{packages,adverts,notifications/feed,profile}` and
links out to the shared company pages. Keep a snapshot of the opened record
for Radix dialogs (`open` flag separate from the item state) or the sheet
animates out empty. Dialog primitives in `globals.css` (`.dialog-overlay`,
`.dialog-content`, `.dialog-sheet`) carry the shared modern styling — gradient
hairline, glow shadow, mobile grab handle — used by every popup in all three
portals.

## Staff roles

`isp_client_employees.role` values: `isp-technician` (ticket claim + field
onboarding at `/isp-technician/:code`), `isp-customercare` (dispatch —
reassign/activate/return/close tickets, clients/accounts/stock at
`/isp-customercare/:code`), `isp-manager` (dispatch, dashboard + chat only),
`isp-sales` (sales agents — dashboard, own tickets + filing, ticket report,
chat at `/isp-sales/:code`; no dispatch or claims overview). Adding a role
touches: `CLIENT_STAFF_ROLES`/`CLIENT_STAFF_ROLE_LABELS` in `api.py` (drives
approval validation + per-role employee-notification rows), the
`isp_client_employees.role` ENUM in `schema.sql`, the CREATE TABLE def and
`ALTER ... MODIFY role` migration in `ensure_schema`, `clientStaffRoles` in
`frontend/src/lib/clientStaff.ts` (HR approve select + notification role
picker), the `AccountDelegate.role`/`ChatRole` unions, `portalRoles` + a
`/{role}/:code` route block in `App.tsx`, `STAFF_ROLE_SEGMENT` and the
per-role sidebar branch in `ClientLayout.tsx`, and a mobile nav in
`components/staff/TechnicianNav.tsx`. "Overview" (whole-team ticket views +
dispatch powers) is hard-coded to `isp-customercare`/`isp-manager` in
`list_onboardings`, `report_onboardings`, `change_onboarding`, and the
frontend `overview`/`canDispatch` gates — other roles see only tickets they
filed, hold, or that sit unclaimed in `new`.

## PWA / app install

`GET /manifest.webmanifest` is served dynamically by `api.py`
(`serve_manifest` + `manifest_app_name`) — the installable app name is the
signed-in ISP's `isp_company_settings.company_name` (employee sessions get
`company_profile_settings`), falling back to the static manifest's "ISP
CENTRIC". The `<link rel="manifest">` in `index.html` needs
`crossorigin="use-credentials"` or the cookie never reaches the endpoint;
the response sends `Vary: Cookie`. `push-sw.js` never caches the manifest —
bump `APP_CACHE` when icons change. `pwa.ts` treats the app as installed via
display-mode media + `navigator.standalone` + `getInstalledRelatedApps()`
(the manifest lists itself in `related_applications`); `InstallAppBanner`
(`components/layout/InstallAppBanner.tsx`, mounted in `App.tsx`) is the
"download the app" card — suppressed when installed and for 7 days after
dismissal (`localStorage["isp-install-dismissed-at"]`), with an iOS Share →
Add to Home Screen path. `lib/appIdentity.ts` mirrors the company name into
`apple-mobile-web-app-title`/`og:site_name` and feeds the banner label.
Icons are generated by `python frontend/scripts/generate_icons.py` (Pillow,
4× supersampled) → `frontend/public/icons/`.
