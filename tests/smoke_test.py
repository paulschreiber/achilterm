"""Check that the built package installs and runs: its command, page and files,
and one terminal. The other tests are run with pytest."""

import subprocess
from importlib.metadata import version

from helpers import (
    COMMAND,
    fetch,
    new_session,
    start_server,
    terminal_query,
    terminate,
    wait_for_screen,
)


def main():
    reported = subprocess.run(
        [COMMAND, "--version"], capture_output=True, text=True, check=True
    ).stdout
    assert version("achilterm-ng") in reported, reported

    server, _, base = start_server()
    try:
        assert "github.com/paulschreiber/achilterm" in fetch(base), "no source link"
        for name in ("achilterm.js", "achilterm.css"):
            assert fetch(base + name), name
        session = new_session(f"{base}u")

        def send(keys):
            return fetch(f"{base}u", terminal_query(session, keys, f=1))

        wait_for_screen(send, "echo marker$((40+2))\r", "marker42")
    finally:
        errors = terminate(server)[1].decode()
    assert "Traceback" not in errors, errors
    print("smoke test passed")


if __name__ == "__main__":
    main()
