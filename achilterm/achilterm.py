#!/usr/bin/env python3

"""Achilterm is an AJAX web based terminal, very easy to install and to use.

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
import array
import codecs
import collections
import concurrent.futures
import contextlib
import decimal
import fcntl
import functools
import gzip
import html
import io
import logging
import mimetypes
import numbers
import os
import pty
import re
import secrets
import selectors
import signal
import socketserver
import sys
import termios
import threading
import time
import typing
import unicodedata
from importlib import metadata
from socket import gethostname
from socketserver import ThreadingMixIn
from urllib.parse import urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import webob
from webob.request import DisconnectionError

try:
    __version__ = metadata.version("achilterm-ng")
except metadata.PackageNotFoundError:
    # Running from a source checkout without installing.
    __version__ = "unknown"

logger = logging.getLogger(__name__)


# A screen cell holds a character in its low 24 bits, which is enough for any
# Unicode character, below its colors: 0xBBFF, a byte each for background and
# foreground.
CHAR_BITS = 24
DEFAULT_FG = 7
DEFAULT_SGR = DEFAULT_FG  # on a black background
BLANK = DEFAULT_SGR << CHAR_BITS | ord(" ")

# The line-drawing character set, as on the Linux console.
LINE_DRAWING = dict(
    zip(
        "+,-.0_`abcdefghijklmnopqrstuvwxyz{|}~",
        "→←↑↓█\xa0◆▒␉␌␍␊°±░␋┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·",
        strict=True,
    )
)

# Controls that end a sequence they're in the middle of, doing nothing else.
ENDS_SEQUENCE = frozenset(map(chr, [*range(1, 7), *range(16, 24), 25, *range(28, 32)]))

# The terminal setting that has Backspace erase a whole UTF-8 character. Python
# only names it from 3.13, and it's the same number on both of these.
IUTF8 = 0x4000 if sys.platform in ("linux", "darwin") else 0

# Characters that aren't shown: controls, some of which would make the XML sent
# to the browser invalid, and those that would reorder or break screen lines.
UNPRINTABLE = frozenset(
    map(
        chr,
        [
            *range(0x20),
            *range(0x7F, 0xA0),
            0x061C,
            0x200E,
            0x200F,
            *range(0x2028, 0x202F),
            *range(0x2066, 0x206A),
            0xFFFE,
            0xFFFF,
        ],
    )
)


# A cell holds a character's code, or one of these. The second cell of a wide
# character holds no character of its own, and always follows the first.
SECOND_HALF = 0
# From here up, codes stand for characters followed by combining ones.
FIRST_CLUSTER = 0x110000
# the most characters in one cell
CLUSTER_LENGTH = 16
# Format characters that take a cell, unlike the rest, in the C library.
VISIBLE_FORMATS = frozenset(
    map(chr, [*range(0x600, 0x606), 0x6DD, 0x70F, 0x890, 0x891, 0x8E2])
) | frozenset(
    map(chr, [0xFFF9, 0xFFFA, 0xFFFB, 0x110BD, 0x110CD, *range(0x13430, 0x13440)])
)


def char_width(c):
    """The cells a character takes, as programs expect: 0, 1 or 2."""
    if c < "\u0300":
        return 1
    # combining marks, formatting characters, and the vowels and final
    # consonants that join a Hangul syllable
    if (
        unicodedata.category(c) in ("Mn", "Me", "Cf")
        and c not in VISIBLE_FORMATS
        or "\u1160" <= c <= "\u11ff"
        or "\ud7b0" <= c <= "\ud7ff"
    ):
        return 0
    return 2 if unicodedata.east_asian_width(c) in "WF" else 1


# Close a terminal when its browser hasn't asked for updates for this many
# seconds. Browsers may slow a hidden tab's requests to one a minute, so shorter
# timeouts than the minimum would close terminals that are still open.
DEFAULT_TIMEOUT = 300
MINIMUM_TIMEOUT = 90
# How many terminals can be open at once. Each is a process, and anyone who can
# reach the server can ask for one.
DEFAULT_MAX_SESSIONS = 20
SESSION_LIMITS = range(1, 10000)
# The largest request read, which holds much more than the page sends at once,
# and the most input kept for a command that isn't reading it.
MAX_REQUEST = 2**20
MAX_INPUT = 4 * 2**20
# Replies to a program's questions are dropped while more input than this waits
# for it, so that output full of questions can't use up the room for typing.
REPLY_ROOM = 4096
# The TCP ports the server can be given; 0 picks a free one.
PORTS = range(65536)
# Give up on a request after this many seconds of silence, whether or not any of
# it has arrived. The page gives up on a reply sooner.
REQUEST_TIMEOUT = 30
# Stop reading a request that hasn't all arrived after this many seconds, even
# if some of it keeps coming.
REQUEST_DEADLINE = 60
# A client must take each piece of a reply within REQUEST_TIMEOUT. Sending it all
# in one call lets far more queue up, and then a slow reader doesn't make room in
# time. With these pieces, 20 kB/s is enough (tried on Linux 6.6).
REPLY_PIECE = 65536
# how many ended sessions to remember the reason for
CLOSE_REASONS = 1000
# Kill what's left of a closed terminal's command after this many seconds.
KILL_DELAY = 5
# seconds to wait for output after sending input, before replying
OUTPUT_WAIT = 0.02
# locales whose text a terminal can show
TERMINAL_LOCALE = re.compile(r"C|POSIX|(.*\.)?UTF-?8(@.*)?", re.IGNORECASE)
# The sizes a terminal can have, and the usual one.
WIDTHS = range(3, 256)
HEIGHTS = range(3, 100)
DEFAULT_WIDTH, DEFAULT_HEIGHT = 80, 25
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


def refuse(status, message, **headers):
    response = webob.Response(text=message, status=status, content_type="text/plain")
    response.headers.update(headers)
    return response


def clamp(value, low, high):
    return max(low, min(value, high))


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


def console_rgb(index):
    """The red, green and blue that the console gives one of 256 colors."""
    if index < 16:
        low, high = (0x55, 0xFF) if index >= 8 else (0, 0xAA)
        return tuple(high if index & bit else low for bit in (1, 2, 4))
    if index < 232:
        cube = index - 16
        return tuple(n * 85 // 2 for n in (cube // 36, cube // 6 % 6, cube % 6))
    # As on the console, which keeps only the low byte of a larger number's.
    return ((index * 10 - 2312) & 0xFF,) * 3


# the codes that select each intensity
BOLD, DIM, NORMAL = 1, 2, 22


class Pen(typing.NamedTuple):
    """How characters are drawn: colors as ANSI numbers, and attributes."""

    fg: int = DEFAULT_FG
    bg: int = 0
    intensity: int = NORMAL
    italic: bool = False
    underline: bool = False
    blink: bool = False
    reverse: bool = False

    @property
    def sgr(self):
        """The foreground and background shown, as the console works them out."""
        # These attributes show as colors of their own, the first that applies.
        if self.italic:
            fg = 2  # green
        elif self.underline:
            fg = 6  # cyan
        elif self.intensity == DIM:
            fg = 8  # dark grey
        else:
            fg = self.fg
        bg = self.bg
        if self.reverse:  # which leaves each one's brightness where it is
            fg, bg = fg & 8 | bg & 7, bg & 8 | fg & 7
        # Blinking shows as a bright background, and bold as a bright color.
        if self.blink:
            bg ^= 8
        if self.intensity == BOLD:
            fg ^= 8
        return bg << 8 | fg

    @property
    def erase_sgr(self):
        """The colors of erased cells."""
        return Pen(fg=self.fg, bg=self.bg, blink=self.blink).sgr

    def with_rgb(self, foreground, rgb):
        """With the nearest of the console's colors to the one given."""
        red, green, blue = rgb
        if not foreground:
            return self._replace(bg=red >> 7 | green >> 7 << 1 | blue >> 7 << 2)
        most = max(rgb)
        hue = sum(bit for bit, n in zip((1, 2, 4), rgb) if n > most // 2)
        if hue == 7 and most <= 0x55:
            return self._replace(fg=0, intensity=BOLD)  # dark grey
        return self._replace(fg=hue, intensity=BOLD if most > 0xAA else NORMAL)


class Terminal:
    def __init__(self, width=80, height=24):
        self.width = width
        self.height = height
        # Output arrives in arbitrary chunks, which can split a character, and
        # programs may write bytes that aren't UTF-8.
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        # replies due to the program, which a reset doesn't discard
        self.outbuf = ""
        self.init()
        self.reset()

    def init(self):
        self.esc_seq = {
            "\x08": self.esc_0x08,
            "\x09": self.esc_0x09,
            "\x0a": self.esc_0x0a,
            "\x0b": self.esc_0x0a,
            "\x0c": self.esc_0x0a,
            "\x0d": self.esc_0x0d,
            "\x0e": self.esc_shift,
            "\x0f": self.esc_shift,
            "\x1b)0": self.esc_g1,
            "\x1b)B": self.esc_g1,
            "\x1b)K": self.esc_g1,
            "\x1b)U": self.esc_g1,
            "\x1b[c": self.esc_da,
            "\x1b[0c": self.esc_da,
            "\x1b7": self.esc_save,
            "\x1b8": self.esc_restore,
            "\x1bD": self.esc_0x0a,
            "\x1bE": self.esc_next_line,
            "\x1bM": self.esc_ri,
            "\x1bZ": self.esc_da,
            "\x1bc": self.reset,
        }
        # Sequences matched by pattern, grouped by the character after ESC so
        # that each is only tried on its own kind.
        self.esc_re = {
            "[": [
                (
                    r"\[(\??)([0-9;]*)([@ABCDEFGHJKLMPXacdefghlmnqrstu`])",
                    self.csi_dispatch,
                ),
                # the Linux console's function keys, with a character after "[["
                (r"\[\[.", self.esc_ignore),
                # Any other, which ends at the first character from "@" on.
                (r"\[(?!\[)[0-?]*[ -/]*[^\x00-?\x7f]", self.esc_ignore),
            ],
            "]": [
                # a title or other such string, which is ignored
                (r"\][0-9]", self.esc_string),
                # setting a color of the palette, and anything else after ESC ]
                (
                    r"\]P(?:[0-9a-fA-F]{7}|[0-9a-fA-F]{0,6}[^0-9a-fA-F])",
                    self.esc_ignore,
                ),
                (r"\][^0-9P]", self.esc_ignore),
            ],
        }
        self.other_re = [
            # choosing a character set
            (r"[()][^ -/]", self.esc_ignore),
            # other strings that are ignored
            (r"[P_^]", self.esc_string),
            # Any other, which ends at the first character from "0" on.
            (r"[ -/]*[^\x00-/\x7f]", self.esc_ignore),
        ]
        for patterns in (*self.esc_re.values(), self.other_re):
            patterns[:] = [(re.compile("\x1b" + k), v) for k, v in patterns]
        # define csi sequences, starting with those that share a method
        self.csi_seq = {
            "@": self.csi_at,
            "`": self.csi_G,
            "a": self.csi_C,
            "e": self.csi_B,
            "f": self.csi_H,
            "s": self.esc_save,
            "u": self.esc_restore,
        }
        for i in [i[4] for i in dir(self) if i.startswith("csi_") and len(i) == 5]:
            self.csi_seq[i] = getattr(self, "csi_" + i)

    def reset(self, s=""):
        self.scr = array.array("q", [BLANK]) * (self.width * self.height)
        # whether there may be a wide character to take care not to split
        self.has_wide = False
        # characters with combining ones, and their cell codes
        self.clusters = []
        self.cluster_codes = {}
        # more than the screen can show, so that forgetting the rest makes room
        self.max_clusters = 2 * self.width * self.height
        self.st = 0
        self.sb = self.height - 1
        self.cx = self.cy = 0
        self.cl = 0
        # Shifting out selects the second character set, which starts as the
        # line-drawing one. The first is ignored, as it is in UTF-8.
        self.set_charset(False, True)
        self.set_pen(Pen())
        self.esc_save("")
        self.buf = ""
        # in a title or other string, whose text is ignored
        self.in_string = False
        self.last_html = ""

    def peek(self, y1, x1, y2, x2):
        return self.scr[self.width * y1 + x1 : self.width * y2 + x2]

    def poke(self, y, x, s):
        pos = self.width * y + x
        self.scr[pos : pos + len(s)] = s

    def is_second_half(self, position):
        return self.scr[position] % (1 << CHAR_BITS) == SECOND_HALF

    def split(self, position):
        """Before cells on one side of a position change but not on the other,
        blank a wide character that has a half on each side."""
        if (
            position % self.width
            and position < len(self.scr)
            and self.is_second_half(position)
        ):
            for half in (position - 1, position):
                colors = self.scr[half] >> CHAR_BITS
                self.scr[half] = colors << CHAR_BITS | ord(" ")

    def zero(self, y1, x1, y2, x2):
        self.split(self.width * y1 + x1)
        self.split(self.width * y2 + x2 + 1)
        w = self.width * (y2 - y1) + x2 - x1 + 1
        z = array.array("q", [self.blank]) * w
        self.scr[self.width * y1 + x1 : self.width * y2 + x2 + 1] = z

    # Each of these moves n cells or rows at once, where n is no more than there
    # are from the starting point to the end of the row or region.

    def scroll_up(self, y1, y2, n=1):
        self.poke(y1, 0, self.peek(y1 + n, 0, y2, self.width))
        self.zero(y2 - n + 1, 0, y2, self.width - 1)

    def scroll_down(self, y1, y2, n=1):
        self.poke(y1 + n, 0, self.peek(y1, 0, y2 - n, self.width))
        self.zero(y1, 0, y1 + n - 1, self.width - 1)

    def scroll_right(self, y, x, n):
        self.split(self.width * y + x)
        self.split(self.width * (y + 1) - n)  # what's pushed off the row
        self.poke(y, x + n, self.peek(y, x, y, self.width - n))
        self.zero(y, x, y, x + n - 1)

    def cursor_down(self):
        self.cl = 0
        # Only the bottom of the scroll region scrolls. Below it, the cursor
        # stops at the bottom of the screen.
        if self.cy == self.sb:
            self.scroll_up(self.st, self.sb)
        elif self.cy < self.height - 1:
            self.cy += 1

    def cursor_right(self):
        q, r = divmod(self.cx + 1, self.width)
        if q:
            self.cl = 1
        else:
            self.cx = r

    def echo(self, c):
        width = 1 if c < "\u0300" else char_width(c)  # quickly, for most text
        if width == 0:
            self.combine(c)
            return
        # A wide character that would straddle two lines goes on the next.
        if self.cl or (width == 2 and self.cx == self.width - 1):
            self.cursor_down()
            self.cx = 0
        position = self.cy * self.width + self.cx
        if width == 2:
            self.has_wide = True
        if self.has_wide:
            self.split(position)
            self.split(position + width)
        colors = self.sgr << CHAR_BITS
        self.scr[position] = colors | ord(c)
        self.cursor_right()
        if width == 2:
            self.scr[position + 1] = colors | SECOND_HALF
            self.cursor_right()

    def combine(self, c):
        """Add a character that takes no cell to the one before the cursor."""
        x = self.cx if self.cl else self.cx - 1
        if x < 0:
            return
        position = self.cy * self.width + x
        if self.is_second_half(position):
            position -= 1
        colors, code = divmod(self.scr[position], 1 << CHAR_BITS)
        text = self.cell_text(code)
        # This asks for a wider, colored form, which wouldn't fit one cell.
        if c == "\ufe0f" and char_width(text[0]) == 1:
            return
        if len(text) < CLUSTER_LENGTH:
            self.scr[position] = colors << CHAR_BITS | self.cluster_code(text + c)

    def cluster_code(self, text):
        """The cell code for a character followed by combining ones."""
        code = self.cluster_codes.get(text)
        if code is None:
            if len(self.clusters) >= self.max_clusters:
                self.forget_clusters()
            code = self.cluster_codes[text] = FIRST_CLUSTER + len(self.clusters)
            self.clusters.append(text)
        return code

    def forget_clusters(self):
        """Keep only the clusters that are on the screen."""
        old, self.clusters, self.cluster_codes = self.clusters, [], {}
        for position, cell in enumerate(self.scr):
            colors, code = divmod(cell, 1 << CHAR_BITS)
            if code >= FIRST_CLUSTER:
                code = self.cluster_code(old[code - FIRST_CLUSTER])
                self.scr[position] = colors << CHAR_BITS | code

    def cell_text(self, code):
        if code < FIRST_CLUSTER:
            return chr(code)
        return self.clusters[code - FIRST_CLUSTER]

    def esc_0x08(self, s):
        if self.cx:
            self.cx -= 1
            self.cl = 0

    def esc_0x09(self, s):
        # to the next tab stop, or else the last column
        self.cx = min((self.cx // 8 + 1) * 8, self.width - 1)

    def esc_0x0a(self, s):
        self.cursor_down()

    def esc_0x0d(self, s):
        self.cl = 0
        self.cx = 0

    def esc_next_line(self, s):
        self.esc_0x0d(s)
        self.cursor_down()

    def set_pen(self, pen):
        self.pen = pen
        self.sgr = pen.sgr
        self.blank = pen.erase_sgr << CHAR_BITS | ord(" ")

    def esc_save(self, s):
        self.cx_bak = self.cx
        self.cy_bak = self.cy
        self.pen_bak = self.pen
        self.charset_bak = self.shifted, self.g1_lines

    def esc_restore(self, s):
        self.cx = self.cx_bak
        self.cy = self.cy_bak
        self.cl = 0
        self.set_pen(self.pen_bak)
        # As on the console, restoring can shift back in, but not out.
        shifted, g1_lines = self.charset_bak
        self.set_charset(self.shifted and shifted, g1_lines)

    def set_charset(self, shifted, g1_lines):
        self.shifted, self.g1_lines = shifted, g1_lines
        self.charmap = LINE_DRAWING if shifted and g1_lines else {}

    def esc_shift(self, s):
        self.set_charset(s == "\x0e", self.g1_lines)

    def esc_g1(self, s):
        self.set_charset(self.shifted, s[-1] == "0")

    def esc_da(self, s):
        self.outbuf += "\x1b[?6c"

    def esc_ri(self, s):
        self.cl = 0
        if self.cy == self.st:
            self.scroll_down(self.st, self.sb)
        elif self.cy:
            self.cy -= 1

    def esc_string(self, *s):
        self.in_string = True

    def esc_ignore(self, *s):
        pass

    def csi_dispatch(self, seq, mo):
        # CSI sequences
        private, s, c = mo.groups()
        f = self.csi_seq.get(c, None)
        # A private one means something else, and none are handled. The console
        # ignores one with more than 16 numbers.
        if f and not private and s.count(";") < 16:
            # A missing number is 0, which each sequence treats as its default.
            l = [min(int(i or 0), 1024) for i in s.split(";")]
            # For these, which count something, that is 1.
            if c in "@ABCDEFLMPae":
                l[0] = l[0] or 1
            handled = f(l)
            # Moving or editing cancels a wrap that was due.
            if c not in "chlmnrs" and handled is not False:
                self.cl = 0

    def csi_at(self, l):
        self.scroll_right(self.cy, self.cx, min(l[0], self.width - self.cx))

    # Up and down aren't limited by the scroll region, as on a Linux console.

    def csi_A(self, l):
        self.cy = max(0, self.cy - l[0])

    def csi_B(self, l):
        self.cy = min(self.height - 1, self.cy + l[0])

    def csi_C(self, l):
        self.cx = min(self.width - 1, self.cx + l[0])

    def csi_D(self, l):
        self.cx = max(0, self.cx - l[0])

    def csi_E(self, l):
        self.csi_B(l)
        self.cx = 0

    def csi_F(self, l):
        self.csi_A(l)
        self.cx = 0

    def csi_G(self, l):
        self.cx = clamp(l[0], 1, self.width) - 1

    def csi_H(self, l):
        row, column = (l + [0])[:2]
        self.cy = clamp(row, 1, self.height) - 1
        self.cx = clamp(column, 1, self.width) - 1

    def csi_J(self, l):
        if l[0] == 0:
            self.zero(self.cy, self.cx, self.height - 1, self.width - 1)
        elif l[0] == 1:
            self.zero(0, 0, self.cy, self.cx)
        elif l[0] in (2, 3):  # 3 is for scrollback too, which there is none of
            self.zero(0, 0, self.height - 1, self.width - 1)
        else:
            return False

    def csi_K(self, l):
        if l[0] == 0:
            self.zero(self.cy, self.cx, self.cy, self.width - 1)
        elif l[0] == 1:
            self.zero(self.cy, 0, self.cy, self.cx)
        elif l[0] == 2:
            self.zero(self.cy, 0, self.cy, self.width - 1)
        else:
            return False

    # Inserting and deleting lines moves those from the cursor's to the bottom of
    # the scroll region, even if the cursor is above the region.

    def csi_L(self, l):
        if self.cy <= self.sb:
            self.scroll_down(self.cy, self.sb, min(l[0], self.sb - self.cy + 1))

    def csi_M(self, l):
        if self.cy <= self.sb:
            self.scroll_up(self.cy, self.sb, min(l[0], self.sb - self.cy + 1))

    def csi_P(self, l):
        w, cx, cy = self.width, self.cx, self.cy
        self.split(cy * w + cx)
        self.split(cy * w + min(cx + l[0], w))
        end = self.peek(cy, cx, cy, w)
        self.csi_K([0])
        self.poke(cy, cx, end[l[0] :])

    def csi_X(self, l):
        # erase this many characters, at least one, without leaving the row
        last = clamp(self.cx + l[0], self.cx + 1, self.width) - 1
        self.zero(self.cy, self.cx, self.cy, last)

    def csi_d(self, l):
        self.cy = clamp(l[0], 1, self.height) - 1

    def csi_m(self, l):
        pen = self.pen
        codes = collections.deque(l)
        while codes:
            i = codes.popleft()
            if i == 0:
                pen = Pen()
            elif i in (BOLD, DIM, NORMAL):
                pen = pen._replace(intensity=i)
            elif i in (3, 23):
                pen = pen._replace(italic=i == 3)
            elif i in (4, 21, 24):
                pen = pen._replace(underline=i != 24)
            elif i in (5, 25):
                pen = pen._replace(blink=i == 5)
            elif i in (7, 27):
                pen = pen._replace(reverse=i == 7)
            elif 30 <= i <= 37:
                pen = pen._replace(fg=i - 30)
            elif i == 39:
                pen = pen._replace(fg=DEFAULT_FG)
            elif 40 <= i <= 47:
                pen = pen._replace(bg=i - 40)
            elif i == 49:
                pen = pen._replace(bg=0)
            elif 90 <= i <= 97:
                pen = pen._replace(fg=i - 90, intensity=BOLD)
            elif 100 <= i <= 107:
                pen = pen._replace(bg=i - 100)
            elif i in (38, 48) and codes:
                # 5 and one of 256 colors, or 2 and red, green and blue. As on
                # the console, if too few numbers follow the 5 or 2, only it is
                # used up.
                kind = codes.popleft()
                if kind == 5 and codes:
                    pen = pen.with_rgb(i == 38, console_rgb(codes.popleft()))
                elif kind == 2 and len(codes) >= 3:
                    rgb = tuple(codes.popleft() & 0xFF for _ in range(3))
                    pen = pen.with_rgb(i == 38, rgb)
        self.set_pen(pen)

    def csi_n(self, l):
        # Programs ask whether the terminal works, and where the cursor is.
        if l[0] == 5:
            self.outbuf += "\x1b[0n"
        elif l[0] == 6:
            self.outbuf += f"\x1b[{self.cy + 1};{self.cx + 1}R"

    def csi_r(self, l):
        # A missing or zero number means the first or last row.
        top, bottom = (l + [0])[:2]
        top = top or 1
        bottom = bottom or self.height
        if top < bottom <= self.height:  # otherwise it's invalid, and ignored
            self.st, self.sb = top - 1, bottom - 1
            self.cx = self.cy = self.cl = 0

    def escape(self):
        e = self.buf
        if e in self.esc_seq:
            self.esc_seq[e](e)
            self.buf = ""
        else:
            for r, f in self.esc_re.get(e[1:2], self.other_re):
                mo = r.match(e)
                if mo:
                    f(e, mo)
                    self.buf = ""
                    break
            else:
                if len(e) > 64:
                    # Too long to keep. A control sequence still has to end
                    # where it does, so remember only that it'll be ignored.
                    self.buf = "\x1b[:" if e[1] == "[" else ""

    def write(self, s):
        s = self.decoder.decode(s)
        for i in s:
            if i not in UNPRINTABLE and not (self.buf or self.in_string):
                if self.charmap:
                    i = self.charmap.get(i, i)
                self.echo(i)  # first, as most output is this
            elif i in "\x18\x1a\x1b":
                # ESC starts a sequence, and these abandon any under way.
                self.in_string = False
                self.buf = i if i == "\x1b" else ""
            elif self.in_string and i not in "\x0e\x0f":
                self.in_string = i != "\x07"
            elif i < " " or i == "\x7f":
                # The usual control characters act even in the middle of a
                # sequence, which then carries on.
                if i in self.esc_seq:
                    self.esc_seq[i](i)
                elif i in ENDS_SEQUENCE:
                    self.buf = ""
            elif self.buf:
                self.buf += i
                self.escape()

    def read(self):
        b = self.outbuf
        self.outbuf = ""
        return b

    def dumphtml(self, color=1):
        h = self.height
        w = self.width
        r = ""
        span = []
        span_bg, span_fg = -1, -1
        cursor = self.cy * w + self.cx
        if self.is_second_half(cursor):
            cursor -= 1

        def tag(text, extra=""):
            classes = f"f{span_fg:d} b{span_bg:d}{extra}"
            return f'<span class="{classes}">{html.escape(text)}</span>'

        def flush():
            text = "".join(span)
            span.clear()
            return tag(text) if text else ""

        for i in range(h * w):
            colors, c = divmod(self.scr[i], 1 << CHAR_BITS)
            # A wide character's second half is shown along with its first.
            if c != SECOND_HALF:
                if color:
                    bg, fg = divmod(colors, 256)
                else:
                    bg, fg = 0, 7
                if i == cursor:
                    bg, fg = 1, 7
                if bg != span_bg or fg != span_fg:
                    r += flush()
                    span_bg, span_fg = bg, fg
                text = chr(c) if c < FIRST_CLUSTER else self.cell_text(c)
                if i % w < w - 1 and self.is_second_half(i + 1):
                    # a span of its own, two cells wide
                    r += flush() + tag(text, " w")
                else:
                    span.append(text)
            if i % w == w - 1 and i < h * w - 1:
                span.append("\n")
        r += flush()
        r = f'<?xml version="1.0" encoding="UTF-8"?><pre class="term">{r}</pre>'
        if self.last_html == r:
            return '<?xml version="1.0"?><idem></idem>'
        self.last_html = r
        return r


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True

    def server_bind(self):
        # Unlike the usual, don't look up the address's name, which can take long.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
        self.setup_environ()


def synchronized(method):
    """Make a method hold its object's lock while it runs."""

    @functools.wraps(method)
    def locked(self, *args):
        with self.lock:
            return method(self, *args)

    return locked


class TooManySessions(Exception):
    """As many terminals are open as are allowed."""


class Multiplex:
    def __init__(
        self, cmd=None, timeout=DEFAULT_TIMEOUT, max_sessions=DEFAULT_MAX_SESSIONS
    ):
        # Checked now, as a wrong type would later stop all terminal output.
        number = isinstance(timeout, (numbers.Real, decimal.Decimal))
        # A NaN isn't equal to itself, and comparing a Decimal one fails.
        if not number or timeout != timeout or not timeout > 0:  # noqa: PLR0124
            raise ValueError("timeout must be a positive number of seconds")
        self.cmd = cmd
        self.timeout = timeout
        self.max_sessions = whole_number(max_sessions, "max_sessions", SESSION_LIMITS)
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
        self.lock = threading.RLock()
        # writing to this pipe ends the output thread's wait early
        self.wake_read, self.wake_write = os.pipe()
        os.set_blocking(self.wake_read, False)
        os.set_blocking(self.wake_write, False)
        self.thread = threading.Thread(target=self.loop)
        self.alive = True
        self.thread.start()

    def create(self, w=DEFAULT_WIDTH, h=DEFAULT_HEIGHT):
        """Start a terminal and return its session ID, or None while stopping.

        Don't call this while holding the lock, which another thread may need.
        """
        # Python runs signal handlers only on the main thread. Starting the
        # terminal on another one means that a handler that raises can't leave a
        # process that was never recorded.
        if threading.current_thread() is not threading.main_thread():
            return self.start_terminal(w, h)
        started = concurrent.futures.Future()

        def start():
            try:
                started.set_result(self.start_terminal(w, h))
            except BaseException as error:  # noqa: BLE001 (raised by the caller)
                started.set_exception(error)

        threading.Thread(target=start).start()
        # If a handler raises while waiting, the terminal that nobody was given
        # is closed when it expires.
        return started.result()

    @synchronized
    def start_terminal(self, w, h):
        if not self.alive:
            return None
        if len(self.proc) >= self.max_sessions:
            raise TooManySessions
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
                self.proc[key] = {
                    "fd": fd,
                    "pid": pid,
                    "term": term,
                    "input": bytearray(),
                    # when the browser last asked for the screen, and how often
                    "seen": time.monotonic(),
                    "shown": 0,
                    # set when there's output, or the session ends
                    "output": threading.Event(),
                }
                fcntl.fcntl(fd, fcntl.F_SETFL, os.O_NONBLOCK)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            self.wake()  # to watch the new terminal
        except BaseException:
            # Don't keep a terminal that nobody was given.
            self.proc_close(key)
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
                with open(0, "rb", closefd=False) as terminal:
                    login = terminal.readline().decode(errors="replace").strip()
                if re.match("^[0-9A-Za-z-_. ]+$", login):
                    cmd = ["ssh"]
                    cmd += ["-oPreferredAuthentications=keyboard-interactive,password"]
                    cmd += ["-oNoHostAuthenticationForLocalhost=yes"]
                    cmd += ["-oLogLevel=FATAL"]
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
            if proc["input"]:
                events |= selectors.EVENT_WRITE
            selector.register(proc["fd"], events, key)

    def proc_close(self, key, reason=None, keep_screen=False):
        """End a session. Its page is told the reason, if one is given, after
        receiving the last screen, if that's to be kept."""
        proc = self.proc.pop(key, None)
        if proc:
            proc["output"].set()  # there's no more to wait for
            if reason:
                self.remember_reason(key, reason)
            if keep_screen:
                # Wait for its page as long as before, counting from now.
                proc.update(seen=time.monotonic(), sent=False)
                proc["input"].clear()  # what the command never read
                self.last_screens[key] = proc
                # Ended terminals don't count towards the limit, so limit these
                # too, forgetting the oldest that its page has had, or else the
                # oldest.
                while len(self.last_screens) > self.max_sessions:
                    screens = self.last_screens
                    sent = (k for k in screens if screens[k]["sent"])
                    del screens[next(sent, next(iter(screens)))]
            with contextlib.suppress(OSError):
                os.close(proc["fd"])
            with contextlib.suppress(OSError):
                try:
                    os.killpg(proc["pid"], signal.SIGTERM)
                except ProcessLookupError:  # it doesn't lead its group yet
                    os.kill(proc["pid"], signal.SIGTERM)
            self.ending[proc["pid"]] = time.monotonic() + KILL_DELAY

    def remember_reason(self, key, reason):
        self.close_reasons[key] = reason
        if len(self.close_reasons) > CLOSE_REASONS:
            del self.close_reasons[next(iter(self.close_reasons))]  # the oldest

    @synchronized
    def reap(self):
        """Collect the processes of closed sessions, killing any that linger."""
        now = time.monotonic()
        for pid, deadline in list(self.ending.items()):
            try:
                collected = os.waitpid(pid, os.WNOHANG)[0] != 0
            except ChildProcessError:
                collected = True  # earlier, or by something else
            # Also collect the rest of the group, if orphans come to this process,
            # as when it's the first in a container.
            with contextlib.suppress(ChildProcessError):
                while ended := os.waitpid(-pid, os.WNOHANG)[0]:
                    collected = collected or ended == pid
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

    def idle_limit(self, proc):
        """How long to wait for a session's page to ask for its screen again."""
        if proc["shown"] < 2:
            # Only the request that started it has asked: the reply with its ID was
            # probably lost, so don't wait as long.
            return min(self.timeout, MINIMUM_TIMEOUT)
        return self.timeout

    @synchronized
    def expire(self):
        """Close the sessions that no browser is showing any more."""
        now = time.monotonic()
        for key, proc in list(self.proc.items()):
            if now - proc["seen"] > self.idle_limit(proc):
                self.proc_close(key, "because the page was disconnected")
        for key, proc in list(self.last_screens.items()):
            if now - proc["seen"] > self.idle_limit(proc):
                del self.last_screens[key]

    @synchronized
    def proc_read(self, key):
        proc = self.proc.get(key)
        if proc is None:
            return
        try:
            data = os.read(proc["fd"], 65536)
        except BlockingIOError:
            return  # there's nothing to read after all
        except OSError:
            data = b""
        if not data:
            # The command has ended. Reading then fails on Linux, but on macOS and
            # BSD every read returns nothing. Its page may not have seen the last
            # of its output yet, so keep the screen.
            self.proc_close(key, keep_screen=True)
            return
        try:
            term = proc["term"]
            term.write(data)
            proc["output"].set()
            reply = term.read()
            if reply and len(proc["input"]) <= REPLY_ROOM:
                self.proc_write(key, reply)
        except Exception:
            # A fault in one terminal mustn't stop the others.
            logger.exception("Closing a terminal whose output couldn't be handled")
            self.proc_close(key, "because of a server error")

    @synchronized
    def proc_write(self, key, s):
        """Send input to a session, or return False if there's no room for it."""
        if key in self.proc:
            data = s.encode("utf-8")
            # A command that has stopped reading mustn't fill the memory.
            if len(self.proc[key]["input"]) + len(data) > MAX_INPUT:
                return False
            self.proc[key]["input"] += data
            self.proc_flush(key)
            if self.proc[key]["input"]:
                self.wake()  # to wait for room for the rest
        return True

    def send_keys(self, key, keys):
        """Send what was typed, and wait briefly for output, such as its echo, or
        return False if there's no room for it.

        This only makes a prompt reply likely: other output also ends the wait.
        """
        proc = self.proc.get(key)
        if proc:
            proc["output"].clear()
            if not self.proc_write(key, keys):
                return False
            # Not all input produces output, so don't wait long.
            proc["output"].wait(OUTPUT_WAIT)
        return True

    @synchronized
    def proc_flush(self, key):
        # The terminal may accept only part of a large input, such as a paste,
        # so keep the rest until it can take more.
        proc = self.proc.get(key)
        if proc and proc["input"]:
            try:
                del proc["input"][: os.write(proc["fd"], proc["input"])]
            except BlockingIOError:
                pass
            except OSError:
                # The command has probably ended. Leave closing to proc_read,
                # which first reads the rest of its output.
                proc["input"].clear()

    @synchronized
    def dump(self, key, color=1, full=False):
        """The screen to send a session's page, or False if it has ended."""
        proc = self.proc.get(key)
        if proc is None:
            # Send a command's last screen until the page shows that it arrived,
            # by asking again without wanting the whole screen once more.
            proc = self.last_screens.get(key)
            if proc is None or (proc["sent"] and not full):
                self.last_screens.pop(key, None)
                return False
            proc["sent"] = True
        proc["seen"] = time.monotonic()
        proc["shown"] += 1
        try:
            term = proc["term"]
            if full:
                term.last_html = ""  # send the screen even if it hasn't changed
            return term.dumphtml(color)
        except Exception:
            logger.exception("Closing a terminal whose screen couldn't be drawn")
            self.proc_close(key)
            self.last_screens.pop(key, None)
            self.remember_reason(key, "because of a server error")
            return False

    def loop(self):
        while self.alive:
            self.expire()
            self.reap()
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
                self.proc_close(key)
            os.close(self.wake_read)
            os.close(self.wake_write)
            self.wake_write = None  # the number may be used again
        # Wait for the processes to end, but not forever for one that can't be
        # killed, such as a command running as another user.
        give_up = time.monotonic() + KILL_DELAY + 1
        while self.ending and time.monotonic() < give_up:
            time.sleep(0.05)
            self.reap()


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
    ):
        # These go into the page's script, so must be sizes it can be given.
        width = whole_number(width, "width", WIDTHS)
        height = whole_number(height, "height", HEIGHTS)
        directory = os.path.dirname(__file__)

        def read(path):
            with open(path, encoding="utf-8") as f:
                return f.read()

        # The files served by name, and the page, which any other name gets.
        self.files = {}
        for name in ("achilterm.css", "achilterm.js", "robots.txt"):
            self.files[name] = read(os.path.join(directory, name))
        page = read(index_file or os.path.join(directory, "achilterm.html"))
        self.page = page % {"width": width, "height": height}
        self.mime = mimetypes.types_map.copy()
        self.mime[".html"] = "text/html; charset=UTF-8"
        # Older Pythons map .js to a type that WebOb won't write text to.
        self.mime[".js"] = "text/javascript; charset=UTF-8"
        self.hosts = LOCAL_HOSTS | {allowed_host(host) for host in allow_hosts}
        self.multi = Multiplex(cmd, timeout, max_sessions)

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
            fields = req.POST
        except (DisconnectionError, TimeoutError):  # it ended early, or stopped
            # The page tries again after this status.
            return refuse(408, "The request was cut off.")
        # Only an empty session ID asks for a new terminal, not a missing one.
        if "s" not in fields:
            return refuse(400, "Missing session ID. Reload the page.")
        return None

    def __call__(self, environ, start_response):
        req = webob.Request(environ)
        path = req.environ.get("PATH_INFO", "")
        to_terminal = path.endswith("/u")
        refused = self.refusal(req, to_terminal)
        if refused:
            return refused(environ, start_response)
        res = webob.Response()
        if to_terminal:
            session = req.POST["s"]
            k = req.POST.get("k", "")
            c = req.POST.get("c", "")
            if not session:
                # A page that names no session is new, and gets a terminal.
                try:
                    session = self.multi.create(*requested_size(req.POST))
                except TooManySessions:
                    # The page shows this, and doesn't keep asking.
                    refused = refuse(
                        409,
                        "Too many terminals are open. Exit one, or wait for closed "
                        "ones to time out, then reload.",
                    )
                    return refused(environ, start_response)
                if session is None:
                    refused = refuse(503, "The server is stopping.")
                    return refused(environ, start_response)
            if k and not self.multi.send_keys(session, k):
                # The page then drops the rest of what it has, rather than send
                # input with a part missing, and says that some may be lost.
                refused = refuse(429, "The command isn't reading its input.")
                return refused(environ, start_response)
            time.sleep(0.002)  # for the rest of the output
            # A page that lost a response asks for the whole screen again.
            dump = self.multi.dump(session, c, bool(req.POST.get("f")))
            if dump is False:
                # Don't start another terminal in its place: the person may go on
                # typing as if it were the one that ended.
                reason = self.multi.close_reasons.get(session)
                ended = " ".join(
                    filter(None, ["This terminal session has ended", reason])
                )
                refused = refuse(410, f"{ended}. Reload the page to start a new one.")
                return refused(environ, start_response)
            res.content_type = "text/xml"
            res.headers["X-Achilterm-Session"] = session
            res.content_encoding = "gzip"
            res.write(gzip.compress(dump.encode("utf-8")))
        else:
            # Another website mustn't show the terminal inside its own page, where
            # it could trick someone into typing into it.
            res.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
            res.headers["X-Frame-Options"] = "SAMEORIGIN"
            n = os.path.basename(path)
            if n in self.files:
                res.content_type = self.mime.get(
                    os.path.splitext(n)[1].lower(), "application/octet-stream"
                )
                res.write(self.files[n])
            elif n.lower().endswith((".js", ".css")):
                # The page in its place would be taken for a script or style sheet.
                refused = refuse(404, "No such file.")
                return refused(environ, start_response)
            else:
                res.content_type = "text/html; charset=UTF-8"
                res.write(self.page)
        return res(environ, start_response)


class RequestReader(io.RawIOBase):
    """A connection's incoming data, given up on if it stops or takes too long."""

    def __init__(self, connection, timeout, deadline):
        self.connection = connection
        self.timeout = timeout
        self.deadline = time.monotonic() + deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request took too long")
        self.connection.settimeout(min(self.timeout, left))
        return self.connection.recv_into(buffer)


class RequestHandler(WSGIRequestHandler):
    # Without these, a request that stops arriving, or only trickles in, keeps
    # its thread waiting.
    timeout = REQUEST_TIMEOUT
    deadline = REQUEST_DEADLINE

    def setup(self):
        super().setup()
        self.rfile.close()
        reader = RequestReader(self.connection, self.timeout, self.deadline)
        self.rfile = io.BufferedReader(reader)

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

    def handle(self):
        try:
            super().handle()
        except TimeoutError as error:
            self.log_error("Request timed out: %r", error)
        except ConnectionError as error:
            self.log_error("Connection lost: %r", error)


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
        type=argument_type(lambda text: whole_number(text, "port", PORTS)),
        default=8022,
        help="set the TCP port (default: %(default)s)",
    )
    parser.add_argument(
        "-c",
        "--command",
        dest="cmd",
        help="set the command (default: /bin/login or ssh localhost)",
    )
    parser.add_argument(
        "-l",
        "--log",
        action="store_true",
        help="log requests to stderr (default: quiet mode)",
    )
    parser.add_argument(
        "-i",
        "--index",
        dest="index_file",
        help="default index file (default: achilterm.html)",
    )
    parser.add_argument(
        "-w",
        "--width",
        type=argument_type(lambda text: whole_number(text, "width", WIDTHS)),
        default=DEFAULT_WIDTH,
        help=f"set the width, from {WIDTHS[0]} to {WIDTHS[-1]} (default: %(default)s)",
    )
    parser.add_argument(
        "-H",
        "--height",
        type=argument_type(lambda text: whole_number(text, "height", HEIGHTS)),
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
        type=argument_type(
            lambda text: whole_number(text, "max-sessions", SESSION_LIMITS)
        ),
        default=DEFAULT_MAX_SESSIONS,
        help="the most terminals open at once (default: %(default)s)",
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
    if args.log:
        handler_class = RequestHandler
    else:
        handler_class = NoLogWSGIRequestHandler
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
    at = AchilTerm(
        args.cmd,
        index_file=args.index_file,
        width=args.width,
        height=args.height,
        timeout=args.timeout,
        allow_hosts=args.allow_hosts,
        max_sessions=args.max_sessions,
    )

    try:
        # Closing the server before the terminals refuses requests made meanwhile.
        with make_server(
            "localhost",
            args.port,
            at,
            handler_class=handler_class,
            server_class=ThreadingWSGIServer,
        ) as server:

            def announce():
                # Written straight to standard output, so that it appears at once,
                # even in a file. Being unable to write it mustn't stop the server.
                address = f"Achilterm at http://localhost:{server.server_port}/\n"
                with contextlib.suppress(OSError):
                    os.write(1, address.encode())

            if sys.stdout:  # otherwise descriptor 1 may be something else by now
                # in its own thread, so that output nobody is reading delays nothing
                threading.Thread(target=announce, daemon=True).start()

            def stop():
                signal.sigwait(stop_signals)
                server.shutdown()

            threading.Thread(target=stop, daemon=True).start()
            server.serve_forever()
    finally:
        at.multi.die()
        at.multi.thread.join()


if __name__ == "__main__":
    main()
