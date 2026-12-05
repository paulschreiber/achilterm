"""Start the installed achilterm command and exercise it over HTTP."""

import contextlib
import ctypes
import decimal
import fcntl
import fractions
import functools
import gzip
import io
import os
import pty
import random
import re
import resource
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from importlib.metadata import version
from unittest import mock
from wsgiref.simple_server import make_server
from xml.etree import ElementTree

import webob

from achilterm.achilterm import (
    CLUSTER_LENGTH,
    DEFAULT_TIMEOUT,
    MINIMUM_TIMEOUT,
    STOP_SIGNALS,
    AchilTerm,
    NoLogWSGIRequestHandler,
    RequestHandler,
    Terminal,
    ThreadingWSGIServer,
    char_width,
    requested_size,
)

COMMAND = os.path.join(os.path.dirname(sys.executable), "achilterm")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# The header the terminal page sends with its requests.
PAGE_HEADERS = {"X-Achilterm": "1"}


def exchange(url, data=None, headers=PAGE_HEADERS):
    """The headers and text of a response."""
    request = urllib.request.Request(url, data, headers)
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        return response.headers, body.decode()


def fetch(url, data=None, headers=PAGE_HEADERS):
    return exchange(url, data, headers)[1]


def status(url, data=None, headers=PAGE_HEADERS):
    try:
        fetch(url, data, headers)
    except urllib.error.HTTPError as error:
        return error.code
    return 200


def terminal_query(session="", keys="", **extra):
    """A page's request. An empty session asks for a new terminal."""
    fields = {"s": session, "w": 80, "h": 25, "c": 1, "k": keys, **extra}
    return urllib.parse.urlencode(fields).encode()


def new_session(url):
    return exchange(url, terminal_query())[0]["X-Achilterm-Session"]


def refusal(url, data):
    """The status and text of a response refusing a request."""
    try:
        fetch(url, data)
    except urllib.error.HTTPError as error:
        assert error.headers.get_content_type() == "text/plain", error.headers
        return error.code, error.read().decode()
    raise AssertionError(f"{data!r} was accepted")


def is_running(pid):
    ps = ["ps", "-o", "stat=", "-p", str(pid)]
    result = subprocess.run(ps, capture_output=True, text=True, check=False)
    # It fails quietly when there's no such process.
    assert result.returncode in (0, 1) and not result.stderr, result
    # An ended process stays as a zombie until it is collected.
    return result.stdout.strip()[:1] not in ("", "Z")


def buffered_environment():
    """This process's environment, leaving Python's output buffered as usual."""
    return {
        name: value for name, value in os.environ.items() if name != "PYTHONUNBUFFERED"
    }


def announced_address(server):
    """The line a server writes as soon as it's listening."""
    assert select.select([server.stdout], [], [], 5)[0], "no address printed"
    line = server.stdout.readline().decode()
    assert line, "the server ended without printing its address"
    return line


def terminate(server):
    """Stop a server and return its output, never leaving it running."""
    server.terminate()
    try:
        return server.communicate(timeout=10)
    finally:
        server.kill()


def start_server(*options):
    port = free_port()
    base = f"http://127.0.0.1:{port}/"
    server = subprocess.Popen(
        [COMMAND, f"--port={port}", "--command=exec /bin/sh", *options],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=buffered_environment(),
    )
    for attempt in range(50):
        try:
            fetch(base)
            return server, port, base
        except OSError:
            time.sleep(0.1)
    server.kill()
    raise AssertionError("server did not start")


def check_access():
    # Leading zeros don't make a number octal, which would make 0100 less than 90.
    server, port, base = start_server(
        "--allow-host=Terminal.Example.com:443", "--timeout=0100"
    )
    url = f"{base}u"
    try:
        # Only requests from the terminal page.
        assert status(url, terminal_query(), headers={}) == 403

        # The server chooses a new terminal's session ID, and only an ID it
        # issued reaches a terminal. One from before a restart, say, is refused.
        session = new_session(url)
        assert re.fullmatch("[0-9a-f]{32}", session), session
        assert new_session(url) != session
        assert status(url, urllib.parse.urlencode({"k": ""}).encode()) == 400
        for unknown in ("1", "a" * 32, session[:-1], session + "a"):
            code, text = refusal(url, terminal_query(unknown))
            assert code == 410, (unknown, code)
            assert "session has ended. Reload" in text, text

        # Only for localhost and the names that were allowed.
        for host, expected in (
            (f"localhost:{port}", 200),
            ("[::1]", 200),
            ("terminal.example.com", 200),
            ("attacker.example", 403),
            ("localhost.attacker.example", 403),
            ("", 403),
        ):
            headers = {**PAGE_HEADERS, "Host": host}
            assert status(base, headers=headers) == expected, host
            assert status(url, terminal_query(session), headers) == expected, host

        # The whole screen is sent again when asked for, even if unchanged.
        time.sleep(1)
        fetch(url, terminal_query(session))
        assert "<idem>" in fetch(url, terminal_query(session))
        assert "<pre" in fetch(url, terminal_query(session, f=1))

        # Other websites may not frame the page.
        with urllib.request.urlopen(base, timeout=10) as response:
            assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
    finally:
        errors = terminate(server)[1].decode()
    assert "Traceback" not in errors, errors

    for option in (
        "unexpected",
        "--timeout=89",
        "--timeout=0x100",
        "--timeout=300.5",
        "--port=abc",
        "--port=",
        "--port=-1",
        "--port=65536",
        "--width=abc",
        "--width=2",
        "--height=100",
        "--allow-host=[nonsense",
        "--allow-host=https://terminal.example.com",
        "--allow-host=*.example.com",
        "--allow-host=a.example,b.example",
    ):
        result = subprocess.run(
            [COMMAND, option], capture_output=True, timeout=10, check=False
        )
        assert result.returncode == 2, (option, result)
        assert b"Traceback" not in result.stderr, (option, result)


