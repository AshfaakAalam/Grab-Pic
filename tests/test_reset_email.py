import smtplib
import unittest
from unittest.mock import patch

from app.core.config import Settings
from app.services.reset_email import send_reset_email


class ResetMailTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(
            database_url="postgresql+psycopg:///unused", _env_file=None,
            smtp_host="smtp.gmail.com", smtp_port=587, smtp_username="sender@example.org",
            smtp_password="test-only", smtp_from="sender@example.org",
        )

    @patch("app.services.reset_email.time.sleep")
    @patch("app.services.reset_email.smtplib.SMTP_SSL")
    @patch("app.services.reset_email.smtplib.SMTP")
    def test_gmail_disconnect_before_submission(self, smtp, tls, sleep):
        smtp.return_value.login.side_effect = smtplib.SMTPServerDisconnected("dropped")
        with self.assertLogs("app.services.reset_email", "WARNING"):
            send_reset_email(self.settings, "guest@example.org", "test-token")
        smtp.return_value.send_message.assert_not_called()
        self.assertEqual(tls.call_args.args, ("smtp.gmail.com", 465))
        self.assertTrue(tls.call_args.kwargs["context"].check_hostname)
        tls.return_value.login.assert_called_once()
        tls.return_value.send_message.assert_called_once()

    @patch("app.services.reset_email.smtplib.SMTP_SSL")
    @patch("app.services.reset_email.smtplib.SMTP")
    def test_no_retry_on_rejection_or_uncertain_submission(self, smtp, tls):
        with self.assertLogs("app.services.reset_email", "ERROR"):
            smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, b"rejected")
            send_reset_email(self.settings, "guest@example.org", "test-token")
            smtp.return_value.login.side_effect = None
            smtp.return_value.send_message.side_effect = smtplib.SMTPServerDisconnected("dropped")
            send_reset_email(self.settings, "guest@example.org", "test-token")
        smtp.return_value.send_message.assert_called_once()
        tls.assert_not_called()
