"""Gateway read & ops endpoints — response shaping for the custody views.

Guards run in api.py (require_director / require_payment_client /
require_owner_client); the functions here take the already-resolved account
id and return plain data. Nothing in this module returns secrets — payout
destinations are shown in full so the director can verify where money goes,
while payer phones stay masked — and nothing moves money except
assign_unmatched, which turns suspense into a confirmed collection under the
same locks the rest of the pipeline uses.
"""

import csv
import io
import json
from decimal import Decimal, InvalidOperation

import gateway_notify
import gateway_store

PAGE = 200


def _page(query):
    try:
        limit = min(500, max(1, int((query.get("limit") or [PAGE])[0])))
    except (TypeError, ValueError):
        limit = PAGE
    try:
        offset = max(0, int((query.get("offset") or [0])[0]))
    except (TypeError, ValueError):
        offset = 0
    return limit, offset


# --- director: company gateway -------------------------------------------------


def overview(cursor):
    return gateway_store.company_overview(cursor)


def clients(cursor):
    import gateway_settle

    rows = gateway_store.client_custody(cursor)
    gateway_settle.held_reasons(cursor, rows)
    company = gateway_store.company_gateway_row(cursor) or {}
    return {
        "clients": rows,
        "directory": gateway_store.client_directory(cursor),
        "maxPayoutPerTx": str(company.get("max_payout_per_tx") or ""),
        "manualTransfers": {
            "enabled": bool(company.get("manual_transfers_enabled", 1)),
            "min": str(company.get("manual_min") or ""),
            "max": str(company.get("manual_max") or ""),
        },
    }


def payments(cursor, query):
    limit, offset = _page(query)
    client_id = (query.get("client") or [None])[0]
    status = (query.get("status") or [None])[0]
    return {"payments": gateway_store.custody_rows(
        cursor, client_id=client_id, status=status, limit=limit, offset=offset)}


def payouts(cursor, query):
    limit, offset = _page(query)
    client_id = (query.get("client") or [None])[0]
    status = (query.get("status") or [None])[0]
    return {"payouts": gateway_store.list_payouts(
        cursor, client_id=client_id, status=status, limit=limit, offset=offset,
        mask=False)}


def batches(cursor, query):
    limit, offset = _page(query)
    client_id = (query.get("client") or [None])[0]
    return {"batches": gateway_store.list_batches(
        cursor, client_id=client_id, limit=limit, offset=offset)}


def ledger(cursor, query):
    limit, offset = _page(query)
    client_id = (query.get("client") or [None])[0]
    return {"entries": gateway_store.list_ledger(
        cursor, client_id, limit=limit, offset=offset)}


def suspense(cursor):
    return {"suspense": gateway_store.suspense_payments(cursor)}


def c2b_health(cursor):
    return {"c2b": gateway_store.c2b_health(cursor)}


