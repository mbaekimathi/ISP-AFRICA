"""PPPoE client SMS for expiry (before/after) and STK payment-link backup."""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import gateway_store


NOTIFY_SUBJECTS = {
    "accountCreated": "Account created",
    "accountActivated": "Account activated",
    "ticketReceived": "Ticket received",
    "technicianAssigned": "Technician assigned",
    "ticketResolved": "Ticket resolved",
    "ticketFailed": "Ticket closed",
    "subscriptionEnding": "Subscription ending",
    "subscriptionExpired": "Subscription expired",
    "stkPushed": "Payment prompt",
    "paymentReceived": "Payment received",
    "accessAdjusted": "Access adjusted",
    "voucherActivated": "Voucher activated",
    "sessionEnding": "Session ending",
    "sessionExpired": "Session expired",
    "maintenance": "Maintenance",
    "employeeWelcome": "Welcome aboard",
    "ticketAssigned": "Ticket assigned",
    "ticketUpdated": "Ticket update",
    "clientOnline": "Client online",
    "clientCannotSurf": "Client cannot surf",
    "clientExpired": "Client expired",
}


SUBSCRIBER_STATUS_EVENTS = {
    "active": "clientOnline",
    "expired": "clientExpired",
    "suspended": "clientCannotSurf",
    "disconnected": "clientCannotSurf",
    "cancelled": "clientCannotSurf",
}


def ensure_pay_token(cursor, subscriber_id):
    """Stable public token used in SMS payment links."""
    import secrets

    cursor.execute("SELECT pay_token FROM pppoe_subscribers WHERE id = %s", (subscriber_id,))
    row = cursor.fetchone() or {}
    token = str(row.get("pay_token") or "").strip()
    if token:
        return token
    token = secrets.token_urlsafe(18)[:24]
    cursor.execute(
        "UPDATE pppoe_subscribers SET pay_token = %s WHERE id = %s AND (pay_token IS NULL OR pay_token = '')",
        (token, subscriber_id),
    )
    if cursor.rowcount == 0:
        cursor.execute("SELECT pay_token FROM pppoe_subscribers WHERE id = %s", (subscriber_id,))
        token = str((cursor.fetchone() or {}).get("pay_token") or token).strip()
    return token


def payment_link(cursor, subscriber_id):
    """Absolute public pay URL, or empty when the public base is unknown."""
    base = gateway_store.public_base(cursor)
    if not base:
        return ""
    token = ensure_pay_token(cursor, subscriber_id)
    return f"{base}/api/public/pay/{token}" if token else ""


def client_pref_enabled(cursor, client_id, key):
    import api as api_mod

    cursor.execute("SELECT * FROM isp_client_notification_settings WHERE client_id = %s", (client_id,))
    prefs = api_mod.public_notification_settings(cursor.fetchone(), api_mod.ISP_CLIENT_NOTIFICATION_TOGGLES)
    return bool(prefs.get(key, True))


def resolve_client_message(cursor, client_id, key):
    import api as api_mod

    return api_mod.resolve_notification_message(
        cursor,
        api_mod.ISP_CLIENT_NOTIFICATION_DEFAULT_MESSAGES,
        key,
        client_id=client_id,
        audience="client",
    )


def employee_pref_enabled(cursor, client_id, role, key):
    """Per-role staff SMS switch — a staff member without a role row gets the
    defaults (all on), so an unassigned role never silences alerts."""
    import api as api_mod

    cursor.execute(
        "SELECT * FROM isp_employee_notification_settings WHERE client_id = %s AND role = %s",
        (client_id, role or ""),
    )
    prefs = api_mod.public_notification_settings(cursor.fetchone(), api_mod.ISP_EMPLOYEE_NOTIFICATION_TOGGLES)
    return bool(prefs.get(key, True))


def resolve_employee_message(cursor, client_id, key):
    import api as api_mod

    return api_mod.resolve_notification_message(
        cursor,
        api_mod.ISP_EMPLOYEE_NOTIFICATION_DEFAULT_MESSAGES,
        key,
        client_id=client_id,
        audience="employee",
    )


