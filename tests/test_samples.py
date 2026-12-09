import configparser
import logging
import pathlib
import re
import tomllib

import pytest

from helpers import post, running_app, wait_until

ROOT = pathlib.Path(__file__).parent.parent
FILTER = ROOT / "fail2ban" / "filter.d" / "achilterm.conf"
JAIL = ROOT / "fail2ban" / "jail.d" / "achilterm.local"
LOGCHECK = ROOT / "logcheck" / "achilterm"

pytestmark = pytest.mark.skipif(
    not FILTER.exists(), reason="the sample files aren't in this tree"
)


def read_config(path):
    # No interpolation: fail2ban's own ``%(name)s`` isn't ours to fill in.
    config = configparser.RawConfigParser(interpolation=None)
    config.read(path)
    return config


def failregex():
    """The filter's regular expression, with <HOST> as fail2ban fills it in."""
    pattern = read_config(FILTER)["Definition"]["failregex"].strip()
    return re.compile(pattern.replace("<HOST>", r"(?P<host>[0-9A-Fa-f:.]+)"))


def logcheck_pattern():
    # POSIX classes, which logcheck's grep understands and ``re`` doesn't.
    pattern = LOGCHECK.read_text().strip()
    pattern = pattern.replace("[:alnum:]", "a-zA-Z0-9").replace(
        "[:cntrl:]", r"\x00-\x1f"
    )
    return re.compile(pattern)


def logged_lines(caplog):
    return [
        message for message in caplog.messages if message.startswith("Terminal for ")
    ]


def test_filter_matches_failed_logins_only(caplog):
    caplog.set_level(logging.INFO, logger="achilterm.sessions")
    forwarded = {"X-Forwarded-For": "198.51.100.1, 2001:db8:1:2:3:4:5:6"}
    with running_app("exit 255") as app:
        assert post(app, headers=forwarded).status_code == 200
        assert wait_until(lambda: logged_lines(caplog)), "nothing was logged"
    failed = logged_lines(caplog)[0]
    match = failregex().search(failed)
    assert match, failed
    assert match["host"] == "2001:db8:1:2:3:4:5:6"

    caplog.clear()
    with running_app("exit 0") as app:
        assert post(app, headers=forwarded).status_code == 200
        assert wait_until(lambda: logged_lines(caplog)), "nothing was logged"
    assert "ended with status 0" in logged_lines(caplog)[0]
    assert not failregex().search(logged_lines(caplog)[0])

    # Closed by the server, which has no status, and a login that took too long.
    for line in (
        "Terminal for 203.0.113.7 was closed after 9 s because the page was closed",
        "Terminal for 203.0.113.7 ended with status 255 after 1000 s",
        "Terminal for 203.0.113.7 ended with status 2550 after 9 s",
    ):
        assert not failregex().search(line), line
    assert failregex().search(
        "Terminal for 203.0.113.7 ended with status 255 after 999 s"
    )


def test_jail_reads_the_journal_of_the_unit():
    jail = read_config(JAIL)["achilterm"]
    assert jail["filter"] == "achilterm"
    # Without journalflags=0, fail2ban skips the journal file of a user's service.
    assert jail["backend"] == "systemd[journalflags=0]"
    assert jail["journalmatch"] == "_SYSTEMD_UNIT=achilterm.service"
    # The addresses to ignore are the user's own.
    assert "ignoreip" not in jail
    unit = (ROOT / "achilterm.service").read_text()
    assert "User=achilterm" in unit


def test_logcheck_hides_all_but_failed_logins():
    pattern = logcheck_pattern()
    body = "[09/Dec/2026 17:09:32] Terminal for 2001:db8::1 "
    for prefix in (
        "2026-12-09T17:09:32-05:00 green achilterm[140096]: ",
        "Dec  9 17:09:32 green achilterm[140096]: ",
    ):
        for hidden in (
            "ended with status 0 after 60 s",
            "ended with status 130 after 7 s",
            "was closed after 16 s because the server stopped",
            "was closed after 3 s",
        ):
            assert pattern.search(prefix + body + hidden), hidden
        assert not pattern.search(prefix + body + "ended with status 255 after 18 s")
    assert not pattern.search("Dec  9 17:09:32 green sshd[1]: Failed password")


def test_readme_links_to_files_that_exist():
    readme = (ROOT / "README.md").read_text()
    paths = re.findall(
        r"\]\(https://github\.com/paulschreiber/achilterm/blob/main/([^)#]+)", readme
    )
    assert paths
    for path in paths:
        assert (ROOT / path).is_file(), path
    for doc in (ROOT / "docs").glob("*.md"):
        for link in re.findall(r"\]\((?!https?:)([^)#]+)", doc.read_text()):
            assert (doc.parent / link).resolve().is_file(), (doc.name, link)


def test_source_distribution_includes_the_samples():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    included = config["tool"]["uv"]["build-backend"]["source-include"]
    for pattern in ("docs/**", "fail2ban/**", "logcheck/**", "CHANGELOG.md"):
        assert pattern in included
