"""Company-gateway Daraja callbacks — /api/daraja/<callback_secret>/<endpoint>.

Endpoints (all POST, all acked immediately):
  stk                  M-Pesa Express result for pooled STK pushes
  c2b/validation       C2B pre-check — logged and accepted
  c2b/confirmation     C2B payment notice — account-matched credit or suspense
  b2c/result, b2c/timeout     payout results for phone destinations
  b2b/result, b2b/timeout     payout results for paybill/till destinations
  account-balance      float answer for the settlement scheduler's checks

Every handler follows the system's proof rule: the raw event is logged and
deduped first, the ack goes out immediately, and real work runs on its own
connection. Nothing here trusts a callback alone — collection crediting
still goes through stkpushquery before money or service moves.
"""

import hmac
import json
import threading
import time

import gateway_store
import pppoe_service

ENDPOINTS = {
    "stk",
    "c2b/validation",
    "c2b/confirmation",
    "b2c/result",
    "b2c/timeout",
    "b2b/result",
    "b2b/timeout",
    "account-balance",
}

ACK = {"ResultCode": 0, "ResultDesc": "Accepted"}

# How long a pooled STK prompt stays credible before the sweep fails it.
STK_STALE_MINUTES = 3
STK_EXPIRE_MINUTES = 30


def route(path):
    """/api/daraja/<secret>/<endpoint> -> (secret, endpoint) or None."""
    parts = [part for part in str(path or "").split("/") if part]
    if len(parts) < 4 or parts[:2] != ["api", "daraja"]:
        return None
    endpoint = "/".join(parts[3:])
    if endpoint not in ENDPOINTS:
        return None
    return parts[2], endpoint


def secret_ok(cursor, supplied):
    """Constant-time compare; 404-worthy misses must not reveal anything."""
    expected = gateway_store.callback_secret(cursor)
    return bool(expected and supplied and hmac.compare_digest(str(supplied), str(expected)))


def handle(cursor, endpoint, payload):
    """Log + dedupe inside the request transaction. Returns True when this
    event is new and should be processed after the ack is sent."""
    event_id = gateway_store.log_callback_event(cursor, endpoint, payload)
    return event_id


def enqueue(connect, endpoint, payload, event_id=None):
    """Process on a fresh connection after the ack — never inside the request."""
    thread = threading.Thread(
        target=_guarded, args=(connect, endpoint, payload, event_id), daemon=True, name="gateway-callback"
    )
    thread.start()


def _guarded(connect, endpoint, payload, event_id):
    try:
        process(connect, endpoint, payload)
        _mark(connect, event_id, "processed")
    except Exception as error:
        print(f"event=gateway-callback endpoint={endpoint} error={type(error).__name__}", flush=True)
        _mark(connect, event_id, "failed")


def _mark(connect, event_id, status):
    if not event_id:
        return
    try:
        with connect() as db:
            with db.cursor() as cursor:
                gateway_store.mark_event_processed(cursor, event_id, status)
                db.commit()
    except Exception:
        pass


def process(connect, endpoint, payload):
    if endpoint == "stk":
        process_stk(connect, payload)
    elif endpoint == "c2b/confirmation":
        process_c2b_confirmation(connect, payload)
    elif endpoint == "account-balance":
        process_account_balance(connect, payload)
    elif endpoint.startswith(("b2c/", "b2b/")):
        process_payout_result(connect, endpoint, payload)
    # c2b/validation is ack-only for now — the confirmation decides crediting.


# --- STK collection -----------------------------------------------------------


def _metadata(stk_callback):
    items = (stk_callback.get("CallbackMetadata") or {}).get("Item") or []
    return {item.get("Name"): item.get("Value") for item in items}


def process_stk(connect, payload):
    """Verify an Express callback, then credit exactly once.

    Two grades of evidence arrive here. A ResultCode 0 callback carrying an
    MpesaReceiptNumber is Daraja's settled-transaction notice over the
    secret-gated endpoint — the receipt only exists once the money moved, and
    stkpushquery can still be answering for the earlier prompt timeout after
    a late PIN, so that callback is credited directly. Anything else (a
    failure report, or a success without metadata) is only a prompt to go ask
    Daraja: stkpushquery decides before anything writes. Whoever wins the FOR
    UPDATE claim — this processor, a phone poll, or the sweep — writes the
    one collection ledger entry and runs the one subscriber credit."""
    import portal_server

    callback = ((payload or {}).get("Body") or {}).get("stkCallback") or {}
    checkout_id = callback.get("CheckoutRequestID")
    if not checkout_id:
        return
    result_code = str(callback.get("ResultCode", ""))
    meta = _metadata(callback)
    receipt = str(meta.get("MpesaReceiptNumber") or "").strip()[:40]
    amount = meta.get("Amount")
    msisdn = str(meta.get("PhoneNumber") or "")
    raw = json.dumps(payload)
    with connect() as db:
        with db.cursor() as cursor:
            settings = portal_server.daraja_settings(cursor, _payment_client(cursor, checkout_id))
    if not settings or not settings.get("gateway_pool"):
        return
    if result_code == "0" and receipt:
        _credit_stk(connect, checkout_id, receipt, amount, msisdn, raw)
        return
    verified = _verify_stk(settings, checkout_id)
    if verified is None:
        return  # Daraja unreachable or the prompt is still open — the sweep retries
    if verified == "paid":
        _credit_stk(connect, checkout_id, receipt, amount, msisdn, raw)
        return
    _fail_stk(connect, checkout_id, result_code,
              verified or callback.get("ResultDesc") or "", raw)


