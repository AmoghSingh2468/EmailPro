"""
The sending interface.

Everything above this layer — the worker, the campaign engine, the UI —
talks to a Transport and never to smtplib. Adding a provider means adding
one file that implements `send`, not touching the campaign engine.

`send` returns a SendResult rather than raising for delivery problems,
because the difference between "this address is dead" and "the provider is
rate-limiting us" determines whether the engine retries or suppresses, and
that decision belongs to the transport that understands its own errors.
"""

from dataclasses import dataclass


@dataclass
class SendResult:
    ok: bool
    error: str = ""
    retryable: bool = False
    permanent: bool = False


class TransportError(RuntimeError):
    """Raised for setup problems that make the whole campaign impossible."""


class Transport:
    name = "base"
    label = "Base transport"
    description = ""
    credential_label = "Credential"
    credential_hint = ""

    def __init__(self, sender_email, sender_name="", credential=""):
        self.sender_email = sender_email
        self.sender_name = sender_name
        self.credential = credential

    def from_header(self):
        if self.sender_name:
            return f"{self.sender_name} <{self.sender_email}>"
        return self.sender_email

    def open(self):
        """Establish any connection. Raises TransportError if unusable."""

    def close(self):
        """Tear down. Must be safe to call more than once."""

    def send(self, to, subject, text_body, html_body=None, headers=None,
             attachment_path=None) -> SendResult:
        raise NotImplementedError

    def verify(self):
        """Check credentials without sending. Returns (ok, message)."""
        try:
            self.open()
            self.close()
            return True, "Connection succeeded."
        except TransportError as exc:
            return False, str(exc)