def check_escape_sequences():
    """No sequence may move the cursor or scroll region off the screen."""
    # A zero or missing row means the first or last, and a region whose top
    # isn't above its bottom is ignored.
    for sequence, region in (
        ("[r", (0, 24)),
        ("[0;0r", (0, 24)),
        ("[1;0r", (0, 24)),
        ("[3r", (2, 24)),
        ("[5;20r", (4, 19)),
        ("[20;5r", (1, 9)),
        ("[99;99r", (1, 9)),
    ):
        term = Terminal(80, 25)
        term.write(f"\x1b[2;10r\x1b{sequence}".encode())
        assert (term.st, term.sb) == region, (sequence, term.st, term.sb)

    # Lines and characters are inserted and deleted within the region and row.
    for sequence, expected in (
        ("[2;1H\x1b[L", "abcd ____ efgh ijkl"),
        ("[2;1H\x1b[2L", "abcd ____ ____ efgh"),
        ("[2;1H\x1b[999L", "abcd ____ ____ ____"),
        ("[2;1H\x1b[2M", "abcd mnop ____ ____"),
        ("[2;1H\x1b[999M", "abcd ____ ____ ____"),
        ("[2;3H\x1b[@", "abcd ef_g ijkl mnop"),
        ("[2;3H\x1b[999@", "abcd ef__ ijkl mnop"),
        ("[2;2H\x1b[X", "abcd e_gh ijkl mnop"),
        ("[2;2H\x1b[999X", "abcd e___ ijkl mnop"),
    ):
        term = Terminal(4, 4)
        term.write(f"abcdefghijklmnop\x1b{sequence}".encode())
        assert rows(term) == expected, (sequence, rows(term))

    numbers = ("", "0", "1", "3", "25", "26", "80", "81", "999")
    parts = ["a", "bbbbbbbbbbbb", "\n", "\r", "\t", "\x08", "\u20ac"]
    parts += ["\u4e2d", "\u4e2d" * 7, "\u0301"]
    parts += ["\x1b7", "\x1b8", "\x1bM", "\x1bc"]
    finals = "@ABCDEFGHJKLMPXacdefhlmrsu`"
    rng = random.Random(1)
    # sequences that have caused trouble, then random ones
    cases = [["\x1b[0;0r\x1b[0d\n"], ["\x1b[r"] + ["a\n"] * 40, ["\x1b[0;0H\x1b[K"]]
    cases += [["\x1b[5;80H\x1b[9@"], ["\x1b[25;80H\x1b[999X"]]
    for trial in range(3000):
        case = []
        for step in range(20):
            if rng.choice((True, False)):
                case.append(rng.choice(parts))
            else:
                values = ";".join(rng.choices(numbers, k=rng.randrange(4)))
                case.append(f"\x1b[{values}{rng.choice(finals)}")
        cases.append(case)
    for case in cases:
        for width, height in ((3, 3), (80, 25)):
            term = Terminal(width, height)
            for text in case:
                term.write(text.encode())
                assert len(term.scr) == width * height, case
                assert 0 <= term.cx < width and 0 <= term.cy < height, case
                assert 0 <= term.st <= term.sb < height, case
            # Every row shown fills the screen's width exactly.
            term.last_html = ""
            for row in screen_text(term.dumphtml()).split("\n"):
                cells = sum(map(char_width, row))
                assert cells == width, (case, row)


def rows(term):
    """A terminal's rows of text, with underscores for spaces."""
    text = "".join(chr(cell & 0xFFFFFF) for cell in term.scr).replace(" ", "_")
    return " ".join(
        text[start : start + term.width] for start in range(0, len(text), term.width)
    )