def _payment_client(cursor, checkout_id):
    cursor.execute(
        "SELECT client_id FROM gateway_payments WHERE checkout_id = %s",
        (str(checkout_id or "")[:64],),
    )
    row = cursor.fetchone()
    return (row or {}).get("client_id")


def _verify_stk(settings, checkout_id):
    """Ask Daraja for the truth. Returns 'paid', a failure string, or None
    when the query could not be made (leave it for the next attempt)."""
    import portal_server

    try:
        result, queried = portal_server.stk_query_shared(settings, checkout_id)
    except Exception:
        return None
    if result is None:
        return None
    state, reason = portal_server.stk_state(result)
    # A still-pending prompt is not a failure — leave it for the next attempt.
    if state == "pending":
        return None
    return "paid" if state == "paid" else (reason or "Payment was declined.")


def _credit_stk(connect, checkout_id, receipt, amount, msisdn, raw):
    pending = None
    vouchers = []
    with connect() as db:
        with db.cursor() as cursor:
            outcome = gateway_store.confirm_collection(
                cursor, checkout_id, receipt=receipt, amount=amount, msisdn=msisdn, raw=raw
            )
            if outcome is None:
                db.commit()
                return
            # The poll often won the claim before this callback delivered the
            # receipt — land the real M-Pesa code everywhere the checkout id
            # was standing in for it, so billings never shows ws_CO_… codes.
            gateway_store.record_collection_receipt(cursor, checkout_id, receipt)
            if outcome == "already":
                db.commit()
                return
            if outcome == "unmatched":
                db.commit()
                _notify_unmatched(connect, checkout_id, "amount-mismatch")
                return
            pending, vouchers = fulfil_stk_credit(cursor, checkout_id)
            db.commit()
    # The buying device stays captive until its Done click calls
    # /hotspot/connect — authorizing on credit would close the captive
    # window before the voucher screen is even seen. sweep() connects
    # anyone whose window died first.
    if pending and vouchers:
        try:
            import portal_server

            with connect() as db:
                with db.cursor() as cursor:
                    portal_server.notify_hotspot_payment_received(cursor, pending, vouchers)
                    db.commit()
        except Exception as error:
            print(
                f"event=hotspot-payment-sms purchase={str(pending.get('purchase_id'))[-6:]} error={type(error).__name__}",
                flush=True,
            )
    print(f"event=gateway-collection checkout={checkout_id[-6:]} state=confirmed", flush=True)


def fulfil_stk_credit(cursor, checkout_id):
    """Credit the subscriber for a confirmed pooled payment — the same claim
    the portal poll takes, so whichever path gets there first wins and the
    other sees status already paid. Returns (pending, vouchers) for hotspot
    purchases so the caller can authorize the router after the commit."""
    import portal_server
    import pppoe_store

    checkout_id = str(checkout_id or "")[:64]
    cursor.execute(
        "SELECT mpesa_receipt FROM gateway_payments WHERE checkout_id = %s",
        (checkout_id,),
    )
    receipt = (cursor.fetchone() or {}).get("mpesa_receipt")
    # A failed row can come back: this claim only runs after stkpushquery
    # proved the money moved, so 'failed' is just a premature callback, never
    # a reason to keep the request dead.
    cursor.execute(
        """
        UPDATE pppoe_stk_requests SET status = 'processing'
        WHERE checkout_id = %s AND status IN ('pending', 'failed')
        """,
        (checkout_id,),
    )
    if cursor.rowcount:
        cursor.execute(
            """
            SELECT r.id, r.client_id, r.subscriber_id, r.package_id, r.package_price,
                   r.amount, r.checkout_id, r.mpesa_code, p.name AS package_name
            FROM pppoe_stk_requests r
            LEFT JOIN isp_packages p ON p.id = r.package_id
            WHERE r.checkout_id = %s
            """,
            (checkout_id,),
        )
        request = cursor.fetchone()
        if request:
            pppoe_store.sync_paid_package(
                cursor,
                request["client_id"],
                request["subscriber_id"],
                request.get("package_id"),
                request.get("package_price"),
            )
            pppoe_store.renew(
                cursor,
                request["client_id"],
                request["subscriber_id"],
                {
                    "amount": format(request["amount"], ".2f"),
                    "mpesaReference": (receipt or request.get("mpesa_code") or checkout_id)[:40],
                    "packageId": request.get("package_id"),
                    "packagePrice": format(request["package_price"], ".2f") if request.get("package_price") is not None else None,
                },
            )
            cursor.execute(
                """
                UPDATE pppoe_stk_requests
                SET status = 'paid', paid_at = NOW(), mpesa_code = COALESCE(%s, mpesa_code)
                WHERE checkout_id = %s
                """,
                (receipt, checkout_id),
            )
        return None, []
    cursor.execute(
        """
        UPDATE hotspot_purchases SET status = 'paid', paid_at = NOW(),
            mpesa_code = COALESCE(%s, mpesa_code)
        WHERE checkout_id = %s AND status IN ('pending', 'failed')
        """,
        (receipt, checkout_id),
    )
    claimed = cursor.rowcount
    row = portal_server.hotspot_pending_for(cursor, checkout_id)
    # The claim covers the normal path; the re-issue branch repairs a purchase
    # marked paid whose voucher insert never landed (crash between commits) —
    # issue_hotspot_vouchers is idempotent, so paid-with-vouchers is untouched.
    if row and (claimed or (
        row["status"] == "paid"
        and not portal_server.hotspot_voucher_list(cursor, row["purchase_id"])
    )):
        pending = portal_server.hotspot_pending_from_row(row)
        return pending, portal_server.issue_hotspot_vouchers(cursor, pending)
    return None, []


