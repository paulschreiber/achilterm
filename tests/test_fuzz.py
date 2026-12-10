"""Random output for the terminal emulator, which must never crash, hang or draw
a screen that isn't well formed, whatever a program writes.

Each case is made from a label such as ``0:tokens:20``, which a failure names.
To run that case alone:

    ACHILTERM_FUZZ_ONLY=0:tokens:20 pytest tests/test_fuzz.py

``ACHILTERM_FUZZ_CASES=10000`` runs many more cases than the default, and
``ACHILTERM_FUZZ_SEED`` makes them different ones.
"""

import os
import random
import time

import pytest

from achilterm.terminal import (
    CELL_CHARS,
    FIRST_CLUSTER,
    SECOND_HALF,
    UNPRINTABLE,
    Terminal,
    char_width,
)
from helpers import screen_text

CASES = int(os.environ.get("ACHILTERM_FUZZ_CASES", "150"))
SEED = os.environ.get("ACHILTERM_FUZZ_SEED", "0")
# One case to run alone, by its label.
ONLY = os.environ.get("ACHILTERM_FUZZ_ONLY", "")
# What one case may take, which is far more than it needs.
SECONDS = 20

SIZES = ((3, 3), (4, 7), (10, 5), (80, 25), (80, 25), (80, 25), (255, 99))


def chars(*codes):
    """A string of characters given by code, so that no odd one is in this file."""
    return "".join(map(chr, codes))


TEXT = [
    "a",
    "hello world",
    "x" * 100,
    chars(0xE9),
    chars(0x65, 0x301),
    chars(0x20AC),
    chars(0x4E2D),
    chars(0x4E2D) * 9,
    chars(0x301),
    chars(0x301) * 40,
    chars(0x200D),
    chars(0xFE0F),
    chars(0x1F600),
    chars(0x1F468, 0x200D, 0x1F469, 0x200D, 0x1F467),
    chars(0x6DD),
    chars(0x2028),
    chars(0x202E),
    chars(0xFEFF),
    chars(0xFFFF),
    chars(0x10FFFF),
    chars(0x3000),
    chars(0xA0),
    " ",
]
# Every control, the C1 controls as characters, and bytes that aren't UTF-8.
CONTROLS = [bytes([c]) for c in range(0x20)] + [b"\x7f"]
CONTROLS += [chr(c).encode() for c in range(0x80, 0xA0)]
INVALID = [bytes([c]) for c in range(0x80, 0x100)] + [b"\xe2\x82", b"\xf0\x9f\x98"]
FINALS = [bytes([c]) for c in range(0x40, 0x7F)]
PARAMETER_BYTES = "0123456789;:?<=>!\"#$%&'()*+,-./ "
SGR_WORDS = [str(n) for n in [*range(10), 21, 22, 23, 24, 25, 27, 28, 29]]
SGR_WORDS += [str(n) for n in [*range(30, 50), *range(90, 108)]]
STRING_STARTS = [b"\x1b]", b"\x1bP", b"\x1bX", b"\x1b^", b"\x1b_", b"\x9d", b"\x90"]
STRING_ENDS = [b"\x07", b"\x1b\\", b"\x18", b"\x1a", b"\x9c", b"", b"\x1b[0m", b"\n"]
CHARSETS = [b"\x1b" + bytes([i]) + bytes([c]) for i in b"()*+-./" for c in b"0AB<K"]
QUERIES = [b"\x1b[5n", b"\x1b[6n", b"\x1b[c", b"\x1b[0c", b"\x1b[>c", b"\x1bZ"]
MODES = [
    b"\x1b[?" + str(n).encode() + bytes([h])
    for n in (1, 3, 5, 6, 7, 25, 47, 1049, 2004)
    for h in b"hl"
]


def number(rng):
    """Often small, sometimes huge, sometimes missing or odd."""
    kind = rng.randrange(10)
    if kind < 4:
        return str(rng.randrange(0, 30))
    if kind < 6:
        return str(
            rng.choice((0, 1, 24, 25, 26, 79, 80, 81, 98, 99, 100, 254, 255, 256))
        )
    if kind < 8:
        return str(rng.randrange(10 ** rng.randrange(1, 60)))
    if kind == 8:
        return "0" * rng.randrange(1, 80) + str(rng.randrange(10))
    return ""


def csi(rng):
    if rng.randrange(5) == 0:
        # anything at all in the parameters
        params = "".join(rng.choices(PARAMETER_BYTES, k=rng.randrange(0, 12)))
    else:
        params = ";".join(number(rng) for _ in range(rng.randrange(0, 6)))
        if rng.randrange(8) == 0:
            params = rng.choice("?><=!") + params
    final = rng.choice(FINALS)
    return b"\x1b[" + params.encode() + final


