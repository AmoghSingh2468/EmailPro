"""
Dry-run transport.

Writes each message to disk as an .eml file and reports success, without
contacting a mail server. This is the default for a new account, and it
exists for three reasons:

  * the whole application can be demonstrated, end to end, with no
    credentials and no network;
  * the test suite exercises the real campaign engine rather than a mock;
  * nobody's first experiment with a contact list lands in real inboxes.

Every message it "sends" is a real, openable RFC-822 file, so the output
can be inspected in any mail client to confirm what would have gone out.
"""

import os
import re
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import config
from transports.base import SendResult, Transport


class ConsoleTransport(Transport):
    name = "console"
    label = "Dry run"
    description = (
        "Writes each message to a file instead of sending it. "
        "Nothing leaves the machine. Use this to rehearse a campaign."
    )
    credential_label = "Not required"
    credential_hint = "Dry run needs no credentials."

    def __init__(self, *args, outbox=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.outbox = outbox or os.path.join(config.DATA_DIR, "outbox")

    def open(self):
        os.makedirs(self.outbox, exist_ok=True)

    def close(self):
        pass

    def send(self, to, subject, text_body, html_body=None, headers=None, attachment_path=None):
        self.open()
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = formataddr((self.sender_name, self.sender_email or "dry-run@localhost")) \
            if self.sender_name else (self.sender_email or "dry-run@localhost")
        msg["To"] = to
        msg["Message-ID"] = make_msgid()
        for key, value in (headers or {}).items():
            msg[key] = value
        msg.set_content(text_body)
        if html_body:
            msg.add_alternative(html_body, subtype="html")

        safe = re.sub(r"[^a-zA-Z0-9._@-]", "_", to)[:60]
        index = len(os.listdir(self.outbox))
        path = os.path.join(self.outbox, f"{index:05d}-{safe}.eml")
        try:
            with open(path, "wb") as fh:
                fh.write(bytes(msg))
        except OSError as exc:
            return SendResult(False, f"could not write dry-run file: {exc}", retryable=True)
        return SendResult(True)

    def verify(self):
        self.open()
        return True, f"Dry run ready. Messages are written to {self.outbox}/."