def check_screen_display():
    """Output appears where, and how, a Linux console would put it."""

    def run(output, width=4, height=4):
        term = Terminal(width, height)
        term.write(output.encode())
        return term

    # Starting from rows of letters, with the scroll region set to the middle two.
    letters = "abcdefghijklmnop"
    region = f"{letters}\x1b[2;3r"
    for output, expected, cursor in (
        # Setting the region moves the cursor home.
        ("", "abcd efgh ijkl mnop", (0, 0)),
        # Wrapping and newlines work above and below the region.
        ("vwxyz", "vwxy zfgh ijkl mnop", (1, 1)),
        ("\n!", "abcd !fgh ijkl mnop", (1, 1)),
        ("\x1b[4;4HXY", "abcd efgh ijkl YnoX", (1, 3)),
        ("\x1b[4;1H\n\n!", "abcd efgh ijkl !nop", (1, 3)),
        # Only the bottom and top of the region scroll it.
        ("\x1b[3;1H\n", "abcd ijkl ____ mnop", (0, 2)),
        ("\x1b[3;1H\x1bM", "abcd efgh ijkl mnop", (0, 1)),
        ("\x1b[2;1H\x1bM", "abcd ____ efgh mnop", (0, 1)),
        ("\x1bM", "abcd efgh ijkl mnop", (0, 0)),
        # Cursor up and down stop only at the screen's edges.
        ("\x1b[3;1H\x1b[9A", "abcd efgh ijkl mnop", (0, 0)),
        ("\x1b[2;1H\x1b[9B", "abcd efgh ijkl mnop", (0, 3)),
        ("\x1b[A", "abcd efgh ijkl mnop", (0, 0)),
        ("\x1b[4;1H\x1b[B", "abcd efgh ijkl mnop", (0, 3)),
        # A region past the screen's end, and a private sequence, are ignored.
        ("\x1b[4;3H\x1b[1;99r", "abcd efgh ijkl mnop", (2, 3)),
        ("\x1b[4;3H\x1b[?1r", "abcd efgh ijkl mnop", (2, 3)),
        # ESC D moves down a line, and ESC E to the start of the next.
        ("\x1b[1;3H\x1bD", "abcd efgh ijkl mnop", (2, 1)),
        ("\x1b[1;3H\x1bE", "abcd efgh ijkl mnop", (0, 1)),
        # Missing numbers keep their places.
        ("\x1b[;3H", "abcd efgh ijkl mnop", (2, 0)),
        ("\x1b[3H", "abcd efgh ijkl mnop", (0, 2)),
        ("\x1b[3;H", "abcd efgh ijkl mnop", (0, 2)),
        ("\x1b[3;3H\x1b[0A\x1b[0D", "abcd efgh ijkl mnop", (1, 1)),
        # A tab doesn't go past the last column.
        ("\t\t!", "abc! efgh ijkl mnop", (3, 0)),
    ):
        term = run(region + output)
        assert rows(term) == expected, (output, rows(term))
        assert (term.cx, term.cy) == cursor, (output, term.cx, term.cy)

    # After the last column, a wrap is due, unless the cursor is moved or the
    # line edited first.
    for sequence, expected in (
        ("", "abcd !___"),
        ("\x1b[m", "abcd !___"),
        ("\x1b[4G", "abc! ____"),
        ("\x1b[1d", "abc! ____"),
        ("\x1b[A", "abc! ____"),
        ("\x1b[K", "abc! ____"),
        ("\x08", "ab!d ____"),
        ("\x1bM", "___! abcd"),
    ):
        term = run(f"abcd{sequence}!", height=2)
        assert rows(term) == expected, (sequence, rows(term))

    # ESC[m resets colors and bold, as does an empty number among others.
    for sequence in ("\x1b[m", "\x1b[0m", "\x1b[1;m"):
        term = run(f"\x1b[1;31;44m{sequence}a")
        assert term.scr[0] == run("a").scr[0], (sequence, hex(term.scr[0]))

    # Titles don't show, however long, nor do palette settings.
    title = "t" * 200
    for sequence in (
        f"\x1b]0;{title}\x07",
        f"\x1b]2;{title}\x1b\\",
        f"\x1b]0;{title}\r\n{title}\x18",
        f"\x1b]0;{title}\x1b[m",
        "\x1b]R",
        "\x1b]P1aabbcc",
        "\x1b]x",
        # An unfinished sequence doesn't spoil the next.
        "\x1b]\x1b[m",
        "\x1b]P\x1b[m",
        "\x1b[2\x18",
        # choosing a character set
        "\x1b)0",
        "\x1b(B",
        # other kinds of strings
        f"\x1bP{title}\x1b\\",
        f"\x1b_{title}\x07",
        f"\x1b^{title}\x1b\\",
    ):
        term = run(f"a{sequence}b")
        assert rows(term).startswith("ab__ ____"), (sequence, rows(term))

    # The bottom-right cell is shown, in its own color.
    screen = run("\x1b[4;4H\x1b[31mZ\x1b[H").dumphtml()
    assert '<span class="f1 b0">Z</span></pre>' in screen, screen
    assert screen_text(screen).splitlines() == ["    "] * 3 + ["   Z"], screen