def register_c2b(cursor, actor_id):
    """Push validation/confirmation URLs to Daraja for the company Paybill."""
    import gateway_settle
    import isp_c2b

    health = gateway_store.c2b_health(cursor)
    if not health.get("confirmationUrl") or not health.get("validationUrl"):
        return None, "Set a public HTTPS callback address before registering C2B URLs."
    if not str(health["confirmationUrl"]).startswith("https://"):
        return None, "Daraja only accepts https callback URLs for C2B registration."
    registration = health.get("registration") or {}
    if registration.get("accountType") != "paybill":
        return None, "Switch the company account type to Paybill — Till numbers cannot carry an account reference."
    company = gateway_settle.company_gateway_settings(cursor)
    if not company:
        return None, "Save the company Daraja credentials first."
    try:
        client = gateway_settle.company_client(company)
        client._drop_token()
        client.token()
        result = client.c2b_register(
            health["confirmationUrl"],
            health["validationUrl"],
            response_type="Cancelled" if isp_c2b.strict_validation() else "Completed",
        )
    except Exception as error:
        import isp_c2b

        detail = isp_c2b._explain_register_error(error, company.get("environment"))
        gateway_store.mark_c2b_registered(cursor, False, detail)
        gateway_store.audit(
            cursor, None, "employee", actor_id, "c2b.register.failed",
            new={"detail": detail},
        )
        return None, detail
    result_code = str((result or {}).get("ResponseCode") or (result or {}).get("errorCode") or "0")
    if result_code not in ("0", "00000000", ""):
        import isp_c2b

        detail = isp_c2b._explain_register_error(
            (result or {}).get("ResponseDescription")
            or (result or {}).get("errorMessage")
            or result_code,
            company.get("environment"),
        )
        gateway_store.mark_c2b_registered(cursor, False, detail)
        gateway_store.audit(
            cursor, None, "employee", actor_id, "c2b.register.failed",
            new={"detail": detail},
        )
        return None, detail
    detail = (
        (result or {}).get("ResponseDescription")
        or (result or {}).get("ConversationID")
        or "C2B URLs registered"
    )
    gateway_store.mark_c2b_registered(cursor, True, str(detail)[:255])
    gateway_store.audit(
        cursor, None, "employee", actor_id, "c2b.register.ok",
        new={"detail": str(detail)[:255]},
    )
    return {"c2b": gateway_store.c2b_health(cursor), "result": result}, None


def retry_payment_credit(cursor, payment_id, actor_id):
    """Director replay of a confirmed pooled payment whose service credit
    failed — the money stays ledgered; only renew re-runs."""
    import gateway_callbacks

    return gateway_callbacks.retry_payment_credit(cursor, payment_id, actor_id)


def mark_c2b_external(cursor, actor_id):
    """Record URLs Safaricom registered manually — used when the portal app is
    not entitled to registerurl and Safaricom applies the generated URLs on
    request. No Daraja call is made."""
    health = gateway_store.c2b_health(cursor)
    if not health.get("confirmationUrl") or not health.get("validationUrl"):
        return None, "Set a public HTTPS callback address first — Safaricom needs the generated URLs."
    registration = health.get("registration") or {}
    if registration.get("accountType") != "paybill":
        return None, "Switch the company account type to Paybill — Till numbers cannot carry an account reference."
    detail = "Registered externally — Safaricom applied the generated URLs."
    gateway_store.mark_c2b_registered(cursor, True, detail)
    gateway_store.audit(
        cursor, None, "employee", actor_id, "c2b.register.external",
        new={"detail": detail},
    )
    return {"c2b": gateway_store.c2b_health(cursor)}, None


def pending_changes(cursor):
    return {"pending": gateway_store.pending_destination_changes(cursor)}


def audit(cursor, query):
    limit, offset = _page(query)
    client_id = (query.get("client") or [None])[0]
    return {"audit": gateway_store.audit_rows(
        cursor, client_id=client_id, limit=limit, offset=offset)}


def notifications(cursor, query):
    limit, _ = _page(query)
    return {"notifications": gateway_notify.feed_items(cursor, "company", limit=limit)}


def settings_view(cursor):
    """The company's gateway ops knobs — secret fields never leave, only
    flags saying they exist."""
    row = gateway_store.company_gateway_row(cursor)
    if not row:
        return {"configured": False}
    return {
        "configured": True,
        "initiatorName": row.get("initiator_name") or "",
        "initiatorPasswordSet": bool(row.get("initiator_password_enc")),
        "payoutShortcode": row.get("payout_shortcode") or "",
        "status": row.get("status"),
        "killSwitch": bool(row.get("kill_switch")),
        "commissionPercent": str(row.get("commission_percent") or ""),
        "commissionFlat": str(row.get("commission_flat") or ""),
        "defaultHoldHours": row.get("default_hold_hours"),
        "minPayout": str(row.get("min_payout") or ""),
        "maxPayoutPerTx": str(row.get("max_payout_per_tx") or ""),
        "payoutFeeEstimate": str(row.get("payout_fee_estimate") or ""),
        "manualMin": str(row.get("manual_min") or ""),
        "manualMax": str(row.get("manual_max") or ""),
        "manualTransfersEnabled": bool(row.get("manual_transfers_enabled", 1)),
    }


