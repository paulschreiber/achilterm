"""Terminal sessions: a command running in a terminal, for each page."""

import collections
import contextlib
import dataclasses
import fcntl
import functools
import logging
import os
import pty
import re
import secrets
import selectors
import signal
import sys
import termios
import threading
import time
from socket import gethostname

from achilterm.terminal import DEFAULT_HEIGHT, DEFAULT_WIDTH, Terminal

logger = logging.getLogger(__name__)

# The terminal setting that has Backspace erase a whole UTF-8 character. Python
# only names it from 3.13, and it's the same number on both of these.
IUTF8 = 0x4000 if sys.platform in ("linux", "darwin") else 0
# Close a terminal when its browser hasn't asked for updates for this many
# seconds. Browsers may slow a hidden tab's requests to one a minute, so shorter
# timeouts than the minimum would close terminals that are still open.
DEFAULT_TIMEOUT = 300
MINIMUM_TIMEOUT = 90
# How many terminals can be open at once. Each is a process, and anyone who can
# reach the server can ask for one. OpenSSH, which most terminals log in
# through, drops logins in progress at random past 10 by default.
DEFAULT_MAX_SESSIONS = 10
# How many of them one client can have open, so that one can't take them all
DEFAULT_MAX_PER_CLIENT = 3
# What to tell someone who can't start a terminal
EXIT_ONE = "Exit one, or wait a few minutes for closed ones to time out, then reload."
# How many terminals one client can start in this many seconds, so that opening
# and ending them can't be used to flood the logins they lead to
CLIENT_STARTS = 6
CLIENT_WINDOW = 60
# The same for the group that a client is in, which for IPv6 holds many clients, so
# that one holding many can't use up all the places. Open terminals and starts are
# counted for the group in the same way, with this many times the limit for a client.
GROUP_FACTOR = 2
GROUP_STARTS = GROUP_FACTOR * CLIENT_STARTS
# How long a terminal waits at its own "login:" prompt, which has no other limit,
# for a name, so that terminals left there don't use up the places for others.
LOGIN_SECONDS = 60
# the most input kept for a command that isn't reading it
MAX_INPUT = 4 * 2**20
# Replies to a program's questions are dropped while more input than this waits
# for it, so that output full of questions can't use up the room for typing.
REPLY_ROOM = 4096
# how many ended sessions to remember the reason for
CLOSE_REASONS = 1000
# Kill what's left of a closed terminal's command after this many seconds.
KILL_DELAY = 5
# How long a command that has closed its terminal has to end, before it's ended.
ENDING_WAIT = 2
# seconds to wait for output after sending input, before replying
OUTPUT_WAIT = 0.02
# locales whose text a terminal can show
TERMINAL_LOCALE = re.compile(r"C|POSIX|(.*\.)?UTF-?8(@.*)?", re.IGNORECASE)


def synchronized(method):
    """Make a method hold its object's lock while it runs."""

    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)

    return locked


class TooManySessions(Exception):
    """No more terminals can be started now. The message says why."""


@dataclasses.dataclass
class Session:
    """A terminal and the process running in it."""

    fd: int
    pid: int
    term: Terminal
    # what's still to be written to the process
    input: bytearray = dataclasses.field(default_factory=bytearray)
    # when the browser last asked for the screen, and how often
    seen: float = dataclasses.field(default_factory=time.monotonic)
    shown: int = 0
    # set when there's output, or the session ends
    output: threading.Event = dataclasses.field(default_factory=threading.Event)
    # whether the screen kept after the command ended has been sent
    sent: bool = False
    # who started it, if a proxy said: an address, and the larger group it is in
    client: str = ""
    group: str = ""
    # the address itself that a proxy reported, for the log
    address: str = ""
    started: float = dataclasses.field(default_factory=time.monotonic)
    # held while the terminal is written to or drawn, which can take long for
    # output made to be hard to handle, and mustn't hold up other sessions
    term_lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)


