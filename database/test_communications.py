import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import api


DISABLED_ROW = {
    "channel": "sms",
    "endpoint": "https://sms.example.test/send",
    "sender": "ISPCENTRIC",
    "api_key": "saved-key",
    "details": '{"enabled": false, "provider": "custom", "username": "u"}',
}

INCOMPLETE_ROW = {
    "channel": "sms",
    "endpoint": "",
    "sender": "",
    "api_key": "",
    "details": '{"enabled": true}',
}

DISPATCH = {"recipient": "254700000000", "subject": "Test", "detail": "hello"}


class ChannelGateTests(unittest.TestCase):
    """Every client notification funnels through api.send_sms / send_whatsapp /
    send_email — each must refuse before any network work when the channel is
    unconfigured or turned off, so a missing/disabled API can never deliver."""

    def test_sms_turned_off_never_touches_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network use")):
            result = api.send_sms(DISABLED_ROW, "254700000000", "hello")
        self.assertFalse(result["ok"])
        self.assertIn("turned off", result["reason"])

    def test_whatsapp_turned_off_never_touches_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network use")):
            result = api.send_whatsapp(DISABLED_ROW, "254700000000", "hello")
        self.assertFalse(result["ok"])
        self.assertIn("turned off", result["reason"])

    def test_email_turned_off_never_touches_network(self):
        with patch("smtplib.SMTP_SSL", side_effect=AssertionError("network use")), patch(
            "smtplib.SMTP", side_effect=AssertionError("network use")
        ):
            result = api.send_email(DISABLED_ROW, "a@b.c", "Subj", "body")
        self.assertFalse(result["ok"])
        self.assertIn("turned off", result["reason"])

    def test_unconfigured_channels_refuse(self):
        self.assertFalse(api.send_sms(None, "254700000000", "hello")["ok"])
        self.assertFalse(api.send_whatsapp(None, "254700000000", "hello")["ok"])
        self.assertFalse(api.send_email(None, "a@b.c", "Subj", "body")["ok"])

    def test_incomplete_channel_refuses_before_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network use")):
            result = api.send_sms(INCOMPLETE_ROW, "254700000000", "hello")
        self.assertFalse(result["ok"])

    def test_resend_without_channel_refuses(self):
        for channel in ("sms", "whatsapp", "email"):
            result = api.Handler.deliver_dispatch(channel, None, DISPATCH)
            self.assertFalse(result["ok"], channel)


class ScheduledMessageTests(unittest.TestCase):
    def test_scheduled_send_time(self):
        self.assertIsNone(api.Handler._scheduled_send_time(None))
        self.assertIsNone(api.Handler._scheduled_send_time(""))
        future = (datetime.now() + timedelta(hours=2)).isoformat(timespec="minutes")
        parsed = api.Handler._scheduled_send_time(future)
        self.assertIsNotNone(parsed)
        self.assertGreater(parsed, datetime.now())
        past = (datetime.now() - timedelta(hours=1)).isoformat(timespec="minutes")
        with self.assertRaises(api.ApiError):
            api.Handler._scheduled_send_time(past)
        with self.assertRaises(api.ApiError):
            api.Handler._scheduled_send_time("not-a-date")
        far = (datetime.now() + timedelta(days=400)).isoformat(timespec="minutes")
        with self.assertRaises(api.ApiError):
            api.Handler._scheduled_send_time(far)


if __name__ == "__main__":
    unittest.main()
