"""What the frontend sees of a transaction's text."""

from __future__ import annotations

import pytest

from custom_components.fibbers_bridge.finance.redact import redact


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (
            "Betaalverzoek van Alex NL91 ABNA 0417 1643 00 voor hobby",
            "Betaalverzoek van Alex NL..4300 voor hobby",
        ),
        (
            "Pasvolgnr: 003 18-12-2026 14:32 Transactie: AB12C3 Term: CT123456 Apple Pay",
            "18-12-2026 14:32 Apple Pay",
        ),
        ("Example Shop kaart 1234 **** **** 5678", "Example Shop kaart"),
        ("Example Shop ****5678", "Example Shop"),
        (
            "Naam: Example Shop Kenmerk: 2026121800012345 Omschrijving: hobby",
            "Naam: Example Shop Omschrijving: hobby",
        ),
        (
            "Kenmerk: 18-12-2026 14:32 0050001234567890 Example Shop",
            "18-12-2026 14:32 Example Shop",
        ),
        (
            "Kenmerk: 18-12-2026 14:32 AB12C345 Omschrijving: hobby",
            "18-12-2026 14:32 Omschrijving: hobby",
        ),
        ("Kenmerk: 18-12-2026 14:32:05", "18-12-2026 14:32:05"),
        (
            "Kenmerk: 18-12-2026-AB12 Example Shop",
            "Example Shop",
        ),  # a reference that starts as a date
        ("Incasso Machtiging ID: EX-12345 Incassant ID: NL00ZZZ123456780000", "Incasso"),
        ("Bestelling 123456789012 Example Shop", "Bestelling Example Shop"),
        ("Naar Oranje spaarrekening X11112222", "Naar Oranje spaarrekening X ···· 2222"),
        (
            "Example Shop 10.00 op 2026-12-18 pas op de kosten",
            "Example Shop 10.00 op 2026-12-18 pas op de kosten",
        ),
        (None, ""),
    ],
)
def test_redact(raw: str | None, shown: str) -> None:
    assert redact(raw) == shown