def notify_staff(cursor, client_id, staff_id, event_key, values=None, client="", ref=""):
    """SMS one ISP employee about a staff notification event — skips and
    failures land in the dispatch ledger just like client SMS."""
    subject = NOTIFY_SUBJECTS.get(event_key, "Staff notification")
    if not client_id or not staff_id:
        return False
    try:
        cursor.execute(
            """SELECT first_name, last_name, phone, status, role
               FROM isp_client_employees WHERE id = %s AND client_id = %s""",
            (staff_id, client_id),
        )
        staff = cursor.fetchone() or {}
    except Exception as error:
        print(f"event=staff-sms event={event_key} staff={staff_id} error={error}", flush=True)
        return False
    phone = str(staff.get("phone") or "").strip()
    if not phone or str(staff.get("status") or "") != "active":
        return False
    name = f"{staff.get('first_name') or ''} {staff.get('last_name') or ''}".strip() or "there"
    client = str(client or (values or {}).get("client") or "")
    try:
        if not employee_pref_enabled(cursor, client_id, staff.get("role"), event_key):
            _dispatch_skip(
                cursor, client_id, phone, subject,
                f"The {event_key} SMS was skipped — the notification is turned off in settings.",
                employee=name, client=client, ref=ref,
            )
            return False
        import api as api_mod

        template = resolve_employee_message(cursor, client_id, event_key)
        if not template:
            _dispatch_skip(
                cursor, client_id, phone, subject, "No notification message is configured.",
                employee=name, client=client, ref=ref,
            )
            return False
        message = api_mod.fill_notification_message(template, {**(values or {}), "name": name}).strip()
        if not message:
            return False
        result = send_client_sms(
            cursor, client_id, phone, message, subject=subject, employee=name, client=client, ref=ref
        )
        return bool(result.get("ok"))
    except Exception as error:
        print(f"event=staff-sms event={event_key} staff={staff_id} error={error}", flush=True)
        _dispatch_skip(
            cursor, client_id, phone, subject, str(error)[:400] or "The SMS could not be prepared.",
            employee=name, client=client, ref=ref,
        )
        return False


def ticket_sms_values(row):
    """Shared placeholders for ticket SMS — {ticket}/{client} plus the
    client's phone, location, scheduled visit, and what the job is about, so
    a single text equips the reader without opening the portal."""
    fault = str(row.get("kind") or "") == "fault"
    if fault:
        client = str(row.get("fault_client") or "").strip()
    else:
        client = f"{row.get('first_name') or ''} {row.get('last_name') or ''}".strip()
    phone = str(row.get("phone") or "").strip()
    location = ", ".join(
        part
        for part in (
            str(row.get("building_name") or "").strip(),
            str(row.get("house_number") or "").strip(),
        )
        if part
    )
    package = str(row.get("package_name") or "").strip()
    if fault:
        request = str(row.get("fault_details") or "").strip() or "reported fault"
    else:
        request = f"new installation — {package}" if package else "new installation"
    visit = row.get("scheduled_date")
    date_text = visit.strftime("%d %b %Y") if hasattr(visit, "strftime") else str(visit or "").strip()
    parts = []
    if phone:
        parts.append(f"Phone: {phone}")
    if location:
        parts.append(f"Location: {location}")
    parts.append(f"Request: {request}")
    if date_text:
        parts.append(f"Visit: {date_text}")
    return {
        "ticket": "fault ticket" if fault else "onboarding ticket",
        "client": client or "a client",
        "phone": phone,
        "location": location,
        "package": package,
        "request": request,
        "date": date_text,
        "visit": f"Visit: {date_text}. " if date_text else "",
        "details": ". ".join(parts) + ".",
    }


def notify_ticket_staff(cursor, row, event_key, actor_id=None, extra=None, skip=None):
    """SMS the staff a ticket touches — its filer (staff_id) and the assigned
    worker (assigned_to) — except the person who made this change and anyone
    already covered by another event."""
    client_id = str(row.get("client_id") or "")
    targets = {str(row.get("staff_id") or ""), str(row.get("assigned_to") or "")} - {""}
    if actor_id:
        targets.discard(str(actor_id))
    targets -= {str(item) for item in (skip or ())}
    values = {**ticket_sms_values(row), **(extra or {})}
    sent = False
    for staff_id in targets:
        try:
            sent = notify_staff(
                cursor, client_id, staff_id, event_key, values, ref=str(row.get("id") or "")
            ) or sent
        except Exception as error:
            print(
                f"event=staff-sms event={event_key} ticket={row.get('id')} staff={staff_id} error={error}",
                flush=True,
            )
    return sent