def check_wide_characters():
    """Wide characters take two cells, and combining ones none."""
    wide, accent = "\u4e2d", "\u0301"

    def lines(output, width=4, height=2):
        term = Terminal(width, height)
        term.write(output.encode())
        screen = term.dumphtml()
        text = screen_text(screen).replace(" ", "_")
        return " ".join(text.split("\n")), (term.cx, term.cy), screen

    for output, expected, cursor in (
        (f"a{wide}b", f"a{wide}b ____", (3, 0)),
        (f"ab{wide}", f"ab{wide} ____", (3, 0)),
        (f"ab{wide}c", f"ab{wide} c___", (1, 1)),
        # It doesn't straddle lines.
        (f"abc{wide}", f"abc_ {wide}__", (2, 1)),
        # Writing over or erasing either half leaves the other blank.
        (f"{wide}c\rx", "x_c_ ____", (1, 0)),
        (f"{wide}c\x1b[2Gx", "_xc_ ____", (2, 0)),
        (f"{wide}c\r\x1b[P", "_c__ ____", (0, 0)),
        (f"a{wide}\x1b[2G\x1b[X", "a___ ____", (1, 0)),
        (f"ab{wide}\r\x1b[@", "_ab_ ____", (0, 0)),
        # Halves of different characters don't join.
        (f"{wide}{wide}\x1b[2G\x1b[2P", "____ ____", (1, 0)),
        # Combining characters take no cell.
        (f"e{accent}x", f"e{accent}x__ ____", (2, 0)),
        (f"{wide}{accent}x", f"{wide}{accent}x_ ____", (3, 0)),
        (f"abcd{accent}e", f"abcd{accent} e___", (1, 1)),
        # With nothing before it, one is dropped.
        (f"{accent}a", "a___ ____", (1, 0)),
    ):
        shown, position, screen = lines(output)
        assert (shown, position) == (expected, cursor), (output, shown, position)

    # A wide character has its own two-cell span, which the cursor covers from
    # either half.
    for column in (1, 2):
        screen = lines(f"{wide}{wide}\x1b[{column}G")[2]
        assert f'<span class="f7 b1 w">{wide}</span>' in screen, screen
        assert f'<span class="f7 b0 w">{wide}</span>' in screen, screen

    # The request for a colored form is dropped from a one-cell character.
    assert lines("\u2764\ufe0fx")[0] == "\u2764x__ ____"
    assert lines("\U0001f600\ufe0f")[0] == "\U0001f600\ufe0f__ ____"

    # What's kept for combined characters is limited.
    term = Terminal(80, 25)
    term.write(("a" + accent * 100).encode())
    assert len(max(term.clusters, key=len)) == CLUSTER_LENGTH, term.clusters
    # Those no longer on the screen are forgotten, so that new ones still show.
    marks = [chr(n) for n in range(0x300, 0x370)]
    term.write(f"\x1b[2;1He{accent}\x1b[H".encode())
    for first in marks:
        for second in marks:
            for third in marks[:3]:
                term.write(f"\ra{first}{second}{third}".encode())
    assert len(term.clusters) <= term.max_clusters, len(term.clusters)
    shown = screen_text(term.dumphtml()).split("\n")
    assert shown[0].startswith(f"a{marks[-1]}{marks[-1]}{marks[2]} "), shown[0]
    assert shown[1].startswith(f"e{accent} "), shown[1]
    term.write(b"\x1bc")
    assert not term.clusters and not term.cluster_codes


def post(app, session="", keys="", **extra):
    """Ask an application running here for a terminal's screen."""
    query = terminal_query(session, keys, **extra)
    request = webob.Request.blank("/u", headers=PAGE_HEADERS, POST=query)
    return request.get_response(app)


def new_app_session(app):
    response = post(app)
    assert response.status_code == 200, response.status
    return response.headers["X-Achilterm-Session"]


@contextlib.contextmanager
def running_app(*args, **options):
    app = AchilTerm(*args, **options)
    try:
        yield app
    finally:
        app.multi.die()
        app.multi.thread.join(10)


def wait_for_screen(send, keys, pattern):
    """Send keys, then wait until the screen matches the pattern."""
    for attempt in range(50):
        # A response only holds the screen when it has changed, so check every
        # one, including the response to the keys.
        screen = send(keys if attempt == 0 else "")
        if "<pre" in screen and re.search(pattern, screen_text(screen)):
            return screen
        time.sleep(0.1)
    raise AssertionError(f"{pattern!r} never appeared: {screen}")


def check_expiry():
    # Runs the application here, to use a timeout shorter than the command allows.
    with running_app("while :; do echo busy; sleep 1; done", timeout=2) as app:
        sessions, pids = {}, {}
        for name in ("shown", "left"):
            sessions[name] = new_app_session(app)
            pids[name] = app.multi.proc[sessions[name]]["pid"]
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


def check_unused():
    """A new terminal closes soon if its page never asks for it again."""
    with running_app("sleep 60") as app:
        unused, used = new_app_session(app), new_app_session(app)
        assert post(app, used).status_code == 200

        def age(seconds):
            for proc in app.multi.proc.values():
                proc["seen"] -= seconds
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


def check_output_fault():
    """If one terminal's output can't be handled, only that one is closed."""

    def fail(*args):
        raise RuntimeError("deliberate failure for this test")

    with running_app("while :; do echo busy; sleep 1; done") as app:
        other = new_app_session(app)
        # reading the output, then drawing the screen
        for method in ("write", "dumphtml"):
            session = new_app_session(app)
            # The error is expected, so collect its log entry instead of showing it.
            with unittest.TestCase().assertLogs("achilterm.achilterm") as logs:
                setattr(app.multi.proc[session]["term"], method, fail)
                for attempt in range(50):
                    time.sleep(0.2)
                    response = post(app, session)
                    if response.status_code != 200:
                        break
            assert response.status_code == 410, response.status
            assert "server error" in response.text, response.text
            errors = [record.exc_info[0] for record in logs.records]
            assert errors == [RuntimeError], errors
        assert post(app, other).status_code == 200
        assert app.multi.thread.is_alive()


def app_screen(app, session, keys="", **extra):
    """Send keys to an application running here, and return its response."""
    response = post(app, session, keys, **extra)
    response.decode_content()
    return response.text


def is_collected(pid):
    """Whether a process is gone altogether, not left as a zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def wait_until(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def check_processes():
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


def connection_refused(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return False
    except ConnectionRefusedError:
        return True
    except (ConnectionResetError, TimeoutError):
        return False  # caught as it closed, so try again


def check_stop(stop, ignored_by_command="HUP"):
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


def check_end_of_output():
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
            assert not app.multi.proc[session]["input"]
            # Having nothing to read yet isn't the end.
            with mock.patch("os.read", side_effect=BlockingIOError):
                app.multi.proc_read(session)
            assert session in app.multi.proc, "a live terminal was closed"
            with mock.patch("os.read", return_value=b""):
                app.multi.proc_read(session)
            assert session not in app.multi.proc, "the terminal stayed open"
        screens_until_ended(app, session)


def screens_until_ended(app, session):
    """The screens a page receives until it's told that its session ended."""
    screens = []
    for attempt in range(50):
        response = post(app, session)
        if response.status_code == 410:
            return screens
        assert response.status_code == 200, response.status
        response.decode_content()
        if "<pre" in response.text:
            screens.append(screen_text(response.text))
        time.sleep(0.1)
    raise AssertionError("the session didn't end")