def save_company_gateway(cursor, payload, actor_id):
    """Validate the ops write, then delegate the whitelisted update."""
    import daraja_client

    updates = {}
    if "initiatorName" in payload:
        updates["initiator_name"] = str(payload["initiatorName"] or "")[:60]
    if payload.get("initiatorPassword"):
        import gateway_crypto

        updates["initiator_password_enc"] = gateway_crypto.seal(
            str(payload["initiatorPassword"]))
    if "payoutShortcode" in payload:
        value = str(payload["payoutShortcode"] or "").strip()
        if value:
            try:
                value = daraja_client.validate_shortcode(value, "payout")
            except daraja_client.DarajaError as error:
                return None, str(error)
        updates["payout_shortcode"] = value
    if "status" in payload:
        if payload["status"] not in ("active", "suspended"):
            return None, "status must be active or suspended."
        updates["status"] = payload["status"]
    if "killSwitch" in payload:
        updates["kill_switch"] = 1 if payload["killSwitch"] else 0
    for key, column in (
        ("commissionPercent", "commission_percent"),
        ("commissionFlat", "commission_flat"),
        ("minPayout", "min_payout"),
        ("maxPayoutPerTx", "max_payout_per_tx"),
        ("payoutFeeEstimate", "payout_fee_estimate"),
        ("manualMin", "manual_min"),
        ("manualMax", "manual_max"),
    ):
        if key not in payload:
            continue
        value = payload[key]
        if value in (None, ""):
            updates[column] = "0"
            continue
        try:
            updates[column] = Decimal(str(value))
        except InvalidOperation:
            return None, f"{key} must be a number."
    if "defaultHoldHours" in payload and payload["defaultHoldHours"] not in (None, ""):
        try:
            hours = int(payload["defaultHoldHours"])
        except (TypeError, ValueError):
            return None, "defaultHoldHours must be a number of hours."
        if not 0 <= hours <= 720:
            return None, "defaultHoldHours must be between 0 and 720."
        updates["default_hold_hours"] = hours
    if "manualTransfersEnabled" in payload:
        updates["manual_transfers_enabled"] = 1 if payload["manualTransfersEnabled"] else 0
    result, error = gateway_store.save_company_gateway(cursor, updates, actor_id)
    if error:
        return None, error
    return {**result, "settings": settings_view(cursor)}, None


def charges_view(cursor):
    """The transaction-charge table + whether it applies. Bands are
    inclusive ranges on the amount collected per payout; a null max on the
    last band means no ceiling."""
    row = gateway_store.company_gateway_row(cursor)
    return {
        "enabled": bool((row or {}).get("txn_fees_enabled")),
        "bands": [
            {
                "id": band["id"],
                "min": str(band["min_amount"]),
                "max": None if band["max_amount"] is None else str(band["max_amount"]),
                "fee": str(band["fee"]),
            }
            for band in gateway_store.fee_bands(cursor)
        ],
    }


def save_charges(cursor, payload, actor_id):
    """Validate the band table, then swap it + flip the flag inside the
    caller's transaction."""
    bands_in = payload.get("bands")
    if not isinstance(bands_in, list):
        return None, "bands must be a list."
    if len(bands_in) > 100:
        return None, "At most 100 charge bands."
    cleaned = []
    for index, raw in enumerate(bands_in):
        raw = raw or {}
        try:
            low = Decimal(str(raw.get("min"))).quantize(Decimal("0.01"))
            high_raw = raw.get("max")
            high = (
                None
                if high_raw in (None, "")
                else Decimal(str(high_raw)).quantize(Decimal("0.01"))
            )
            fee = Decimal(str(raw.get("fee"))).quantize(Decimal("0.01"))
        except (InvalidOperation, TypeError, ValueError):
            return None, f"Band {index + 1}: start, end, and fee must be numbers."
        if low < 0 or fee < 0 or (high is not None and high < low):
            return None, f"Band {index + 1}: check the start, end, and fee."
        cleaned.append({"min": low, "max": high, "fee": fee})
    cleaned.sort(key=lambda band: band["min"])
    for previous, following in zip(cleaned, cleaned[1:]):
        if previous["max"] is None:
            return None, "Only the last band may have no end amount."
        if following["min"] <= previous["max"]:
            return None, (
                "Charge bands may not overlap — the next start must be above "
                f"{previous['max']}."
            )
    enabled = bool(payload.get("enabled"))
    row = gateway_store.company_gateway_row(cursor)
    if enabled and not row:
        return None, "Configure the company Daraja credentials first."
    gateway_store.save_fee_bands(cursor, cleaned, actor_id)
    if row:
        gateway_store.save_company_gateway(
            cursor, {"txn_fees_enabled": enabled}, actor_id)
    return {"outcome": "saved", "charges": charges_view(cursor)}, None