def _authorize_hotspot(connect, pending, vouchers):
    """Mirror the portal's post-commit router authorization for a hotspot
    purchase fulfilled off-poll (callback or sweep)."""
    import portal_server

    try:
        grant = portal_server.authorize_hotspot_grant(pending, vouchers[0] if vouchers else None)
    except Exception as error:
        grant = {"username": "", "password": "", "authorized": False, "error": str(error)}
    with connect() as db:
        with db.cursor() as cursor:
            if vouchers and grant.get("online"):
                cursor.execute(
                    """
                    UPDATE hotspot_vouchers
                    SET status = 'used', used_at = NOW(), redeemed_ip = %s, redeemed_mac = %s
                    WHERE id = %s AND status = 'issued'
                    """,
                    (pending["ip"], pending["mac"], vouchers[0]["id"]),
                )
            cursor.execute(
                """
                UPDATE hotspot_purchases
                SET username = %s, password = %s, authorized = %s
                WHERE id = %s
                """,
                (
                    grant["username"],
                    grant["password"],
                    1 if grant.get("authorized") else 0,
                    pending["purchase_id"],
                ),
            )
            db.commit()


def _fail_stk(connect, checkout_id, code, reason, raw):
    status = "cancelled" if code == "1032" else "failed"
    with connect() as db:
        with db.cursor() as cursor:
            # Only pooled checkouts are ours to touch — a forged or stray
            # payload naming someone else's request must never change it.
            if _payment_client(cursor, checkout_id) is None:
                db.commit()
                return
            gateway_store.fail_collection(cursor, checkout_id, status, reason, raw)
            # Mirror the portal's outcome onto the tracked requests so their
            # poll answers failed instead of pending forever.
            cursor.execute(
                "UPDATE pppoe_stk_requests SET status = 'failed', last_error = %s WHERE checkout_id = %s AND status = 'pending'",
                (str(reason or "Payment was declined.")[:255], str(checkout_id or "")[:64]),
            )
            cursor.execute(
                "UPDATE hotspot_purchases SET status = 'failed' WHERE checkout_id = %s AND status = 'pending'",
                (str(checkout_id or "")[:64],),
            )
            db.commit()


def _notify_unmatched(connect, checkout_id, reason):
    import gateway_notify

    with connect() as db:
        with db.cursor() as cursor:
            cursor.execute(
                "SELECT id, client_id, amount FROM gateway_payments WHERE checkout_id = %s",
                (str(checkout_id or "")[:64],),
            )
            payment = cursor.fetchone()
            if not payment:
                db.commit()
                return
            detail = f"{reason}; payment {payment['id'][:8]} amount KES {payment['amount']}"
            gateway_notify.send(
                cursor,
                gateway_notify.notice(
                    "company",
                    "unmatched_payment",
                    "A pooled payment needs review",
                    detail,
                    client_id=payment["client_id"],
                ),
            )
            _client_alert(cursor, "A pooled payment needs review", detail, payment["client_id"])
            db.commit()


def _client_alert(cursor, subject, detail, client_id):
    """Mirror a payment problem onto the affected ISP's own feed — a pooled
    collection that stalls still belongs to their subscriber."""
    if not client_id:
        return
    import gateway_notify

    gateway_notify.send(
        cursor,
        gateway_notify.notice("client", "unmatched_payment", subject, detail, client_id=client_id),
    )


