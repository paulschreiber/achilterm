"""Achilterm is an AJAX web-based terminal, very easy to install and to use.

Copyright (C) 2013-2016 Florent Gallaire <fgallaire@gmail.com>
Copyright (C) 2006 Antony Lesuisse (email: al AT udev.org)

Modified in November 2026 by Paul Schreiber and published as achilterm-ng:
https://github.com/paulschreiber/achilterm

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""

import argparse
import collections
import contextlib
import errno
import gzip
import io
import ipaddress
import logging
import logging.handlers
import os
import queue
import re
import signal
import socket
import socketserver
import sys
import threading
import time
from importlib import metadata
from urllib.parse import parse_qsl, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import webob
from webob.request import DisconnectionError

from achilterm.sessions import (
    DEFAULT_MAX_PER_CLIENT,
    DEFAULT_MAX_SESSIONS,
    DEFAULT_TIMEOUT,
    MINIMUM_TIMEOUT,
    Multiplex,
    TooManySessions,
)
from achilterm.terminal import DEFAULT_HEIGHT, DEFAULT_WIDTH, HEIGHTS, WIDTHS

try:
    __version__ = metadata.version("achilterm-ng")
except metadata.PackageNotFoundError:
    # Running from a source checkout without installing.
    __version__ = "unknown"

SESSION_LIMITS = range(1, 10000)
# The largest request read: a page sends at most 65536 characters of keys at once,
# each as at most 9 characters (%XX three times), and a few short fields.
MAX_REQUEST = 65536 * 9 + 1024
# The most fields in a request: the page sends 6.
MAX_FIELDS = 16
# The TCP ports the server can be given; 0 picks a free one.
PORTS = range(65536)
# Give up on a request after this many seconds of silence, whether or not any of
# it has arrived. The page gives up on a reply sooner.
REQUEST_TIMEOUT = 30
# Stop reading a request that hasn't all arrived after this many seconds, even
# if some of it keeps coming.
REQUEST_DEADLINE = 60
# All of a request's start line and headers must arrive in this many seconds. A
# proxy only passes on a request once it has them all, so a page's own always do.
HEAD_DEADLINE = 10
# After that, a request's body must arrive at least this fast, in bytes a second,
# beyond the time for the headers.
BODY_RATE = 16384
# The most requests in progress at once for one client behind a proxy. A page
# makes one at a time for each terminal, and a client has only a few terminals.
MAX_CLIENT_REQUESTS = 8
# The same for the larger network that an IPv6 client's is in (see
# forwarded_group), so that someone with many networks can't use up the rest.
MAX_GROUP_REQUESTS = 4 * MAX_CLIENT_REQUESTS
# The prefix length of that larger network.
GROUP_PREFIX = 48
# A client must take each piece of a reply within REQUEST_TIMEOUT. Sending it all
# in one call lets far more queue up, and then a slow reader doesn't make room in
# time. With these pieces, 20 kB/s is enough (tried on Linux 6.6).
REPLY_PIECE = 65536
# The most connections served at once. A terminal's page needs one at a time, so
# this is far more than the terminals allowed; others are refused, not queued.
MAX_CONNECTIONS = 128
# The most a request's start line and headers may add up to, with up to one
# read of the body after them, so 72 KiB. A request line or header is also
# limited to 64 KiB, and up to 100 headers are read, which together would let
# each connection hold megabytes.
MAX_HEAD = 2**16
# How much of a request is read at a time. Python's own default has varied.
READ_SIZE = 8192
# Signals that stop the server.
STOP_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
# Names a request may use for this server. Refusing others stops a website from
# reaching it by pointing its own name at this machine.
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def host_name(host):
    """The name in a Host header, without any port, or None if it isn't one."""
    try:
        return urlsplit("//" + host).hostname
    except ValueError:
        return None


