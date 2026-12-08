import contextlib
import ctypes
import fcntl
import functools
import os
import re
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

import pytest

from achilterm.achilterm import STOP_SIGNALS
from helpers import (
    COMMAND,
    announced_address,
    app_screen,
    connection_refused,
    fetch,
    is_collected,
    is_running,
    new_app_session,
    new_session,
    post,
    running_app,
    screen_text,
    screens_until_ended,
    start_server,
    terminal_query,
    wait_for_screen,
    wait_until,
)


def test_processes():
    """Closed terminals leave no processes behind, even ones that won't end."""
    with adopting_orphans(), mock.patch("achilterm.achilterm.KILL_DELAY", 1):
        check_cleanup()


@contextlib.contextmanager
def adopting_orphans():
    """Have orphans come to this process, as they do to the first in a container,
    so that they must be collected too. Only Linux can ask for that."""
    if sys.platform != "linux":
        yield
        return
    prctl = ctypes.CDLL(None).prctl
    set_child_subreaper = 36
    assert prctl(set_child_subreaper, 1, 0, 0, 0) == 0
    try:
        yield
    finally:
        prctl(set_child_subreaper, 0, 0, 0, 0)


def check_cleanup():
    command = """read mode
        [ $mode = exit ] && exit
        [ $mode = stubborn ] && trap '' HUP TERM
        [ $mode = child ] && trap '' HUP TERM
        sleep 60 &
        [ $mode = child ] && trap - HUP TERM
        echo "child $!"; wait"""

    def start(app, mode):
        """A session, its process and that process's own child."""
        session = new_app_session(app)
        pid = app.multi.proc[session]["pid"]
        send = functools.partial(app_screen, app, session)
        screen = wait_for_screen(send, mode + "\r", "child [0-9]+")
        child = int(re.search("child ([0-9]+)", screen_text(screen))[1])
        return session, pid, child

    def close(app, session):
        with app.multi.lock:
            app.multi.proc_close(session)

    def ends(pid, child, seconds=5):
        return wait_until(
            lambda: is_collected(pid) and is_collected(child), seconds=seconds
        )

    with running_app(command) as app:
        session = new_app_session(app)
        pid = app.multi.proc[session]["pid"]
        post(app, session, "exit\r")
        assert wait_until(functools.partial(is_collected, pid)), "exited"

        session, pid, child = start(app, "ordinary")
        close(app, session)
        assert ends(pid, child), "closed"

        # The command, or only something it started, ignores signals.
        for mode in ("stubborn", "child"):
            session, pid, child = start(app, mode)
            close(app, session)
            time.sleep(0.3)
            assert is_running(child), f"{mode}: killed too soon"
            assert ends(pid, child), f"{mode}: survived"
        assert wait_until(lambda: not app.multi.ending), app.multi.ending

        session, pid, child = start(app, "stubborn")
    # Stopping the server ends them too, and no more are started.
    assert ends(pid, child, 1), "outlived the server"
    assert post(app).status_code == 503
    assert not app.multi.proc