def check_payout(cursor, payout_id, actor_id):
    """Director-triggered Transaction Status probe — the answer arrives on
    the normal b2c/b2b result callback."""
    import gateway_settle

    return gateway_settle.check_payout_status(cursor, payout_id, actor_id)


def mark_payout_failed(cursor, payout_id, actor_id):
    return gateway_store.fail_payout_manually(cursor, payout_id, actor_id)


def manual_transfer(cursor, payload, actor_id):
    """Director sends part of a client's held pool to its configured
    destination — outside the schedule. Validation of the shape happens
    here; the money rules live in gateway_settle.manual_transfer."""
    import gateway_settle

    amount = payload.get("amount")
    if amount in (None, ""):
        return None, "Enter the amount to transfer."
    try:
        amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        return None, "Enter a valid amount."
    reason = str(payload.get("reason") or "")[:160]
    return gateway_settle.manual_transfer(
        cursor, payload.get("clientId"), amount, reason, actor_id)


def client_restrictions(cursor):
    """Pooled clients and the settlement rules the director may tune —
    everything that gates their payouts except the destination, which stays
    owner-only."""
    return {"clients": [
        {
            "clientId": row["client_id"],
            "name": row.get("name"),
            "balance": row.get("balance"),
            "settlementMode": row.get("settlement_mode"),
            "holdHours": row.get("hold_hours"),
            "settleEveryNTx": row.get("settle_every_n_tx"),
            "settleSchedule": gateway_store._parse_schedule(row.get("settle_schedule")),
            "minPayoutOverride": (
                None if row.get("min_payout_override") is None
                else str(row["min_payout_override"])),
        }
        for row in gateway_store.client_custody(cursor)
    ]}


def save_client_restrictions(cursor, payload, actor_id):
    """Director edit of a pooled client's settlement rules — the same fields
    the owner controls in payment settings. The destination is never touched
    here; it stays owner-only."""
    client_id = str(payload.get("clientId") or "").strip()
    if not client_id:
        return None, "clientId is required."
    cursor.execute(
        "SELECT gateway_mode FROM isp_payout_settings WHERE client_id = %s",
        (client_id,),
    )
    row = cursor.fetchone()
    if not row or row.get("gateway_mode") != "company_gateway":
        return None, "That client is not pooled on the company gateway."
    fields, error = _settlement_fields(payload)
    if error:
        return None, error
    outcome = gateway_store.save_payout_settings(
        cursor, client_id, fields, actor_id, actor_kind="employee")
    return {"outcome": outcome, **client_restrictions(cursor)}, None


def assign_suspense(cursor, payment_id, payload, actor_id):
    """Director stages an unmatched payment's attribution — a client AND the
    subscriber whose line it credits. Nothing enters the pool here; a
    second director approves it through suspense/approve. Runs inside the
    caller's transaction wrapper."""
    client_id = str(payload.get("clientId") or payload.get("client_id") or "")
    subscriber_id = str(payload.get("subscriberId") or payload.get("subscriber_id") or "")
    if not client_id:
        return None, "clientId is required."
    if not subscriber_id:
        return None, "subscriberId is required — attribution must credit a subscriber's line."
    result, error = gateway_store.request_assignment(
        cursor, payment_id, client_id, subscriber_id, actor_id)
    if error:
        return None, error
    gateway_notify.send(
        cursor,
        gateway_notify.notice(
            "company", "unmatched_payment", "Suspense attribution staged",
            f"Payment {payment_id[:8]} → {client_id[:8]} "
            f"awaits a second director.",
        ),
    )
    return {"staged": result}, None