def check_last_output():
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
            return proc["seen"] + app.multi.idle_limit(proc) - time.monotonic()

        def about(limit, session):
            return limit - 10 < time_left(session) <= limit

        def age(sessions, seconds):
            sessions[session]["seen"] -= seconds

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
            app.multi.proc[session]["input"] += b"never read"
            with mock.patch("os.read", return_value=b""):
                app.multi.proc_read(session)
        assert about(DEFAULT_TIMEOUT, session), time_left(session)
        assert not app.multi.last_screens[session]["input"]

        # If it can't be drawn, the page is told why the session ended.
        session = end_command(app)
        app.multi.last_screens[session]["term"].dumphtml = None
        with unittest.TestCase().assertLogs("achilterm.achilterm"):
            response = post(app, session)
        assert response.status_code == 410, response.status
        assert "server error" in response.text, response.text


def check_failed_start():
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


def check_without_path():
    """Commands get a default PATH when the server has none."""
    command = 'echo "path=$PATH"; sleep 30'
    with mock.patch.dict(os.environ), running_app(command) as app:
        del os.environ["PATH"]
        # The whole screen: the reply that started the terminal may have shown it.
        send = functools.partial(app_screen, app, new_app_session(app), f=1)
        wait_for_screen(send, "", re.escape(f"path={os.defpath}"))


def check_environment():
    """Commands get the server's locale, and a terminal of the size asked for."""
    command = 'echo "$LANG,${LC_ALL-unset},$LC_CTYPE"; stty size; sleep 30'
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
        wait_for_screen(send, "", r"en_CA\.UTF-8,unset,C\.UTF-8\s+25 80 ")


def check_closed_streams():
    """Logging in works in a server started with standard input and output
    closed."""
    if os.getuid() == 0:
        return  # root's terminals run /bin/login, which asks for itself
    port = free_port()
    base = f"http://127.0.0.1:{port}/"
    shell = f'exec "$0" --port={port} <&- >&-'
    server = subprocess.Popen(["/bin/sh", "-c", shell, COMMAND], stderr=subprocess.PIPE)
    try:
        assert wait_until(lambda: not connection_refused(port)), "no server"
        url = f"{base}u"
        session = new_session(url)

        def send(keys):
            return fetch(url, terminal_query(session, keys, f=1))

        wait_for_screen(send, "", "login: ")
        # A name that isn't allowed ends the session, once it has been read.
        screens, query = [], terminal_query(session, "!\r", f=1)
        for _ in range(50):
            try:
                screens.append(fetch(url, query))
            except urllib.error.HTTPError as error:
                assert error.code == 410, error.code
                break
            # Not the whole screen, which would keep an ended session open.
            query = terminal_query(session)
            time.sleep(0.1)
        else:
            raise AssertionError(f"the session didn't end: {screens[-1]}")
        assert not any("couldn" in screen for screen in screens), screens
    finally:
        terminate(server)


def check_announcement():
    """A server says where it is, and runs even if it can't."""
    # Asked for any free port, it names the one it got.
    server = subprocess.Popen(
        [COMMAND, "--port=0"], stdout=subprocess.PIPE, env=buffered_environment()
    )
    try:
        port = int(re.search("localhost:([0-9]+)/", announced_address(server))[1])
        assert port, "no port"
        assert "Achilterm" in fetch(f"http://127.0.0.1:{port}/")
    finally:
        terminate(server)

    # Its output goes nowhere, or isn't being read and has no room.
    reader, writer = os.pipe()
    os.close(reader)
    check_unwritten_announcement(writer)
    reader, writer = os.pipe()
    os.set_blocking(writer, False)
    with contextlib.suppress(BlockingIOError):
        while True:
            os.write(writer, b"x" * 4096)
    os.set_blocking(writer, True)
    try:
        check_unwritten_announcement(writer)
    finally:
        os.close(reader)


def check_unwritten_announcement(output):
    """A server whose standard output can't take its address still serves."""
    port = free_port()
    server = subprocess.Popen(
        [COMMAND, f"--port={port}"], stdout=output, stderr=subprocess.PIPE
    )
    os.close(output)
    try:
        assert wait_until(lambda: not connection_refused(port)), "not listening"
        assert "Achilterm" in fetch(f"http://127.0.0.1:{port}/")
    finally:
        errors = terminate(server)[1].decode()
    assert server.returncode == 0 and not errors, (server.returncode, errors)


