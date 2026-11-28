# ISP CENTRIC

## Running

`python database/api.py` starts everything in one process: the JSON API on
`ISP_API_PORT` (default 8765), the built React app from `frontend/dist`
(`ISP_WEB_ROOT` overrides), the embedded RADIUS listeners, the captive portal,
and the WireGuard management tunnel. On a fresh machine it also creates the
`ISP-DB` database and tables; run `python database/seed.py` once to add the
demo accounts. Configuration lives in `.env` (see `.env.example`) or real
environment variables. To deploy on another machine, follow
[DEPLOYMENT.md](DEPLOYMENT.md).

## PPPoE and RADIUS

PPPoE subscribers are stored in this application's database. Authentication rows are written to the RADIUS SQL tables in the same database: `radcheck`, `radreply`, `radusergroup`, `radgroupreply`, `radacct`, and `nas`.

The API embeds its own RADIUS server (`database/radius_server.py`). When `api.py` starts it binds UDP 1812 (authentication: PAP, CHAP, MS-CHAPv1, MS-CHAPv2) and UDP 1813 (accounting into `radacct`) on all interfaces, so routers at the WireGuard tunnel address `10.88.0.1` are answered directly — no external FreeRADIUS install is required. If the ports are already taken (for example by a real FreeRADIUS pointed at the same tables), the embedded listener logs `bind-failed` and steps aside. Allow inbound UDP 1812 and 1813 to `python.exe` in Windows Firewall.

Point every MikroTik at that RADIUS server. On the router:

```
/radius add address=<radius-host> secret=<secret> service=ppp
/radius incoming set accept=yes
/ppp aaa set use-radius=yes accounting=yes interim-update=5m
```

The first time a client is registered on a router, the registration response includes the shared secret once. The same value is stored sealed in `isp_radius_nas` for this app's own use, while `nas.secret` holds the plaintext secret the RADIUS server needs to verify requests — restrict the database user accordingly.

Every subscriber keeps working credentials, so each account can dial. Subscribers inside an active subscription land in the `pppoe-subscribed` address list with the package `Mikrotik-Rate-Limit`. A package with **Speed burst** enabled carries MikroTik burst parameters instead of a flat cap — `u/d 2u/2d u/d t/t` — so the client can run at double speed while its rolling average stays under the package rate for the configured window (default 8 s); the same string drives hotspot profiles. Blocked accounts are split by reason at a 64k/64k cap: `suspended` lands in `pppoe-suspended` (paused notice), while pending, expired, disconnected, and cancelled accounts land in `pppoe-expired` (recharge portal). Both lists are dropped in the forward chain instead of being deleted.

### Captive portal

The API also runs a walled-garden portal (`database/portal_server.py`) on `ISP_PORTAL_PORT` (default 8790, all interfaces — `ISP_PORTAL_HOST` overrides). The router dst-nats TCP/80 from `pppoe-suspended` and `pppoe-expired` to `10.88.0.1:8790` and lets the two lists reach that host in the forward chain; everything else stays blocked. Suspended visitors see a paused notice; everyone else sees a pay page that auto-identifies them through `radacct`, offers an M-Pesa STK prompt (Daraja creds from ISP payment settings) plus Paybill/Till instructions, and polls `stkpushquery` — an approved payment calls the normal `renew` path, so the session drops and re-authenticates into `pppoe-subscribed` on its own. Because only plain HTTP can be intercepted, HTTPS browsing shows a connection error while blocked; phones and laptops still surface the portal through the OS captive-network check. Allow inbound TCP 8790 to `python.exe` in Windows Firewall.

Active sessions carry no `Session-Timeout`; the five-minute PPPoE sweep disconnects a session when its subscription expires, so a renewal made while online never cuts the client at the old expiry. `Session-Timeout` makes a restricted session re-authenticate every 15 minutes, so status changes apply without waiting for the client to hang up. A disconnect request is also sent to UDP 3799 when a session should drop. If the router does not answer, the account change is still saved and the attempt is reported as queued. Re-authentication never sends a disconnect: a stale radacct row is closed in place instead, so a surfing session can only be ended by expiry, an explicit suspend/disconnect/terminate action, or the router itself.

The API runs the activation and expiry sweep for every client every five minutes (`ISP_PPPOE_SWEEP_SECONDS`). `POST /api/pppoe/jobs` and opening the PPPoE client list run the same check for the signed-in ISP account.

### Wholesale links

A PPPoE package marked **Business dedicated** (`link_kind = 'wholesale'` on `isp_packages`/`company_packages`) is a reseller tier: subscribers registered against it become wholesale links — a handoff to a downstream ISP that bills its own customers elsewhere — labelled and listed under `?kind=wholesale`. A **routed prefix** (`routed_prefix`, unique system-wide, IPv4 /8–/30) is delivered to the NAS as `Framed-Route` via the link's static framed IP, so the downstream network gets a real routed block instead of hiding behind NAT. The prefix must not overlap any other routed prefix, the shared client pool `10.10.0.0/24`, the portal netmap space `10.89.0.0/16`, the management tunnel, or the router's own framed pool; it also requires a static IP as its gateway, and is only accepted on business packages. `Framed-Route` is only sent while the subscription can surf — a restricted session gets no route, so the whole downstream network loses its return path on the next re-auth (suspended or expired), and a `list:prefix` `Mikrotik-Address-List` entry additionally parks the block in the same blocked list while the session lasts. Upgrading or renewing onto a retail package drops the routed block; deleting the client or moving it to another MikroTik releases the prefix for reuse; editing the prefix sends a disconnect so the route installs on redial. The captive portal's offer list prefers packages matching the subscriber's own tier, so resellers renew onto business packages.

### Hotspot pay page

The same portal also serves pay-per-use hotspot guests. A RouterOS hotspot runs on ports configured for `hotspot` use, and on the PPPoE customer port whenever enforcement is off (plain DHCP — the `dhcp-portal` server). Its login page is fetched from the portal (`/hotspot-page/login.html` into the `isp-portal` directory) and simply bounces the guest to `http://10.88.0.1:8790/hotspot`, so the walled garden only needs the portal host, plus a `srcnat` masquerade (`isp-centric-portal-nat`) toward it — blocked PPPoE lists skip that masquerade (`isp-centric-portal-nat-skip`) so the recharge page can still identify them by IP. Every router uses the same client range, so that skip is a `netmap` into the router's own block: router `10.88.0.N` maps client `10.10.0.H` to `10.89.N.H`, the portal looks up the session by NAS `10.88.0.N` and host `H`, and each WireGuard peer's `AllowedIPs` is only its tunnel address plus its `10.89.N.0/24`.

On `/hotspot` the guest picks a package whose `service_type` is `hotspot` and pays by STK push. The purchase lands in `hotspot_purchases`; `stkpushquery` polling decides the outcome, and an approved payment creates a hotspot user (`hs-…`, `limit-uptime` from the package validity, `shared-users` from simultaneous devices) and logs the waiting device in through `/ip/hotspot/active/login`. Extra devices on a shared bundle sign in to the hotspot page with the shown username and password.
