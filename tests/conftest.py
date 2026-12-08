import functools
import time
import urllib.error
from xml.etree import ElementTree

import pytest

from helpers import (
    fetch,
    new_session,
    start_server,
    terminal_query,
    terminate,
    wait_for_screen,
)


class Server:
    """A running server, and the terminals a test opens on it."""

    def __init__(self, port, base):
        self.port, self.base = port, base
        # the session ID of each terminal, by the name the test uses
        self.sessions = {}

    def terminal(self, name, keys=""):
        if name not in self.sessions:
            self.sessions[name] = new_session(f"{self.base}u")
        # POST, as the browser does, so that large input fits.
        response = fetch(f"{self.base}u", terminal_query(self.sessions[name], keys))
        # The browser can't update the screen from invalid XML.
        ElementTree.fromstring(response.encode())
        return response

    def expect(self, name, keys, pattern):
        send = functools.partial(self.terminal, name)
        return wait_for_screen(send, keys, pattern)

    def end_shell(self, name):
        """End a terminal's shell, and wait until its page is told."""
        keys = "\x15exit\r"
        for attempt in range(50):
            try:
                self.terminal(name, keys)
            except urllib.error.HTTPError as error:
                text = error.read().decode()
                # told that it ended, not that something went wrong with it
                assert error.code == 410 and "has ended. Reload" in text, text
                return
            keys = ""
            time.sleep(0.1)
        raise AssertionError(f"{name} didn't end")


@pytest.fixture
def server():
    process, port, base = start_server()
    try:
        yield Server(port, base)
    finally:
        errors = terminate(process)[1].decode()
    assert "Traceback" not in errors, errors
