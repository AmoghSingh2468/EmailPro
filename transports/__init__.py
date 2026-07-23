"""Transport registry — the one place that knows which providers exist."""

from transports.base import SendResult, Transport, TransportError
from transports.console import ConsoleTransport
from transports.smtp_transport import SMTPTransport

REGISTRY = {
    ConsoleTransport.name: ConsoleTransport,
    SMTPTransport.name: SMTPTransport,
}

DEFAULT = ConsoleTransport.name


def build(name, sender_email="", sender_name="", credential=""):
    cls = REGISTRY.get(name or DEFAULT, REGISTRY[DEFAULT])
    return cls(sender_email=sender_email, sender_name=sender_name, credential=credential)


def choices():
    return [
        {
            "name": cls.name,
            "label": cls.label,
            "description": cls.description,
            "credential_label": cls.credential_label,
            "credential_hint": cls.credential_hint,
        }
        for cls in REGISTRY.values()
    ]


__all__ = [
    "REGISTRY", "DEFAULT", "build", "choices",
    "Transport", "TransportError", "SendResult",
    "ConsoleTransport", "SMTPTransport",
]