def check_sizes():
    """A new terminal has the size asked for, or the usual one if it can't."""
    usual = (80, 25)
    for width, height, expected in (
        ("80", "25", usual),
        ("3", "3", (3, 3)),
        ("255", "99", (255, 99)),
        ("080", "09", (80, 9)),
        ("2", "30", usual),
        ("256", "30", usual),
        ("100", "2", usual),
        ("100", "100", usual),
        ("-80", "30", usual),
        ("abc", "30", usual),
        ("100", "", usual),
        ("8.5", "30", usual),
        ("9" * 5000, "30", usual),
        (None, "30", usual),
    ):
        size = requested_size({"w": width, "h": height})
        assert size == expected, (str(width)[:20], height, size)
    assert requested_size({}) == usual

    # The page's settings are checked the same way, and may have leading zeros.
    for options in (
        {"width": 256},
        {"height": 2},
        {"width": None},
        {"width": 80.5},
        {"height": float("inf")},
        {"width": "0x50"},
    ):
        with unittest.TestCase().assertRaisesRegex(ValueError, "must be a whole"):
            AchilTerm(**options)
    with running_app("sleep 30", width="0100", height="030") as app:
        page = webob.Request.blank("/").get_response(app).text
        assert '("term",100,30)' in page, page
        for fields, expected in (
            ({"w": 100, "h": 30}, (100, 30)),
            ({"w": "abc", "h": 30}, usual),
        ):
            response = post(app, **fields)
            assert response.status_code == 200, (fields, response.status)
            response.decode_content()
            rows = screen_text(response.text).splitlines()
            assert (len(rows[0]), len(rows)) == expected, (fields, len(rows))


def check_content_types():
    """Only a whole URL-encoded UTF-8 form, as the page sends, reaches a terminal."""
    form = "application/x-www-form-urlencoded"
    upload = webob.Request.blank("/u", POST={"s": "", "k": ("k", b"x")})
    plain = terminal_query()
    with running_app("sleep 30") as app:

        def status(content_type, body=plain, **environ):
            headers = {**PAGE_HEADERS, "Content-Type": content_type}
            request = webob.Request.blank(
                "/u", method="POST", body=body, headers=headers
            )
            request.environ.update(environ)
            return request.get_response(app).status_code

        for content_type, body in (
            (f"{form};charset=nonsense", plain),
            (f"{form};charset=latin-1", plain),
            ("multipart/form-data", plain),
            (upload.headers["Content-Type"], upload.body),
            ("text/plain", plain),
            ("", plain),
        ):
            assert status(content_type, body) == 415, content_type
        # Less arrives than was announced, as when a connection drops.
        arriving = {"wsgi.input": io.BytesIO(b"s="), "webob.is_body_seekable": False}
        assert status(form, CONTENT_LENGTH="1000", **arriving) == 408
        assert not app.multi.proc, "a refused request started a terminal"
        # The browser names the character set; other clients may not.
        for content_type in (form, f"{form};charset=UTF-8", f"{form}; charset=utf8"):
            assert status(content_type) == 200, content_type


def check_embedding():
    """What an application that includes this one relies on."""
    # A relative index file is found from the current directory, which stays so.
    with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
        here = os.getcwd()
        with open("page.html", "w") as page:
            page.write("own page %(width)s")
        with running_app('basename "$PWD"; sleep 30', "page.html") as app:
            assert os.getcwd() == here, os.getcwd()
            response = webob.Request.blank("/").get_response(app)
            assert response.text == "own page 80", response.text
            # Commands start there too.
            send = functools.partial(app_screen, app, new_app_session(app), f=1)
            wait_for_screen(send, "", re.escape(os.path.basename(here)))

    # A missing script or style sheet isn't answered with the page.
    with running_app("sleep 30") as app:
        for path, expected in (
            ("/achilterm.js", 200),
            ("/achilterm.css", 200),
            ("/missing.js", 404),
            ("/some/where/missing.CSS", 404),
            ("/", 200),
            ("/anything", 200),
        ):
            response = webob.Request.blank(path).get_response(app)
            assert response.status_code == expected, (path, response.status)

    for timeout in ("300", None, 0, -1, float("nan")):
        with unittest.TestCase().assertRaisesRegex(ValueError, "timeout must be"):
            AchilTerm(timeout=timeout)
    for timeout in (300, 0.5, fractions.Fraction(1, 2), decimal.Decimal(300)):
        with running_app("sleep 30", timeout=timeout):
            pass

    # A signal sent while a terminal is being started, whose handler raises,
    # mustn't leave its process unrecorded, whatever other threads there are.
    real_fork, children = pty.fork, []

    def fork_and_signal():
        pid, fd = real_fork()
        if pid:
            children.append(pid)
            os.kill(os.getpid(), signal.SIGUSR1)
            time.sleep(0.1)  # time for the signal to be handled
        return pid, fd

    def interrupt(signum, frame):
        raise KeyboardInterrupt

    old = signal.signal(signal.SIGUSR1, interrupt)
    done = threading.Event()
    other = threading.Thread(target=done.wait)  # which could take the signal
    other.start()
    try:
        with running_app("sleep 30") as app:
            with (
                mock.patch("pty.fork", fork_and_signal),
                unittest.TestCase().assertRaises(KeyboardInterrupt),
            ):
                app.multi.create()
            # The terminal is recorded all the same, to be closed with the others.
            assert wait_until(
                lambda: [proc["pid"] for proc in app.multi.proc.values()] == children
            ), (app.multi.proc, children)
        assert wait_until(lambda: is_collected(children[0])), children
    finally:
        done.set()
        other.join()
        signal.signal(signal.SIGUSR1, old)


