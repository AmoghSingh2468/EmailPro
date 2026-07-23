"""
SMTP transport, defaulting to Gmail.

The interesting part is not the sending, it is the error classification.
SMTP replies in the 5xx range mean the address will never work and the
contact should be suppressed; 4xx means the server is busy or throttling
and the same address should be tried again later. Treating both as
"failed" — as the first version of this project did — silently discards
deliverable contacts and keeps retrying dead ones.
"""

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import config
from transports.base import SendResult, Transport, TransportError

PERMANENT_CODES = {500, 501, 503, 510, 511, 512, 513, 517, 550, 551, 553, 554}
RETRYABLE_CODES = {421, 450, 451, 452, 454, 471}


class SMTPTransport(Transport):
    name = "smtp"
    label = "Gmail / SMTP"
    description = "Sends through your own mailbox. Free, and capped at roughly 500 a day."
    credential_label = "App password"
    credential_hint = (
        "A 16-character Gmail App Password, not your account password. "
        "Generate one at myaccount.google.com under Security, with 2-Step Verification on."
    )

    def __init__(self, *args, host=None, port=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.host = host or config.SMTP_HOST
        self.port = port or config.SMTP_PORT
        self.server = None

    def open(self):
        if not self.sender_email or not self.credential:
            raise TransportError(
                "No sender address or app password saved. Add them in Settings."
            )
        try:
            context = ssl.create_default_context()
            self.server = smtplib.SMTP_SSL(
                self.host, self.port, context=context, timeout=config.SMTP_TIMEOUT
            )
        except OSError as exc:
            raise TransportError(
                f"Could not reach {self.host}:{self.port}. Check the network connection. ({exc})"
            ) from exc
        try:
            self.server.login(self.sender_email, self.credential)
        except smtplib.SMTPAuthenticationError as exc:
            self.close()
            raise TransportError(
                "The mail server rejected that address and app password. "
                "Gmail needs a 16-character App Password, not your login password."
            ) from exc
        except smtplib.SMTPException as exc:
            self.close()
            raise TransportError(f"Could not sign in to the mail server: {exc}") from exc

    def close(self):
        if self.server is not None:
            try:
                self.server.quit()
            except Exception:
                pass
            self.server = None

    def _build(self, to, subject, text_body, html_body, headers, attachment_path):
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = formataddr((self.sender_name, self.sender_email)) if self.sender_name \
            else self.sender_email
        msg["To"] = to
        msg["Message-ID"] = make_msgid()
        for key, value in (headers or {}).items():
            msg[key] = value

        msg.set_content(text_body)
        if html_body:
            msg.add_alternative(html_body, subtype="html")

        if attachment_path:
            import mimetypes
            import os

            with open(attachment_path, "rb") as fh:
                data = fh.read()
            guessed, _ = mimetypes.guess_type(attachment_path)
            maintype, subtype = (guessed or "application/octet-stream").split("/", 1)
            msg.add_attachment(
                data, maintype=maintype, subtype=subtype,
                filename=os.path.basename(attachment_path),
            )
        return msg

    def send(self, to, subject, text_body, html_body=None, headers=None, attachment_path=None):
        if self.server is None:
            self.open()
        try:
            msg = self._build(to, subject, text_body, html_body, headers, attachment_path)
        except OSError as exc:
            return SendResult(False, f"attachment unreadable: {exc}", permanent=True)

        try:
            self.server.send_message(msg)
            return SendResult(True)
        except smtplib.SMTPRecipientsRefused as exc:
            code = next(iter(exc.recipients.values()))[0] if exc.recipients else 550
            return SendResult(
                False, f"rejected ({code})",
                retryable=code in RETRYABLE_CODES, permanent=code in PERMANENT_CODES,
            )
        except smtplib.SMTPResponseException as exc:
            return SendResult(
                False, f"{exc.smtp_code}: {exc.smtp_error}",
                retryable=exc.smtp_code in RETRYABLE_CODES,
                permanent=exc.smtp_code in PERMANENT_CODES,
            )
        except smtplib.SMTPServerDisconnected:
            self.server = None
            return SendResult(False, "server disconnected", retryable=True)
        except Exception as exc:  # noqa: BLE001 - transport must not crash the run
            return SendResult(False, str(exc), retryable=True)
