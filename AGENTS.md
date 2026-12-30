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

`/director/:code/dashboard` (`IspClientsPage`) can suspend, edit, delete, or
toggle adverts on an ISP client account — `POST
/api/director/clients/{status,update,delete,adverts}`, all behind
`require_reviewer`. `adverts` flips `isp_clients.adverts_enabled` (the same
flag the company-adverts page sets through `save_advert_client` — when off,
`require_advert_client` blocks every `/api/adverts` call and the portal shows
no adverts). `isp_clients.status` is `pending|approved|suspended`;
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

Required ticket fields (create + edit): first name, phone (10–15 digits),
building/location, and `faultDetails` for faults — last name, email, house,
package stay optional. Onboarding tickets additionally require the PPPoE
username/password (`clean_ticket_details` shares the contact rules across
`create_onboarding_ticket` and the `update` action). The technician `/onboard`
page (`create_onboarding`) is stricter — it provisions on approval, so it
still requires last name, email, router, and package.

## Ticket approval

Tickets filed by non-dispatcher staff (`opened_by` is an
`isp_client_employees` row whose role is not `isp-customercare`/`isp-manager`
— technicians and unroled staff) carry `isp_onboardings.needs_approval = 1` and
stay `pendingApproval` until an approver (owner, manager, or customercare)
posts `POST /api/client/onboardings/:id/approve` (`change_onboarding`), which
stamps `approved_by`/`approved_at` and texts the filer a `ticketUpdated`
"approved". Approving a fault ticket (or an onboarding ticket without
provisioning fields) also texts the client `ticketReceived` — their first
word that the request is in the queue. While pending the ticket shows in the
New queue with an "Awaiting
approval" badge but `claim`, `reassign`, and `onboard` all 409 — the first
client SMS (`ticketReceived`, `technicianAssigned`, `accountCreated`, …)
can't fire. `close` is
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
untouched), then `_notify_ticket_edited` re-selects the row and texts the
filer/assignee a `ticketUpdated` "updated" staff SMS plus the client a
`ticketUpdated` SMS (`ticket_updated` toggle + template under Notification
settings) — the client text is skipped while the ticket is still
`pendingApproval` since it was never acknowledged to them.

Dispatcher/owner-filed tickets are acknowledged at filing: `create_onboarding_ticket`
texts the client `ticketReceived` (`ticket_received` toggle + template) when
`needs_approval = 0`; staff-filed tickets get the same SMS on `approve`
instead.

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

