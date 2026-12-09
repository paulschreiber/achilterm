import contextlib
import email.message
import io
import re
import select
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock
from wsgiref.simple_server import make_server

import pytest
import webob

from achilterm.achilterm import (
    MAX_FIELDS,
    MAX_REQUEST,
    AchilTerm,
    NoLogWSGIRequestHandler,
    RequestHandler,
    ThreadingWSGIServer,
    forwarded_address,
    forwarded_client,
    forwarded_group,
    requested_size,
)
from achilterm.sessions import MAX_INPUT, REPLY_ROOM
from helpers import (
    COMMAND,
    PAGE_HEADERS,
    exchange,
    fetch,
    new_app_session,
    new_session,
    post,
    refusal,
    running_app,
    screen_text,
    start_server,
    status,
    terminal_query,
    terminate,
    wait_until,
)


def test_access():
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
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert response.headers["Referrer-Policy"] == "no-referrer"
            # not the Python version
            assert response.headers["Server"] == "achilterm"
            assert "Cache-Control" not in response.headers
        headers, _ = exchange(url, terminal_query(session))
        assert headers["Cache-Control"] == "no-store"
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
        "--max-sessions=0",
        "--max-sessions-per-client=0",
        "--allow-host=[nonsense",
        "--allow-host=https://terminal.example.com",
        "--allow-host=*.example.com",
        "--allow-host=a.example,b.example",
    ):
        result = subprocess.run(
            [COMMAND, option], capture_output=True, timeout=10, check=False
        )
        assert result.returncode == 2, (option, result)
        # The message names the option.
        assert option.split("=")[0].encode() in result.stderr, (option, result)
        assert b"Traceback" not in result.stderr, (option, result)


def test_sizes():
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
        with pytest.raises(ValueError, match="must be a whole"):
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


def form_post(app, body):
    """The response to a request with this body, as a page sends one."""
    request = webob.Request.blank("/u", headers=PAGE_HEADERS, POST=body)
    return request.get_response(app)


def test_form_limits():
    """The most a page sends at once is read, and no more fields or text of
    another kind than it sends."""
    with running_app("cat >/dev/null; sleep 30") as app:
        # in the longest form, three percent-encoded bytes for each character
        query = terminal_query(k="\u20ac" * 65536)
        assert len(query) <= MAX_REQUEST
        assert form_post(app, query).status_code == 200
        fields = {f"f{i}": "" for i in range(MAX_FIELDS)}
        assert form_post(app, terminal_query(**fields)).status_code == 400
        # Not URL-encoded, so not ASCII
        assert form_post(app, "s=\u20ac".encode()).status_code == 400


def test_limits():
    """Only so many terminals are opened, and only so large a request is read."""
    with running_app("sleep 30", max_sessions=2) as app:
        session = new_app_session(app)
        new_app_session(app)
        response = post(app)
        assert response.status_code == 409, response.status
        assert "Too many terminals" in response.text, response.text
        assert len(app.multi.proc) == 2

        response = post(app, k="x" * MAX_REQUEST)
        assert response.status_code == 413, response.status

        # Input that nothing reads isn't kept without limit, and the page is told.
        with mock.patch("os.write", side_effect=BlockingIOError):
            assert app.multi.proc_write(session, "x" * (MAX_INPUT - 1))
            response = post(app, session, "xx")
            assert response.status_code == 429, response.status
            assert len(app.multi.proc[session].input) == MAX_INPUT - 1

        # Replies to the program stop while much input waits.
        proc = app.multi.proc[session]
        proc.input[:] = b"x" * (REPLY_ROOM + 1)
        with mock.patch("os.write", side_effect=BlockingIOError):
            with mock.patch("os.read", return_value=b"\x1b[6n"):
                app.multi.proc_read(session)
            assert len(proc.input) == REPLY_ROOM + 1

        # Only so many ended terminals' screens are kept, the latest ones.
        with app.multi.lock:
            keys = list(app.multi.proc)
            for key in keys:
                app.multi.proc_close(key, keep_screen=True)
            assert list(app.multi.last_screens) == keys
        app.multi.max_sessions = 1
        session = new_app_session(app)
        with app.multi.lock:
            app.multi.proc_close(session, keep_screen=True)
            assert list(app.multi.last_screens) == [session]

    with pytest.raises(ValueError, match="max_sessions must be"):
        AchilTerm(max_sessions=0)