def sgr(rng):
    words = []
    for _ in range(rng.randrange(1, 12)):
        kind = rng.randrange(8)
        if kind < 4:
            words.append(rng.choice(SGR_WORDS))
        elif kind == 4:
            words.append(f"{rng.choice((38, 48))};5;{number(rng)}")
        elif kind == 5:
            words.append(
                f"{rng.choice((38, 48))};2;{number(rng)};{number(rng)};{number(rng)}"
            )
        elif kind == 6:
            words.append(f"{rng.choice((38, 48))};{number(rng)}")
        else:
            words.append(rng.choice(("38", "48", "38;2", "48;5", "")))
    return b"\x1b[" + ";".join(words).encode() + b"m"


def string(rng):
    letters = "abc 0123;\x1b\\\x07" + chars(0x4E2D, 0x301)
    body = "".join(rng.choices(letters, k=rng.randrange(0, 60)))
    return rng.choice(STRING_STARTS) + body.encode() + rng.choice(STRING_ENDS)


def token(rng):
    kind = rng.randrange(100)
    if kind < 30:
        return rng.choice(TEXT).encode()
    if kind < 40:
        return rng.choice(CONTROLS)
    if kind < 45:
        return rng.choice(INVALID)
    if kind < 65:
        return csi(rng)
    if kind < 77:
        return sgr(rng)
    if kind < 82:
        return string(rng)
    if kind < 86:
        return rng.choice(CHARSETS)
    if kind < 89:
        return rng.choice(QUERIES)
    if kind < 92:
        return rng.choice(MODES)
    if kind < 96:
        # an escape and one more, which may end a sequence or be a whole one
        return b"\x1b" + bytes([rng.randrange(0x20, 0x7F)])
    if kind < 98:
        return b"\x1b"
    return bytes(rng.randrange(256) for _ in range(rng.randrange(1, 40)))


def raw(rng):
    """Bytes with many escapes and brackets, and few letters."""
    alphabet = b"\x1b\x1b\x1b[[];;0123456789?!>mHJKLrhl\x07\\ \n\r\x08\x9b\xe2\x82\xac"
    length = rng.randrange(1, 1500)
    return bytes(
        rng.choice(alphabet) if rng.randrange(4) else rng.randrange(256)
        for _ in range(length)
    )


def stream(rng):
    if rng.randrange(4) == 0:
        return raw(rng)
    return b"".join(token(rng) for _ in range(rng.randrange(1, 400)))


def chunks(rng, data):
    """The output in pieces that may end anywhere, even inside a character."""
    start = 0
    while start < len(data):
        size = rng.choice((1, 2, 3, 7, 64, 500, 4096))
        yield data[start : start + size]
        start += size


def check(term):
    width, height = term.width, term.height
    assert len(term.scr) == width * height
    assert 0 <= term.cx < width and 0 <= term.cy < height, (term.cx, term.cy)
    assert 0 <= term.st <= term.sb < height, (term.st, term.sb)
    assert len(term.buf) <= 80, len(term.buf)
    assert len(term.clusters) <= term.max_clusters
    for y in range(height):
        x = 0
        while x < width:
            cell = term.scr[y * width + x]
            assert cell >= 0, (y, x, cell)
            code = cell % CELL_CHARS
            assert code != SECOND_HALF, f"second half with no first at {y},{x}"
            assert code < FIRST_CLUSTER + len(term.clusters), (y, x, code)
            text = term.cell_text(code)
            assert text and not set(text[0]) & UNPRINTABLE, (y, x, text)
            if char_width(text[0]) == 2:
                assert x + 1 < width, f"wide character in the last column, {y},{x}"
                second = term.scr[y * width + x + 1]
                assert second % CELL_CHARS == SECOND_HALF, (y, x)
                assert second >> 24 == cell >> 24, f"halves differ in color, {y},{x}"
                x += 1
            x += 1


def draw(term):
    """What is sent to the browser for the screen: well formed, and as wide as
    the screen, in every row."""
    term.last_html = ""
    html = term.dumphtml()
    html.encode("utf-8")
    rows = screen_text(html).split("\n")
    assert len(rows) == term.height, len(rows)
    for row in rows:
        assert sum(map(char_width, row)) == term.width, repr(row)


def run(name, make):
    labels = [f"{SEED}:{name}:{n}" for n in range(CASES)]
    if ONLY:
        labels = [ONLY] if ONLY.split(":")[-2] == name else []
    for label in labels:
        rng = random.Random(label)
        width, height = rng.choice(SIZES)
        term = Terminal(width, height)
        data = make(rng)
        started = time.perf_counter()
        try:
            for piece in chunks(rng, data):
                term.write(piece)
                check(term)
                # The answers to queries are short.
                assert len(term.read()) <= 64 * len(piece) + 64
                if rng.randrange(20) == 0:
                    draw(term)
            draw(term)
        except Exception as error:
            raise AssertionError(
                f"seed {label!r}, {width}x{height}, {len(data)} bytes: "
                f"{type(error).__name__}: {error}\n{data[:300]!r}"
            ) from error
        elapsed = time.perf_counter() - started
        assert elapsed < SECONDS, f"seed {label!r} took {elapsed:.1f} s"


@pytest.mark.parametrize("name", ["tokens", "raw"])
def test_random_output_is_drawn(name):
    run(name, stream if name == "tokens" else raw)
