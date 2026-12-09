"""The terminal emulator: what a program's output draws on the screen."""

import array
import codecs
import collections
import html
import re
import typing
import unicodedata

# The sizes a terminal can have, and the usual one.
WIDTHS = range(3, 256)
HEIGHTS = range(3, 100)
DEFAULT_WIDTH, DEFAULT_HEIGHT = 80, 25


# A screen cell holds a character in its low 24 bits, which is enough for any
# Unicode character, below its colors: 0xBBFF, a byte each for background and
# foreground.
CHAR_BITS = 24
# One more than the largest character code in a cell.
CELL_CHARS = 1 << CHAR_BITS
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
# What is sent for a screen that hasn't changed.
IDEM = '<?xml version="1.0"?><idem></idem>'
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


def clamp(value, low, high):
    return max(low, min(value, high))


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
    def __init__(self, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT):
        self.width = width
        self.height = height
        # Output arrives in arbitrary chunks, which can split a character, and
        # programs may write bytes that aren't UTF-8.
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        # replies due to the program, which a reset doesn't discard
        self.outbuf = ""
        self.reset()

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
        # How many times it has been written to, and the number when last drawn,
        # so that a screen that nothing changed needn't be drawn again.
        self.writes = 0
        self.drawn = 0

    def peek(self, y1, x1, y2, x2):
        return self.scr[self.width * y1 + x1 : self.width * y2 + x2]

    def poke(self, y, x, s):
        pos = self.width * y + x
        self.scr[pos : pos + len(s)] = s

    def is_second_half(self, position):
        return self.scr[position] % CELL_CHARS == SECOND_HALF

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
        start = self.width * y1 + x1
        end = self.width * y2 + x2 + 1
        self.split(start)
        self.split(end)
        self.scr[start:end] = array.array("q", [self.blank]) * (end - start)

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
        if self.cx < self.width - 1:
            self.cx += 1
        else:
            self.cl = 1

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
        colors, code = divmod(self.scr[position], CELL_CHARS)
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
            colors, code = divmod(cell, CELL_CHARS)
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
        f = self.csi_seq.get(c)
        # A private one means something else, and none are handled. The console
        # ignores one with more than 16 numbers.
        if f and not private and s.count(";") < 16:
            # A missing number is 0, which each sequence treats as its default.
            l = [min(int(i or 0), 1024) for i in s.split(";")]
            # For these, which count something, that is 1.
            if c in "@ABCDEFLMPae":
                l[0] = l[0] or 1
            handled = f(self, l)
            # Moving or editing cancels a wrap that was due.
            if c not in "mnrs" and handled is not False:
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

    def erase(self, mode, top, bottom):
        """Erase from the cursor to the end (0), from the start to the cursor
        (1) or all (2) of the rows from top to bottom."""
        if mode == 0:
            self.zero(self.cy, self.cx, bottom, self.width - 1)
        elif mode == 1:
            self.zero(top, 0, self.cy, self.cx)
        elif mode == 2:
            self.zero(top, 0, bottom, self.width - 1)
        else:
            return False

    def csi_J(self, l):
        # 3 is for scrollback too, which there is none of
        return self.erase(2 if l[0] == 3 else l[0], 0, self.height - 1)

    def csi_K(self, l):
        return self.erase(l[0], self.cy, self.cy)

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
            self.esc_seq[e](self, e)
            self.buf = ""
        else:
            for r, f in self.esc_re.get(e[1:2], self.other_re):
                mo = r.match(e)
                if mo:
                    f(self, e, mo)
                    self.buf = ""
                    break
            else:
                if len(e) > 64:
                    # Too long to keep. A control sequence still has to end
                    # where it does, so remember only that it'll be ignored.
                    self.buf = "\x1b[:" if e[1] == "[" else ""

    def write(self, s):
        self.writes += 1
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
                    self.esc_seq[i](self, i)
                elif i in ENDS_SEQUENCE:
                    self.buf = ""
            elif self.buf:
                self.buf += i
                self.escape()

    def read(self):
        b = self.outbuf
        self.outbuf = ""
        return b

    def dumphtml(self):
        if self.last_html and self.drawn == self.writes:
            return IDEM
        self.drawn = self.writes
        h = self.height
        w = self.width
        r = ""
        span = []
        # the colors and whether the cursor is on the cell of the span being built
        span_bg, span_fg, span_cursor = -1, -1, False
        cursor = self.cy * w + self.cx
        if self.is_second_half(cursor):
            cursor -= 1

        def tag(text, extra=""):
            classes = f"f{span_fg:d} b{span_bg:d}{' c' if span_cursor else ''}{extra}"
            return f'<span class="{classes}">{html.escape(text)}</span>'

        def flush():
            text = "".join(span)
            span.clear()
            return tag(text) if text else ""

        for i in range(h * w):
            colors, c = divmod(self.scr[i], CELL_CHARS)
            # A wide character's second half is shown along with its first.
            if c != SECOND_HALF:
                bg, fg = divmod(colors, 256)
                at_cursor = i == cursor
                if at_cursor:
                    bg, fg = 1, 7
                if bg != span_bg or fg != span_fg or at_cursor != span_cursor:
                    r += flush()
                    span_bg, span_fg, span_cursor = bg, fg, at_cursor
                text = self.cell_text(c)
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
            return IDEM
        self.last_html = r
        return r

    # What each control character and fixed sequence does.
    esc_seq: typing.ClassVar = {
        "\x08": esc_0x08,
        "\x09": esc_0x09,
        "\x0a": esc_0x0a,
        "\x0b": esc_0x0a,
        "\x0c": esc_0x0a,
        "\x0d": esc_0x0d,
        "\x0e": esc_shift,
        "\x0f": esc_shift,
        "\x1b)0": esc_g1,
        "\x1b)B": esc_g1,
        "\x1b)K": esc_g1,
        "\x1b)U": esc_g1,
        "\x1b[c": esc_da,
        "\x1b[0c": esc_da,
        "\x1b7": esc_save,
        "\x1b8": esc_restore,
        "\x1bD": esc_0x0a,
        "\x1bE": esc_next_line,
        "\x1bM": esc_ri,
        "\x1bZ": esc_da,
        "\x1bc": reset,
    }
    # Sequences matched by pattern, grouped by the character after ESC so that
    # each is only tried on its own kind.
    esc_re: typing.ClassVar = {
        "[": [
            (
                re.compile(r"\x1b\[(\??)([0-9;]*)([@ABCDEFGHJKLMPXacdefghlmnqrstu`])"),
                csi_dispatch,
            ),
            # the Linux console's function keys, with a character after "[["
            (re.compile(r"\x1b\[\[."), esc_ignore),
            # Any other, which ends at the first character from "@" on.
            (re.compile(r"\x1b\[(?!\[)[0-?]*[ -/]*[^\x00-?\x7f]"), esc_ignore),
        ],
        "]": [
            # a title or other such string, which is ignored
            (re.compile(r"\x1b\][0-9]"), esc_string),
            # setting a color of the palette, and anything else after ESC ]
            (
                re.compile(r"\x1b\]P(?:[0-9a-fA-F]{7}|[0-9a-fA-F]{0,6}[^0-9a-fA-F])"),
                esc_ignore,
            ),
            (re.compile(r"\x1b\][^0-9P]"), esc_ignore),
        ],
    }
    other_re: typing.ClassVar = [
        # choosing a character set
        (re.compile(r"\x1b[()][^ -/]"), esc_ignore),
        # other strings that are ignored
        (re.compile(r"\x1b[P_^]"), esc_string),
        # Any other, which ends at the first character from "0" on.
        (re.compile(r"\x1b[ -/]*[^\x00-/\x7f]"), esc_ignore),
    ]
    # What each final character of a CSI sequence does.
    csi_seq: typing.ClassVar = {
        "@": csi_at,
        "A": csi_A,
        "B": csi_B,
        "e": csi_B,
        "C": csi_C,
        "a": csi_C,
        "D": csi_D,
        "E": csi_E,
        "F": csi_F,
        "G": csi_G,
        "`": csi_G,
        "H": csi_H,
        "f": csi_H,
        "J": csi_J,
        "K": csi_K,
        "L": csi_L,
        "M": csi_M,
        "P": csi_P,
        "X": csi_X,
        "d": csi_d,
        "m": csi_m,
        "n": csi_n,
        "r": csi_r,
        "s": esc_save,
        "u": esc_restore,
    }
