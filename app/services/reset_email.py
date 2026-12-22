import logging
import smtplib
import ssl
import time
from datetime import timedelta
from email.message import EmailMessage

from app.core.config import Settings

logger = logging.getLogger(__name__)
RESET_LIFETIME = timedelta(minutes=30)


def send_reset_email(settings: Settings, address: str, token: str) -> None:
    # A URL fragment keeps the secret out of HTTP request lines and access logs.
    link = f"{settings.app_base_url}auth/reset-password#{token}"
    minutes = RESET_LIFETIME // timedelta(minutes=1)
    stage = "message preparation"
    try:
        message = EmailMessage()
        message["Subject"] = "Reset your GrabPic password"
        message["From"] = settings.smtp_from
        message["To"] = address
        message.set_content(
            f"Open this link within {minutes} minutes to choose a new GrabPic password.\n\n"
            f"{link}\n\n"
            "You can use this link once. If you didn't request it, ignore this email. "
            "Your password will stay the same.\n"
        )
        host, port = settings.smtp_host, settings.smtp_port
        context = ssl.create_default_context()
        # Allow a local test inbox on port 1025 without credentials.
        local = host in {"localhost", "127.0.0.1", "::1"} and port == 1025
        for attempt in range(2):
            try:
                stage = "connection"
                if port == 465:
                    client = smtplib.SMTP_SSL(host, port, timeout=20, context=context)
                else:
                    client = smtplib.SMTP(host, port, timeout=20)
                with client:
                    if port != 465 and (not local or settings.smtp_username):
                        stage = "STARTTLS"
                        client.ehlo()
                        client.starttls(context=context)
                    stage = "EHLO"
                    client.ehlo()
                    if settings.smtp_username:
                        stage = "authentication"
                        client.login(settings.smtp_username, settings.smtp_password.get_secret_value())
                    # Once submission starts a disconnect leaves acceptance uncertain.
                    stage = "message submission"
                    client.send_message(message)
                    stage = "connection shutdown"
                    logging.getLogger("uvicorn.error").info(
                        "SMTP accepted the GrabPic password reset message on port %s", port
                    )
                return
            except smtplib.SMTPServerDisconnected as exc:
                if attempt or stage != "authentication":
                    raise
                previous_port = port
                if host.lower() == "smtp.gmail.com" and port == 587:
                    port = 465  # Gmail's implicit TLS endpoint, same verified host.
                logger.warning(
                    "SMTP disconnected during authentication on port %s (%s). Retrying once on port %s",
                    previous_port, type(exc.__context__).__name__ if exc.__context__ else "no detail", port,
                )
                time.sleep(1)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        # SMTP exceptions may contain recipient addresses or message contents.
        if stage == "connection shutdown":
            logger.warning("SMTP shutdown failed after acceptance (%s)", type(exc).__name__)
            return
        code = getattr(exc, "smtp_code", None)
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            code = next(iter(exc.recipients.values()))[0] if exc.recipients else None
        logger.error(
            "Password reset delivery failed during %s (%s, SMTP code %s)",
            stage, type(exc).__name__, code if isinstance(code, int) else "unavailable",
        )