def allowed_host(value):
    """A name given with --allow-host, in the form host_name() returns."""
    host = value
    if host.count(":") > 1 and not host.startswith("["):
        host = f"[{host}]"  # an IPv6 address given without brackets
    name = host_name(host)
    if (
        not name
        or not re.fullmatch("[a-z0-9._:-]+", name)
        or any(character in host for character in "/@?#")
    ):
        raise ValueError(f"{value!r} isn't a host name")
    return name


def forwarded_address(value):
    """Who a proxy says is using a page: the last address in the value of
    X-Forwarded-For, as the proxy adds it, or empty if there isn't one, as for
    someone using the server directly, who is on this machine anyway."""
    last = value.rsplit(",", 1)[-1].strip()
    if last.startswith("["):  # [2001:db8::1] or [2001:db8::1]:443
        last = last[1:].partition("]")[0]
    elif last.count(":") == 1:  # 192.0.2.1:443
        last = last.partition(":")[0]
    try:
        address = ipaddress.ip_address(last)
    except ValueError:
        return ""
    # A scope (fe80::1%eth0) can hold anything, and isn't who is using a page.
    if getattr(address, "scope_id", None):
        return ""
    return str(getattr(address, "ipv4_mapped", None) or address)


def forwarded_client(value):
    """Who the limits count in place of an address: the address, or for IPv6, the
    network of 2**64 addresses that one client is given, so that it can't start
    from a new address each time. Empty for no one, but a value that isn't an
    address stands for a client of its own, which is the same for them all, and so
    is no way to avoid the limits."""
    address = forwarded_address(value)
    if not address:
        return "?" if value.strip(" ,") else ""
    if ":" in address:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return address


def forwarded_group(client):
    """The larger group that a client counts towards as well, so that someone with
    many IPv6 networks, as an ordinary allocation gives, can't use up everything:
    for IPv6, the network of its provider-assigned size that holds it, and for
    others, the client itself."""
    if "/" in client:
        return str(ipaddress.ip_network(client).supernet(new_prefix=GROUP_PREFIX))
    return client


def refuse(status, message, **headers):
    response = webob.Response(text=message, status=status, content_type="text/plain")
    response.headers.update(headers)
    return response


def whole_number(value, name, allowed):
    """A value as a number, if it is one of those allowed."""
    with contextlib.suppress(ValueError):
        # In decimal, with any leading zeros, and without cutting off fractions.
        number = int(str(value))
        if number in allowed:
            return number
    smallest, largest = allowed[0], allowed[-1]
    raise ValueError(f"{name} must be a whole number from {smallest} to {largest}")


def timeout_seconds(value):
    """A --timeout as a number, if it's long enough."""
    with contextlib.suppress(ValueError):
        number = int(value)
        if number >= MINIMUM_TIMEOUT:
            return number
    raise ValueError(
        f"timeout must be a whole number of seconds, at least {MINIMUM_TIMEOUT}"
    )


def argument_type(check):
    """A type for argparse that reports why check() refused a value."""

    def convert(text):
        try:
            return check(text)
        except ValueError as error:
            raise argparse.ArgumentTypeError(str(error)) from None

    return convert


def number_argument(name, allowed):
    """A type for argparse that takes a whole number in the range allowed."""
    return argument_type(lambda text: whole_number(text, name, allowed))


def form_fields(req):
    """The fields of a request's form, read once, or ValueError if they aren't
    what a page sends. Not req.POST, which keeps every field, however many there
    are, and uses a lot of memory for them."""
    fields = req.environ.get("achilterm.fields")
    if fields is None:
        # Only ASCII, as it is URL-encoded, and at most so many fields.
        pairs = parse_qsl(
            req.body.decode("ascii"),
            keep_blank_values=True,
            encoding="utf-8",
            errors="replace",
            max_num_fields=MAX_FIELDS,
        )
        fields = req.environ["achilterm.fields"] = dict(pairs)
    return fields


def requested_size(fields):
    """The size a page asks for a new terminal, or the usual size if that's
    missing or no terminal can have it."""
    try:
        return (
            whole_number(fields.get("w"), "w", WIDTHS),
            whole_number(fields.get("h"), "h", HEIGHTS),
        )
    except ValueError:
        return DEFAULT_WIDTH, DEFAULT_HEIGHT