def check_stalled_requests():
    """A silent, trickled or reset request, and a client that stops reading, are
    given up on, but a slow reply isn't cut off."""
    head = (
        b"POST /u HTTP/1.1\r\nHost: localhost\r\nX-Achilterm: 1\r\n"
        b"Content-Type: application/x-www-form-urlencoded\r\n"
        b"Content-Length: 100\r\n"
    )
    page = b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n"
    limit = 0.5
    size = 2**25

    def exchange_bytes(server, sent, pause=0, between=0):
        """All that comes back, read after a pause, and a megabyte at a time."""
        with socket.create_connection(server.server_address, timeout=10) as link:
            link.sendall(sent)
            time.sleep(pause)
            reply = bytearray()
            with link.makefile("rb") as replies:
                while data := replies.read(2**20):
                    reply += data
                    time.sleep(between)
            return bytes(reply)

    def trickle(server):
        """Seconds until a request sent a byte at a time is given up on."""
        start = time.monotonic()
        with socket.create_connection(server.server_address, timeout=10) as link:
            while time.monotonic() < start + 10:
                try:
                    link.sendall(b"G")
                except OSError:
                    break
                if select.select([link], [], [], limit / 5)[0]:
                    break
        return time.monotonic() - start

    def reset(server, sent):
        with socket.create_connection(server.server_address, timeout=10) as link:
            link.sendall(sent)
            time.sleep(0.1)
            # closing with this resets the connection
            linger = struct.pack("ii", 1, 0)
            link.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
        time.sleep(0.1)

    with (
        mock.patch.object(RequestHandler, "timeout", limit),
        mock.patch.object(RequestHandler, "deadline", limit * 3),
        running_app("sleep 30") as app,
    ):
        # Far more than the connection holds while nothing is being read.
        app.files["index"] = "x" * size
        for handler in (RequestHandler, NoLogWSGIRequestHandler):
            with (
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
                make_server(
                    "127.0.0.1",
                    0,
                    app,
                    server_class=ThreadingWSGIServer,
                    handler_class=handler,
                ) as server,
            ):
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    # Nothing at all, part of the headers, and part of the body.
                    for sent, expected in (
                        (b"", b""),
                        (head, b""),
                        (head + b"\r\ns=", b"HTTP/1.0 408 "),
                    ):
                        reply = exchange_bytes(server, sent)
                        assert reply[:13] == expected, (sent, reply)
                    # These don't depend on logging, so one handler is enough.
                    if handler is RequestHandler:
                        # Longer altogether than either limit, but never stopping.
                        reply = exchange_bytes(server, page, between=limit / 10)
                        body = reply.partition(b"\r\n\r\n")[2]
                        assert len(body) == size, len(body)
                        reply = exchange_bytes(server, page, pause=limit * 3)
                        assert len(reply) < size, "a reply nobody read was kept"
                        assert trickle(server) < limit * 6, "a trickle was waited for"
                    for sent in (b"POS", head, head + b"\r\ns="):
                        reset(server, sent)
                finally:
                    server.shutdown()
            errors = stderr.getvalue()
            assert "Traceback" not in errors, errors
            # Requests are only logged if asked for.
            assert ("timed out" in errors) == (handler is RequestHandler), errors
        assert not app.multi.proc, "a stalled request started a terminal"


def check_close_reasons():
    """Only so many ended sessions are remembered."""
    with running_app("sleep 30") as app:
        with mock.patch("achilterm.achilterm.CLOSE_REASONS", 2):
            for key in "abc":
                app.multi.remember_reason(key, "because")
        assert list(app.multi.close_reasons) == ["b", "c"], app.multi.close_reasons


def check_no_name_lookup():
    """Starting to listen doesn't wait for a name lookup."""
    lookup = mock.patch("socket.getfqdn", side_effect=AssertionError("looked up"))
    with lookup, ThreadingWSGIServer(("127.0.0.1", 0), RequestHandler) as server:
        assert server.base_environ["SERVER_PORT"] == str(server.server_port)


def check_background_output():
    """A server in the background of a terminal set to "tostop" keeps running."""
    port = free_port()
    shell = 'stty tostop; set -m; "$0" --port="$1" & echo "pid $!."; sleep 60'
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execv("/bin/bash", ["bash", "-c", shell, COMMAND, str(port)])
        finally:
            os._exit(127)
    output = bytearray()

    def announced():
        if select.select([fd], [], [], 0)[0]:
            output.extend(os.read(fd, 1024))
        return b"Achilterm at" in output

    try:
        # Writing its address would have suspended it.
        assert wait_until(announced, 20), output
        assert fetch(f"http://127.0.0.1:{port}/")
    finally:
        if started := re.search(rb"pid (\d+)\.", output):
            os.kill(int(started[1]), signal.SIGKILL)
        os.kill(pid, signal.SIGKILL)
        os.close(fd)
        os.waitpid(pid, 0)


