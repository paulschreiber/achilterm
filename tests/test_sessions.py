import logging
import re
import sys
import threading
import time
from unittest import mock

import pytest

from achilterm.sessions import DEFAULT_TIMEOUT, MINIMUM_TIMEOUT
from helpers import (
    app_expect,
    app_screen,
    is_running,
    new_app_session,
    post,
    refusal,
    running_app,
    screen_text,
    screens_until_ended,
    terminal_query,
    wait_until,
)


def test_expiry():
    # Runs the application here, to use a timeout shorter than the command allows.
    with running_app("while :; do echo busy; sleep 1; done", timeout=2) as app:
        sessions, pids = {}, {}
        for name in ("shown", "left"):
            sessions[name] = new_app_session(app)
            pids[name] = app.multi.proc[sessions[name]].pid
            assert post(app, sessions[name]).status_code == 200
        # A terminal closes once no page asks for it, even while it has output,
        # and stays open while one does.
        for attempt in range(50):
            time.sleep(0.2)
            assert post(app, sessions["shown"]).status_code == 200
            # Go on past the timeout, so that "shown" has to outlast it.
            if attempt > 12 and not is_running(pids["left"]):
                break
        assert is_running(pids["shown"]), "a shown terminal was closed"
        assert not is_running(pids["left"]), "an abandoned terminal stayed open"
        # Its page is told, every time, and gets no new terminal.
        for attempt in range(2):
            response = post(app, sessions["left"])
            assert response.status_code == 410, response.status
            assert "disconnected. Reload" in response.text, response.text
        assert len(app.multi.proc) == 1, app.multi.proc


def test_unused():
    """A new terminal closes soon if its page never asks for it again."""
    with running_app("sleep 60") as app:
        unused, used = new_app_session(app), new_app_session(app)
        assert post(app, used).status_code == 200

        def age(seconds):
            for proc in app.multi.proc.values():
                proc.seen -= seconds
            app.multi.expire()

        with app.multi.lock:
            # A slowed page may take this long to ask again.
            age(MINIMUM_TIMEOUT - 10)
            assert list(app.multi.proc) == [unused, used]
            age(11)
            assert list(app.multi.proc) == [used]

    # However long the timeout, the clock arithmetic copes, both for open
    # terminals and for the last screens of ended ones.
    with running_app("read line", timeout=10**400) as app:
        ended, running = new_app_session(app), new_app_session(app)
        for session in (ended, running):
            assert post(app, session).status_code == 200
        post(app, ended, "\r")
        assert wait_until(lambda: ended in app.multi.last_screens)
        app.multi.expire()
        assert list(app.multi.proc) == [running], app.multi.proc
        assert ended in app.multi.last_screens, app.multi.last_screens


def test_output_fault(caplog):
    """If one terminal's output can't be handled, only that one is closed."""

    def fail(*args):
        raise RuntimeError("deliberate failure for this test")

    with running_app("while :; do echo busy; sleep 1; done") as app:
        other = new_app_session(app)
        # reading the output, then drawing the screen
        for method in ("write", "dumphtml"):
            session = new_app_session(app)
            caplog.clear()
            setattr(app.multi.proc[session].term, method, fail)
            for attempt in range(50):
                time.sleep(0.2)
                response = post(app, session)
                if response.status_code != 200:
                    break
            assert response.status_code == 410, response.status
            assert "server error" in response.text, response.text
            errors = [(record.name, record.exc_info[0]) for record in caplog.records]
            assert errors == [("achilterm.sessions", RuntimeError)], errors
        assert post(app, other).status_code == 200
        assert app.multi.thread.is_alive()