def notify_ticket_status(cursor, row, status_text, actor_id=None, skip=None):
    return notify_ticket_staff(
        cursor, row, "ticketUpdated", actor_id=actor_id, extra={"status": status_text}, skip=skip
    )


def notify_subscriber_transition(cursor, client_id, subscriber_id, new_status, old_status=None, ref=""):
    """Tell the staff member who brought a client in when that client's surf
    state flips — online, expired, or cut off."""
    if not new_status or new_status == old_status:
        return False
    event_key = SUBSCRIBER_STATUS_EVENTS.get(str(new_status))
    if not event_key:
        return False
    return notify_subscriber_staff(cursor, client_id, subscriber_id, event_key, ref=ref)


def notify_subscriber_staff(cursor, client_id, subscriber_id, event_key, ref=""):
    """SMS the staff member recorded on the subscriber (staff_id)."""
    subject = NOTIFY_SUBJECTS.get(event_key, "Staff notification")
    try:
        row = _subscriber_billing_row(cursor, subscriber_id)
    except Exception as error:
        _lookup_failure(cursor, subscriber_id, subject, error, ref=ref)
        return False
    if not row or str(row.get("client_id") or "") != str(client_id):
        return False
    staff_id = str(row.get("staff_id") or "").strip()
    if not staff_id:
        return False
    try:
        values = subscriber_message_values(cursor, row)
    except Exception:
        values = {
            "name": f"{row.get('first_name') or ''} {row.get('last_name') or ''}".strip() or "a client",
            "package": str(row.get("package_name") or "internet package").strip(),
        }
    values["client"] = values.get("name") or "a client"
    values["status"] = str(row.get("status") or "").replace("_", " ")
    contact = values["client"]
    if values.get("phone"):
        contact = f"{contact} — {values['phone']}"
    values["contact"] = contact
    return notify_staff(cursor, client_id, staff_id, event_key, values, ref=ref)


def _unsealed_password(row):
    """Plain PPPoE password from the sealed column; '' when it cannot be read."""
    sealed = str(row.get("password_sealed") or "").strip()
    if not sealed:
        return ""
    try:
        import routeros_api

        return routeros_api.open_password(sealed)
    except Exception:
        return ""


def _speed_text(row):
    """"10Mbps" style label from the package's download rate (upload fallback)."""
    for field in ("download_mbps", "upload_mbps"):
        try:
            mbps = int(row.get(field) or 0)
        except (TypeError, ValueError):
            mbps = 0
        if mbps > 0:
            return f"{mbps}Mbps"
    return ""


def subscriber_message_values(cursor, row, extra=None):
    link = payment_link(cursor, row["id"])
    name = f"{row.get('first_name') or ''} {row.get('last_name') or ''}".strip() or "customer"
    package = str(row.get("package_name") or row.get("package") or "internet package").strip()
    expiry = row.get("expiry_date")
    if hasattr(expiry, "strftime"):
        expiry_text = expiry.strftime("%d %b %Y")
    else:
        expiry_text = str(expiry or "").strip() or "soon"
    location = ", ".join(
        part
        for part in (
            str(row.get("building_name") or "").strip(),
            str(row.get("house_number") or "").strip(),
        )
        if part
    )
    amount = row.get("amount")
    if amount is None:
        amount = row.get("price") or row.get("package_price") or ""
    try:
        amount_text = format(Decimal(amount or 0), ".2f")
    except Exception:
        amount_text = str(amount or "").strip() or "0.00"
    values = {
        "name": name,
        "package": package,
        "expiry": expiry_text,
        "amount": amount_text,
        "phone": str(row.get("phone") or "").strip(),
        "link": link or "your provider",
        "username": str(row.get("pppoe_username") or "").strip(),
        "password": _unsealed_password(row),
        "speed": _speed_text(row),
        "router": str(row.get("router_name") or "").strip() or "your router",
        "ssid": str(row.get("wifi_ssid") or "").strip(),
        "wifiPassword": str(row.get("wifi_password") or "").strip(),
        "location": location,
        "where": f" at {location}" if location else "",
    }
    if extra:
        values.update(extra)
    return values