def approve_suspense(cursor, payment_id, actor_id):
    """Second director confirms the staged attribution — the collection
    books and the subscriber's line renews, same as an auto-matched C2B."""
    result, error = gateway_store.approve_assignment(cursor, payment_id, actor_id)
    if error:
        return None, error
    import gateway_callbacks

    credited = gateway_callbacks._fulfil_c2b_credit(
        cursor, result["client_id"], result["subscriber_id"],
        result["amount"], result.get("mpesa_receipt"), result.get("package_id"))
    gateway_notify.send(
        cursor,
        gateway_notify.notice(
            "client", "payment_credited", "A pooled payment was credited to you",
            f"KES {result['balance']} pool balance after attribution.",
            client_id=result["client_id"],
        ),
    )
    if not credited:
        gateway_notify.send(
            cursor,
            gateway_notify.notice(
                "company", "unmatched_payment",
                "Approved attribution needs service credit",
                f"Payment {payment_id[:8]} pooled but renew failed for "
                f"{result['subscriber_id'][:8]}.",
                client_id=result["client_id"],
            ),
        )
    return {"assigned": result, "credited": credited}, None


def reject_suspense(cursor, payment_id, actor_id):
    """Drop a staged attribution — the payment stays in plain suspense."""
    result, error = gateway_store.reject_assignment(cursor, payment_id, actor_id)
    if error:
        return None, error
    return {"rejected": result}, None


def subscriber_options(cursor, client_id):
    return {"subscribers": gateway_store.subscriber_directory(cursor, client_id)}


def export_csv(cursor, kind, query):
    """Server-side CSV for the director's records. Phones stay masked — the
    export is a ledger, not a contact list."""
    limit, _ = _page(query)
    client_id = (query.get("client") or [None])[0]
    out = io.StringIO()
    writer = csv.writer(out)
    if kind == "payments":
        writer.writerow(["id", "client_id", "source", "channel", "msisdn", "amount",
                         "mpesa_receipt", "status", "custody", "confirmed_at", "created_at"])
        for row in gateway_store.custody_rows(cursor, client_id=client_id, limit=limit):
            writer.writerow([row.get("id"), row.get("client_id"), row.get("source"),
                             row.get("channel"), row.get("msisdn"), row.get("amount"),
                             row.get("mpesa_receipt"), row.get("status"), row.get("custody"),
                             row.get("confirmed_at"), row.get("created_at")])
    elif kind == "payouts":
        writer.writerow(["id", "batch_id", "client_id", "destination_type", "destination",
                         "account_reference", "amount", "status", "mpesa_receipt",
                         "batch_status", "submitted_at", "confirmed_at"])
        for row in gateway_store.list_payouts(cursor, client_id=client_id, limit=limit):
            writer.writerow([row.get("id"), row.get("batch_id"), row.get("client_id"),
                             row.get("destination_type"), row.get("destination_value"),
                             row.get("account_reference"), row.get("amount"), row.get("status"),
                             row.get("mpesa_receipt"), row.get("batch_status"),
                             row.get("submitted_at"), row.get("confirmed_at")])
    elif kind == "batches":
        writer.writerow(["id", "client_id", "period_from", "period_to", "gross", "commission",
                         "payout_fee", "net", "status", "entries", "payouts"])
        for row in gateway_store.list_batches(cursor, client_id=client_id, limit=limit):
            writer.writerow([row.get("id"), row.get("client_id"), row.get("period_from"),
                             row.get("period_to"), row.get("gross"), row.get("commission"),
                             row.get("payout_fee"), row.get("net"), row.get("status"),
                             row.get("entries"), row.get("payouts")])
    elif kind == "ledger" and client_id:
        writer.writerow(["id", "client_id", "payment_id", "payout_id", "type", "amount",
                         "balance_after", "created_at"])
        for row in gateway_store.list_ledger(cursor, client_id, limit=limit):
            writer.writerow([row.get("id"), row.get("client_id"), row.get("payment_id"),
                             row.get("payout_id"), row.get("type"), row.get("amount"),
                             row.get("balance_after"), row.get("created_at")])
    else:
        return None, "kind must be payments, payouts, batches, or ledger (ledger needs client)."
    return {"filename": f"gateway-{kind}.csv", "csv": out.getvalue()}, None


