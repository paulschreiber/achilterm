import re
import socket
import time
from unittest import mock

from helpers import app_screen, new_app_session, running_app, screen_text


def test_prompt_output():
    """Output and large input mustn't wait for the output thread's next look."""

    def appears(app, session, text, keys=""):
        """Seconds until a terminal's screen shows the text."""
        start = time.monotonic()
        while time.monotonic() < start + 10:
            if text in app_screen(app, session, keys, f=1):
                return time.monotonic() - start
            keys = ""
            time.sleep(0.01)
        raise AssertionError(f"{text!r} never appeared")

    # The output thread looks again every second, so several new terminals would
    # together wait much longer than this if creating one didn't wake it.
    with running_app("printf ready; exec cat") as app:
        waited = sum(appears(app, new_app_session(app), "ready") for _ in range(6))
        assert waited < 2, f"new terminals' output took {waited:.1f} s"
    command = "stty raw -echo; printf ready; head -c 200000 | wc -c; sleep 60"
    with running_app(command) as app:
        waited = 0
        for _ in range(4):
            session = new_app_session(app)
            appears(app, session, "ready")
            waited += appears(app, session, "200000", "x" * 200000)
        assert waited < 2, f"large inputs took {waited:.1f} s"
    # A reply to input waits for output that takes a moment to come. Allow much
    # longer than usual, so that a busy machine doesn't fail this.
    command = "stty -echo; printf ready; read x; sleep 0.2; echo answered; sleep 60"
    patched = mock.patch("achilterm.achilterm.OUTPUT_WAIT", 5)
    with patched, running_app(command) as app:
        session = new_app_session(app)
        appears(app, session, "ready")
        start = time.monotonic()
        screen = app_screen(app, session, "\r")
        assert "answered" in screen, screen
        # and no longer than that output takes
        assert time.monotonic() - start < 4, "the reply waited too long"


def test_shared_server(server):
    """Several terminals on one server."""
    # An idle connection must not block other requests.
    with socket.create_connection(("127.0.0.1", server.port)):
        server.terminal("first")
        server.terminal("second")

        # Ending one session must leave the others working.
        server.end_shell("first")
        server.expect("second", "echo marker$((40+2))\r", "marker42")
        server.terminal("third")

        # A large paste must arrive complete.
        # The command line mustn't match: it's echoed before echo is off.
        command = "stty raw -echo; echo ready$((1+1)); head -c $((50000*2)) | wc -c"
        server.expect("third", command + "\r", "ready2")
        server.expect("third", "x" * 100000, "100000")

        # Split characters, invalid bytes and terminal queries in the output
        # must not stop screen updates for any session.
        server.terminal("fourth")
        server.expect(
            "fourth",
            "printf '\\303'; sleep 0.5; printf '\\251 \\377\\n'; echo ok$((5+5))\r",
            "ok10",
        )
        server.expect(
            "fourth",
            "stty raw -echo; printf '\\033[c'; head -c 5 | od -An -c; stty sane\r",
            r"\[\s+\?\s+6\s+c",
        )
        server.expect("second", "echo still$((6+6))\r", "still12")

        # Characters beyond Latin-1 must appear as written, in the usual
        # colors, and control characters must not break the response.
        server.terminal("fifth")
        text = "\u00e9\u20ac\u03bb\u0416\u2500\u4e2d\U0001f600"
        # C0 and C1 controls, DEL, a noncharacter, a direction override and
        # a line separator.
        controls = "\x01\x02\x0e\x0f\x7f\x85\ufffe\u202e\u2028"
        octal = "".join(f"\\{byte:03o}" for byte in (controls + text).encode())
        screen = server.expect(
            "fifth",
            f"printf '<{octal}>\\n'; echo end$((7+7))\r",
            "end14",
        )
        assert f"<{text}>" in screen_text(screen), screen
        colors = set(re.findall(r'class="f(\d+) b(\d+)"', screen))
        assert colors <= {("7", "0"), ("7", "1")}, colors