def test_slow_output_doesnt_hold_up_other_sessions():
    """While one terminal's output is being drawn, the others are still served."""
    with running_app("while :; do echo busy; sleep 1; done") as app:
        slow = new_app_session(app)
        other = new_app_session(app)
        reading, release = threading.Event(), threading.Event()
        write = app.multi.proc[slow].term.write

        def stall(data):
            reading.set()
            release.wait(10)
            return write(data)

        app.multi.proc[slow].term.write = stall
        try:
            assert reading.wait(5), "its output was never read"
            start = time.monotonic()
            assert post(app, other).status_code == 200
            assert new_app_session(app)
            assert time.monotonic() - start < 3
        finally:
            release.set()
        # and what was held is drawn when it's let go
        assert wait_until(lambda: "busy" in screen_text(app_screen(app, slow, f=1)))


def test_end_of_output():
    """A terminal closes when a read returns nothing, as on macOS and BSD, but not
    when there's nothing to read yet."""
    with running_app("sleep 30") as app:
        session = new_app_session(app)
        # Hold the lock so that only these reads happen.
        with app.multi.lock:
            # Failing to send input leaves the output still to be read.
            with mock.patch("os.write", side_effect=OSError):
                app.multi.proc_write(session, "x")
            assert session in app.multi.proc, "closed before its output was read"
            assert not app.multi.proc[session].input
            # Having nothing to read yet isn't the end.
            with mock.patch("os.read", side_effect=BlockingIOError):
                app.multi.proc_read(session)
            assert session in app.multi.proc, "a live terminal was closed"
            with mock.patch("os.read", return_value=b""):
                app.multi.proc_read(session)
            assert session not in app.multi.proc, "the terminal stayed open"
        screens_until_ended(app, session)


def test_last_output(caplog):
    """A page receives what a command printed last, then hears that it ended."""

    def end_command(app):
        """A session whose command has ended before its page asked again."""
        session = new_app_session(app)
        app.multi.proc_write(session, "\r")
        assert wait_until(lambda: session in app.multi.last_screens), "not kept"
        return session

    with running_app("read x; echo last words") as app:
        session = end_command(app)
        screens = screens_until_ended(app, session)
        assert len(screens) == 1 and "last words" in screens[0], screens

        # A page that lost the reply gets the screen again when it asks for it.
        session = end_command(app)
        for attempt, extra in enumerate(({}, {"f": 1}, {"f": 1})):
            response = post(app, session, **extra)
            assert response.status_code == 200, (attempt, response.status)
            response.decode_content()
            assert "last words" in screen_text(response.text), attempt
        assert post(app, session).status_code == 410
        assert session not in app.multi.last_screens

        # The screen waits as long as a live session would, so less for a page that
        # has asked only once, and again each time it's sent.
        def time_left(session):
            proc = app.multi.last_screens[session]
            return proc.seen + app.multi.idle_limit(proc) - time.monotonic()

        def about(limit, session):
            return limit - 10 < time_left(session) <= limit

        def age(sessions, seconds):
            sessions[session].seen -= seconds

        def expired(session):
            with app.multi.lock:
                app.multi.expire()
                return session not in app.multi.last_screens

        # A page that has asked once, and doesn't come back, is soon given up on.
        session = end_command(app)
        assert about(MINIMUM_TIMEOUT, session), time_left(session)
        age(app.multi.last_screens, MINIMUM_TIMEOUT + 1)
        assert expired(session)
        assert post(app, session).status_code == 410

        # Asking again, here after the end, shows that the page got its ID.
        session = end_command(app)
        post(app, session)
        assert about(DEFAULT_TIMEOUT, session), time_left(session)
        age(app.multi.last_screens, DEFAULT_TIMEOUT - 10)
        assert post(app, session, f=1).status_code == 200
        assert about(DEFAULT_TIMEOUT, session), time_left(session)
        age(app.multi.last_screens, DEFAULT_TIMEOUT + 1)
        assert expired(session)

        # The wait starts when the command ends, however long ago the page asked,
        # and input the command never read is dropped.
        session = new_app_session(app)
        post(app, session)
        with app.multi.lock:
            age(app.multi.proc, DEFAULT_TIMEOUT - 5)
            app.multi.proc[session].input += b"never read"
            with mock.patch("os.read", return_value=b""):
                app.multi.proc_read(session)
        assert about(DEFAULT_TIMEOUT, session), time_left(session)
        assert not app.multi.last_screens[session].input

        # If it can't be drawn, the page is told why the session ended.
        session = end_command(app)
        app.multi.last_screens[session].term.dumphtml = None
        caplog.clear()
        response = post(app, session)
        names = [record.name for record in caplog.records]
        assert "achilterm.sessions" in names, "the error wasn't logged"
        assert response.status_code == 410, response.status
        assert "server error" in response.text, response.text


