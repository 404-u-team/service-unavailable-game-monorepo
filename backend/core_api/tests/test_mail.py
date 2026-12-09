from unittest import TestCase
from unittest.mock import ANY, patch

from src.config import Settings
from src.services import auth


class MailTransportTests(TestCase):
    def test_smtp_transport_options(self):
        for implicit_tls, starttls, port in ((True, True, 465), (False, True, 587), (False, False, 25)):
            with self.subTest(implicit_tls=implicit_tls, starttls=starttls):
                settings = Settings(
                    _env_file=None,
                    smtp_host="mail.example.com",
                    smtp_port=port,
                    smtp_from="sender@example.com",
                    smtp_username="sender@example.com",
                    smtp_password="password",
                    smtp_ssl=implicit_tls,
                    smtp_starttls=starttls,
                )
                with patch.object(auth, "settings", settings), patch.object(
                    auth.smtplib, "SMTP"
                ) as smtp, patch.object(auth.smtplib, "SMTP_SSL") as smtp_ssl:
                    auth.send_mail("player@example.com", "Verify", "Example code")

                if implicit_tls:
                    smtp_ssl.assert_called_once_with(settings.smtp_host, port, timeout=8, context=ANY)
                    smtp.assert_not_called()
                    server = smtp_ssl.return_value.__enter__.return_value
                else:
                    smtp.assert_called_once_with(settings.smtp_host, port, timeout=8)
                    smtp_ssl.assert_not_called()
                    server = smtp.return_value.__enter__.return_value

                methods = [name for name, _, _ in server.method_calls]
                expected = ["starttls"] if starttls and not implicit_tls else []
                self.assertEqual(methods, [*expected, "login", "send_message"])