# --- ISP: own gateway ledger -----------------------------------------------------


def isp_summary(cursor, client_id):
    import gateway_settle

    summary = gateway_store.isp_gateway_summary(cursor, client_id)
    hold = None
    rows = gateway_store.client_custody(cursor, client_id)
    if rows:
        hold = gateway_settle.held_reason(
            cursor, rows[0], gateway_settle.company_gateway_settings(cursor),
            gateway_store.fee_bands(cursor), audience="client")
    summary["hold"] = hold
    return summary


def isp_settings(cursor, client_id):
    return {"settings": gateway_store.isp_payout_settings_row(cursor, client_id)}


def isp_fees(cursor):
    """The fee side of the company gateway, safe to show a client deciding
    whether to pool: commission, estimated payout fees, bounds, and the
    banded charge table — numbers only, no credentials."""
    row = gateway_store.company_gateway_row(cursor)
    if not row:
        return {"configured": False}
    return {
        "configured": True,
        "commissionPercent": str(row.get("commission_percent") or ""),
        "commissionFlat": str(row.get("commission_flat") or ""),
        "payoutFeeEstimate": str(row.get("payout_fee_estimate") or ""),
        "minPayout": str(row.get("min_payout") or ""),
        "maxPayoutPerTx": str(row.get("max_payout_per_tx") or ""),
        "txnFeesEnabled": bool(row.get("txn_fees_enabled")),
        "bands": [
            {
                "id": band["id"],
                "min": str(band["min_amount"]),
                "max": None if band["max_amount"] is None else str(band["max_amount"]),
                "fee": str(band["fee"]),
            }
            for band in gateway_store.fee_bands(cursor)
        ],
    }


def isp_payments(cursor, client_id, query):
    limit, offset = _page(query)
    status = (query.get("status") or [None])[0]
    return {"payments": gateway_store.custody_rows(
        cursor, client_id=client_id, status=status, limit=limit, offset=offset,
        mask=False)}


def isp_payouts(cursor, client_id, query):
    limit, offset = _page(query)
    status = (query.get("status") or [None])[0]
    return {"payouts": gateway_store.list_payouts(
        cursor, client_id=client_id, status=status, limit=limit, offset=offset,
        mask=False)}


def isp_ledger(cursor, client_id, query):
    limit, offset = _page(query)
    return {"entries": gateway_store.list_ledger(cursor, client_id, limit=limit, offset=offset)}


def isp_notifications(cursor, client_id, query):
    limit, _ = _page(query)
    return {"notifications": gateway_notify.feed_items(
        cursor, "client", client_id=client_id, limit=limit)}


_SCHEDULE_DAYS = {
    "daily", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday",
}


def clean_settle_schedule(value):
    """Validate the multi-period payout schedule → JSON TEXT for the store.
    Each period is {day: daily|weekday, time: HH:MM}."""
    if value in (None, ""):
        return None, None
    if not isinstance(value, list) or not value or len(value) > 24:
        return None, "settleSchedule must be a list of 1–24 payout periods."
    cleaned = []
    for index, entry in enumerate(value):
        entry = entry or {}
        day = str(entry.get("day") or "").lower()
        if day not in _SCHEDULE_DAYS:
            return None, f"Period {index + 1}: choose a day."
        time_text = str(entry.get("time") or "")
        parts = time_text.split(":")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            return None, f"Period {index + 1}: enter a time."
        hour, minute = int(parts[0]), int(parts[1])
        if hour > 23 or minute > 59:
            return None, f"Period {index + 1}: enter a valid time."
        period = {"day": day, "time": f"{hour:02d}:{minute:02d}"}
        if period in cleaned:
            return None, f"Period {index + 1} duplicates another period."
        cleaned.append(period)
    return json.dumps(cleaned), None


