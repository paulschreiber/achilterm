import pathlib

import pytest

UNIT = pathlib.Path(__file__).parent.parent / "achilterm.service"


@pytest.mark.skipif(not UNIT.exists(), reason="the unit isn't in this tree")
def test_unit_signals_only_the_server_when_stopping():
    # With systemd's default, every terminal's ssh is signalled at once, and exits
    # with 255, which the log reports as a failed login that fail2ban counts.
    assert "KillMode=mixed" in UNIT.read_text().splitlines()


PUBLISH = pathlib.Path(__file__).parent.parent / ".github" / "workflows" / "publish.yml"


@pytest.mark.skipif(not PUBLISH.exists(), reason="the workflow isn't in this tree")
def test_only_a_release_publishes_to_pypi():
    # A run started by hand is a dry run: it must end at TestPyPI, whatever else is
    # changed in the workflow.
    text = PUBLISH.read_text()
    assert (
        "environment: ${{ github.event_name == 'release' && 'pypi' || 'testpypi' }}"
        in text
    )
    assert "https://test.pypi.org/legacy/" in text
    assert "github.event_name == 'release' && 'https://upload.pypi.org/legacy/'" in text
    assert "workflow_dispatch:" in text