@pytest.mark.parametrize(
    ("stop", "ignored_by_command"),
    [
        (signal.SIGINT, "HUP"),
        (signal.SIGHUP, "HUP"),
        # Only killing ends this command, which takes the server several seconds.
        (signal.SIGTERM, "HUP TERM"),
    ],
)
def test_stop(stop, ignored_by_command):
    """Stopping the server with a signal closes its terminals."""
    others = (signal.SIGQUIT, signal.SIGPIPE, signal.SIGXFSZ)
    signals = (*STOP_SIGNALS, *others)
    # Only Linux shows a process's signals this way. Elsewhere, have a shell send
    # itself each one: dash, as bash always ignores SIGQUIT.
    linux = sys.platform == "linux"
    if linux:
        report = "grep -E '^Sig(Ign|Blk)' /proc/self/status"
    else:
        names = " ".join(signal.Signals(signum).name[3:] for signum in signals)
        report = (
            f"for s in {names}; do /bin/dash -c 'kill -s $0 $$' $s;"
            " echo status $s $?; done"
        )
    command = f"{report}; trap '' {ignored_by_command}; echo \"pid $$\"; exec sleep 60"
    # The server leaves a signal alone if it inherits ignoring it, as it does
    # SIGQUIT here, though its commands mustn't.
    inherited = {
        stop: signal.signal(stop, signal.SIG_DFL),
        signal.SIGQUIT: signal.signal(signal.SIGQUIT, signal.SIG_IGN),
    }
    try:
        server, port, base = start_server(f"--command={command}")
    finally:
        for signum, handler in inherited.items():
            signal.signal(signum, handler)

    def send(session, keys):
        # The whole screen, as the reply that started the terminal, which is
        # discarded here, may already have shown the command's output.
        return fetch(f"{base}u", terminal_query(session, keys, f=1))

    try:
        announced = announced_address(server)
        assert announced == f"Achilterm at http://localhost:{port}/\n", announced
        show = functools.partial(send, new_session(f"{base}u"))
        screen = screen_text(wait_for_screen(show, "", "pid [0-9]+"))
        pid = int(re.search("pid ([0-9]+)", screen)[1])
        # The command ignores and blocks no signals, whatever the server does.
        if linux:
            for name in ("SigIgn", "SigBlk"):
                mask = int(re.search(f"{name}:\\s+([0-9a-f]+)", screen)[1], 16)
                for signum in signals:
                    assert not mask >> (signum - 1) & 1, (name, signum, hex(mask))
        else:
            for signum in signals:
                # the status of a shell that the signal ended
                name = signal.Signals(signum).name[3:]
                ended = rf"status {name} {128 + signum}\b"
                assert re.search(ended, screen), (name, screen)
        # A second server can't use the same port, and mustn't hang.
        second = subprocess.run(
            [COMMAND, f"--port={port}"], check=False, capture_output=True, timeout=10
        )
        assert second.returncode != 0, second
        assert b"Achilterm at" not in second.stdout, "claimed to be running"
        server.send_signal(stop)
        if "TERM" in ignored_by_command:
            # While it waits to kill the command, the server takes no connections.
            refused = functools.partial(connection_refused, port)
            assert wait_until(refused, 2), "still listening"
            assert server.poll() is None, "didn't wait to kill the command"
        # More signals, including while it waits to kill a command, mustn't cut
        # that short or cause errors.
        for attempt in range(20):
            for signum in STOP_SIGNALS:
                server.send_signal(signum)
            if server.poll() is not None:
                break
            time.sleep(0.05)
        errors = server.communicate(timeout=10)[1].decode()
        assert server.returncode == 0, (stop, server.returncode, errors)
        assert "Traceback" not in errors, errors
        assert wait_until(lambda: not is_running(pid)), f"outlived {stop!r}"
    finally:
        server.kill()
        server.communicate(timeout=10)


def test_failed_start():
    """A command that can't be started says so, and leaves nothing running."""
    # an expected kind of error, and any other
    failure = FileNotFoundError(2, "No such file or directory")
    check_failed_exec(failure, "FileNotFoundError: [Errno 2] No such")
    check_failed_exec(AttributeError(), "AttributeError:")

    # A terminal that can't be set up is closed again.
    failure = OSError("deliberate failure")
    with running_app("sleep 30") as app:
        with (
            mock.patch("fcntl.fcntl", side_effect=failure),
            unittest.TestCase().assertRaisesRegex(OSError, "deliberate"),
        ):
            app.multi.create()
        assert not app.multi.proc, app.multi.proc
        assert wait_until(lambda: not app.multi.ending), app.multi.ending


def check_failed_exec(failure, reason):
    server_pid = os.getpid()
    with running_app("true") as app:
        # Don't read the output before the first reply, which would discard it.
        with (
            mock.patch("os.execvpe", side_effect=failure),
            mock.patch.object(app.multi, "proc_read"),
        ):
            session = new_app_session(app)
            # The new process must never get back here.
            assert os.getpid() == server_pid
        text = "".join(screens_until_ended(app, session))
        message = text.partition("couldn't start /bin/sh: ")[2]
        assert reason in message, text.strip()


def test_without_path():
    """Commands get a default PATH when the server has none."""
    command = 'echo "path=$PATH"; sleep 30'
    with mock.patch.dict(os.environ), running_app(command) as app:
        del os.environ["PATH"]
        # The whole screen: the reply that started the terminal may have shown it.
        send = functools.partial(app_screen, app, new_app_session(app), f=1)
        wait_for_screen(send, "", re.escape(f"path={os.defpath}"))


def test_environment():
    """Commands get the server's locale, and a terminal of the size asked for."""
    command = 'echo "$LANG,${LC_ALL-unset},$LC_CTYPE"; stty size; '
    command += "stty -a | grep -o -e '-*iutf8'; sleep 30"
    locale = {"LANG": "en_CA.UTF-8", "LC_CTYPE": "C.UTF-8"}
    # Not passed on, as the terminal couldn't show its text.
    locale["LC_ALL"] = "en_CA.ISO-8859-1"
    # A server that's slow after forking mustn't let the command see no size.
    real_fcntl = fcntl.fcntl

    def slow(*args):
        time.sleep(0.2)
        return real_fcntl(*args)

    with mock.patch.dict(os.environ, locale), running_app(command) as app:
        with mock.patch("fcntl.fcntl", slow):
            session = new_app_session(app)
        send = functools.partial(app_screen, app, session, f=1)
        wait_for_screen(send, "", r"en_CA\.UTF-8,unset,C\.UTF-8\s+25 80\s+iutf8 ")
