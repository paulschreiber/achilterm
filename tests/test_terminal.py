import random
from unittest import mock

from achilterm.terminal import CLUSTER_LENGTH, IDEM, Terminal, char_width
from helpers import screen_text


def test_escape_sequences():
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

    # With a scroll region of the two middle rows.
    for sequence, expected in (
        ("[1;1H\x1b[M", "efgh ijkl ____ mnop"),
        ("[1;1H\x1b[L", "____ abcd efgh mnop"),
        ("[3;1H\x1b[M", "abcd efgh ____ mnop"),
        ("[3;1H\x1b[L", "abcd efgh ____ mnop"),
        ("[4;1H\x1b[M", "abcd efgh ijkl mnop"),
        ("[4;1H\x1b[L", "abcd efgh ijkl mnop"),
        ("[3J", "____ ____ ____ ____"),
    ):
        term = Terminal(4, 4)
        term.write(f"abcdefghijklmnop\x1b[2;3r\x1b{sequence}".encode())
        assert rows(term) == expected, (sequence, rows(term))

    # An erase that isn't one doesn't cancel a wrap that's due, unlike others.
    for sequence, expected in (
        ("[5J", "abcd e___"),
        ("[5K", "abcd e___"),
        ("[1K", "___e ____"),
    ):
        term = Terminal(4, 2)
        term.write(f"abcd\x1b{sequence}e".encode())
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


def test_screen_display():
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

    # Control characters act in the middle of a sequence, which then carries on.
    for sequence in ("\x1b", "\x1b[", "\x1b[1", "\x1b(", "\x1b#", "\x1b]"):
        end = {"\x1b(": "B", "\x1b#": "8", "\x1b]": "R"}.get(sequence, "m")
        if sequence == "\x1b":
            end = "="
        term = run(f"a{sequence}\r\n\x00\x07\x7f{end}b")
        assert rows(term).startswith("a___ b___"), (sequence, rows(term))

    # ESC[m resets colors and bold, as does an empty number among others.
    for sequence in ("\x1b[m", "\x1b[0m", "\x1b[1;m"):
        term = run(f"\x1b[1;31;44m{sequence}a")
        assert term.scr[0] == run("a").scr[0], (sequence, hex(term.scr[0]))

    # The foreground and background that each sequence leaves, as the console
    # would. 8 more than a color is its bright or bold form.
    for codes, colors in (
        ("31;44", (1, 4)),
        ("1;31;44;39", (15, 4)),
        ("31;44;49", (1, 0)),
        ("1;31;22", (1, 0)),
        ("31;44;7", (4, 1)),
        ("31;44;7;27", (1, 4)),
        ("1;31;44;7", (12, 1)),
        ("7;32", (0, 2)),
        ("91;104", (9, 4)),
        # one of 256 colors
        ("38;5;1;48;5;2", (1, 2)),
        ("38;5;9", (9, 0)),
        ("38;5;8", (8, 0)),
        ("38;5;196;48;5;21", (9, 4)),
        ("38;5;244", (7, 0)),
        # red, green and blue
        ("38;2;0;170;0;48;2;200;200;0", (2, 3)),
        ("38;5;256", (15, 0)),  # past the end, as the console has it
        # dim, italic and underline have colors of their own
        ("31;2", (8, 0)),
        ("1;2", (8, 0)),
        ("2;1;31", (9, 0)),
        ("31;2;22", (1, 0)),
        ("2;38;5;1", (1, 0)),
        ("31;4", (6, 0)),
        ("31;21;24", (1, 0)),
        ("31;4;3", (2, 0)),
        ("31;3;23", (1, 0)),
        ("1;4", (14, 0)),
        ("31;44;4;7", (4, 6)),
        ("2;7", (8, 0)),
        # blink shows as a bright background
        ("44;5", (7, 12)),
        ("44;5;25", (7, 4)),
        # If too few numbers follow, only the 5 or 2 is used up.
        ("38;5", (7, 0)),
        ("38;2;1;31", (9, 0)),
        ("48;9;31", (1, 0)),
        ("48;2;255;255;255;38;2;255;255;255", (15, 7)),
    ):
        cell = run(f"\x1b[{codes}ma").scr[0]
        bg, fg = divmod(cell >> 24, 256)
        assert (fg, bg) == colors, (codes, fg, bg)

    # Erased cells, and those that scrolling, inserting or deleting leaves, take
    # the current colors, though not bold, underline or reverse.
    for sequence, cell in (
        ("\x1b[2J", 0),
        ("\x1b[K", 0),
        ("\x1b[X", 0),
        ("\x1b[@", 0),
        ("\x1b[P", 3),
        ("\x1b[L", 0),
        ("\x1b[M", 12),
        ("\x1bM", 0),
        ("\x1b[4;1H\n", 12),
    ):
        term = run(f"\x1b[1;4;7;31;44m{sequence}")
        assert divmod(term.scr[cell] >> 24, 256) == (4, 1), (sequence, cell)
        assert chr(term.scr[cell] & 0xFFFFFF) == " ", (sequence, cell)

    # Shifting out draws lines, unless the second character set was changed.
    for output, expected in (
        ("\x0elqk\x0fq", "┌─┐q"),
        ("\x1b)Ba\x0eq\x1b)0q", "aq─_"),
        ("\x1b(0q\x0e\x1bcq", "q___"),
        ("\x1b7\x0eq\x1b8\x1b[Cq", "─q__"),
        ("\x0e\x1b7\x1b)B\x1b8q", "─___"),
        ("\x1b7\x0f\x1b8q", "q___"),
        ("\x0e\x1b]0;t\x0f\x07q", "q___"),
        ("a\x05b", "ab__"),
    ):
        term = run(output, height=1)
        assert rows(term) == expected, (output, rows(term))

    # More than 16 numbers, or most control characters, spoil a sequence.
    for output, expected in (("0;" * 15 + "31m", 1), ("0;" * 16 + "31m", 7)):
        term = run(f"\x1b[{output}a")
        assert term.scr[0] >> 24 & 0xFF == expected, output
    for control in "\x01\x05\x06\x10\x19\x1f":
        term = run(f"\x1b[{control}2J")
        assert rows(term).startswith("2J__ "), (control, rows(term))

    # Restoring the cursor restores the colors too.
    for save, restore in (("\x1b7", "\x1b8"), ("\x1b[s", "\x1b[u")):
        term = run(f"\x1b[1;31m{save}\x1b[0;42m{restore}a")
        assert term.scr[0] == run("\x1b[1;31ma").scr[0], (save, hex(term.scr[0]))

    # A sequence too long to keep is still ignored as a whole.
    for length in (*range(55, 75), *range(120, 135), 200):
        term = run(f"a\x1b[{'1' * length}mbc")
        assert rows(term).startswith("abc_ "), (length, rows(term))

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
        "\x1b(%5",
        # sequences that are only ignored
        "\x1b#8",
        "\x1b=",
        "\x1b>",
        "\x1bH",
        "\x1bo",
        "\x1b\\",
        # unsupported sequences end where they should
        "\x1b%G",
        "\x1b#3",
        "\x1b<",
        "\x1b[9;30]",
        "\x1b[>c",
        "\x1b[>0;1m",
        "\x1b[=5h",
        "\x1b[38:5:1m",
        "\x1b[2 q",
        "\x1b[!p",
        "\x1b[5i",
        "\x1b[[A",
        "\x1b\u00e9",
        "\x1b[1\u00e9",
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