Every ticket SMS — client (`ticketReceived`, `technicianAssigned`,
`ticketUpdated`, `ticketResolved`,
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

Every send lands in `isp_communication_dispatches` via
`log_communication_dispatch`; its `ref` column links a dispatch back to the
`isp_onboardings` id that caused it — the notify helpers take `ref=` and the
ticket paths pass the row id (`register_subscriber`/`renew` read it from the
payload's `ticketRef`; `activate`/`set_status` carry a `ref` kwarg). Resends
(`failed_dispatch_row` → `resend_*_communication`) keep the same `ref`.
`list_onboardings` joins the assignee's name (`tech_first`/`tech_last` →
`assignedName`) and attaches each ticket's newest `ref`-tagged dispatch as
`smsStatus`/`smsSubject`/`smsReason`/`smsAt` on `public_onboarding` — the
customercare dashboard's "Latest tickets" table renders them as the
Sent/Failed message line under each row.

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
and the every-10s polls that run `probe_mikrotik_tunnels` (the router list
and `/api/dashboard/summary` — TCP connect to `tunnel_ip:8728`,
`ISP_TUNNEL_LIST_PROBE_TIMEOUT` default 2.0s) feed the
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

The paste script (`buildWinboxScript`) is bootstrap-only — management comment
tags `isp-centric-api-lan`/`-api`/`-api-net`/`-icmp`/`-coa`/`-wg-udp`/`-conntrack`,
`isp-centric-no-nat`, `isp-centric-hotspot-bypass`; cleanup removes by comment so
re-pastes are idempotent and never touch the forward chain or subscriber config.
Guards: backup save is best-effort (warns, never aborts), `/user set` carries
`disabled=no` + an `address` reset (RouterOS 7 `/user` takes `address=` —
`allowed-address=` is the ROS 6 spelling and fails to parse), the api service
accepts only private ranges + the tunnel net, WG `mtu=1380`, and the endpoint is
`:resolve`d so a missing `/ip dns` is a WARN not a dead tunnel. One syntax error
anywhere in the `{…}` paste aborts the WHOLE script before anything runs (no
backup, cleanup, or user) — the tail lines then execute bare at the prompt with
`$inAnchor`/`$outAnchor`/`$natAnchor` undefined, so firewall accepts land at the
chain tail behind any drop. `buildRecoveryScripts` (recovery page) re-asserts
the same user/service/filter state and the `isp-centric-api-net` rule when
`tunnelIp` is passed — keep it in sync with the paste script's access pieces.

A failed onboarding must not leave a router row behind: `reap_stale_onboardings`
(runs inside `reconcile_all`, every `ISP_RECONCILE_SECONDS`) deletes
`identity`/`waiting` devices whose `COALESCE(authorized_at, created_at)` is
older than `ISP_ONBOARDING_TTL_SECONDS` (default 1800, floor 300) — the row has
to exist during the attempt (WG peer + sealed `api_secret`), so teardown is the
"not saved" path. It shares `delete_mikrotik_records` with the manual delete,
which also republishes WireGuard peers. The onboarding page shows an error when
its 4s `GET /api/mikrotiks/:id` poll starts 404ing after a reap.

## Performance

`GET /api/client/system` is the client-scoped twin of `GET /api/director/system`
— both reuse `system_snapshot()` (host CPU/memory/disk/DB/API/uplink + persisted
`isp_system_health_events` drops), but the client version swaps the global
`active_session_summary` for `client_session_summary` (that account's sign-ins +
its live PPPoE subscribers only — never the staff `people` list). The
`/account/settings` page (`AccountSettingsPage.tsx`) polls it every 8s and reads
each router's `/api/mikrotiks/:id/live` in a stalest-first round-robin (~25s/device,
3 in flight, paused while the tab is hidden) plus `/health?range=days` for the
7-day downtime bars. The card also derives live throughput from consecutive
`usage` WAN counters and renders `live.health.trend` (last-hour status cells) —
no extra endpoint needed for either. Shared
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
subject, detail, outcome, employee, client)` — it feeds `GET
/api/communications/status`. The optional `employee`/`client` kwargs snapshot
who the message concerned (the staff member the ticket/subscriber is
allocated to and the customer it was about) into same-named columns — the
status page shows them as the Employee and Client columns. Staff SMS fill
`employee` from the recipient employee and `client` from `values["client"]`;
client SMS fill `client` from the subscriber/ticket contact and `employee`
from `pppoe_subscribers.staff_id` (joined into `_subscriber_billing_row`) or
the ticket's `assigned_to`. Resends carry the stored pair forward. The
company status page (`/company-settings/communications`, endpoint
`GET /api/employee/company/communications/status`) shows the company gateways
plus every dispatch logged with `source='company'`. Every send funnels
through `api.send_sms`/`send_whatsapp`/`send_email`, which refuse
(`ok:False`, ledger row) when the `load_active_channel` row is missing,
incomplete, or `details.enabled=false` — a channel that is not configured
and active never delivers; `test_communications.py` locks the gate.
Compose on the status page (`ComposeMessageDialog`) posts
`POST /api/notifications/message` — `scheduledAt` stores an
`isp_scheduled_messages` row (validated fields + channel gate at schedule
time) instead of sending; `deliver_scheduled_messages` runs inside
`radius_sweep_loop`, claims `pending` rows due (→ `sending`), and sends via
`deliver_client_message`, the shared resolver/deliverer extracted from
`send_client_message`. Cancel a pending send with
`POST /api/notifications/message/cancel`; pending rows ride
`communication_status` as `scheduled`.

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

## Paybill auto-credit (C2B)

Manual Lipa na M-Pesa payments auto-renew a PPPoE line when the account
number **exactly** matches a `pppoe_username` (prefixes never credit — a
typo that uniquely prefixes another username parks in suspense with a
"did you mean" hint from `diagnose_*_ref`). Two parallel flows:

- **Pooled** (`gateway_mode='company_gateway'`, always on): Safaricom posts
  to `/api/daraja/<callback_secret>/c2b/confirmation` →
  `gateway_callbacks.process_c2b_confirmation` →
  `gateway_store.resolve_c2b_subscriber` → `record_c2b_matched` writes the
  `gateway_payments` row + a `collection` entry on the ISP's
  `gateway_ledger_entries` (settlement pays it out later) → `pppoe_store.renew`.
  Anything un-creditable lands as `status='unmatched'` suspense (attributed
  to the client/subscriber when known) + a company `unmatched_payment`
  notice.
- **Own shortcode** (`isp_payout_settings.c2b_enabled`, off by default —
  any gateway mode may arm it, incl. pooled): the ISP saves its own Daraja
  creds (account type must be `paybill`), enables "Manual Paybill
  recognition" on `/account/settings/isp-payments`, then "Register C2B
  URLs" pushes `/api/daraja/isp/<c2b_secret>/c2b/{validation,confirmation}`
  to Daraja via `isp_c2b.register`. `isp_c2b.process_confirmation` renews
  and records on `isp_c2b_payments` (`confirmed`/`unmatched`/`credit_failed`)
  — this money never touches the pool ledger. Unmatched + credit failures
  send client-scoped `gateway_notifications`; `credit_failed` means matched
  but renew threw — re-run manually.
  The same secret also gates a per-ISP STK result endpoint
  `/api/daraja/isp/<c2b_secret>/stk` (`isp_c2b.process_stk`, scoped by
  checkout ownership then `record_daraja_callback`) — `sync_stk_url` writes
  it onto `isp_payment_settings.callback_url` at enable, re-save, and
  registration, so own-Daraja prompts need no `ISP_DARAJA_CALLBACK_TOKEN`.

Guards on both paths: `BusinessShortCode` must equal the configured
shortcode; `pppoe_service.whole_days_purchased` floors the days (an amount
below one day's cost → suspense, so micro-payments can't ceiling-round
into free service); duplicate receipts dedupe on the unique key and a
repeat receipt with **different** amount/ref raises a "Conflicting M-Pesa
receipt" notice (dedup-poisoning tripwire). The own-shortcode secret is
looked up by `c2b_secret_key` (sha256 index) then verified constant-time —
it lives inside the registered URLs, so `public_payment` masks
`confirmationUrl`/`validationUrl`/`callbackUrl` for non-owner sessions
(`owner_session_view` = not `session_opened_by`/`session_staff_id`;
`require_owner_client` rejects both staff sign-ins and director-entered
sessions). C2B validation is ack-only by default — the confirmation
decides crediting. Set `ISP_C2B_STRICT_VALIDATION=1` to reject unresolved
refs at validation instead: verdicts come from
`gateway_callbacks.validate_c2b` / `isp_c2b.validation_verdict`
(shortcode + exact-match), and `*_register` then sends Daraja
`ResponseType=Cancelled` so the verdict is honoured (typos get declined
instead of parking as paid suspense).

Ops affordances on top of the guards:

- **Auto-credit ceiling**: a payment buying more than
  `pppoe_service.MAX_AUTO_CREDIT_CYCLES` (12) cycles parks in suspense —
  a misplaced decimal can't credit years unattended.
- **Payer SMS**: parked payments text the paying MSISDN
  (`_notify_payer`/`_payer_alert`) on the attributable client's channel.
- **Suspense auto-retry**: `gateway_sweep_loop` also runs
  `gateway_callbacks.retry_unmatched_c2b` + `isp_c2b.retry_unmatched`
  every pass — a never-matched ref (no subscriber attached) re-resolves
  and auto-credits once the subscriber exists (30-day lookback);
  `gateway_store.credit_unmatched_c2b` promotes the pooled row to a
  confirmed collection + ledger entry without re-inserting.
- **Manual credit retry**: pooled renew failures track
  `gateway_payments.credit_status` ('ok'/'failed'); a director replays
  via `POST /api/employee/company/gateway/payments/retry-credit`
  (`gateway_callbacks.retry_payment_credit`, retry link on the payments
  tab). Own-shortcode `credit_failed` rows replay via
  `POST /api/payments/c2b/retry` (`isp_c2b.retry_credit`, Retry button on
  the payments page).
- **Secret rotation**: `POST /api/payments/c2b/rotate-secret`
  (`isp_c2b.rotate_secret`) replaces the callback secret — old URLs die
  instantly, `c2b_register_ok` clears so health shows re-registration is
  needed, and the synced `callback_url` re-points.
- **Event audit**: isp-path callbacks log into `gateway_callback_events`
  as `isp/<endpoint>` (same dedupe + processed/failed marking as the
  company path).

## Payout settings gate

The password gates on `/account/settings/isp-payments` ("Company gateway"
card) and `/billings/gateway/settings` are the shared two-step
`SettingsVerificationGate` (`frontend/src/components/auth/`): password →
6-digit code → unlock. `POST /api/gateway/settings` with only `{password}`
verifies the password then calls `issue_settings_verification`, which stages
a salted sha256 row in `isp_settings_verifications` (10 min TTL, 5 attempts,
45 s resend cooldown, 8 codes/hour cap) and sends the code via
`pppoe_notify.send_client_email`/`send_client_sms` to the `isp_clients`
email/phone — returns `{verificationRequired, delivery.sent[]}` with masked
destinations. `{password, code}` consumes the code
(`consume_settings_verification`) and falls through to `save_isp_settings`
(empty fields → "unchanged", which is the unlock). Real saves
(`{password, ...fields}`) still need the password AND a consumed code within
`SETTINGS_UNLOCK_MINUTES` (30 min) — `settings_verified_recently` — so a
stolen password alone cannot move payout settings.

The `gateway_mode` switch (`company_gateway` ↔ `own_daraja`, a plain
`{gatewayMode}` field on `POST /api/gateway/settings`) is offered on both
pages — the "Company gateway" card on `/account/settings/isp-payments` and
the "How you collect" section on `/billings/gateway/settings`. Opting in
runs `GET /api/gateway/settings/check` (`gateway_precheck`) first and only
saves `company_gateway` when every check passes; opting out saves
`own_daraja` directly with no preflight.

## Hotspot receipt & adverts

`/thank-you?purchase=<id>` (`portal_server.thankyou_hotspot_page`) is the paid
hotspot receipt — ordered vouchers → partner adverts (`adverts_html`: icon +
name-caption cards grouped per `category` into labelled horizontal `.advgroup`
rows; `category` is a free-text column on both `isp_client_adverts` and
`company_adverts`, `''` renders unlabelled first) → `thanks_html` appreciation
(`client_company`: saved
company name, owner-name fallback). The page never navigates or self-closes:
the paid screen on the shop page fires the grant itself — `paid()` arms a
background `POST /hotspot/connect` (`bgconnect`) ~2s after the receipt is on
screen, and `connect=1` on `/thank-you` arms `connect_script`, which waits
`HOTSPOT_CONNECT_DELAY` then POSTs `/hotspot/connect` (or `/hotspot/redeem`
with a voucher code) — the endpoint is idempotent, so the second caller just
gets `connected` back. A partner tap while still captive runs the connect
first (`advgo`) then opens the site; the OS may still dismiss the captive
window once the grant lands — the `Receipt:` link in the payment SMS
reopens the same page in a normal browser. The `paymentReceived` SMS
(`hotspot_payment_sms_text`) is sectioned payment line → vouchers →
`{receipt}` → `{partners}` → `{thanks}`; those three are pre-composed
fragments that resolve empty and collapse the blank runs, and the safety
append still forces every voucher code into custom templates. Placeholders +
default mirror in `notificationMessages.ts` (hotspot `paymentReceived`).
