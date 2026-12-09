import pathlib

import pytest

UNIT = pathlib.Path(__file__).parent.parent / "achilterm.service"


@pytest.mark.skipif(not UNIT.exists(), reason="the unit isn't in this tree")
def test_unit_signals_only_the_server_when_stopping():
    # With systemd's default, every terminal's ssh is signalled at once, and exits
    # with 255, which the log reports as a failed login that fail2ban counts.
    assert "KillMode=mixed" in UNIT.read_text().splitlines()
