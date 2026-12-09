"""What the tests share."""

import contextlib
import gzip
import os
import re
import select
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from xml.etree import ElementTree

import webob

from achilterm.achilterm import AchilTerm

COMMAND = os.path.join(os.path.dirname(sys.executable), "achilterm")

# The header the terminal page sends with its requests.
PAGE_HEADERS = {"X-Achilterm": "1"}


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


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
    fields = {"s": session, "w": 80, "h": 25, "k": keys, **extra}
    return urllib.parse.urlencode(fields).encode()


def new_session(url):
    """A new terminal, started as a different client each time, so that tests
    that open several aren't held to the limits for one client."""
    headers = {**PAGE_HEADERS, "X-Forwarded-For": uuid.uuid4().hex}
    return exchange(url, terminal_query(), headers)[0]["X-Achilterm-Session"]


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
    # The server picks a free port, which nothing else can then take first.
    server = subprocess.Popen(
        [COMMAND, "--port=0", "--command=exec /bin/sh", *options],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=buffered_environment(),
    )
    try:
        announced = announced_address(server)
        address = re.fullmatch("Achilterm at http://localhost:([0-9]+)/\n", announced)
        assert address, announced
        port = int(address[1])
    except BaseException:
        server.kill()
        # to say why it didn't start
        print(server.communicate()[1].decode(errors="replace"), file=sys.stderr)
        raise
    return server, port, f"http://127.0.0.1:{port}/"


def post(app, session="", keys="", **extra):
    """Ask an application running here for a terminal's screen."""
    query = terminal_query(session, keys, **extra)
    headers = PAGE_HEADERS
    if not session:
        # A new terminal comes from a different client each time, so that tests
        # that open several aren't held to the limits for one client.
        headers = {**headers, "X-Forwarded-For": uuid.uuid4().hex}
    request = webob.Request.blank("/u", headers=headers, POST=query)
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


def connection_refused(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return False
    except ConnectionRefusedError:
        return True
    except (ConnectionResetError, TimeoutError):
        return False  # caught as it closed, so try again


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


def screen_text(response):
    return "".join(ElementTree.fromstring(response.encode()).itertext())