def send_client_sms(
    cursor, client_id, phone, message,
    subject="Client notification", employee="", client="", ref="",
):
    import api as api_mod

    mode, sms = api_mod.load_active_sms(cursor, client_id)
    if not sms:
        result = {"ok": False, "reason": "No SMS gateway is configured."}
    else:
        details = api_mod.communication_details(sms.get("details"))
        if details.get("enabled") is False:
            result = {"ok": False, "reason": "The SMS channel is turned off."}
        else:
            result = api_mod.send_sms(sms, phone, message)
    api_mod.log_communication_dispatch(
        cursor, client_id, "sms", mode, phone, subject, message, result,
        employee=employee, client=client, ref=ref,
    )
    return result


def send_client_whatsapp(
    cursor, client_id, phone, message,
    subject="Client notification", employee="", client="", ref="",
):
    import api as api_mod

    mode, whatsapp = api_mod.load_active_channel(cursor, client_id, "whatsapp")
    if not whatsapp:
        result = {"ok": False, "reason": "No WhatsApp gateway is configured."}
    else:
        result = api_mod.send_whatsapp(whatsapp, phone, message)
    api_mod.log_communication_dispatch(
        cursor, client_id, "whatsapp", mode, phone, subject, message, result,
        employee=employee, client=client, ref=ref,
    )
    return result


def send_client_email(
    cursor, client_id, address, subject, text_body, html_body="",
    employee="", client="", ref="",
):
    import api as api_mod

    mode, mail = api_mod.load_active_channel(cursor, client_id, "email")
    if not mail:
        result = {"ok": False, "reason": "No email gateway is configured."}
    else:
        result = api_mod.send_email(mail, address, subject, text_body, html_body)
    api_mod.log_communication_dispatch(
        cursor, client_id, "email", mode, address, subject, text_body, result,
        employee=employee, client=client, ref=ref,
    )
    return result


def _welcome_email_html(message, link):
    import html as html_lib

    safe_message = html_lib.escape(message)
    button = ""
    if link:
        safe_link = html_lib.escape(link, quote=True)
        button = (
            f'<p><a href="{safe_link}" style="display:inline-block;padding:12px 18px;'
            'background:#5b21b6;color:#fff;border-radius:10px;text-decoration:none;'
            'font-weight:600">Open the staff portal</a></p>'
        )
    return (
        '<!doctype html><html><body style="font-family:Segoe UI,Arial,sans-serif;'
        f'line-height:1.5;color:#0f172a"><p>{safe_message}</p>{button}</body></html>'
    )