def started_by(app, client):
    """Ask for a new terminal, as a page that a proxy passes on for this client."""
    return post(app, headers={"X-Forwarded-For": f"203.0.113.9, {client}"})


def test_logged_address():
    """The log names the client that a proxy reports, and the proxy."""
    handler = RequestHandler.__new__(RequestHandler)
    handler.client_address = ("127.0.0.1", 5)
    for forwarded, logged in (
        ([], "127.0.0.1"),
        (["198.51.100.7"], "198.51.100.7 (via 127.0.0.1)"),
        (["203.0.113.9, 2001:DB8::1"], "2001:db8::1 (via 127.0.0.1)"),
        # repeated headers count as the application sees them: joined
        (["198.51.100.1", "203.0.113.7"], "203.0.113.7 (via 127.0.0.1)"),
        (["203.0.113.9,"], "127.0.0.1"),
        (["198.51.100.7\x1b[2J evil"], "127.0.0.1"),
        (["deadbeef"], "127.0.0.1"),
    ):
        handler.headers = email.message.Message()
        for value in forwarded:
            handler.headers["X-Forwarded-For"] = value
        assert handler.address_string() == logged, forwarded
    del handler.headers
    assert handler.address_string() == "127.0.0.1"


def test_forwarded_address_forms():
    """Ports and brackets, which some proxies add, aren't part of the address."""
    for value, address in (
        ("203.0.113.7:51234", "203.0.113.7"),
        ("[2001:db8::1]", "2001:db8::1"),
        ("[2001:db8::1]:443", "2001:db8::1"),
        ("2001:db8::1", "2001:db8::1"),
        ("unknown", ""),
        ("", ""),
    ):
        assert forwarded_address(value) == address, value