class ThreadingWSGIServer(socketserver.ThreadingMixIn, WSGIServer):
    daemon_threads = True
    # Connections waiting to be accepted: a burst shouldn't be reset while the
    # server is busy, and the most open at once is limited anyway.
    request_queue_size = 128

    def __init__(self, *args, **kwargs):
        self.free = threading.BoundedSemaphore(MAX_CONNECTIONS)
        # the requests in progress for each client, and a lock for changing them
        self.busy = collections.Counter()
        self.busy_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def begin(self, client):
        """Count a request for a client and its group, unless either has too
        many, and say which."""
        group = forwarded_group(client)
        with self.busy_lock:
            if self.busy[client] >= MAX_CLIENT_REQUESTS:
                return False
            if group != client and self.busy[group] >= MAX_GROUP_REQUESTS:
                return False
            self.busy[client] += 1
            if group != client:
                self.busy[group] += 1
            return True

    def end(self, client):
        group = forwarded_group(client)
        with self.busy_lock:
            for key in {client, group}:
                self.busy[key] -= 1
                if not self.busy[key]:
                    del self.busy[key]

    def process_request(self, request, client_address):
        if not self.free.acquire(blocking=False):
            # Each connection has a thread, so past this, refuse before starting
            # one. The client is told if it takes the reply at once.
            with contextlib.suppress(OSError):
                request.settimeout(1)
                request.send(b"HTTP/1.0 503 Service Unavailable\r\n\r\n")
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            # No thread was started to give this connection's place back.
            self.free.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.free.release()

    def server_bind(self):
        # Unlike the usual, don't look up the address's name, which can take long.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
        self.setup_environ()


class IPv6ThreadingWSGIServer(ThreadingWSGIServer):
    address_family = socket.AF_INET6

    def server_bind(self):
        # Only IPv6, so that this doesn't ask for the IPv4 port as well.
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


def make_servers(app, handler_class, port):
    """Servers for the same port on 127.0.0.1 and, if there is IPv6, ::1, which
    "localhost" also names. If another program listens on only one of them, a
    client may be sent to that one in place of this server. A program that
    already has ::1 stops this one starting, as it may be there to read what
    people type; with port 0, another free port is chosen."""
    for _ in range(20):
        server = make_server(
            "localhost",
            port,
            app,
            handler_class=handler_class,
            server_class=ThreadingWSGIServer,
        )
        try:
            server6 = make_server(
                "::1",
                server.server_port,
                app,
                handler_class=handler_class,
                server_class=IPv6ThreadingWSGIServer,
            )
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                # There is no IPv6, or no ::1: nothing can be there instead.
                return [server]
            server.server_close()
            if port:
                sys.exit(
                    f"Port {port} is already in use on ::1, where the program "
                    "that has it may be getting what is meant for Achilterm."
                )
            continue
        # The same limits on connections and requests for both.
        server6.free, server6.busy, server6.busy_lock = (
            server.free,
            server.busy,
            server.busy_lock,
        )
        return [server, server6]
    sys.exit("No free port.")