def test_close_reasons():
    """Only so many ended sessions are remembered."""
    with running_app("sleep 30") as app:
        with mock.patch("achilterm.sessions.CLOSE_REASONS", 2):
            for key in "abc":
                app.multi.remember_reason(key, "because")
        assert list(app.multi.close_reasons) == ["b", "c"], app.multi.close_reasons


def test_ended_session_is_not_reused(server):
    # A tab whose shell has ended must never reach a newer terminal. On a new
    # server, the next terminal reuses the ended one's file descriptor.
    server.terminal("stale")
    server.end_shell("stale")
    server.terminal("newer")
    server.expect("newer", "echo private$((20+1))\r", "private21")
    query = terminal_query(server.sessions["stale"], "\x15echo intruder$((30+1))\r")
    code, text = refusal(f"{server.base}u", query)
    assert code == 410, (code, text)
    time.sleep(1)
    screen = server.terminal("newer", " ")
    assert "intruder31" not in screen_text(screen), screen_text(screen)
    server.end_shell("newer")


def test_end_is_logged(caplog):
    caplog.set_level(logging.INFO, logger="achilterm.sessions")

    def lines():
        return [
            record.getMessage()
            for record in caplog.records
            if record.name == "achilterm.sessions"
            and record.getMessage().startswith("Terminal for ")
        ]

    with running_app("exit 255") as app:
        # For the address itself that the proxy reports, not its /64 network.
        forwarded = {"X-Forwarded-For": "198.51.100.1, 2001:db8:1:2:3:4:5:6"}
        assert post(app, headers=forwarded).status_code == 200
        assert wait_until(lines), "nothing was logged"
        assert re.fullmatch(
            r"Terminal for 2001:db8:1:2:3:4:5:6 ended with status 255 after \d+ s",
            lines()[0],
        )
        # Without a proxy, nobody is named.
        caplog.clear()
        assert post(app).status_code == 200
        assert wait_until(lines), "nothing was logged"
        assert re.fullmatch(
            r"Terminal for - ended with status 255 after \d+ s", lines()[0]
        )

    # A terminal that its page closes has no status, though ssh, which is ended by
    # a signal with 255 once logged in, is no different from a failed login then.
    caplog.clear()
    with running_app("trap 'exit 255' TERM HUP; echo ready; sleep 60 & wait") as app:
        session = new_app_session(app)
        # The whole screen each time: it may have been drawn before the first asking.
        app_expect(app, session, "", "ready", f="1")
        post(app, session, x="1")
        assert wait_until(lines), "nothing was logged"
        assert re.fullmatch(
            r"Terminal for - was closed after \d+ s because the page was closed",
            lines()[0],
        )
        # Not logged again when it has been collected.
        assert wait_until(lambda: not app.multi.ending)
        assert len(lines()) == 1


@pytest.mark.skipif(
    sys.platform != "linux", reason="only Linux ends a terminal that a command closed"
)
def test_close_of_terminal_is_not_a_status(caplog):
    caplog.set_level(logging.INFO, logger="achilterm.sessions")
    # A command that closes its terminal and goes on is hung up on, which isn't
    # a status that says how it ended.
    with running_app("exec 0<&- 1>&- 2>&-; sleep 60") as app:
        assert post(app).status_code == 200
        assert wait_until(
            lambda: any(" was closed after " in m for m in caplog.messages), seconds=8
        ), caplog.messages
        assert not any("status" in m for m in caplog.messages)