def notify_employee_welcome(cursor, client_id, staff, password, link):
    """Welcome a newly registered ISP employee on every channel — SMS and
    WhatsApp to their phone, email to their address — with their sign-in
    details. It runs at registration (active or pending) because the
    password is only readable before it is hashed."""
    subject = NOTIFY_SUBJECTS.get("employeeWelcome", "Welcome aboard")
    if not client_id or not staff:
        return False
    try:
        role = str(staff.get("role") or "").strip()
        phone = str(staff.get("phone") or "").strip()
        email = str(staff.get("email") or "").strip()
        if not employee_pref_enabled(cursor, client_id, role, "employeeWelcome"):
            _dispatch_skip(
                cursor, client_id, phone, subject,
                "The employeeWelcome notification is turned off in settings.",
            )
            return False
        import api as api_mod

        template = resolve_employee_message(cursor, client_id, "employeeWelcome")
        if not template:
            _dispatch_skip(
                cursor, client_id, phone, subject, "No notification message is configured."
            )
            return False
        cursor.execute(
            "SELECT company_name FROM isp_company_settings WHERE client_id = %s",
            (client_id,),
        )
        company = str((cursor.fetchone() or {}).get("company_name") or "").strip()
        if not company:
            cursor.execute(
                "SELECT first_name, last_name FROM isp_clients WHERE id = %s",
                (client_id,),
            )
            owner = cursor.fetchone() or {}
            company = (
                f"{owner.get('first_name') or ''} {owner.get('last_name') or ''}".strip()
                or "the team"
            )
        pending = str(staff.get("status") or "") != "active"
        values = {
            "name": f"{staff.get('first_name') or ''} {staff.get('last_name') or ''}".strip()
            or "there",
            "company": company,
            "role": api_mod.CLIENT_STAFF_ROLE_LABELS.get(role) or "a team member",
            "loginCode": str(staff.get("login_code") or ""),
            "password": str(password or ""),
            "link": link or "the client sign-in page",
            "approval": " Sign-in opens once your account is approved." if pending else "",
        }
        message = api_mod.fill_notification_message(template, values).strip()
        if not message:
            return False
        sent = False
        employee = values["name"]
        if phone:
            result = send_client_sms(cursor, client_id, phone, message, subject=subject, employee=employee)
            sent = bool(result.get("ok")) or sent
            result = send_client_whatsapp(cursor, client_id, phone, message, subject=subject, employee=employee)
            sent = bool(result.get("ok")) or sent
        if email:
            result = send_client_email(
                cursor, client_id, email, subject, message,
                _welcome_email_html(message, link), employee=employee,
            )
            sent = bool(result.get("ok")) or sent
        return sent
    except Exception as error:
        print(f"event=staff-welcome staff={staff.get('id')} error={error}", flush=True)
        _dispatch_skip(
            cursor, client_id, str(staff.get("phone") or ""), subject,
            str(error)[:400] or "The welcome could not be prepared.",
            employee=f"{staff.get('first_name') or ''} {staff.get('last_name') or ''}".strip(),
        )
        return False


def _dispatch_skip(cursor, client_id, phone, subject, reason, employee="", client="", ref=""):
    """Record a blocked client SMS in the dispatch ledger so it is visible on
    the communications status page instead of vanishing silently."""
    import api as api_mod

    if not client_id:
        return
    try:
        mode, _sms = api_mod.load_active_sms(cursor, client_id)
    except Exception:
        mode = "own"
    api_mod.log_communication_dispatch(
        cursor, client_id, "sms", mode, phone, subject, "", {"ok": False, "reason": reason},
        employee=employee, client=client, ref=ref,
    )


def _lookup_failure(cursor, subscriber_id, subject, error, ref=""):
    """Dispatch a ledger row for a notify that died reading the subscriber —
    e.g. a schema the running code does not match."""
    print(f"event=client-sms sub={subscriber_id} error={error}", flush=True)
    try:
        cursor.execute(
            "SELECT client_id, phone, first_name, last_name FROM pppoe_subscribers WHERE id = %s",
            (subscriber_id,),
        )
        row = cursor.fetchone() or {}
        _dispatch_skip(
            cursor, row.get("client_id") or "", row.get("phone") or "", subject,
            str(error)[:400] or "The SMS could not be prepared.",
            client=f"{row.get('first_name') or ''} {row.get('last_name') or ''}".strip(),
            ref=ref,
        )
    except Exception:
        pass


def subscriber_message(cursor, row, event_key, extra=None):
    """(message, reason) — message '' with a human reason when suppressed."""
    client_id = str(row.get("client_id") or "")
    if not client_id or not client_pref_enabled(cursor, client_id, event_key):
        return "", "the notification is turned off in settings"
    import api as api_mod

    template = resolve_client_message(cursor, client_id, event_key)
    if not template:
        return "", "no notification message is configured"
    message = api_mod.fill_notification_message(template, subscriber_message_values(cursor, row, extra)).strip()
    return message, "the message rendered empty"