def _payer_alert(cursor, client_id, msisdn, amount, receipt, bill_ref):
    """Text the paying phone when their money parks — a customer whose
    payment could not be applied should hear it from us, not find out when
    the line stays off. Only sent when the ISP is known (their channel)."""
    phone = str(msisdn or "").strip()
    if not client_id or not phone:
        return
    try:
        import pppoe_notify

        pppoe_notify.send_client_sms(
            cursor,
            client_id,
            phone,
            f"We received KES {amount} (receipt {receipt}) on the Paybill but the "
            f"account number “{bill_ref or '—'}” matches no subscriber, so it could "
            f"not be applied yet. Please contact us to have it credited.",
            subject="Unmatched payment",
        )
    except Exception as error:
        print(f"event=gateway-c2b-payer-sms error={type(error).__name__}", flush=True)


REJECT = {"ResultCode": "C2B00011", "ResultDesc": "Rejected — unknown account reference"}


def validate_c2b(cursor, payload):
    """Strict-mode validation answer for the pooled endpoint: True only
    when the payment lands on our shortcode and the account reference
    resolves to exactly one pooled subscriber."""
    body = payload or {}
    business = str(body.get("BusinessShortCode") or "").strip()
    expected = _company_short_code(cursor)
    if expected and business != expected:
        return False
    ref = body.get("BillRefNumber") or body.get("BillRef")
    return gateway_store.resolve_c2b_subscriber(cursor, ref) is not None


# --- C2B ----------------------------------------------------------------------


def _c2b_floor_days(amount, matched):
    """Whole days the payment buys at the subscription/package rate — 0
    means the amount can't cover even one day and must not auto-credit
    (ceiling rounding would otherwise turn KES 1 into a full day)."""
    from decimal import Decimal

    import pppoe_service

    try:
        price = matched.get("sub_price") or matched.get("package_price") or 0
        price = Decimal(str(price))
        if price <= 0:
            return None  # unpriced — let renew decide
        cycle = int(matched.get("sub_cycle_days") or 30)
        return pppoe_service.whole_days_purchased(amount, price, cycle)
    except Exception:
        return None


def _company_short_code(cursor):
    cursor.execute("SELECT short_code FROM company_daraja_settings WHERE id = 1")
    return str((cursor.fetchone() or {}).get("short_code") or "").strip()


def _receipt_conflict(cursor, receipt, amount, bill_ref):
    """True when this receipt exists with different facts — a forged or
    replayed confirmation must not silently swallow the real payment."""
    from decimal import Decimal

    cursor.execute(
        "SELECT amount, account_reference FROM gateway_payments WHERE mpesa_receipt = %s",
        (str(receipt or "")[:40],),
    )
    row = cursor.fetchone()
    if not row:
        return False
    same_amount = Decimal(str(row.get("amount") or "0")) == Decimal(str(amount or "0"))
    same_ref = str(row.get("account_reference") or "") == str(bill_ref or "")
    return not (same_amount and same_ref)


def _notify_conflict(cursor, receipt, amount, bill_ref, client_id=None):
    import gateway_notify

    detail = (
        f"Receipt {receipt} KES {amount} ref {bill_ref or '—'} "
        f"was already recorded with different details — review needed"
    )
    gateway_notify.send(
        cursor,
        gateway_notify.notice("company", "unmatched_payment", "Conflicting M-Pesa receipt", detail),
    )
    _client_alert(cursor, "Conflicting M-Pesa receipt", detail, client_id)