class AchilTerm:
    def __init__(
        self,
        cmd=None,
        index_file=None,
        *,
        width=DEFAULT_WIDTH,
        height=DEFAULT_HEIGHT,
        timeout=DEFAULT_TIMEOUT,
        allow_hosts=(),
        max_sessions=DEFAULT_MAX_SESSIONS,
        max_per_client=DEFAULT_MAX_PER_CLIENT,
    ):
        # These go into the page's script, so must be sizes it can be given.
        width = whole_number(width, "width", WIDTHS)
        height = whole_number(height, "height", HEIGHTS)
        directory = os.path.dirname(__file__)

        def read(path):
            with open(path, encoding="utf-8") as f:
                return f.read()

        # The files served by name, and the page, which any other name gets.
        self.files = {
            name: (content_type, read(os.path.join(directory, name)))
            for name, content_type in (
                ("achilterm.css", "text/css"),
                ("achilterm.js", "text/javascript"),
                ("robots.txt", "text/plain"),
            )
        }
        page = read(index_file or os.path.join(directory, "achilterm.html"))
        self.page = page % {"width": width, "height": height}
        self.hosts = LOCAL_HOSTS | {allowed_host(host) for host in allow_hosts}
        max_sessions = whole_number(max_sessions, "max_sessions", SESSION_LIMITS)
        max_per_client = whole_number(max_per_client, "max_per_client", SESSION_LIMITS)
        self.multi = Multiplex(cmd, timeout, max_sessions, max_per_client)

    def refusal(self, req, to_terminal):
        """The response to a request that mustn't be served, or None."""
        if host_name(req.environ.get("HTTP_HOST", "")) not in self.hosts:
            return refuse(403, "Unknown host name. Start achilterm with --allow-host.")
        if not to_terminal:
            return None
        # Keystrokes are only accepted in a request body, because servers and
        # proxies commonly log addresses.
        if req.method != "POST":
            return refuse(405, "Use POST.", Allow="POST")
        # Another website's page can't send this header without permission, which
        # is never given.
        if "X-Achilterm" not in req.headers:
            return refuse(403, "Missing X-Achilterm header. Reload the page.")
        # The page sends a URL-encoded form in UTF-8. Reading other kinds can fail,
        # or give uploaded files where text is expected.
        form = "application/x-www-form-urlencoded"
        if (req.content_type, req.charset) != (form, "UTF-8"):
            return refuse(415, "Send a URL-encoded UTF-8 form. Reload the page.")
        # Checked before reading, which takes the whole body into memory.
        if req.content_length is None or not 0 <= req.content_length <= MAX_REQUEST:
            return refuse(413, "The request is too large, or doesn't give its size.")
        try:
            fields = form_fields(req)
        except (DisconnectionError, TimeoutError):  # it ended early, or stopped
            # The page tries again after this status.
            return refuse(408, "The request was cut off.")
        except ValueError:
            return refuse(400, "The form isn't one the page sends. Reload the page.")
        # Only an empty session ID asks for a new terminal, not a missing one.
        if "s" not in fields:
            return refuse(400, "Missing session ID. Reload the page.")
        return None

    def __call__(self, environ, start_response):
        res = self.respond(webob.Request(environ))
        # The type is what the server says it is, and what a terminal shows isn't
        # kept by the browser or passed on to other sites through a link. A Server
        # header here replaces the one that names the Python version.
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Referrer-Policy"] = "no-referrer"
        res.headers["Server"] = "achilterm"
        if environ.get("PATH_INFO", "").endswith("/u"):
            res.headers["Cache-Control"] = "no-store"
        return res(environ, start_response)

    def respond(self, req):
        # Not req.path_info, which fails on a path that isn't UTF-8.
        path = req.environ.get("PATH_INFO", "")
        to_terminal = path.endswith("/u")
        refused = self.refusal(req, to_terminal)
        if refused:
            return refused
        return self.terminal(req) if to_terminal else self.file(os.path.basename(path))

    def terminal(self, req):
        """Send a page's keys to its terminal, and return the screen."""
        fields = form_fields(req)
        session = fields["s"]
        k = fields.get("k", "")
        if fields.get("x"):
            # The page is gone.
            self.multi.close(session)
            return webob.Response(status=204)
        if not session:
            # A page that names no session is new, and gets a terminal.
            try:
                forwarded = req.headers.get("X-Forwarded-For", "")
                client = forwarded_client(forwarded)
                session = self.multi.create(
                    *requested_size(fields),
                    group=forwarded_group(client),
                    client=client,
                    address=forwarded_address(forwarded),
                )
            except TooManySessions as error:
                # The page shows this, and doesn't keep asking.
                return refuse(409, str(error))
            if session is None:
                return refuse(503, "The server is stopping.")
        if k and not self.multi.send_keys(session, k):
            # The page then drops the rest of what it has, rather than send
            # input with a part missing, and says that some may be lost.
            return refuse(429, "The command isn't reading its input.")
        time.sleep(0.002)  # for the rest of the output
        # A page that lost a response asks for the whole screen again.
        dump = self.multi.dump(session, bool(fields.get("f")))
        if dump is False:
            # Don't start another terminal in its place: the person may go on
            # typing as if it were the one that ended.
            reason = self.multi.close_reasons.get(session)
            ended = " ".join(filter(None, ["This terminal session has ended", reason]))
            return refuse(410, f"{ended}. Reload the page to start a new one.")
        res = webob.Response(content_type="text/xml", content_encoding="gzip")
        res.headers["X-Achilterm-Session"] = session
        res.body = gzip.compress(dump.encode("utf-8"))
        return res

    def file(self, name):
        """The file of this name, or else the page."""
        if name in self.files:
            content_type, text = self.files[name]
        elif name.lower().endswith((".js", ".css")):
            # The page in its place would be taken for a script or style sheet.
            return refuse(404, "No such file.")
        else:
            content_type, text = "text/html", self.page
        res = webob.Response(text=text, content_type=content_type, charset="UTF-8")
        # Another website mustn't show the terminal inside its own page, where
        # it could trick someone into typing into it.
        res.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        res.headers["X-Frame-Options"] = "SAMEORIGIN"
        return res