def append_pppoe_details(message, row):
    """Tack the client's PPPoE credentials and package speed onto account
    messages that didn't already place them — ISPs can position them via
    {username}/{password}/{speed}."""
    username = str(row.get("pppoe_username") or "").strip()
    if not username or username in message:
        return message
    parts = [f"PPPoE username: {username}"]
    password = _unsealed_password(row)
    if password:
        parts.append(f"password: {password}")
    speed = _speed_text(row)
    if speed:
        parts.append(f"speed: {speed}")
    return f"{message} {' '.join(parts)}".strip()


def append_wifi_details(message, row):
    """Tack the client's WiFi credentials onto account messages that didn't
    already place them — ISPs can position them via {ssid}/{wifiPassword}."""
    ssid = str(row.get("wifi_ssid") or "").strip()
    if not ssid or ssid in message:
        return message
    password = str(row.get("wifi_password") or "").strip()
    suffix = f"WiFi name: {ssid}" + (f" Password: {password}" if password else "")
    return f"{message} {suffix}".strip()


def _row_names(row):
    """(employee, client) display names for the dispatch ledger — the staff
    member the subscriber is linked to and the subscriber themselves."""
    employee = f"{row.get('staff_first_name') or ''} {row.get('staff_last_name') or ''}".strip()
    client = f"{row.get('first_name') or ''} {row.get('last_name') or ''}".strip()
    return employee, client


def notify_subscriber(cursor, row, event_key, extra=None, ref=""):
    """Send one client-notification SMS; skips and failures are dispatched to
    the ledger with a reason so they are visible on the status page."""
    client_id = str(row.get("client_id") or "")
    phone = str(row.get("phone") or "").strip()
    subject = NOTIFY_SUBJECTS.get(event_key, "Client notification")
    if not client_id or not phone:
        return False
    employee, client = _row_names(row)
    try:
        message, reason = subscriber_message(cursor, row, event_key, extra)
        if not message:
            _dispatch_skip(
                cursor, client_id, phone, subject, f"The {event_key} SMS was skipped — {reason}.",
                employee=employee, client=client, ref=ref,
            )
            return False
        if event_key in ("accountCreated", "accountActivated"):
            message = append_pppoe_details(message, row)
            message = append_wifi_details(message, row)
        result = send_client_sms(
            cursor, client_id, phone, message, subject=subject, employee=employee, client=client, ref=ref
        )
        return bool(result.get("ok"))
    except Exception as error:
        print(f"event=client-sms event={event_key} sub={row.get('id')} error={error}", flush=True)
        _dispatch_skip(
            cursor, client_id, phone, subject, str(error)[:400] or "The SMS could not be prepared.",
            employee=employee, client=client, ref=ref,
        )
        return False


def notify_stk_pushed(cursor, row, amount):
    """Backup SMS with a payment link whenever an STK prompt is started."""
    import api as api_mod

    client_id = str(row.get("client_id") or "")
    phone = str(row.get("phone") or "").strip()
    if not client_id or not phone:
        return False
    employee, client = _row_names(row)
    extra = {"amount": format(Decimal(amount or 0), ".2f")}
    template = resolve_client_message(cursor, client_id, "stkPushed") or (
        "Hi {name}, an M-Pesa prompt of KSh {amount} was sent. "
        "If you missed it, pay here: {link}"
    )
    message = api_mod.fill_notification_message(
        template, subscriber_message_values(cursor, row, extra)
    ).strip()
    if not message:
        return False
    return bool(
        send_client_sms(
            cursor, client_id, phone, message, subject="Payment prompt", employee=employee, client=client
        ).get("ok")
    )


def notify_account_created(cursor, subscriber_id, paid=False, extra=None, ref=""):
    """Welcome SMS on registration — the unpaid case carries the payment link
    that activates the account on first payment; an already-paid or free
    account gets the activation welcome instead."""
    subject = "Account activated" if paid else "Account created"
    try:
        row = _subscriber_billing_row(cursor, subscriber_id)
    except Exception as error:
        _lookup_failure(cursor, subscriber_id, subject, error, ref=ref)
        return False
    if not row:
        return False
    return notify_subscriber(cursor, row, "accountActivated" if paid else "accountCreated", extra, ref=ref)