def process_c2b_confirmation(connect, payload):
    """Credit a manual Paybill payment when BillRefNumber uniquely identifies
    a pooled PPPoE subscriber; otherwise park it in suspense for review.

    Daraja delivers C2B confirmations after the money has already moved, so
    there is no stkpushquery step here — the receipt is the proof. Matching
    is exact against company_gateway accounts only; ambiguous refs and
    below-minimum amounts never auto-assign."""
    body = payload or {}
    receipt = body.get("TransID")
    amount = body.get("TransAmount")
    msisdn = body.get("MSISDN")
    bill_ref = body.get("BillRefNumber") or body.get("BillRef")
    business = str(body.get("BusinessShortCode") or "").strip()
    raw = json.dumps(payload)
    if not receipt:
        return
    with connect() as db:
        with db.cursor() as cursor:
            expected_short = _company_short_code(cursor)
            matched = gateway_store.resolve_c2b_subscriber(cursor, bill_ref) \
                if _c2b_amount_ok(amount) else None
            attributed = matched if matched else None
            hold_reason = None
            if expected_short and business and business != expected_short:
                hold_reason = f"paid to shortcode {business}, expected {expected_short}"
                matched = None
            elif not _c2b_amount_ok(amount):
                hold_reason = "invalid or zero payment amount"
            elif matched:
                days = _c2b_floor_days(amount, matched)
                cycle = int(matched.get("sub_cycle_days") or 30)
                if days == 0:
                    hold_reason = "below minimum — amount does not buy a full day"
                    matched = None
                elif days is not None and days > cycle * pppoe_service.MAX_AUTO_CREDIT_CYCLES:
                    hold_reason = (
                        f"above auto-credit limit — buys {days} days "
                        f"(over {pppoe_service.MAX_AUTO_CREDIT_CYCLES} cycles); credit manually"
                    )
                    matched = None
            if matched:
                payment_id = gateway_store.record_c2b_matched(
                    cursor,
                    receipt,
                    amount,
                    msisdn,
                    bill_ref,
                    raw,
                    matched["client_id"],
                    matched["subscriber_id"],
                )
                if payment_id:
                    credited = _fulfil_c2b_credit(
                        cursor,
                        matched["client_id"],
                        matched["subscriber_id"],
                        amount,
                        receipt,
                        matched.get("package_id"),
                    )
                    cursor.execute(
                        "UPDATE gateway_payments SET credit_status = %s WHERE id = %s",
                        ("ok" if credited else "failed", payment_id),
                    )
                    db.commit()
                    print(
                        f"event=gateway-c2b receipt={str(receipt)[-6:]} "
                        f"sub={str(matched['subscriber_id'])[:8]} "
                        f"credit={'ok' if credited else 'failed'}",
                        flush=True,
                    )
                    if not credited:
                        _notify_c2b_credit_failed(
                            connect, payment_id, receipt, amount, bill_ref, matched["client_id"]
                        )
                    return
                if _receipt_conflict(cursor, receipt, amount, bill_ref):
                    _notify_conflict(
                        cursor, receipt, amount, bill_ref, (attributed or {}).get("client_id")
                    )
                db.commit()
                return  # duplicate receipt — already handled
            payment_id = gateway_store.record_c2b_unmatched(
                cursor,
                receipt,
                amount,
                msisdn,
                bill_ref,
                raw,
                client_id=(attributed or {}).get("client_id"),
                subscriber_id=(attributed or {}).get("subscriber_id"),
                reason=hold_reason or "",
            )
            if payment_id:
                import gateway_notify

                diagnosis = gateway_store.diagnose_c2b_ref(cursor, bill_ref)
                detail = hold_reason or diagnosis["message"]
                subject = "Unmatched M-Pesa payment received"
                body = f"Receipt {receipt} KES {amount} ref {bill_ref or '—'} — {detail}"
                gateway_notify.send(
                    cursor,
                    gateway_notify.notice(
                        "company",
                        "unmatched_payment",
                        subject,
                        body,
                        client_id=(attributed or {}).get("client_id"),
                    ),
                )
                _client_alert(cursor, subject, body, (attributed or {}).get("client_id"))
                _payer_alert(
                    cursor,
                    (attributed or {}).get("client_id"),
                    msisdn,
                    amount,
                    receipt,
                    bill_ref,
                )
            elif _receipt_conflict(cursor, receipt, amount, bill_ref):
                _notify_conflict(
                    cursor, receipt, amount, bill_ref, (attributed or {}).get("client_id")
                )
            db.commit()


def _c2b_amount_ok(amount):
    try:
        from decimal import Decimal

        return Decimal(str(amount)) > 0
    except Exception:
        return False


def _fulfil_c2b_credit(cursor, client_id, subscriber_id, amount, receipt, package_id):
    """Renew the matched subscriber from a confirmed C2B collection."""
    import pppoe_store

    try:
        from decimal import Decimal

        money = format(Decimal(str(amount)), ".2f")
        pppoe_store.renew(
            cursor,
            client_id,
            subscriber_id,
            {
                "amount": money,
                "mpesaReference": str(receipt or "")[:40],
                "packageId": package_id,
            },
        )
        return True
    except Exception as error:
        print(
            f"event=gateway-c2b-credit sub={str(subscriber_id)[:8]} "
            f"error={type(error).__name__}",
            flush=True,
        )
        return False


def _notify_c2b_credit_failed(connect, payment_id, receipt, amount, bill_ref, client_id):
    import gateway_notify

    try:
        with connect() as db:
            with db.cursor() as cursor:
                detail = (
                    f"Receipt {receipt} KES {amount} ref {bill_ref or '—'} "
                    f"matched but renew failed; payment {str(payment_id)[:8]}"
                )
                subject = "Manual payment needs service credit"
                gateway_notify.send(
                    cursor,
                    gateway_notify.notice(
                        "company", "unmatched_payment", subject, detail, client_id=client_id
                    ),
                )
                _client_alert(cursor, subject, detail, client_id)
                db.commit()
    except Exception:
        pass


