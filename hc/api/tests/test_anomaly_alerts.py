from __future__ import annotations

from datetime import timedelta as td
from unittest.mock import Mock, patch

from django.core import mail
from django.utils.timezone import now

from hc.api.management.commands.sendalerts import Command, notify_anomaly
from hc.api.models import Channel, Check, Ping
from hc.test import BaseTestCase


class AnomalyAlertsTestCase(BaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.check = Check.objects.create(
            project=self.project, name="Nightly backup", anomaly_enabled=True
        )

        self.channel = Channel(project=self.project, kind="email")
        self.channel.value = "alice@example.org"
        self.channel.email_verified = True
        self.channel.save()
        self.channel.checks.add(self.check)

    def add_pings(self, hours_since_last: float) -> None:
        """Add 12 daily pings, then one more hours_since_last hours later."""
        t = now() - td(days=30)
        for i in range(12):
            t += td(hours=24)
            Ping.objects.create(owner=self.check, created=t)
        t += td(hours=hours_since_last)
        Ping.objects.create(owner=self.check, created=t)
        self.check.check_anomaly(t)
        self.check.refresh_from_db()

    def test_anomaly_queues_a_warning(self) -> None:
        self.add_pings(31)
        self.assertTrue(self.check.anomaly_open)
        self.assertTrue(self.check.anomaly_alert_pending)

    def test_normal_ping_queues_nothing(self) -> None:
        self.add_pings(24)
        self.assertFalse(self.check.anomaly_open)
        self.assertFalse(self.check.anomaly_alert_pending)

    def test_second_anomaly_in_a_row_is_not_queued_again(self) -> None:
        self.add_pings(31)
        Check.objects.filter(id=self.check.id).update(anomaly_alert_pending=False)

        t = now() + td(hours=40)
        Ping.objects.create(owner=self.check, created=t)
        self.check.check_anomaly(t)
        self.check.refresh_from_db()

        self.assertTrue(self.check.anomaly_open)
        self.assertFalse(self.check.anomaly_alert_pending)

    def test_normal_ping_closes_the_anomaly(self) -> None:
        self.add_pings(31)
        last = Ping.objects.filter(owner=self.check).order_by("-created")[0].created
        t = last + td(hours=24)
        Ping.objects.create(owner=self.check, created=t)
        self.check.check_anomaly(t)
        self.check.refresh_from_db()

        self.assertFalse(self.check.anomaly_open)

    def test_it_sends_email(self) -> None:
        self.add_pings(31)
        result = notify_anomaly(self.check)

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["alice@example.org"])
        self.assertEqual(message.subject, "ANOMALY | Nightly backup")
        self.assertIn("received a ping at an unusual time", message.body)
        self.assertIn("List-Unsubscribe", message.extra_headers)
        assert result
        self.assertIn("(email) OK", result)

    def test_it_skips_unverified_email(self) -> None:
        self.channel.email_verified = False
        self.channel.save()
        result = notify_anomaly(self.check)

        self.assertEqual(len(mail.outbox), 0)
        assert result
        self.assertIn("Skipped", result)

    def test_it_ignores_other_channel_kinds(self) -> None:
        self.channel.kind = "webhook"
        self.channel.save()
        notify_anomaly(self.check)
        self.assertEqual(len(mail.outbox), 0)

    @patch("hc.api.management.commands.sendalerts.notify_anomaly")
    def test_process_one_anomaly(self, mock_notify: Mock) -> None:
        self.add_pings(31)
        mock_notify.return_value = None

        command = Command(stdout=Mock())
        self.assertTrue(command.process_one_anomaly())
        command.executor.shutdown(wait=True)

        mock_notify.assert_called_once()
        self.check.refresh_from_db()
        self.assertFalse(self.check.anomaly_alert_pending)

    def test_process_one_anomaly_finds_no_work(self) -> None:
        self.assertFalse(Command(stdout=Mock()).process_one_anomaly())