def test_forwarded_client():
    """What the limits count: addresses, networks of them, and the unreadable."""
    for value, client in (
        ("203.0.113.7", "203.0.113.7"),
        ("203.0.113.9, [2001:db8:1:2:3:4:5:6]:443", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        # Not an address, so the same client as any other that isn't.
        ("unknown", "?"),
        ("fe80::1%eth0", "?"),
        ("203.0.113.9, junk", "?"),
        # No one, as for someone using the server directly.
        ("", ""),
        (" , ", ""),
    ):
        assert forwarded_client(value) == client, value
    assert forwarded_address("fe80::1%eth0") == ""
    assert forwarded_address("::ffff:203.0.113.7") == "203.0.113.7"


def raw_post(port, headers):
    """The status of a request for a new terminal, sent with these header lines."""
    body = terminal_query()
    head = (
        "POST /u HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
        "X-Achilterm: 1\r\nContent-Type: application/x-www-form-urlencoded\r\n"
        f"Content-Length: {len(body)}\r\n{headers}\r\n"
    )
    with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
        connection.sendall(head.encode() + body)
        reply = b""
        while chunk := connection.recv(65536):
            reply += chunk
    return int(reply.split(b" ", 2)[1])


def test_forwarded_header_names():
    """A header whose name differs only in having underscores adds nothing."""
    server, port, _ = start_server("--max-sessions-per-client=1")
    try:
        real = "X-Forwarded-For: 203.0.113.9, 198.51.100.1\r\n"
        assert raw_post(port, real + "X_Forwarded_For: 198.51.100.77\r\n") == 200
        for other in ("198.51.100.78", "garbage", ""):
            headers = real + f"X_Forwarded_For: {other}\r\n"
            assert raw_post(port, headers) == 409, other
        assert raw_post(port, "X-Forwarded-For: 198.51.100.2\r\n") == 200
        # Names that wsgiref gives a CGI variable stay out of the headers.
        headers = "Content_Type: text/plain\r\nX-Forwarded-For: 198.51.100.3\r\n"
        assert raw_post(port, headers) == 200
    finally:
        errors = terminate(server)[1].decode()
    assert "Traceback" not in errors, errors


def test_forwarded_group():
    """An IPv6 client is in a larger group, and anything else is its own."""
    for value, group in (
        ("2001:db8:1:2::/64", "2001:db8:1::/48"),
        ("2001:db8:1:ffff::/64", "2001:db8:1::/48"),
        ("2001:db8:2:2::/64", "2001:db8:2::/48"),
        ("203.0.113.7", "203.0.113.7"),
        ("?", "?"),
        ("", ""),
    ):
        assert forwarded_group(value) == group, value


def test_groups_of_clients():
    """Someone with many networks in a group can't use up all the terminals."""

    def start(subnet, host=1):
        return started_by(app, f"2001:db8:0:{subnet}::{host}").status_code

    with running_app("sleep 30", max_sessions=10, max_per_client=3) as app:
        # 2 clients fill the group's 6, the whole allowance of three more.
        for subnet in (1, 2):
            assert [start(subnet) for _ in range(3)] == [200, 200, 200]
        # A third network in the group has none, but others do.
        assert start(3) == 409
        assert start(3, 2) == 409
        assert started_by(app, "2001:db8:1:1::1").status_code == 200
        assert started_by(app, "203.0.113.7").status_code == 200
        # Closing some frees places in the group.
        for session in list(app.multi.proc)[:2]:
            post(app, session, x=1)
        assert start(3) == 200


def test_group_starts():
    """The group's starts a minute are limited as well."""
    with (
        running_app("sleep 30", max_sessions=50, max_per_client=50) as app,
        mock.patch("achilterm.sessions.CLIENT_STARTS", 100),
        mock.patch("achilterm.sessions.GROUP_STARTS", 4),
    ):
        statuses = []
        for subnet in range(6):
            response = started_by(app, f"2001:db8:0:{subnet}::1")
            statuses.append(response.status_code)
            with app.multi.lock:
                app.multi.proc_close(response.headers.get("X-Achilterm-Session", ""))
        assert statuses == [200] * 4 + [409] * 2, statuses
        assert started_by(app, "2001:db8:1:0::1").status_code == 200


def test_closing_a_session():
    """A page that is going away ends its terminal, and frees its place."""
    with running_app("sleep 30", max_per_client=1) as app:
        response = started_by(app, "198.51.100.1")
        session = response.headers["X-Achilterm-Session"]
        assert started_by(app, "198.51.100.1").status_code == 409
        # A request for a terminal that isn't there, or no terminal, starts none.
        for named in ("0" * 32, ""):
            closing = post(app, named, x=1)
            assert closing.status_code == 204, closing.status
        assert len(app.multi.proc) == 1
        closing = post(app, session, x=1)
        assert closing.status_code == 204, closing.status
        assert not app.multi.proc
        assert app.multi.close_reasons[session].endswith("the page was closed")
        assert started_by(app, "198.51.100.1").status_code == 200
        # Nor is the last screen of a command that ended kept for it.
        app.multi.last_screens[session] = object()
        assert post(app, session, x=1).status_code == 204
        assert session not in app.multi.last_screens
        # Only a request from a page is believed.
        request = webob.Request.blank("/u", POST=terminal_query(session, x=1))
        assert request.get_response(app).status_code == 403


def test_per_client_limits():
    """One client can't take every terminal, or start them in a flood."""
    # The address that counts is the last one the proxy added, not one sent by
    # the client, which comes first.
    with running_app("sleep 30", max_sessions=8, max_per_client=2) as app:
        for _ in range(2):
            assert started_by(app, "198.51.100.1").status_code == 200
        response = started_by(app, "198.51.100.1")
        assert response.status_code == 409, response.status
        assert "You have too many terminals open" in response.text, response.text
        assert started_by(app, "198.51.100.2").status_code == 200
        # Someone using the server directly, with no proxy, isn't held to these.
        for _ in range(3):
            assert post(app).status_code == 200

    with (
        running_app("sleep 30", max_per_client=5) as app,
        mock.patch("achilterm.sessions.CLIENT_STARTS", 2),
    ):
        for _ in range(2):
            response = started_by(app, "198.51.100.1")
            with app.multi.lock:
                app.multi.proc_close(response.headers["X-Achilterm-Session"])
        # None is open, but two were just started.
        response = started_by(app, "198.51.100.1")
        assert response.status_code == 409, response.status
        assert "started just now" in response.text, response.text
        assert started_by(app, "198.51.100.2").status_code == 200
        # Later, the client may start more, and nothing is kept for it.
        with mock.patch("achilterm.sessions.CLIENT_WINDOW", 0):
            assert started_by(app, "198.51.100.1").status_code == 200
            time.sleep(0.01)
            app.multi.expire()
            assert not app.multi.starts, app.multi.starts

    with pytest.raises(ValueError, match="max_per_client must be"):
        AchilTerm(max_per_client=0)


def test_content_types():
    """Only a whole URL-encoded UTF-8 form, as the page sends, reaches a terminal."""
    form = "application/x-www-form-urlencoded"
    upload = webob.Request.blank("/u", POST={"s": "", "k": ("k", b"x")})
    plain = terminal_query()
    with running_app("sleep 30") as app:

        def post_status(content_type, body=plain, **environ):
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
            assert post_status(content_type, body) == 415, content_type
        # Less arrives than was announced, as when a connection drops.
        arriving = {"wsgi.input": io.BytesIO(b"s="), "webob.is_body_seekable": False}
        assert post_status(form, CONTENT_LENGTH="1000", **arriving) == 408
        assert not app.multi.proc, "a refused request started a terminal"
        # The browser names the character set; other clients may not.
        for content_type in (form, f"{form};charset=UTF-8", f"{form}; charset=utf8"):
            assert post_status(content_type) == 200, content_type


@contextlib.contextmanager
def serving(app):
    """The address of a server for the application, in the background."""
    with make_server(
        "127.0.0.1",
        0,
        app,
        server_class=ThreadingWSGIServer,
        handler_class=NoLogWSGIRequestHandler,
    ) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield server
        finally:
            server.shutdown()


def test_error_replies_and_odd_lengths():
    """Replies made by the server itself carry the same headers, and a length
    with thousands of digits is just refused."""
    with (
        mock.patch("achilterm.achilterm.MAX_CLIENT_REQUESTS", 0),
        running_app("sleep 30") as app,
        serving(app) as server,
    ):
        with socket.create_connection(server.server_address, timeout=10) as link:
            link.sendall(b"GET / HTTP/1.0\r\nX-Forwarded-For: 198.51.100.1\r\n\r\n")
            reply = link.recv(2000).decode()
        assert reply.startswith("HTTP/1.0 503"), reply
        assert "Server: achilterm\r\n" in reply, reply
        assert "X-Content-Type-Options: nosniff" in reply, reply
        assert "Python" not in reply, reply

    with (
        running_app("sleep 30") as app,
        serving(app) as server,
        mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
    ):
        head = b"POST /u HTTP/1.0\r\nContent-Length: " + b"9" * 5000 + b"\r\n\r\n"
        with socket.create_connection(server.server_address, timeout=10) as link:
            link.sendall(head)
            assert link.recv(100)[:12] == b"HTTP/1.0 403"
        assert "Traceback" not in stderr.getvalue(), stderr.getvalue()


def test_requests_in_progress():
    """One client behind a proxy can't use up the connections with requests that
    stall, but others can still be served."""
    waiting = (
        b"POST /u HTTP/1.1\r\nHost: localhost\r\nX-Achilterm: 1\r\n"
        b"Content-Type: application/x-www-form-urlencoded\r\n"
        b"X-Forwarded-For: %s\r\nContent-Length: 100\r\n\r\ns="
    )
    complete = b"GET / HTTP/1.0\r\nHost: localhost\r\nX-Forwarded-For: %s\r\n\r\n"

    def ask(server, sent):
        with socket.create_connection(server.server_address, timeout=10) as link:
            link.sendall(sent)
            return link.recv(100)[:12]

    with (
        mock.patch("achilterm.achilterm.MAX_CLIENT_REQUESTS", 2),
        running_app("sleep 30") as app,
        serving(app) as server,
    ):
        held = [socket.create_connection(server.server_address) for _ in range(2)]
        try:
            for link in held:
                link.sendall(waiting % b"198.51.100.1")
            assert wait_until(lambda: server.busy["198.51.100.1"] == 2)
            assert ask(server, complete % b"198.51.100.1") == b"HTTP/1.0 503"
            # Others, and clients with no proxy, are served.
            assert ask(server, complete % b"198.51.100.2") == b"HTTP/1.0 200"
            assert ask(server, b"GET / HTTP/1.0\r\n\r\n") == b"HTTP/1.0 403"
        finally:
            for link in held:
                link.close()
        # Closing them gives their places back.
        assert wait_until(lambda: not server.busy), server.busy
        assert ask(server, complete % b"198.51.100.1") == b"HTTP/1.0 200"


def test_request_body_time():
    """A body has time in proportion to its length, after the headers' time."""
    head = (
        b"POST /u HTTP/1.1\r\nHost: localhost\r\nX-Achilterm: 1\r\n"
        b"Content-Type: application/x-www-form-urlencoded\r\n"
        b"Content-Length: %d\r\n\r\n"
    )

    def ask(server, length, pause):
        """The reply to a body of that length, sent in two parts."""
        start = time.monotonic()
        with socket.create_connection(server.server_address, timeout=10) as link:
            link.sendall(head % length + b"s=")
            time.sleep(pause)
            try:
                link.sendall(b"x" * (length - 2))
            except OSError:
                pass
            reply = link.recv(100)[:12]
        return reply, time.monotonic() - start

    with (
        mock.patch.object(RequestHandler, "timeout", 5),
        mock.patch.object(RequestHandler, "deadline", 5),
        mock.patch.object(RequestHandler, "head_deadline", 0.3),
        mock.patch.object(RequestHandler, "body_rate", 100),
        running_app("sleep 30") as app,
        serving(app) as server,
    ):
        # 10 bytes get 0.4 s, so this is cut off, and long before the 5 s of
        # silence that is allowed.
        reply, seconds = ask(server, 10, 1)
        assert reply == b"HTTP/1.0 408", reply
        assert seconds < 2, seconds
        # 300 bytes get 3.3 s, so this isn't.
        reply, seconds = ask(server, 300, 1)
        assert reply != b"HTTP/1.0 408", reply


def test_stalled_requests(caplog):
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
        app.page = "x" * size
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
                except AssertionError as error:
                    # which says what the server made of the request
                    error.add_note(stderr.getvalue())
                    raise
                finally:
                    server.shutdown()
            errors = stderr.getvalue()
            assert "Traceback" not in errors, errors
            # Requests are only logged if asked for.
            assert ("timed out" in errors) == (handler is RequestHandler), errors
        assert not app.multi.proc, "a stalled request started a terminal"
    # pytest takes logged errors, so they don't reach the stderr checked above.
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert not errors, errors


def test_page_and_files(server):
    page = fetch(server.base)
    assert "github.com/paulschreiber/achilterm" in page, "no source link"
    assert "position: fixed" in fetch(server.base + "achilterm.css"), "link not pinned"
    for name in ("achilterm.js", "achilterm.css"):
        assert fetch(server.base + name), name

    # Crawlers are asked to stay away. They only read a plain text file.
    headers, robots = exchange(f"{server.base}robots.txt")
    assert headers.get_content_type() == "text/plain", headers
    assert robots == "User-agent: *\nDisallow: /\n", robots

    # Keystrokes must not be accepted in an address, which may be logged.
    assert status(f"{server.base}u?s=get&w=80&h=25&k=x") == 405