def _retry_unmatched_row(connect, row):
    """One parked c2b payment gets another look — the ref may resolve to a
    pooled subscriber registered since the payment landed."""
    with connect() as db:
        with db.cursor() as cursor:
            cursor.execute(
                "SELECT id, status FROM gateway_payments WHERE id = %s FOR UPDATE",
                (row["id"],),
            )
            current = cursor.fetchone()
            if not current or current["status"] != "unmatched":
                db.commit()
                return
            matched = gateway_store.resolve_c2b_subscriber(
                cursor, row.get("account_reference")
            )
            if not matched:
                db.commit()
                return
            days = _c2b_floor_days(row.get("amount"), matched)
            cycle = int(matched.get("sub_cycle_days") or 30)
            if days is not None and (
                days < 1 or days > cycle * pppoe_service.MAX_AUTO_CREDIT_CYCLES
            ):
                db.commit()
                return  # still outside auto-credit limits — stays parked
            credited_row = gateway_store.credit_unmatched_c2b(
                cursor, row["id"], matched["client_id"], matched["subscriber_id"]
            )
            if not credited_row:
                db.commit()
                return
            credited = _fulfil_c2b_credit(
                cursor,
                matched["client_id"],
                matched["subscriber_id"],
                row.get("amount"),
                row.get("mpesa_receipt"),
                matched.get("package_id"),
            )
            cursor.execute(
                "UPDATE gateway_payments SET credit_status = %s WHERE id = %s",
                ("ok" if credited else "failed", row["id"]),
            )
            import gateway_notify

            detail = (
                f"Receipt {row.get('mpesa_receipt')} KES {row.get('amount')} ref "
                f"{row.get('account_reference') or '—'} matched "
                f"{matched['pppoe_username']} and "
                + ("credited" if credited else "could not credit — renew failed")
            )
            gateway_notify.send(
                cursor,
                gateway_notify.notice(
                    "company",
                    "unmatched_payment",
                    "Parked payment applied" if credited else "Manual payment needs service credit",
                    detail,
                    client_id=matched["client_id"],
                ),
            )
            _client_alert(
                cursor,
                "Parked payment applied" if credited else "Manual payment needs service credit",
                detail,
                matched["client_id"],
            )
            db.commit()
            print(
                f"event=gateway-c2b-retry receipt={str(row.get('mpesa_receipt'))[-6:]} "
                f"credit={'ok' if credited else 'failed'}",
                flush=True,
            )


def retry_unmatched_c2b(connect, limit=50):
    """Sweep parked c2b suspense — refs that matched nobody at delivery can
    resolve once the subscriber exists. Runs inside the gateway sweep."""
    with connect() as db:
        with db.cursor() as cursor:
            rows = gateway_store.unmatched_c2b_retry_rows(cursor, limit)
    for row in rows:
        try:
            _retry_unmatched_row(connect, row)
        except Exception as error:
            print(
                f"event=gateway-c2b-retry payment={str(row.get('id'))[:8]} "
                f"error={type(error).__name__}",
                flush=True,
            )


def retry_payment_credit(cursor, payment_id, actor_id):
    """Director replay of a confirmed pooled payment whose subscriber credit
    failed — money is already in the ledger, so only renew re-runs."""
    cursor.execute(
        """
        SELECT id, client_id, subscriber_id, amount, mpesa_receipt,
               account_reference, status, credit_status
        FROM gateway_payments WHERE id = %s FOR UPDATE
        """,
        (str(payment_id or "")[:36],),
    )
    row = cursor.fetchone()
    if not row:
        return None, "That payment could not be found."
    if row["status"] != "confirmed":
        return None, "Only confirmed payments can be retried."
    if row.get("credit_status") != "failed":
        return None, "This payment's credit did not fail — nothing to retry."
    if not row.get("client_id") or not row.get("subscriber_id"):
        return None, "The payment has no subscriber to credit."
    cursor.execute(
        "SELECT package_id FROM pppoe_subscribers WHERE id = %s",
        (row["subscriber_id"],),
    )
    package_id = (cursor.fetchone() or {}).get("package_id")
    credited = _fulfil_c2b_credit(
        cursor, row["client_id"], row["subscriber_id"],
        row["amount"], row["mpesa_receipt"], package_id,
    )
    if not credited:
        return None, "The credit is still failing — check the subscriber's package."
    cursor.execute(
        "UPDATE gateway_payments SET credit_status = 'ok' WHERE id = %s",
        (row["id"],),
    )
    gateway_store.audit(
        cursor, row["client_id"], "employee", actor_id, "payment.credit.retried",
        new={"paymentId": row["id"], "receipt": row.get("mpesa_receipt")},
    )
    return {"id": row["id"], "creditStatus": "ok"}, ""


# --- Payout results -------------------------------------------------------------


def process_payout_result(connect, endpoint, payload):
    """Result or timeout for a submitted payout — status update, ledger
    finalization, batch rollup and the notifications all land in one
    transaction, so a duplicate callback is a strict no-op."""
    result = ((payload or {}).get("Result") or {})
    originator = result.get("OriginatorConversationID")
    conversation = result.get("ConversationID")
    timed_out = endpoint.endswith("/timeout")
    if timed_out:
        status, receipt, error = "timed_out", None, "Daraja reported a queue timeout."
    else:
        code = str(result.get("ResultCode", ""))
        status = "confirmed" if code == "0" else "failed"
        receipt = _result_receipt(result)
        error = result.get("ResultDesc")
    with connect() as db:
        with db.cursor() as cursor:
            payout = gateway_store.apply_payout_result(
                cursor, originator, conversation, status, receipt=receipt, error=error,
                extra_ids=_inner_conversation_ids(result),
            )
            if payout:
                # Refresh the row — apply_payout_result just rewrote it.
                cursor.execute(
                    "SELECT * FROM gateway_payouts WHERE id = %s", (payout["id"],)
                )
                payout = cursor.fetchone() or payout
                gateway_store.finalize_payout_outcome(cursor, payout, receipt=receipt)
                _notify_payout_outcome(cursor, payout, status, receipt, error)
            db.commit()
    if payout:
        print(
            f"event=gateway-payout payout={str(payout['id'])[:8]} state={status}",
            flush=True,
        )