def check_many_descriptors():
    """Terminals must work when their descriptors are numbered 1024 or higher."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = 2048 if hard == resource.RLIM_INFINITY else min(2048, hard)
    if wanted < 1100:
        print(f"skipping the descriptor check: the open file limit is {hard}")
        return
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, wanted), hard))
    filler = [os.open(os.devnull, os.O_RDONLY)]
    try:
        while filler[-1] < 1024:
            filler.append(os.open(os.devnull, os.O_RDONLY))
        with running_app('read line; echo "got $line"; sleep 30') as app:
            send = functools.partial(app_screen, app, new_app_session(app))
            wait_for_screen(send, "input\r", "got input")
            assert min(proc["fd"] for proc in app.multi.proc.values()) >= 1024
    finally:
        for fd in filler:
            os.close(fd)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def check_prompt_output():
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


def screen_text(response):
    return "".join(ElementTree.fromstring(response.encode()).itertext())


def main():
    reported = subprocess.run(
        [COMMAND, "--version"], capture_output=True, text=True, check=True
    ).stdout
    assert version("achilterm-ng") in reported, reported

    server, port, base = start_server()

    # the session ID of each terminal this test opens, by the name used here
    sessions = {}

    def terminal(name, keys=""):
        if name not in sessions:
            sessions[name] = new_session(f"{base}u")
        # POST, as the browser does, so that large input fits.
        response = fetch(f"{base}u", terminal_query(sessions[name], keys))
        # The browser can't update the screen from invalid XML.
        ElementTree.fromstring(response.encode())
        return response

    def expect(name, keys, pattern):
        send = functools.partial(terminal, name)
        return wait_for_screen(send, keys, pattern)

    def end_shell(name):
        """End a terminal's shell, and wait until its page is told."""
        keys = "\x15exit\r"
        for attempt in range(50):
            try:
                terminal(name, keys)
            except urllib.error.HTTPError as error:
                text = error.read().decode()
                # told that it ended, not that something went wrong with it
                assert error.code == 410 and "has ended. Reload" in text, text
                return
            keys = ""
            time.sleep(0.1)
        raise AssertionError(f"{name} didn't end")

    try:
        index = fetch(base)
        assert "github.com/paulschreiber/achilterm" in index, "no source link"
        for name in ("achilterm.js", "achilterm.css"):
            assert fetch(base + name), name

        # Crawlers are asked to stay away. They only read a plain text file.
        headers, robots = exchange(f"{base}robots.txt")
        assert headers.get_content_type() == "text/plain", headers
        assert robots == "User-agent: *\nDisallow: /\n", robots

        # Keystrokes must not be accepted in an address, which may be logged.
        assert status(f"{base}u?s=get&w=80&h=25&c=1&k=x") == 405

        # A tab whose shell has ended must never reach a newer terminal. This
        # runs first, while the next terminal would reuse the ended one's file
        # descriptor.
        terminal("stale")
        end_shell("stale")
        terminal("newer")
        expect("newer", "echo private$((20+1))\r", "private21")
        query = terminal_query(sessions["stale"], "\x15echo intruder$((30+1))\r")
        code, text = refusal(f"{base}u", query)
        assert code == 410, (code, text)
        time.sleep(1)
        screen = terminal("newer", " ")
        assert "intruder31" not in screen_text(screen), screen_text(screen)
        end_shell("newer")

        # An idle connection must not block other requests.
        with socket.create_connection(("127.0.0.1", port)):
            terminal("first")
            terminal("second")

            # Ending one session must leave the others working.
            end_shell("first")
            expect("second", "echo marker$((40+2))\r", "marker42")
            terminal("third")

            # A large paste must arrive complete.
            # The command line mustn't match: it's echoed before echo is off.
            command = "stty raw -echo; echo ready$((1+1)); head -c $((50000*2)) | wc -c"
            expect("third", command + "\r", "ready2")
            expect("third", "x" * 100000, "100000")

            # Split characters, invalid bytes and terminal queries in the output
            # must not stop screen updates for any session.
            terminal("fourth")
            expect(
                "fourth",
                "printf '\\303'; sleep 0.5; printf '\\251 \\377\\n'; echo ok$((5+5))\r",
                "ok10",
            )
            expect(
                "fourth",
                "stty raw -echo; printf '\\033[c'; head -c 5 | od -An -c; stty sane\r",
                r"\[\s+\?\s+6\s+c",
            )
            expect("second", "echo still$((6+6))\r", "still12")

            # Characters beyond Latin-1 must appear as written, in the usual
            # colors, and control characters must not break the response.
            terminal("fifth")
            text = "\u00e9\u20ac\u03bb\u0416\u2500\u4e2d\U0001f600"
            # C0 and C1 controls, DEL, a noncharacter, a direction override and
            # a line separator.
            controls = "\x01\x02\x0e\x7f\x85\ufffe\u202e\u2028"
            octal = "".join(f"\\{byte:03o}" for byte in (controls + text).encode())
            screen = expect(
                "fifth",
                f"printf '<{octal}>\\n'; echo end$((7+7))\r",
                "end14",
            )
            assert f"<{text}>" in screen_text(screen), screen
            colors = set(re.findall(r'class="f(\d+) b(\d+)"', screen))
            assert colors <= {("7", "0"), ("7", "1")}, colors
    finally:
        errors = terminate(server)[1].decode()

    assert "Traceback" not in errors, errors
    check_access()
    check_escape_sequences()
    check_screen_display()
    check_wide_characters()
    check_expiry()
    check_unused()
    check_output_fault()
    check_processes()
    check_stop(signal.SIGINT)
    check_stop(signal.SIGHUP)
    # Only killing ends this command, which takes the server several seconds.
    check_stop(signal.SIGTERM, "HUP TERM")
    check_end_of_output()
    check_last_output()
    check_failed_start()
    check_without_path()
    check_environment()
    check_closed_streams()
    check_sizes()
    check_content_types()
    check_embedding()
    check_stalled_requests()
    check_close_reasons()
    check_no_name_lookup()
    check_background_output()
    check_many_descriptors()
    check_prompt_output()
    check_announcement()
    print("smoke test passed")


if __name__ == "__main__":
    main()