class Multiplex:
    def __init__(
        self,
        cmd=None,
        timeout=DEFAULT_TIMEOUT,
        max_sessions=DEFAULT_MAX_SESSIONS,
        max_per_client=DEFAULT_MAX_PER_CLIENT,
    ):
        if not timeout > 0:  # also false for a NaN
            raise ValueError("timeout must be a positive number of seconds")
        self.cmd = cmd
        self.timeout = timeout
        self.max_sessions = max_sessions
        self.max_per_client = max_per_client
        # when each client started its latest terminals, within CLIENT_WINDOW
        self.starts = {}
        # Sessions are keyed by an ID that the server chooses, too random to be
        # guessed or, unlike the kernel's file descriptors, to be used again.
        self.proc = {}
        # why a session was closed, by key, when there is a reason to give
        self.close_reasons = {}
        # the sessions whose commands have ended, by key, kept until their pages
        # have received the last screen
        self.last_screens = {}
        # when to kill each closed session's process group, until nothing is left
        self.ending = {}
        # how each closed session ended, for the log: who started it, and how long
        # it lasted, and the command's exit status if it ended by itself
        self.finished = collections.deque()
        # the commands that closed their terminals, by process ID, until they end:
        # who started them, how long they lasted, and when to give up waiting
        self.ended = {}
        self.lock = threading.RLock()
        # writing to this pipe ends the output thread's wait early
        self.wake_read, self.wake_write = os.pipe()
        os.set_blocking(self.wake_read, False)
        os.set_blocking(self.wake_write, False)
        self.thread = threading.Thread(target=self.loop)
        self.alive = True
        self.thread.start()

    def admit(self, client, group):
        """Raise TooManySessions if a client can't have another terminal, or the
        group that it is in has too many, which is more than for one client."""
        now = time.monotonic()
        for who, starts_allowed, open_allowed in (
            (client, CLIENT_STARTS, self.max_per_client),
            (group, GROUP_STARTS, GROUP_FACTOR * self.max_per_client),
        ):
            starts = self.starts.get(who, ())
            if sum(now - start <= CLIENT_WINDOW for start in starts) >= starts_allowed:
                raise TooManySessions(
                    "Too many terminals were started just now. "
                    "Wait a minute, then reload."
                )
            if sum(who in (p.client, p.group) for p in self.proc.values()) >= (
                open_allowed
            ):
                raise TooManySessions("You have too many terminals open. " + EXIT_ONE)

    @synchronized
    def create(
        self, w=DEFAULT_WIDTH, h=DEFAULT_HEIGHT, client="", group="", address=""
    ):
        """Start a terminal and return its session ID, or None while stopping."""
        group = group or client
        if not self.alive:
            return None
        if len(self.proc) >= self.max_sessions:
            raise TooManySessions("Too many terminals are open. " + EXIT_ONE)
        if client:  # which a proxy gives, for someone who isn't on this machine
            self.admit(client, group)
        key = secrets.token_hex(16)
        term = Terminal(w, h)
        # Hold signals back while forking, so that the child handles none as this
        # process, or one that includes this application, would.
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])  # what's blocked now
        try:
            try:
                signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
                pid, fd = pty.fork()
                if pid == 0:
                    self.exec_command(w, h)  # never returns
                # Record the session first, so that its process gets cleaned up.
                self.proc[key] = Session(
                    fd, pid, term, client=client, group=group, address=address
                )
                for who in {client, group} - {""}:
                    self.starts.setdefault(who, []).append(time.monotonic())
                fcntl.fcntl(fd, fcntl.F_SETFL, os.O_NONBLOCK)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            self.wake()  # to watch the new terminal
        except BaseException:
            # Don't keep a terminal that nobody was given, or say it was closed.
            self.proc_close(key, log=False)
            raise
        return key

    def exec_command(self, w, h):
        """In a new terminal's process, run the command in its place."""
        name = "the command"
        try:
            # Set the size here, so that the command never sees another.
            termios.tcsetwinsize(1, (h, w))
            attributes = termios.tcgetattr(1)
            attributes[0] |= IUTF8
            termios.tcsetattr(1, termios.TCSANOW, attributes)
            # The command starts with the usual handling of every signal, and none
            # blocked, whatever the server inherited or set, or Python chose, such
            # as ignoring broken pipes.
            for signum in signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP}:
                with contextlib.suppress(OSError, ValueError):
                    signal.signal(signum, signal.SIG_DFL)
            signal.pthread_sigmask(signal.SIG_SETMASK, [])
            # The command mustn't inherit other terminals or connections.
            try:
                end = max(map(int, os.listdir("/proc/self/fd"))) + 1
            except OSError:
                end = os.sysconf("SC_OPEN_MAX")
            os.closerange(3, end)
            if self.cmd:
                cmd = ["/bin/sh", "-c", self.cmd]
            elif os.getuid() == 0:
                cmd = ["/bin/login"]
            else:
                # Use the terminal's descriptors: sys.stdin and sys.stdout are
                # None if the server started with them closed, and may hold
                # what the server hasn't written yet.
                os.write(1, f"{gethostname()} login: ".encode())

                def give_up(signum, frame):
                    os.write(1, b"\r\nLogin timed out.\r\n")
                    os._exit(0)

                signal.signal(signal.SIGALRM, give_up)
                signal.alarm(LOGIN_SECONDS)
                with open(0, "rb", closefd=False) as terminal:
                    login = terminal.readline().decode(errors="replace").strip()
                signal.alarm(0)
                if re.match("^[0-9A-Za-z-_. ]+$", login):
                    cmd = ["ssh"]
                    cmd += ["-oPreferredAuthentications=keyboard-interactive,password"]
                    cmd += ["-oNoHostAuthenticationForLocalhost=yes"]
                    cmd += ["-oLogLevel=FATAL"]
                    # Nothing to forward, and no ~ commands: the person is only
                    # to log in, whatever else the server's ssh would let them do.
                    cmd += ["-e", "none", "-oClearAllForwardings=yes"]
                    cmd += ["-oForwardAgent=no", "-oForwardX11=no"]
                    cmd += ["-F/dev/null", "-l", login, "localhost"]
                else:
                    os._exit(0)
            env = {}
            env["COLUMNS"] = str(w)
            env["LINES"] = str(h)
            env["TERM"] = "linux"
            env["PATH"] = os.environ.get("PATH", os.defpath)
            # The server's locale, so that commands can use more than ASCII, but
            # not one with another encoding, as the terminal only speaks UTF-8.
            # In the C locale, Python itself sets LC_CTYPE to a UTF-8 one.
            for variable in ("LANG", "LC_ALL", "LC_CTYPE"):
                value = os.environ.get(variable, "")
                if TERMINAL_LOCALE.fullmatch(value):
                    env[variable] = value
            name = cmd[0]
            os.execvpe(cmd[0], cmd, env)
        except BaseException as error:  # noqa: BLE001 (say why, whatever it is)
            reason = f"{type(error).__name__}: {error}"
            message = f"achilterm: couldn't start {name}: {reason}\r\n"
            os.write(2, message.encode(errors="replace"))
        finally:
            # This process is a copy of the server, and mustn't carry on as one.
            os._exit(127)

    @synchronized
    def die(self):
        self.alive = False
        self.wake()

    @synchronized
    def wake(self):
        """Have the output thread look again at what to wait for."""
        if self.wake_write is not None:
            # If the pipe is full, the thread is going to wake anyway.
            with contextlib.suppress(BlockingIOError):
                os.write(self.wake_write, b"\0")

    @synchronized
    def watch(self, selector):
        """Wait for each session's output, for room for any pending input, and
        to be woken."""
        selector.register(self.wake_read, selectors.EVENT_READ)
        for key, proc in self.proc.items():
            events = selectors.EVENT_READ
            if proc.input:
                events |= selectors.EVENT_WRITE
            selector.register(proc.fd, events, key)

    @synchronized
    def close(self, key):
        """End a session whose page has gone, and forget the screen kept for it."""
        self.proc_close(key, "because the page was closed")
        self.last_screens.pop(key, None)

    def proc_close(self, key, reason=None, keep_screen=False, log=True):
        """End a session. Its page is told the reason, if one is given, after
        receiving the last screen, if that's to be kept. A command that ended by
        itself, which is what keeping the screen is for, isn't signalled until
        reap() has taken its exit status, or a moment has passed. The log says
        how it ended, unless this isn't a terminal that anyone was given."""
        proc = self.proc.pop(key, None)
        if proc:
            proc.output.set()  # there's no more to wait for
            if reason:
                self.remember_reason(key, reason)
            if keep_screen:
                # Wait for its page as long as before, counting from now.
                proc.seen, proc.sent = time.monotonic(), False
                proc.input.clear()  # what the command never read
                self.last_screens[key] = proc
                # Ended terminals don't count towards the limit, so limit these
                # too, forgetting the oldest that its page has had, or else the
                # oldest.
                while len(self.last_screens) > self.max_sessions:
                    screens = self.last_screens
                    sent = (k for k in screens if screens[k].sent)
                    del screens[next(sent, next(iter(screens)))]
            with contextlib.suppress(OSError):
                os.close(proc.fd)
            seconds = int(time.monotonic() - proc.started)
            if keep_screen:
                # It ended by itself, or is ending. Signalling it first could change
                # its status: ssh ends with 255 when signalled, as when a login fails.
                until = time.monotonic() + ENDING_WAIT
                self.ended[proc.pid] = (proc.address, seconds, until)
            else:
                if log:
                    self.finished.append((proc.address, seconds, None, reason))
                self.terminate(proc.pid)
            self.ending[proc.pid] = time.monotonic() + KILL_DELAY

    def terminate(self, pid):
        """End a command that hasn't been collected, and what it started."""
        with contextlib.suppress(OSError):
            try:
                os.killpg(pid, signal.SIGTERM)
            except ProcessLookupError:  # it doesn't lead its group yet
                os.kill(pid, signal.SIGTERM)

    def remember_reason(self, key, reason):
        self.close_reasons[key] = reason
        if len(self.close_reasons) > CLOSE_REASONS:
            del self.close_reasons[next(iter(self.close_reasons))]  # the oldest

    @synchronized
    def reap(self):
        """Collect the processes of closed sessions, killing any that linger."""
        now = time.monotonic()
        for pid, deadline in list(self.ending.items()):
            status = None
            try:
                collected, raw = os.waitpid(pid, os.WNOHANG)
                if collected:
                    status = os.waitstatus_to_exitcode(raw)
            except ChildProcessError:
                collected = True  # earlier, or by something else
            if pid in self.ended and (collected or now >= self.ended[pid][2]):
                address, seconds, _ = self.ended.pop(pid)
                # A signal's number isn't a status, and says that it was killed.
                exited = status if status is not None and status >= 0 else None
                reason = None
                if status is not None and status < 0:
                    reason = f"because its command was killed by signal {-status}"
                if status is None:
                    reason = (
                        "because its status was lost"
                        if collected
                        else "because its command didn't end"
                    )
                self.finished.append((address, seconds, exited, reason))
                if collected:
                    # what it started and left running
                    with contextlib.suppress(OSError):
                        os.killpg(pid, signal.SIGTERM)
                else:
                    self.terminate(pid)
            # The command leads a process group, holding what it started. The
            # group's number isn't used again while anything is left in it.
            try:
                os.killpg(pid, signal.SIGKILL if now > deadline else 0)
            except ProcessLookupError:
                if collected:
                    del self.ending[pid]
                    continue
            except PermissionError:
                pass  # what's left runs as another user
            if now > deadline:
                self.ending[pid] = now + KILL_DELAY

    def log_finished(self):
        """Say how closed terminals ended, and for whom. The status is only for
        commands that ended by themselves, not those that this server closed,
        which ssh ends with 255 once logged in as well as when a login fails.
        Not done while holding the lock, which a log that is stuck would hold."""
        while self.finished:
            address, seconds, status, reason = self.finished.popleft()
            address = address or "-"
            if status is None:
                logger.info(
                    "Terminal for %s was closed after %d s%s",
                    address,
                    seconds,
                    f" {reason}" if reason else "",
                )
            else:
                logger.info(
                    "Terminal for %s ended with status %d after %d s",
                    address,
                    status,
                    seconds,
                )

    def idle_limit(self, proc):
        """How long to wait for a session's page to ask for its screen again."""
        if proc.shown < 2:
            # Only the request that started it has asked: the reply with its ID was
            # probably lost, so don't wait as long.
            return min(self.timeout, MINIMUM_TIMEOUT)
        return self.timeout

    @synchronized
    def expire(self):
        """Close the sessions that no browser is showing any more."""
        now = time.monotonic()
        for key, proc in list(self.proc.items()):
            if now - proc.seen > self.idle_limit(proc):
                self.proc_close(key, "because the page was disconnected")
        for key, proc in list(self.last_screens.items()):
            if now - proc.seen > self.idle_limit(proc):
                del self.last_screens[key]
        recent = {
            client: [start for start in starts if now - start <= CLIENT_WINDOW]
            for client, starts in self.starts.items()
        }
        self.starts = {client: starts for client, starts in recent.items() if starts}

    def proc_read(self, key):
        with self.lock:
            proc = self.proc.get(key)
            if proc is None:
                return
            try:
                data = os.read(proc.fd, 65536)
            except BlockingIOError:
                return  # there's nothing to read after all
            except OSError:
                data = b""
            if not data:
                # The command has ended. Reading then fails on Linux, but on macOS
                # and BSD every read returns nothing. Its page may not have seen
                # the last of its output yet, so keep the screen.
                self.proc_close(key, keep_screen=True)
                return
        # Without the lock for all sessions, which would wait for this one's
        # output to be drawn. Only this thread writes to terminals, in order.
        try:
            with proc.term_lock:
                proc.term.write(data)
                reply = proc.term.read()
            proc.output.set()
            if reply:
                with self.lock:
                    if len(proc.input) <= REPLY_ROOM:
                        self.proc_write(key, reply)
        except Exception:
            # A fault in one terminal mustn't stop the others.
            logger.exception("Closing a terminal whose output couldn't be handled")
            with self.lock:
                self.proc_close(key, "because of a server error")

    @synchronized
    def proc_write(self, key, s):
        """Send input to a session, or return False if there's no room for it."""
        proc = self.proc.get(key)
        if proc:
            data = s.encode("utf-8")
            # A command that has stopped reading mustn't fill the memory.
            if len(proc.input) + len(data) > MAX_INPUT:
                return False
            proc.input += data
            self.proc_flush(key)
            if proc.input:
                self.wake()  # to wait for room for the rest
        return True

    def send_keys(self, key, keys):
        """Send what was typed, and wait briefly for output, such as its echo, or
        return False if there's no room for it.

        This only makes a prompt reply likely: other output also ends the wait.
        """
        proc = self.proc.get(key)
        if proc:
            proc.output.clear()
            if not self.proc_write(key, keys):
                return False
            # Not all input produces output, so don't wait long.
            proc.output.wait(OUTPUT_WAIT)
        return True

    @synchronized
    def proc_flush(self, key):
        # The terminal may accept only part of a large input, such as a paste,
        # so keep the rest until it can take more.
        proc = self.proc.get(key)
        if proc and proc.input:
            try:
                del proc.input[: os.write(proc.fd, proc.input)]
            except BlockingIOError:
                pass
            except OSError:
                # The command has probably ended. Leave closing to proc_read,
                # which first reads the rest of its output.
                proc.input.clear()

    def dump(self, key, full=False):
        """The screen to send a session's page, or False if it has ended."""
        with self.lock:
            proc = self.proc.get(key)
            if proc is None:
                # Send a command's last screen until the page shows that it
                # arrived, by asking again without wanting the whole screen once
                # more.
                proc = self.last_screens.get(key)
                if proc is None or (proc.sent and not full):
                    self.last_screens.pop(key, None)
                    return False
                proc.sent = True
            proc.seen = time.monotonic()
            proc.shown += 1
        try:
            # Not under the lock for all sessions, which this one's output may
            # keep waiting for it.
            with proc.term_lock:
                term = proc.term
                if full:
                    term.last_html = ""  # send the screen even if it hasn't changed
                return term.dumphtml()
        except Exception:
            logger.exception("Closing a terminal whose screen couldn't be drawn")
            with self.lock:
                self.proc_close(key)
                self.last_screens.pop(key, None)
                self.remember_reason(key, "because of a server error")
            return False

    def loop(self):
        while self.alive:
            self.expire()
            self.reap()
            self.log_finished()
            # Unlike select(), poll() works with any number of descriptors.
            try:
                with selectors.PollSelector() as selector:
                    self.watch(selector)
                    ready = selector.select(1.0)
            except OSError:
                # Keep trying: if this thread ended, every terminal would freeze.
                logger.exception("Couldn't wait for terminal output")
                time.sleep(1)
                continue
            # A session may have ended while waiting. Its key no longer matches
            # anything, even if a new session has its file descriptor.
            # Only the wake pipe is watched without a session's key.
            sessions = [(item, events) for item, events in ready if item.data]
            if len(sessions) < len(ready):
                os.read(self.wake_read, 65536)
            for item, events in sessions:
                if events & selectors.EVENT_WRITE:
                    self.proc_flush(item.data)
                if events & selectors.EVENT_READ:
                    self.proc_read(item.data)
            if any(events & selectors.EVENT_READ for item, events in sessions):
                time.sleep(0.002)
        # Requests may still be ending sessions while the server stops.
        with self.lock:
            for key in list(self.proc):
                self.proc_close(key, "because the server stopped")
            os.close(self.wake_read)
            os.close(self.wake_write)
            self.wake_write = None  # the number may be used again
        # Wait for the processes to end, but not forever for one that can't be
        # killed, such as a command running as another user.
        give_up = time.monotonic() + KILL_DELAY + 1
        while self.ending and time.monotonic() < give_up:
            time.sleep(0.05)
            self.reap()
        self.log_finished()