def _inner_conversation_ids(result):
    """Transaction Status answers echo the original transaction's
    OriginatorConversationID inside ResultParameters."""
    ids = []
    for item in ((result.get("ResultParameters") or {}).get("ResultParameter") or []):
        if item.get("Key") in ("OriginatorConversationID", "OriginalConversationID"):
            ids.append(item.get("Value"))
    return ids


def _notify_payout_outcome(cursor, payout, status, receipt, error):
    import gateway_notify

    amount = payout.get("amount")
    where = f"{payout.get('destination_type') or ''} {gateway_store.mask_msisdn(payout.get('destination_value'))}"
    if status == "confirmed":
        notice = gateway_notify.notice(
            "client", "payout_delivered", "Settlement paid",
            f"KES {amount} sent to {where.strip()} — ref {receipt or 'pending'}",
            client_id=payout.get("client_id"),
        )
    elif status == "timed_out":
        notice = gateway_notify.notice(
            "company", "payout_review", "Payout timed out — verify before action",
            f"KES {amount} to {where.strip()} queued past Daraja's timeout; run Transaction Status before retrying.",
            client_id=payout.get("client_id"),
        )
    else:
        notice = gateway_notify.notice(
            "company", "payout_failed", "Payout failed",
            f"KES {amount} to {where.strip()}: {str(error or '')[:120]}",
            client_id=payout.get("client_id"),
        )
    gateway_notify.send(cursor, notice)


def _result_receipt(result):
    for item in ((result.get("ResultParameters") or {}).get("ResultParameter") or []):
        if item.get("Key") in ("TransactionID", "ReceiptNo"):
            return item.get("Value")
    return None


# --- Account Balance ------------------------------------------------------------


def process_account_balance(connect, payload):
    """Store the async Account Balance answer — the scheduler reads
    last_known_balance when deciding whether a batch can be covered. A
    failed or unparseable result never overwrites the last good figure."""
    result = ((payload or {}).get("Result") or {})
    if int(result.get("ResultCode") or -1) != 0:
        return
    balance = parse_account_balance(result)
    if balance is None:
        return
    with connect() as db:
        with db.cursor() as cursor:
            gateway_store.record_balance_check(cursor, balance)
            db.commit()


def parse_account_balance(result):
    """Daraja returns accounts as "Name|Currency|min|current|available|reserved|uncleared"
    blocks joined by '&'. Take the sum of available balances; None when the
    body can't be understood (never guess a float)."""
    from decimal import Decimal, InvalidOperation

    for item in ((result.get("ResultParameters") or {}).get("ResultParameter") or []):
        if item.get("Key") != "AccountBalance":
            continue
        total = Decimal("0")
        found = False
        for block in str(item.get("Value") or "").split("&"):
            fields = block.split("|")
            if len(fields) >= 5:
                try:
                    total += Decimal(fields[4].strip() or "0")
                    found = True
                except InvalidOperation:
                    continue
        return total if found else None
    return None


# --- Stale-payment sweep --------------------------------------------------------