def notify_ticket_client(cursor, client_id, recipient, event_key, extra=None, employee="", ref=""):
    """SMS for ticket events — the ticket's client may not be a subscriber yet."""
    phone = str((recipient or {}).get("phone") or "").strip()
    subject = NOTIFY_SUBJECTS.get(event_key, "Client notification")
    if not client_id or not phone:
        return False
    client = str((recipient or {}).get("name") or "").strip()
    try:
        if not client_pref_enabled(cursor, client_id, event_key):
            _dispatch_skip(
                cursor, client_id, phone, subject,
                f"The {event_key} SMS was skipped — the notification is turned off in settings.",
                employee=employee, client=client, ref=ref,
            )
            return False
        import api as api_mod

        template = resolve_client_message(cursor, client_id, event_key)
        if not template:
            _dispatch_skip(
                cursor, client_id, phone, subject, "No notification message is configured.",
                employee=employee, client=client, ref=ref,
            )
            return False
        values = {"name": client or "customer"}
        if extra:
            values.update(extra)
        message = api_mod.fill_notification_message(template, values).strip()
        if not message:
            return False
        result = send_client_sms(
            cursor, client_id, phone, message, subject=subject, employee=employee, client=client, ref=ref
        )
        return bool(result.get("ok"))
    except Exception as error:
        print(f"event=ticket-sms event={event_key} error={error}", flush=True)
        _dispatch_skip(
            cursor, client_id, phone, subject, str(error)[:400] or "The SMS could not be prepared.",
            employee=employee, client=client, ref=ref,
        )
        return False


def notify_ticket_done(cursor, subscriber_id, ref=""):
    """Fault/support ticket resolved — a pay-to-reconnect prompt when the line
    still cannot surf, otherwise confirmation that the account is active."""
    import pppoe_store

    try:
        row = _subscriber_billing_row(cursor, subscriber_id)
    except Exception as error:
        _lookup_failure(cursor, subscriber_id, "Account activated", error, ref=ref)
        return False
    if not row:
        return False
    can_surf = pppoe_store.subscription_can_surf(row, date.today())
    return notify_subscriber(cursor, row, "accountActivated" if can_surf else "subscriptionExpired", ref=ref)


def notify_onboarded(cursor, subscriber_id, ref=""):
    """Onboarding ticket submitted for an account that already exists — the
    activation welcome when the client has paid in full (or the package is
    free), otherwise the pay link that activates them once it lands."""
    try:
        row = _subscriber_billing_row(cursor, subscriber_id)
    except Exception as error:
        _lookup_failure(cursor, subscriber_id, "Account created", error, ref=ref)
        return False
    if not row:
        return False
    try:
        price = Decimal(str(row.get("price") or 0))
    except (InvalidOperation, TypeError, ValueError):
        price = Decimal(0)
    paid = str(row.get("billing_status") or "") == "paid" or price <= 0
    return notify_subscriber(cursor, row, "accountActivated" if paid else "accountCreated", ref=ref)


def notify_payment_credited(cursor, subscriber_id, amount, was_surfing, ref=""):
    """Post-payment SMS — the activation welcome when the line could not surf
    before the payment, a receipt with the new expiry otherwise."""
    subject = "Payment received" if was_surfing else "Account activated"
    try:
        row = _subscriber_billing_row(cursor, subscriber_id)
    except Exception as error:
        _lookup_failure(cursor, subscriber_id, subject, error, ref=ref)
        return False
    if not row:
        return False
    try:
        extra = {"amount": format(Decimal(amount or 0), ".2f")}
    except Exception:
        extra = {"amount": str(amount or "0.00")}
    return notify_subscriber(
        cursor, row, "paymentReceived" if was_surfing else "accountActivated", extra, ref=ref
    )


def notify_access_adjusted(cursor, subscriber_id, days, ref=""):
    """Staff moved the service window without a payment — tell the client how
    many days were added or removed and where access now ends."""
    try:
        row = _subscriber_billing_row(cursor, subscriber_id)
    except Exception as error:
        _lookup_failure(cursor, subscriber_id, "Access adjusted", error, ref=ref)
        return False
    if not row:
        return False
    try:
        signed = f"{int(days):+d}"
    except (TypeError, ValueError):
        signed = str(days or "0")
    return notify_subscriber(cursor, row, "accessAdjusted", {"days": signed}, ref=ref)