def test_wide_characters():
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
        assert f'<span class="f7 b1 c w">{wide}</span>' in screen, screen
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


def test_reports():
    """Programs are told that the terminal works, and where the cursor is."""
    term = Terminal(10, 5)
    term.write(b"\x1b[3;4H\x1b[5n\x1b[6n\x1b[c")
    assert term.read() == "\x1b[0n\x1b[3;4R\x1b[?6c"
    term.write(b"\x1b[5n\x1bc")
    assert term.read() == "\x1b[0n"
    # Asking while a wrap is due leaves it due, with the cursor in the last column.
    term.write(b"\x1b[1;1H0123456789\x1b[6nA")
    assert term.read() == "\x1b[1;10R"
    assert (term.cy, term.cx) == (1, 1)


def test_unchanged_screen_isnt_drawn_again():
    """A screen written to nothing since it was last drawn is said to be the same
    without being drawn, and is still sent whole when asked for."""
    term = Terminal(80, 25)
    term.write(b"hello")
    first = term.dumphtml()
    assert "hello" in first
    with mock.patch("achilterm.terminal.html.escape", side_effect=AssertionError):
        assert term.dumphtml() == IDEM
        assert term.dumphtml() == IDEM
    # Asked for again, as after a lost reply
    term.last_html = ""
    assert term.dumphtml() == first
    # Any write that changes the screen, or only the cursor, shows.
    term.write(b"!")
    assert "hello!" in term.dumphtml()
    term.write(b"\x1b[H")
    assert term.dumphtml() not in (IDEM, first)
    # A write that changes nothing is drawn, and found to be the same.
    term.write(b"")
    assert term.dumphtml() == IDEM