def sweep(connect):
    """Resolve STK rows nobody is still asking about — pooled payments parked
    in gateway_payments, and non-pooled requests whose portal poll went away.
    Verified payments still credit; expired prompts fail so the ops views
    stay honest."""
    import portal_server

    with connect() as db:
        with db.cursor() as cursor:
            stale = gateway_store.stale_initiated_payments(cursor, STK_STALE_MINUTES)
            recheck = gateway_store.failed_payment_rechecks(cursor, STK_STALE_MINUTES)
            direct = gateway_store.direct_stk_candidates(cursor, STK_STALE_MINUTES)
            clients = {
                row["client_id"]
                for row in stale + recheck + direct
                if row.get("client_id")
            }
            settings_by_client = {}
            for client_id in clients:
                settings_by_client[client_id] = portal_server.daraja_settings(cursor, client_id)
    for row in stale:
        try:
            checkout_id = row["checkout_id"]
            settings = settings_by_client.get(row.get("client_id"))
            if not settings or not settings.get("gateway_pool"):
                continue
            verified = _verify_stk(settings, checkout_id)
            if verified is None:
                continue
            if verified == "paid":
                _credit_stk(connect, checkout_id, None, None, "", None)
            elif not _age_ok(row):
                _fail_stk(connect, checkout_id, "expired", "The prompt expired before it was paid.", None)
        except Exception as error:
            print(f"event=gateway-sweep checkout={str(row.get('checkout_id'))[-6:]} error={type(error).__name__}", flush=True)
    # Rows already marked failed get one more look on a spaced schedule — a
    # premature cancel/timeout callback can mark a payment that still lands,
    # and nobody may be left polling to catch it.
    for row in recheck:
        try:
            checkout_id = row["checkout_id"]
            settings = settings_by_client.get(row.get("client_id"))
            if not settings or not settings.get("gateway_pool"):
                continue
            verified = _verify_stk(settings, checkout_id)
            if verified is None:
                continue  # unreachable — try again on the next pass
            with connect() as db:
                with db.cursor() as cursor:
                    gateway_store.mark_payment_verified(cursor, checkout_id)
                db.commit()
            if verified == "paid":
                _credit_stk(connect, checkout_id, None, None, "", None)
        except Exception as error:
            print(f"event=gateway-sweep checkout={str(row.get('checkout_id'))[-6:]} error={type(error).__name__}", flush=True)
    # Non-pooled requests (the client's own Daraja) have no gateway row — when
    # the browser that was polling goes away this is the only code left asking
    # Daraja. Same rule as pooled: a verified 'paid' credits, an expired prompt
    # fails, everything else waits for the next pass.
    for row in direct:
        try:
            checkout_id = row["checkout_id"]
            settings = settings_by_client.get(row.get("client_id"))
            if not settings or settings.get("gateway_pool"):
                continue
            verified = _verify_stk(settings, checkout_id)
            if verified is None:
                continue
            with connect() as db:
                with db.cursor() as cursor:
                    gateway_store.mark_direct_verified(cursor, row["source"], checkout_id)
                db.commit()
            if verified == "paid":
                _fulfil_direct(connect, checkout_id)
            elif row["status"] == "pending" and not _age_ok(row):
                _fail_direct(connect, row["source"], checkout_id, verified)
        except Exception as error:
            print(f"event=gateway-sweep checkout={str(row.get('checkout_id'))[-6:]} error={type(error).__name__}", flush=True)
    # Paid hotspot purchases normally wait for the buyer's Done click. When
    # the captive window died first — killed popup, dead phone, walked away —
    # this pass connects them once the grace window has passed, so a paid
    # bundle is never stranded on the captive side.
    try:
        with connect() as db:
            with db.cursor() as cursor:
                waiting = portal_server.hotspot_unauthorized(cursor, portal_server.HOTSPOT_CONNECT_GRACE)
    except Exception:
        waiting = []
    for row in waiting:
        try:
            pending = portal_server.hotspot_pending_from_row(row)
            with connect() as db:
                with db.cursor() as cursor:
                    vouchers = portal_server.issue_hotspot_vouchers(cursor, pending)
                    db.commit()
            _authorize_hotspot(connect, pending, vouchers)
        except Exception as error:
            print(f"event=hotspot-connect purchase={str(row.get('purchase_id'))[-6:]} error={type(error).__name__}", flush=True)


def _age_ok(row):
    created = row.get("created_at")
    try:
        return (time.time() - created.timestamp()) < STK_EXPIRE_MINUTES * 60
    except (AttributeError, TypeError):
        return False


def _fulfil_direct(connect, checkout_id):
    """Credit a verified non-pooled payment — fulfil_stk_credit's claim
    guards make a repeat call a no-op, so the poll and this sweep can never
    double-credit. The device connects on its Done click or the sweep's
    hotspot_unauthorized pass."""
    pending = None
    vouchers = []
    with connect() as db:
        with db.cursor() as cursor:
            pending, vouchers = fulfil_stk_credit(cursor, checkout_id)
            db.commit()
    if pending and vouchers:
        try:
            import portal_server

            with connect() as db:
                with db.cursor() as cursor:
                    portal_server.notify_hotspot_payment_received(cursor, pending, vouchers)
                    db.commit()
        except Exception as error:
            print(
                f"event=hotspot-payment-sms purchase={str(pending.get('purchase_id'))[-6:]} error={type(error).__name__}",
                flush=True,
            )


def _fail_direct(connect, source, checkout_id, reason):
    """Expired non-pooled prompt — mirror the portal's failed outcome so the
    row stops looking open."""
    reason = str(reason or "The prompt expired before it was paid.")[:255]
    with connect() as db:
        with db.cursor() as cursor:
            if source == "pppoe":
                cursor.execute(
                    "UPDATE pppoe_stk_requests SET status = 'failed', last_error = %s WHERE checkout_id = %s AND status = 'pending'",
                    (reason, str(checkout_id or "")[:64]),
                )
            else:
                cursor.execute(
                    "UPDATE hotspot_purchases SET status = 'failed' WHERE checkout_id = %s AND status = 'pending'",
                    (str(checkout_id or "")[:64],),
                )
            db.commit()