def _subscriber_billing_row(cursor, subscriber_id):
    cursor.execute(
        """
        SELECT s.id, s.client_id, s.first_name, s.last_name, s.phone, s.pppoe_username, s.status,
               s.pay_token, s.wifi_ssid, s.wifi_password, s.staff_id, s.password_sealed,
               s.building_name, s.house_number,
               sub.expiry_date, sub.price, sub.billing_status,
               sub.ending_notice_on, sub.expired_notice_on,
               p.name AS package_name, p.download_mbps, p.upload_mbps, d.name AS router_name,
               e.first_name AS staff_first_name, e.last_name AS staff_last_name
        FROM pppoe_subscribers s
        LEFT JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        LEFT JOIN isp_packages p ON p.id = s.package_id
        LEFT JOIN isp_mikrotik_devices d ON d.id = s.router_id
        LEFT JOIN isp_client_employees e ON e.id = s.staff_id
        WHERE s.id = %s AND s.deleted = 0
        """,
        (subscriber_id,),
    )
    return cursor.fetchone()


def mark_notice(cursor, subscriber_id, column, day):
    cursor.execute(
        f"UPDATE pppoe_subscriptions SET {column} = %s WHERE subscriber_id = %s",
        (day.isoformat(), subscriber_id),
    )


def notify_expiry_for_subscriber(cursor, subscriber_id, kind):
    """kind is 'ending' (day before) or 'expired' (after cut-off)."""
    row = _subscriber_billing_row(cursor, subscriber_id)
    if not row:
        return False
    today = date.today()
    if kind == "ending":
        noticed = row.get("ending_notice_on")
        if noticed and str(noticed) == today.isoformat():
            return False
        if not notify_subscriber(cursor, row, "subscriptionEnding"):
            return False
        mark_notice(cursor, subscriber_id, "ending_notice_on", today)
        return True
    if kind == "expired":
        noticed = row.get("expired_notice_on")
        expiry = row.get("expiry_date")
        if noticed and expiry and str(noticed) == str(expiry):
            return False
        if not notify_subscriber(cursor, row, "subscriptionExpired"):
            return False
        mark_notice(cursor, subscriber_id, "expired_notice_on", expiry or today)
        return True
    return False


def dispatch_expiry_notices(cursor, client_id=None):
    """Send before-expiry and after-expiry SMS with payment links."""
    today = date.today()
    tomorrow = today + timedelta(days=1)
    params = []
    client_filter = ""
    if client_id:
        client_filter = " AND s.client_id = %s"
        params.append(client_id)

    cursor.execute(
        f"""
        SELECT s.id
        FROM pppoe_subscribers s
        JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        WHERE s.deleted = 0 AND s.service = 'pppoe'
          AND s.status IN ('active', 'pending_activation')
          AND sub.expiry_date = %s
          AND (sub.ending_notice_on IS NULL OR sub.ending_notice_on <> %s)
          {client_filter}
        """,
        [tomorrow.isoformat(), today.isoformat(), *params],
    )
    for row in cursor.fetchall():
        try:
            notify_expiry_for_subscriber(cursor, row["id"], "ending")
        except Exception as error:
            print(f"event=pppoe-ending-sms sub={row['id']} error={error}", flush=True)

    cursor.execute(
        f"""
        SELECT s.id
        FROM pppoe_subscribers s
        JOIN pppoe_subscriptions sub ON sub.subscriber_id = s.id
        WHERE s.deleted = 0 AND s.service = 'pppoe'
          AND s.status = 'expired'
          AND sub.expiry_date IS NOT NULL
          AND sub.expiry_date <= %s
          AND (sub.expired_notice_on IS NULL OR sub.expired_notice_on <> sub.expiry_date)
          {client_filter}
        """,
        [today.isoformat(), *params],
    )
    for row in cursor.fetchall():
        try:
            notify_expiry_for_subscriber(cursor, row["id"], "expired")
        except Exception as error:
            print(f"event=pppoe-expired-sms sub={row['id']} error={error}", flush=True)
