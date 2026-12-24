"""The help page and README must keep up with what the app offers."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HELP = (ROOT / "help.html").read_text()
README = (ROOT / "README.md").read_text()


@pytest.mark.parametrize("feature", [
    "Grafana Bridge", "call home", "performance monitoring", "file audit logging",
    "NFS", "SMB", "S3", "secure_path", "421",
])
def test_help_page_mentions_what_the_app_does(feature):
    assert feature.lower() in HELP.lower()


@pytest.mark.parametrize("doc", [HELP, README], ids=["help.html", "README.md"])
def test_docs_do_not_offer_the_removed_swift_object_protocol(doc):
    assert "Swift" not in doc


def test_readme_verifies_the_rpm_signature_explicitly():
    """dnf does not check the signature of a local package by default."""
    assert "rpm --checksig" in README