class RequestReader(io.RawIOBase):
    """A connection's incoming data, given up on if it stops or takes too long."""

    def __init__(self, connection, timeout, deadline):
        self.connection = connection
        self.timeout = timeout
        self.started = time.monotonic()
        self.deadline = self.started + deadline
        # how much more may arrive before the headers have been read, or None
        self.head_room = MAX_HEAD + READ_SIZE

    def readable(self):
        return True

    def readinto(self, buffer):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request took too long")
        self.connection.settimeout(min(self.timeout, left))
        if self.head_room is not None:
            buffer = memoryview(buffer)[: self.head_room + 1]
        count = self.connection.recv_into(buffer)
        if self.head_room is not None:
            self.head_room -= count
            if self.head_room < 0:
                raise ConnectionAbortedError("the request's headers were too large")
        return count


class RequestHandler(WSGIRequestHandler):
    # Without these, a request that stops arriving, or only trickles in, keeps
    # its thread waiting.
    server_version = "achilterm"
    sys_version = ""
    timeout = REQUEST_TIMEOUT
    deadline = REQUEST_DEADLINE
    head_deadline = HEAD_DEADLINE
    body_rate = BODY_RATE
    # the client that a request in progress is counted for, if any
    counted = ""

    def version_string(self):
        return self.server_version

    def end_headers(self):
        # The replies made here, as for too many requests, not the application's.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def get_environ(self):
        environ = super().get_environ()
        # wsgiref gives X_Forwarded_For and X-Forwarded-For the same name and joins
        # their values, so that a client can add to what a proxy reports, and a
        # proxy may pass on a name with underscores, which others drop. Leave out
        # the ones with underscores.
        names = set(self.headers)
        affected = {
            "HTTP_" + name.replace("-", "_").upper() for name in names if "_" in name
        }
        for key in affected:
            environ.pop(key, None)
        # What the others say, without them
        for name in names:
            key = "HTTP_" + name.replace("-", "_").upper()
            # Not CONTENT_TYPE and the like, which wsgiref gives no HTTP_ name.
            if "_" not in name and key in affected and key[5:] not in environ:
                values = (value.strip() for value in self.headers.get_all(name))
                environ[key] = ",".join(values)
        return environ

    def setup(self):
        super().setup()
        self.rfile.close()
        self.reader = RequestReader(
            self.connection, self.timeout, min(self.deadline, self.head_deadline)
        )
        self.rfile = io.BufferedReader(self.reader, READ_SIZE)

        send = self.wfile.write

        def send_in_pieces(data):
            # A socket's timeout covers the whole of what's sent at once, which
            # would cut off a large reply on a slow connection.
            self.connection.settimeout(self.timeout)
            with memoryview(data) as view:
                try:
                    for start in range(0, view.nbytes, REPLY_PIECE):
                        send(view[start : start + REPLY_PIECE])
                except TimeoutError as error:
                    self.log_error("Reply timed out: %r", error)
                    # which wsgiref takes as the client having left
                    raise ConnectionAbortedError from error
                return view.nbytes

        self.wfile.write = send_in_pieces

    def address_string(self):
        """Who is logged: the address a proxy reports, and the one that connected
        if that is another, since anyone on this machine can send the header."""
        # There are no headers if the request couldn't be read.
        headers = getattr(self, "headers", None)
        # as the application gets them, with repeated headers joined
        values = headers.get_all("X-Forwarded-For", []) if headers else []
        client = forwarded_address(",".join(values))
        peer = super().address_string()
        return f"{client} (via {peer})" if client else peer

    def parse_request(self):
        try:
            parsed = super().parse_request()
        finally:
            # What follows the headers is limited by the length they give.
            self.reader.head_room = None
        if not parsed:
            return False
        # The body may take longer, in proportion to its length.
        length = self.headers.get("Content-Length", "").strip()
        # Not more digits than a number of bytes could have, which int() refuses.
        if length.isascii() and length.isdigit() and len(length) <= 12:
            length = min(int(length), MAX_REQUEST)
        else:
            length = 0
        allowed = self.head_deadline + length / self.body_rate
        self.reader.deadline = self.reader.started + min(self.deadline, allowed)
        # A client behind a proxy has only so many requests in progress.
        values = self.headers.get_all("X-Forwarded-For", [])
        client = forwarded_client(",".join(values))
        if client:
            if not self.server.begin(client):
                self.send_error(503, "Too many requests at once. Try again.")
                return False
            self.counted = client
        return True

    def handle(self):
        try:
            super().handle()
        except TimeoutError as error:
            self.log_error("Request timed out: %r", error)
        except ConnectionError as error:
            self.log_error("Connection lost: %r", error)
        finally:
            if self.counted:
                self.server.end(self.counted)


