Achilterm
=========

**Achilterm** is a lightweight **UTF-8** web based terminal.

![Achilterm](https://raw.githubusercontent.com/paulschreiber/achilterm/main/img/achilterm.png)

Achilterm is written in Python (and some AJAX javascript for client
side).

Achilterm is **very simple to install**. It runs on Unix systems such as
Linux and macOS (tested on both), with Python 3.11 or later and WebOb 1.8.11
or later.

Achilterm is initially forked from Ajaxterm which was inspired by
Anyterm.

Achilterm was developed by Florent Gallaire <fgallaire@gmail.com>

Original source: <https://github.com/fgallaire/achilterm>

About achilterm-ng
------------------

``achilterm-ng`` is a modified version of Achilterm, maintained by Paul
Schreiber since November 2026. It installs the same ``achilterm`` command and
Python module, so don't install it alongside the original ``achilterm``
package. See the [changelog](#changelog) for what's different.

Source and bug reports: <https://github.com/paulschreiber/achilterm>

Download and Install
--------------------

To install the latest release from PyPI into its own virtual environment:

    $ sudo python3 -m venv /opt/achilterm
    $ sudo /opt/achilterm/bin/pip install achilterm-ng
    $ sudo ln -s /opt/achilterm/bin/achilterm /usr/local/bin/achilterm

Development
-----------

Development uses [uv](https://docs.astral.sh/uv/). To get the source and set
up an environment with the development tools:

    $ git clone https://github.com/paulschreiber/achilterm.git
    $ cd achilterm
    $ uv sync

To run the development version:

    $ uv run achilterm

To run the tests:

    $ uv run pytest

The terminal page's JavaScript has its own tests, which need Node 22 or newer:

    $ node --test "tests/js/*.test.js"

To lint the code and check its formatting:

    $ uv run ruff check .
    $ uv run ruff format --check .

To run these and the other checks, including ESLint and Prettier for the
JavaScript:

    $ uv run pre-commit run --all-files

To run them automatically before each commit:

    $ uv run pre-commit install

After changing dependencies in ``pyproject.toml``, update ``uv.lock`` with
``uv lock`` and commit both files.

The version number is set in ``pyproject.toml``. To change it, run
``uv version`` with the new number, which also updates ``uv.lock``, and
update the man page and changelog.

Running
-------

To run Achilterm after installation:

    $ achilterm

To run Achilterm from the source (this needs WebOb), in the directory that
holds the ``achilterm`` directory:

    $ python3 -m achilterm

Then point your browser to this URL: ``http://localhost:8022/``

As root, Achilterm runs ``/bin/login``; otherwise it runs ``ssh localhost``.
For other commands and settings, see ``achilterm --help`` or
``man achilterm``.

Achilterm runs in the foreground. To keep it running, use systemd (below) or
your system's service manager. For a temporary server, ``nohup`` works on most
systems, though some still stop it when you log out:

    $ nohup achilterm &

Run it as an unprivileged user rather than root, unless you want it to use
``/bin/login``.

Run in a container
------------------

Don't run Achilterm as a container's first process, which has to collect the
processes that terminals leave behind. Use an init such as ``tini``, as with
``docker run --init``.

Run with systemd
----------------

``achilterm.service`` runs Achilterm as an unprivileged ``achilterm`` user.
Users log in over SSH to ``localhost``, so an SSH server with password
authentication must be running.

Create the user, install the unit and start it:

    $ sudo useradd --system --user-group --create-home --shell /usr/sbin/nologin achilterm
    $ sudo cp achilterm.service /etc/systemd/system/
    $ sudo systemctl daemon-reload
    $ sudo systemctl enable --now achilterm

The unit signals only Achilterm when it stops (``KillMode=mixed``), and
Achilterm ends the terminals itself. If you change that, every ``ssh`` is
signalled at once and exits with status 255, which the log reports as a failed
login (see fail2ban below).

The unit limits the service's files, processes, memory and access to the
system, which the default command, ``ssh``, doesn't need more than. If you use
``-c`` with a command that needs more, or run as root with ``/bin/login``, relax
``ProtectSystem``, ``ProtectHome``, ``CapabilityBoundingSet``, ``PrivateDevices``
or the ``SystemCallFilter`` lines in the unit. It was tried with a login through
``ssh`` in a system unit. The commented-out ``IPAddressDeny`` lines are untried,
because the kernel it was tried on didn't enforce them.

The unit expects ``/usr/local/bin/achilterm``. If yours is elsewhere, change
``ExecStart``. To see errors:

    $ sudo journalctl -u achilterm

Achilterm listens on ``127.0.0.1`` and, if the machine has IPv6, ``::1``, which
are the two addresses that ``localhost`` can mean, so that no other program can
take either. It serves plain HTTP. For remote access, use an SSH tunnel or an
HTTPS reverse proxy with access control.

Apache configuration example
----------------------------

Anyone who can reach Achilterm can try to log in, so put it behind HTTPS and
consider restricting who can reach it. **With ``-c``, there is no login:**
anyone who can reach Achilterm, including other users of the same machine, can
use the command, so only use it with a command that asks who they are or is
safe for anyone. This Apache 2.4 example serves it at
``https://terminal.example.com/achilterm/``.

Enable the modules it needs (on Debian or Ubuntu):

    $ sudo a2enmod ssl proxy proxy_http

Apache sends ``127.0.0.1`` as the host name in this example, which Achilterm
accepts by default. If your proxy passes on the public name instead, as with
``ProxyPreserveHost On``, start Achilterm with
``--allow-host=terminal.example.com``.

Achilterm serves a ``robots.txt`` that asks crawlers not to fetch anything.
Crawlers only look for it at the root of a host, so the example also passes
``/robots.txt`` to Achilterm. Leave out the ``ProxyPassMatch`` line if the
host serves other pages that search engines should find. Keep its ``^`` and
``$``: access limits on ``/achilterm/`` don't cover other addresses passed to
Achilterm. ``robots.txt`` itself doesn't restrict access.

**Protect every address that your proxy passes to Achilterm.** Achilterm
treats any address ending in ``/u`` as a terminal request, whatever comes
before it, so access limits on one location don't protect a terminal reached
through another.

Add this virtual host, using your own server name and certificate:

    <VirtualHost *:443>
        ServerName terminal.example.com

        SSLEngine on
        SSLCertificateFile /etc/ssl/certs/terminal.example.com.pem
        SSLCertificateKeyFile /etc/ssl/private/terminal.example.com.key

        RedirectMatch permanent "^/achilterm$" "/achilterm/"

        ProxyPassMatch "^/robots\.txt$" "http://127.0.0.1:8022/robots.txt"

        <Location "/achilterm/">
            Require all granted

            ProxyPass "http://127.0.0.1:8022/"
            ProxyPassReverse "http://127.0.0.1:8022/"
        </Location>
    </VirtualHost>

Then check the configuration and reload Apache:

    $ sudo apache2ctl configtest
    $ sudo systemctl reload apache2

To limit access to known networks, replace ``Require all granted`` with:

    Require ip 192.0.2.0/24

Achilterm's time limits for a request (10 seconds for the headers, then 16 KiB
a second for the body) don't reach a slow visitor behind Apache, which passes a
request on only once it has all its headers. Set Apache's own limits in the
virtual host, for example (``handshake`` needs Apache 2.4.39 or later):

    RequestReadTimeout handshake=5 header=10-20,MinRate=500 body=10-30,MinRate=1000

Leave Apache adding the ``X-Forwarded-For`` header, as it does by default.
``ProxyAddHeaders Off`` stops it, so that the limits for each client no longer
apply, and ``RequestHeader set X-Forwarded-For`` replaces the address that
Achilterm counts with whatever you set.

Behind a proxy that adds an ``X-Forwarded-For`` address, as Apache does,
Achilterm limits the terminals that one client can open (see
``--max-sessions-per-client``). A client is the last address that the proxy adds,
or for IPv6, its network of 2**64 addresses. An IPv6 client is also counted with
the others in its /48, which may be more than its network: together they can have
twice as many terminals open and start twice as many a minute, and four times as
many requests in progress. A value that isn't an address, such as ``unknown``,
counts as one client for everyone who has such a value. Without the header,
requests aren't limited this way, and only the total applies. People behind one
shared address, as at a company or with a proxy or CDN in front of Apache that
adds no address of its own (see ``mod_remoteip``), share one client's allowance.

Logins made through Achilterm reach SSH from ``localhost``, so tools that
block addresses after failed logins, such as fail2ban, normally ignore them.
Use strong passwords on every account that can log in over SSH.

Achilterm logs how each terminal ended, with the address that the proxy reports,
whether or not it logs requests (``--log``), so that fail2ban can block the
address instead. ``ssh`` exits with status 255 when it gives up on a login:

    [09/Dec/2026 16:04:11] Terminal for 203.0.113.7 ended with status 255 after 9 s

A terminal that this server closes, because its page closed or went away or the
server stopped, is logged without a status, as ``ssh`` also exits with 255 when it
is ended while logged in:

    [09/Dec/2026 16:04:20] Terminal for 203.0.113.7 was closed after 9 s because the page was closed

A filter for the first, in ``/etc/fail2ban/filter.d/achilterm.conf``:

    [Definition]
    failregex = Terminal for <HOST> ended with status 255 after \d+ s$

and a jail that reads the journal of the service that runs Achilterm:

    [achilterm]
    enabled = true
    filter = achilterm
    backend = systemd[journalflags=0]
    journalmatch = _SYSTEMD_UNIT=achilterm.service
    maxretry = 3
    findtime = 10m

``journalflags=0`` is needed when Achilterm runs as its own user, as in
``achilterm.service``: journald keeps the output of services that run as a
regular user in a separate file for that user, and fail2ban reads only the system
files unless told otherwise. Without it the jail starts, but never sees a line.

Behind a proxy or CDN, a ban on the server's firewall doesn't stop the address,
as the connections come from the proxy. Add an action that blocks it at the proxy
too, such as one of fail2ban's ``cloudflare`` actions.

Each terminal allows a few password attempts, so 3 failed terminals are about 9
guesses. This catches only those who leave ``ssh`` to give up. Someone who closes
the page after each guess is never blocked, and is limited only by the 6
terminals a minute (see below). A rule for ``Terminal for <HOST> was closed
after``, with a larger ``maxretry``, counts those too, but also people who close a
page that they are done with, and every terminal when the server stops, or whose
command was killed.

The log names the full IPv6 address, but the limits below count a client by its
/64. Someone with a /64 can use a different address for each terminal, and then
no address reaches ``maxretry``.

The status is also 255 when ssh can't reach the server or the connection is lost,
and when someone who logged in ends their session with ``exit 255``, which blocks
only themselves. With ``--command``, the status is the command's own. As the
address comes from ``X-Forwarded-For`` (see below), anyone on the machine can name
another address in a request to the port and have it blocked: keep addresses that
must not be blocked in fail2ban's ``ignoreip``.

For the same reason, OpenSSH 9.8 and later counts every failed web login against
``localhost``, and refuses further logins from it for some minutes after a few.
To avoid that, add this to ``sshd_config``:

    PerSourcePenaltyExemptList 127.0.0.1,::1

That also turns off OpenSSH's own protection against guessed passwords for every
login that comes through Achilterm, and for every other program on the machine
that connects to ``localhost``. Then only Achilterm's limits slow someone down:
3 terminals at once and 6 starts a minute for each client, and 10 terminals in
all. Each terminal allows a few password attempts, so someone with many
addresses, as with IPv6 or a botnet, can still try many passwords. Without a login
at the proxy, anyone who can reach the site can do this, so prefer to put one
there, and limit who may log in over SSH from ``localhost``, for example in
``sshd_config``:

    Match Address 127.0.0.1,::1
        AllowUsers alice bob
        PermitRootLogin no

The limits keep one visitor from using all the terminals, but not many visitors
together: a few clients with addresses in different /48 networks can still use
them all. Give the terminal a host name of its own, not a path on a site that
runs other applications.

Achilterm logs the address that the proxy reports in ``X-Forwarded-For``, with
the address that connected. Anyone on the machine can reach the port itself and
send that header, with any address in it, so a local user can use up the
allowance of a client they name, or fill the log with other addresses. Local users
can also reach a terminal's page through the proxy, unless you limit that, as in
``Require ip`` above. On a machine shared with people you don't trust, don't
leave the port unused while the service is stopped, and keep its firewall rules to
local access only.

Achilterm won't start if another program already has the port on ``::1``, where
"localhost" may lead a client first. If the machine has no IPv6 when it starts,
it listens on ``127.0.0.1`` only, so restart it after turning IPv6 on.

The Paste button sends text to the terminal at once, as if it were typed, and
not as a bracketed paste, so a program can't tell it from typing. Anything
copied from a web page may contain hidden lines, so look at it first in a text
editor before pasting commands into a terminal that is logged in.

Changelog
---------

### 0.30 (December 2026)

The first release of ``achilterm-ng``.

**Changes that may need action**

-  Python 3.11 or later and WebOb 1.8.11 or later are required, and the page
   needs a browser that supports
   [Baseline widely available](https://web.dev/baseline) features

-  Daemon mode and the ``-d``, ``-P`` and ``-u`` options are gone: use a
   service manager such as systemd

-  Achiltermlite and the ``-L`` option are gone: a custom ``--index`` page must
   use ``achilterm.js`` and ``achilterm.css``, and call ``achilterm.Terminal``
   (not ``Terminal_ctor`` or ``window.achilterm``), which returns nothing

-  Requests for host names other than localhost need ``--allow-host``

-  A page that is closed ends its terminal at once, and not after the timeout
   (unless the browser keeps the page to show again)

-  The log names the address that a proxy reports in ``X-Forwarded-For``, and
   the address that connected

-  The server logs a line to stderr when each terminal ends, with the address
   that a proxy reports and, if its command ended by itself, the exit status,
   so that fail2ban can block failed logins (status 255 for ``ssh``), even
   without ``--log``

-  The server serves at most 128 connections at once, and refuses a request
   whose start line and headers add up to more than 72 KiB, without a reply
   (the headers must arrive within 10 seconds, then the body at 16 KiB a second or
   faster), and at most 8 requests are in progress at once for one client
   behind a proxy

-  At most 10 terminals are open at once, and 3 for one client (see
   ``--max-sessions`` and ``--max-sessions-per-client``), 6 are started a
   minute for one client, and a terminal whose page has gone is closed (see
   ``--timeout``). A client behind a proxy is the last address in
   ``X-Forwarded-For``, or for IPv6, its /64, and the others in its /48 count
   towards twice these limits. A request past the limits for requests in
   progress gets a 503, which the page tries again

-  The server listens on ``127.0.0.1`` and, if the machine has IPv6, ``::1``,
   and doesn't start if another program has the port on ``::1``: point a proxy
   at ``127.0.0.1``

-  A terminal left at Achilterm's own ``login:`` prompt, used when it isn't
   run as root and has no ``--command``, ends after a minute

-  Unexpected or unusable command-line arguments are refused, and a value that
   starts with ``-`` must be joined to its option, as in ``--command=...``

-  Closing a terminal ends everything in its command's process group: a job
   meant to outlive it needs ``setsid``

-  Commands start in the directory Achilterm is run from

-  Only ``achilterm.css``, ``achilterm.js`` and ``robots.txt`` are served by
   name

-  Code that creates ``AchilTerm`` can no longer pass ``lite``, and must pass
   ``width`` and ``height`` by name

-  The code is in three modules: ``achilterm.terminal`` (``Terminal`` and
   ``char_width``), ``achilterm.sessions`` (``Multiplex``) and
   ``achilterm.achilterm`` (the rest), and errors in sessions are logged by
   ``achilterm.sessions``. Run the source with ``python3 -m achilterm``, not by
   running ``achilterm.py``

-  Code that embeds ``AchilTerm`` should start terminals from a thread that
   signal handlers don't interrupt, and gets ``TypeError``, not ``ValueError``,
   for a ``timeout`` that isn't a number

**Security**

-  Fix a flaw that could connect a tab whose shell had ended to another user's
   terminal

-  Use random session IDs, accept keystrokes only in POST requests, which
   aren't logged, and refuse requests and frames from other websites

-  Limit the size and fields of requests, give up on ones that stall or arrive
   too slowly, and limit the requests in progress for each client

-  Ignore ``X-Forwarded-For`` headers whose names have underscores, count IPv6
   clients by network, and leave scopes out of logged addresses

-  Send ``nosniff`` and no-referrer headers, and a ``Server`` header that doesn't
   name the Python version; the page refuses redirects

-  Run ``ssh`` for the terminal's own login without ``~`` commands or
   forwarding, and limit the systemd unit's devices, system calls and memory

-  Write to and draw one terminal without holding up the others

**Terminal**

-  Support 256, RGB and bright colors; dim, italic, underlined and blinking
   text; wide and combining characters; line drawing; and cursor position
   requests

-  Fix wrapping, tabs, cursor movement, scroll regions, line editing and
   escape sequences that could hide output or stop every terminal

-  Give commands a UTF-8 locale from the server, and the right size from the
   start

**Page**

-  Fix special keys, Alt and Mac Option combinations and the Paste button in
   current browsers, and remove support for Internet Explorer

-  Show output sooner, retry after a lost connection, say when a session ends
   and ask before leaving a page whose terminal may still be running

-  Make Colors and Paste real buttons, and link to the source code

**Server**

-  Serve requests on threads, and fix crashes, hangs and leftover processes
   when sessions end or Achilterm stops

-  Add a systemd unit, a ``robots.txt`` and an up-to-date Apache example, move
   to ``pyproject.toml`` and move the project to GitHub

Compared to anyterm
-------------------

-  There are no partial updates: each reply is either the whole screen,
   compressed with gzip, or nothing new, which keeps the code simple.

-  Achilterm polls the server for updates, waiting longer and longer, up
   to two seconds, while the screen doesn't change, and sends a key press
   at once. Anyterm instead keeps a request waiting and uses a second
   connection for key presses, which is better when no keys are pressed.

License
-------

Achilterm files are released under the GNU AGPLv3 or above license.

Achilterm codebase from Ajaxterm by Antony Lesuisse (email: al AT
udev.org), License Public Domain.