def _settlement_fields(payload):
    """Validated settlement timing/limit fields for one client — shared by
    the owner's settings write and the director's pooled-client edit."""
    fields = {}
    if "settlementMode" in payload:
        fields["settlement_mode"] = str(payload["settlementMode"])
    if "holdHours" in payload and payload["holdHours"] not in (None, ""):
        try:
            fields["hold_hours"] = int(payload["holdHours"])
        except (TypeError, ValueError):
            return None, "holdHours must be a number of hours."
    if "settleEveryNTx" in payload:
        if payload["settleEveryNTx"] in (None, ""):
            fields["settle_every_n_tx"] = None
        else:
            try:
                fields["settle_every_n_tx"] = int(payload["settleEveryNTx"])
            except (TypeError, ValueError):
                return None, "settleEveryNTx must be a number of transactions."
    if "settleSchedule" in payload:
        schedule, error = clean_settle_schedule(payload["settleSchedule"])
        if error:
            return None, error
        fields["settle_schedule"] = schedule
    if fields.get("settlement_mode") == "transactions" and (
        fields.get("settle_every_n_tx") is None
        or int(fields["settle_every_n_tx"]) < 1
        or int(fields["settle_every_n_tx"]) > 10000
    ):
        return None, "Choose how many transactions trigger a payout (1–10000)."
    if fields.get("settlement_mode") == "scheduled" and not fields.get("settle_schedule"):
        return None, "Add at least one payout period."
    if "minPayoutOverride" in payload:
        raw_override = payload["minPayoutOverride"]
        if raw_override in (None, ""):
            fields["min_payout_override"] = None
        else:
            try:
                fields["min_payout_override"] = Decimal(str(raw_override))
            except InvalidOperation:
                return None, "minPayoutOverride must be a number."
            if fields["min_payout_override"] < 0:
                return None, "minPayoutOverride cannot be negative."
    return fields, None


def save_isp_settings(cursor, client_id, payload, actor_id, public_base=""):
    """Owner-only settings write — validated here, staged in the store."""
    fields, error = _settlement_fields(payload)
    if error:
        return None, error
    if "gatewayMode" in payload:
        fields["gateway_mode"] = str(payload["gatewayMode"])
    if "destination" in payload:
        destination = payload["destination"] or {}
        fields["destination_type"] = destination.get("type")
        fields["destination_value"] = destination.get("value")
        fields["account_reference"] = destination.get("accountReference")
        if fields["destination_type"] not in ("phone", "paybill", "till"):
            return None, "destination.type must be phone, paybill, or till."
        import daraja_client
        try:
            if fields["destination_type"] == "phone":
                fields["destination_value"] = daraja_client.normalize_msisdn(
                    fields["destination_value"])
            else:
                fields["destination_value"] = daraja_client.validate_shortcode(
                    fields["destination_value"], "destination")
        except daraja_client.DarajaError as error:
            return None, str(error)
        if fields["destination_type"] == "paybill" and not fields["account_reference"]:
            cursor.execute(
                "SELECT client_code FROM isp_clients WHERE id = %s", (client_id,))
            client = cursor.fetchone() or {}
            fields["account_reference"] = str(client.get("client_code") or "").strip()
            if not fields["account_reference"]:
                return None, "accountReference is required for a paybill destination."
        if fields["destination_type"] == "phone" and fields["account_reference"]:
            return None, "accountReference only applies to paybill destinations."
    try:
        outcome = gateway_store.save_payout_settings(
            cursor, client_id, fields, actor_id, request_base=public_base)
    except gateway_store.PayoutSettingsError as error:
        return None, str(error)
    return {"outcome": outcome, "settings": gateway_store.isp_payout_settings_row(cursor, client_id)}, None