class NoLogWSGIRequestHandler(RequestHandler):
    def log_message(self, format, *args):
        pass


def main():
    parser = argparse.ArgumentParser(usage="%(prog)s [options]")
    parser.add_argument(
        "--version", action="version", version="Achilterm version " + __version__
    )
    parser.add_argument(
        "-p",
        "--port",
        type=number_argument("port", PORTS),
        default=8022,
        help="set the TCP port (default: %(default)s)",
    )
    parser.add_argument(
        "-c",
        "--command",
        dest="cmd",
        help="set the command (default: /bin/login when run as root, otherwise "
        "ssh localhost); with this option there is no login, so anyone who can "
        "reach Achilterm can use the command",
    )
    parser.add_argument(
        "-l",
        "--log",
        action="store_true",
        help="log requests to stderr (default: quiet)",
    )
    parser.add_argument(
        "-i",
        "--index",
        dest="index_file",
        help="serve this file as the main page in place of the bundled "
        "achilterm.html; in it, %%(width)s and %%(height)s are replaced by the "
        "terminal size, and a literal percent sign is written %%%%",
    )
    parser.add_argument(
        "-w",
        "--width",
        type=number_argument("width", WIDTHS),
        default=DEFAULT_WIDTH,
        help=f"set the width, from {WIDTHS[0]} to {WIDTHS[-1]} (default: %(default)s)",
    )
    parser.add_argument(
        "-H",
        "--height",
        type=number_argument("height", HEIGHTS),
        default=DEFAULT_HEIGHT,
        help=f"set the height, from {HEIGHTS[0]} to {HEIGHTS[-1]} "
        "(default: %(default)s)",
    )
    parser.add_argument(
        "--timeout",
        type=argument_type(timeout_seconds),
        default=DEFAULT_TIMEOUT,
        help="close a terminal not shown by a browser for this many seconds "
        f"(default: %(default)s, at least {MINIMUM_TIMEOUT})",
    )
    parser.add_argument(
        "--max-sessions",
        type=number_argument("max-sessions", SESSION_LIMITS),
        default=DEFAULT_MAX_SESSIONS,
        help="the most terminals open at once (default: %(default)s)",
    )
    parser.add_argument(
        "--max-sessions-per-client",
        type=number_argument("max-sessions-per-client", SESSION_LIMITS),
        default=DEFAULT_MAX_PER_CLIENT,
        help="the most terminals open for one address, as a proxy reports it in "
        "X-Forwarded-For (default: %(default)s)",
    )
    parser.add_argument(
        "--allow-host",
        type=argument_type(allowed_host),
        action="append",
        dest="allow_hosts",
        default=[],
        metavar="NAME",
        help="also accept requests for this host name; repeat for more "
        "(default: only localhost, 127.0.0.1 and ::1)",
    )
    args = parser.parse_args()
    handler_class = RequestHandler if args.log else NoLogWSGIRequestHandler
    # How a terminal's command ended is logged to stderr the way that requests are,
    # with the date inside brackets. There's one line for each terminal, so it isn't
    # left out with the requests, which make many. Another thread writes them, so
    # that a stderr that nobody reads stops no terminal.
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(message)s", "%d/%b/%Y %H:%M:%S")
    )
    log_queue = queue.SimpleQueue()
    log_writer = logging.handlers.QueueListener(log_queue, handler)
    package_logger = logging.getLogger("achilterm")
    package_logger.addHandler(logging.handlers.QueueHandler(log_queue))
    package_logger.setLevel(logging.INFO)
    package_logger.propagate = False  # not also to a root logger set up by others
    # Close the terminals when stopped, as by Ctrl-C, kill or closing the terminal
    # running the server, unless a signal is meant to be ignored, as hangups are
    # under nohup. Block these signals before starting any threads, which inherit
    # that, so that they interrupt nothing and one thread can wait for them.
    stop_signals = {
        signum for signum in STOP_SIGNALS if signal.getsignal(signum) != signal.SIG_IGN
    }
    signal.pthread_sigmask(signal.SIG_BLOCK, stop_signals)
    # In the background of a terminal set to "tostop", writing to it would
    # suspend the server.
    signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    log_writer.start()  # after the signals are blocked, which it inherits
    at = AchilTerm(
        args.cmd,
        index_file=args.index_file,
        width=args.width,
        height=args.height,
        timeout=args.timeout,
        allow_hosts=args.allow_hosts,
        max_sessions=args.max_sessions,
        max_per_client=args.max_sessions_per_client,
    )

    try:
        # Closing the servers before the terminals refuses requests made meanwhile.
        with contextlib.ExitStack() as stack:
            servers = make_servers(at, handler_class, args.port)
            for server in servers:
                stack.enter_context(server)

            def announce():
                # Written straight to standard output, so that it appears at once,
                # even in a file. Being unable to write it mustn't stop the server.
                address = f"Achilterm at http://localhost:{servers[0].server_port}/\n"
                with contextlib.suppress(OSError):
                    os.write(1, address.encode())

            if sys.stdout:  # otherwise descriptor 1 may be something else by now
                # in its own thread, so that output nobody is reading delays nothing
                threading.Thread(target=announce, daemon=True).start()

            def stop():
                signal.sigwait(stop_signals)
                # The one that this thread serves last, as that ends its wait,
                # and the others mustn't be left waiting on a closed socket.
                for server in reversed(servers):
                    server.shutdown()

            for server in servers[1:]:
                threading.Thread(target=server.serve_forever, daemon=True).start()
            threading.Thread(target=stop, daemon=True).start()
            servers[0].serve_forever()
    finally:
        at.multi.die()
        at.multi.thread.join()
        # Writing what is left, but not waiting for a stderr that nobody reads.
        writing = threading.Thread(target=log_writer.stop, daemon=True)
        writing.start()
        writing.join(2)
