import contextlib
import fractions
import os
import pty
import re
import resource
import select
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from importlib.metadata import version
from unittest import mock
from wsgiref.simple_server import make_server

import pytest
import webob

from achilterm.achilterm import (
    AchilTerm,
    NoLogWSGIRequestHandler,
    RequestHandler,
    ThreadingWSGIServer,
)
from helpers import (
    COMMAND,
    app_expect,
    buffered_environment,
    connection_refused,
    fetch,
    free_port,
    new_app_session,
    new_session,
    running_app,
    start_server,
    terminal_query,
    terminate,
    wait_for_screen,
    wait_until,
)


def test_closed_streams():
    """Logging in works in a server started with standard input and output
    closed."""
    if os.getuid() == 0:
        pytest.skip("root's terminals run /bin/login, which asks for itself")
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


def can_use_ipv6():
    """Whether this machine can listen on ::1."""
    try:
        with socket.socket(socket.AF_INET6) as sock:
            sock.bind(("::1", 0))
    except OSError:
        return False
    return True


needs_ipv6 = pytest.mark.skipif(not can_use_ipv6(), reason="no IPv6 on this machine")


@needs_ipv6
def test_both_loopbacks():
    """Where "localhost" can mean ::1, nothing else can be listening there."""
    server, port, _ = start_server()
    try:
        assert "Achilterm" in fetch(f"http://[::1]:{port}/")
        assert "Achilterm" in fetch(f"http://127.0.0.1:{port}/")
        with socket.socket(socket.AF_INET6) as other, pytest.raises(OSError):
            other.bind(("::1", port))
    finally:
        errors = terminate(server)[1].decode()
    assert "Traceback" not in errors, errors


@needs_ipv6
def test_taken_ipv6_port():
    """A server doesn't start while another program has the port on ::1."""
    with socket.socket(socket.AF_INET6) as other:
        other.bind(("::1", 0))
        port = other.getsockname()[1]
        other.listen()
        server = subprocess.run(
            [COMMAND, f"--port={port}"],
            check=False,
            capture_output=True,
            timeout=20,
            env=buffered_environment(),
        )
    assert server.returncode != 0
    assert f"Port {port} is already in use on ::1" in server.stderr.decode()
    assert b"Traceback" not in server.stderr, server.stderr


def test_announcement():
    """A server says where it is, and runs even if it can't."""
    # Asked for any free port, it names the one it got.
    server, port, base = start_server()
    try:
        assert port, "no port"
        assert "Achilterm" in fetch(base)
    finally:
        errors = terminate(server)[1]
    assert not errors, errors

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


def test_embedding():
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
            session = new_app_session(app)
            app_expect(app, session, "", re.escape(os.path.basename(here)), f=1)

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
        # The page's names get it filled in, not the template or a download.
        for path in ("/", "/index", "/achilterm.html"):
            response = webob.Request.blank(path).get_response(app)
            assert response.content_type == "text/html", (path, response.content_type)
            assert "%(width)" not in response.text, path
        # An embedding server may leave out an empty path.
        request = webob.Request.blank("/")
        del request.environ["PATH_INFO"]
        assert request.get_response(app).status_code == 200

    for timeout in (0, -1, float("nan")):
        with pytest.raises(ValueError, match="timeout must be"):
            AchilTerm(timeout=timeout)
    for timeout in (300, 0.5, fractions.Fraction(1, 2)):
        with running_app("sleep 30", timeout=timeout):
            pass


def test_no_name_lookup():
    """Starting to listen doesn't wait for a name lookup."""
    lookup = mock.patch("socket.getfqdn", side_effect=AssertionError("looked up"))
    with lookup, ThreadingWSGIServer(("127.0.0.1", 0), RequestHandler) as server:
        assert server.base_environ["SERVER_PORT"] == str(server.server_port)


def test_background_output():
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


def test_connection_and_header_limits():
    """Stalled connections and large headers can't use up the server."""
    with (
        mock.patch("achilterm.achilterm.MAX_CONNECTIONS", 2),
        running_app("sleep 30") as app,
        make_server(
            "127.0.0.1",
            0,
            app,
            server_class=ThreadingWSGIServer,
            handler_class=NoLogWSGIRequestHandler,
        ) as server,
    ):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        address = server.server_address

        def ask(sent, full=False):
            # A thread gives its place back just after the reply, so wait for it,
            # or the server may be full when this arrives.
            assert full or wait_until(lambda: server.free._value == 2)
            with socket.create_connection(address, timeout=10) as link:
                try:
                    link.sendall(sent)
                    return link.recv(100)
                except ConnectionResetError:
                    return b""

        # Two connections that send nothing hold all the room.
        with (
            socket.create_connection(address),
            socket.create_connection(address),
        ):
            assert wait_until(lambda: server.free._value == 0)
            assert ask(b"GET / HTTP/1.0\r\n\r\n", full=True)[:12] == b"HTTP/1.0 503"
        assert wait_until(lambda: server.free._value == 2)
        assert ask(b"GET / HTTP/1.0\r\n\r\n")[:12] == b"HTTP/1.0 403"

        # Up to 72 kB altogether is read, and answered, in headers that are
        # each under the limit for one.
        for count in (1, 3):
            headers = b"".join(
                b"X-%d: %s\r\n" % (n, b"a" * 24000) for n in range(count)
            )
            reply = ask(b"POST /u HTTP/1.0\r\n" + headers + b"\r\n")
            assert reply[:12] == b"HTTP/1.0 403", reply
        headers = b"".join(b"X-%d: %s\r\n" % (n, b"a" * 25000) for n in range(3))
        assert ask(b"POST /u HTTP/1.0\r\n" + headers + b"\r\n") == b""
        # A request with more headers than allowed is dropped without a reply.
        headers = b"".join(b"X-%d: %s\r\n" % (n, b"a" * 60000) for n in range(3))
        assert ask(b"POST /u HTTP/1.0\r\n" + headers + b"\r\n") == b""
        assert wait_until(lambda: server.free._value == 2)
        # while a large body is fine
        page = b"s=&w=80&h=25&k=" + b"a" * 200000
        head = b"POST /u HTTP/1.0\r\nHost: 127.0.0.1:%d\r\nX-Achilterm: 1\r\n"
        head += b"Content-Type: application/x-www-form-urlencoded\r\n"
        head += b"Content-Length: %d\r\n\r\n"
        sent = head % (address[1], len(page)) + page
        assert ask(sent)[:12] == b"HTTP/1.0 200"


def test_many_descriptors():
    """Terminals must work when their descriptors are numbered 1024 or higher."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = 2048 if hard == resource.RLIM_INFINITY else min(2048, hard)
    if wanted < 1100:
        pytest.skip(f"the open file limit is {hard}")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, wanted), hard))
    filler = [os.open(os.devnull, os.O_RDONLY)]
    try:
        while filler[-1] < 1024:
            filler.append(os.open(os.devnull, os.O_RDONLY))
        with running_app('read line; echo "got $line"; sleep 30') as app:
            app_expect(app, new_app_session(app), "input\r", "got input")
            assert min(proc.fd for proc in app.multi.proc.values()) >= 1024
    finally:
        for fd in filler:
            os.close(fd)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_version():
    reported = subprocess.run(
        [COMMAND, "--version"], capture_output=True, text=True, check=True
    ).stdout
    assert version("achilterm-ng") in reported, reported
