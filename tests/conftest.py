import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import biosimilar


def make_row(
    name="Examplezumab-abcd",
    approval_date="01/01/2026",
    reference_product="Example (exampleumab)",
    links=None,
    summary="",
):
    """Build a sample row. Includes 'pharmacist_summary' (default "") since real rows
    passed to build_email() always have it, added by summarize_new_products()."""
    return {
        "biosimilar_name": name,
        "approval_date": approval_date,
        "reference_product": reference_product,
        "more_information": links if links is not None else [
            {"text": "Package Insert", "url": f"https://www.fda.gov/{name}.pdf"}
        ],
        "pharmacist_summary": summary,
    }


@pytest.fixture
def snapshot_path(tmp_path, monkeypatch):
    """Redirect the module's snapshot dir/file into a tmp_path so tests never touch
    the real ~/.biosimilars directory."""
    snapshot_dir = tmp_path / ".biosimilars"
    snapshot_file = snapshot_dir / "biosimilar_products.csv"
    monkeypatch.setattr(biosimilar, "SNAPSHOT_DIR", snapshot_dir)
    monkeypatch.setattr(biosimilar, "SNAPSHOT_PATH", snapshot_file)
    return snapshot_file


@pytest.fixture
def email_env(monkeypatch):
    """Set valid values for the email-related module globals send_email() reads."""
    monkeypatch.setattr(biosimilar, "EMAIL_FROM", "sender@example.com")
    monkeypatch.setattr(biosimilar, "GMAIL_APP_PASSWORD", "app-password")
    monkeypatch.setattr(biosimilar, "EMAIL_TO", "pharmacist@example.com")
