Achilterm
=========

**Achilterm** is a lightweight **UTF-8** web based terminal.

![Achilterm](https://raw.githubusercontent.com/paulschreiber/achilterm/main/img/achilterm.png)

Achilterm is written in Python (and some AJAX javascript for client
side).

Achilterm is **very simple to install**. It runs on Unix systems such as
Linux and macOS (tested on both).

Achilterm is initially forked from Ajaxterm which was inspired by
Anyterm.

Achilterm was developed by Florent Gallaire <f@gallai.re>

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

To run Achilterm from the source (this needs WebOb):

    $ ./achilterm/achilterm.py

Then point your browser to this URL: ``http://localhost:8022/``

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

The unit expects ``/usr/local/bin/achilterm``. If yours is elsewhere, change
``ExecStart``. To see errors:

    $ sudo journalctl -u achilterm

Achilterm listens on ``localhost`` and serves plain HTTP. For remote access,
use an SSH tunnel or an HTTPS reverse proxy with access control.

Documentation and Caveats
-------------------------

-  Achilterm supports Python 3.11 and above

-  Achilterm requires WebOb 1.8.11 or later

-  If run as root achilterm will run ``/bin/login``, otherwise it will run
   ``ssh localhost``. To use another command, use the ``-c`` option.

-  By default Achilterm only listens at ``127.0.0.1:8022``. For remote
   access, it is strongly recommended to use **HTTPS**, which is simple to
   set up with the Apache web server and ``mod_proxy``, as shown below.

Commandline usage
-----------------

    usage: achilterm [options]

    options:
      -h, --help            show this help message and exit
      --version             show program's version number and exit
      -p, --port PORT       set the TCP port (default: 8022)
      -c, --command CMD     set the command (default: /bin/login or ssh localhost)
      -l, --log             log requests to stderr (default: quiet mode)
      -i, --index INDEX_FILE
                            default index file (default: achilterm.html)
      -w, --width WIDTH     set the width, from 3 to 255 (default: 80)
      -H, --height HEIGHT   set the height, from 3 to 99 (default: 25)
      --timeout TIMEOUT     close a terminal not shown by a browser for this many
                            seconds (default: 300, at least 90)
      --max-sessions MAX_SESSIONS
                            the most terminals open at once (default: 20)
      --allow-host NAME     also accept requests for this host name; repeat for
                            more (default: only localhost, 127.0.0.1 and ::1)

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

Apache sends ``localhost`` as the host name in this example, which Achilterm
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

        ProxyPassMatch "^/robots\.txt$" "http://localhost:8022/robots.txt"

        <Location "/achilterm/">
            Require all granted

            ProxyPass "http://localhost:8022/"
            ProxyPassReverse "http://localhost:8022/"
        </Location>
    </VirtualHost>

Then check the configuration and reload Apache:

    $ sudo apache2ctl configtest
    $ sudo systemctl reload apache2

To limit access to known networks, replace ``Require all granted`` with:

    Require ip 192.0.2.0/24

Logins made through Achilterm reach SSH from ``localhost``, so tools that
block addresses after failed logins, such as fail2ban, normally ignore them.
Use strong passwords on every account that can log in over SSH.

Changelog
---------

### 0.30 (December 2026)

-  Publish as ``achilterm-ng``

-  Send Ctrl-Space, and answer programs that ask where the cursor is

-  Open at most 20 terminals at once (see ``--max-sessions``), and limit the
   size of a request and the input kept for a command that isn't reading it

-  The terminal page needs a browser that supports
   [Baseline widely available](https://web.dev/baseline) features

-  Remove ``achilterm.Terminal_ctor``; custom pages should call
   ``achilterm.Terminal``, which no longer returns an object.
   ``window.achilterm`` is no longer set: use ``achilterm``

-  Don't hide the output that follows an unsupported or interrupted escape
   sequence

-  Support 256, RGB and bright colors, and turning off bold, reverse and each
   color by itself

-  Show dim, italic, underlined and blinking text as the Linux console does,
   and erase with the current background color

-  Fix inserting and deleting lines outside or at the edge of the scroll region,
   and erasing with `ESC[3J`

-  Make Colors and Paste real buttons, which screen readers recognize, and let
   Enter follow a focused link

-  Keep showing that the connection is lost when Colors or Paste is clicked,
   and stop waiting after Option-N when the page is clicked

-  Draw lines when a program shifts to the line-drawing character set, and make
   Backspace erase whole characters at a line-buffered prompt

-  Serve only ``achilterm.css``, ``achilterm.js`` and ``robots.txt`` by name,
   not other files put beside them; read these and the ``--index`` page as
   UTF-8; and accept an embedding server that leaves out ``PATH_INFO``

-  Serve a ``robots.txt`` that asks crawlers not to fetch anything

-  Give wide characters, such as Chinese ones and most emoji, two cells, and
   show combining characters, such as accents, with the one before

-  Show the bottom-right character; reset colors with ``ESC[m``; hide long
   window titles; and fix text wrapping, newlines, tabs, cursor movement and
   scroll regions in several cases

-  Answer 404 for a ``.js`` or ``.css`` file that doesn't exist, instead of
   sending the terminal page

-  Don't change the current directory: commands now start in the directory
   Achilterm is run from, and ``AchilTerm`` finds a relative ``index_file``
   there; ``AchilTerm`` also doesn't lose track of a process if a signal handler
   raises while its terminal is starting

-  Give up on requests that take too long to arrive and on replies that aren't
   being read, don't print a traceback when a client resets its connection,
   keep running in the background of a terminal set to ``tostop``, and start
   without looking up a host name

-  Give commands the server's ``LANG``, ``LC_ALL`` and ``LC_CTYPE`` when they
   name a UTF-8, ``C`` or ``POSIX`` locale, set the terminal's size before they
   start, and fix logging in when the server is started with standard input or
   output closed

-  Show a new terminal's first output, accept large pastes, redraw after
   clicking Colors, and show the response to typing sooner

-  Remove daemon mode and its ``-d``/``--daemon``, ``-P``/``--pidfile`` and
   ``-u``/``--uid`` options; run Achilterm under a service manager such as
   systemd, which also chooses the user it runs as

-  Remove Achiltermlite, the stripped-down page, and its ``-L``/``--lite``
   option; a custom ``--index`` page based on it must use ``achilterm.js`` and
   ``achilterm.css`` instead. Code creating ``AchilTerm`` can no longer pass
   ``lite``, and must pass ``width`` and ``height`` by name

-  Serve requests on threads, so an idle connection no longer blocks others

-  Fix a crash and a held lock when a session ends, which made other
   requests hang

-  Don't close an idle session while the browser is still polling it

-  Keep running if a session closes while Achilterm is waiting for output

-  Fix an error serving the terminal's JavaScript on Python 3.11

-  Fix installation with pip, which failed when WebOb wasn't already present

-  Fix the Paste button, which only worked in old browsers

-  Fix special keys, such as Backspace, the arrows and Ctrl-C, in current
   browsers, and remove support for Internet Explorer

-  Keep Alt with the arrows or Home from leaving the page, by sending the key to
   the terminal; Alt with Backspace deletes a word in shells such as bash and
   zsh

-  Send Alt with digits and punctuation, and send a capital letter for Alt-Shift
   with a letter

-  On a Mac, type punctuation that needs Option, such as ``[``, ``|`` and ``@``
   on a German keyboard, and type ``~`` with Option-N then Space; Option with
   other keys sends Alt, usually going by the key's position on a U.S. keyboard

-  Ask before leaving or reloading a page whose terminal may still be running,
   since that loses the terminal

-  Send typing and show its output promptly, rather than sometimes after up to
   two seconds

-  Reject a ``--width`` or ``--height`` that can't be used, instead of ignoring
   it or serving a blank page, and fix a server error for a request with a size
   that isn't a number; sizes are now read as decimal, so forms such as ``0x50``
   are rejected and ``0120`` means 120

-  Reject unexpected command-line arguments instead of ignoring them; an
   option's value that starts with ``-`` must now be joined to it, as in
   ``--command=...``

-  Reject a ``--port`` that isn't a number from 0 to 65535 with a usage error,
   instead of a traceback

-  Accept only URL-encoded UTF-8 forms, as the page sends, in terminal
   requests

-  Refuse unreadable or cut-off terminal requests instead of failing with a
   server error

-  Close a connection that stays silent for 30 seconds, instead of waiting for
   the rest of its request forever

-  Fix large input, such as a long paste, being cut off

-  Fix escape sequences that could stop or stall every terminal, move the
   cursor off the screen or change the screen's size, including the common
   "reset scroll region"

-  Fix terminals stopping when the server has more than about a thousand files
   and connections open

-  Clean up the processes of closed terminals, including when Achilterm is
   stopped: ask everything in a command's process group to end, and kill what
   remains after five seconds; a job meant to outlive its terminal needs
   ``setsid``

-  Start commands with the usual handling of broken pipes and other signals

-  Exit, rather than hang, when the port is already in use

-  When a command can't be started, say why in the terminal and end its new
   process, which used to carry on as a second copy of the server; start
   commands even if ``PATH`` isn't set

-  Show the last of a command's output before saying that its session ended

-  Notice on macOS and BSD that a command has ended, instead of leaving its
   terminal open

-  Have the server issue random 128-bit session IDs, and refuse requests from
   other websites or for unknown host names (see ``--allow-host``)

-  When a session ends, for example after ``exit``, say so instead of starting
   a new login; reload the page to start another

-  Close terminals whose page is no longer open (see ``--timeout``)

-  Don't let other websites show the terminal in a frame

-  Retry after a lost connection, ignoring typing until it returns (though
   Ctrl-Shift-R still reloads the page, as Command-R does at any time on a Mac),
   and show why a page was refused

-  Fix a security flaw that could connect a tab whose shell had ended to
   another user's terminal

-  Fix characters beyond Latin-1 showing as other characters, and ignore
   control characters that could stop the screen updating or reorder it

-  Fix output that stopped screen updates for every session, such as a split
   or invalid character, or a program asking the terminal to identify itself

-  Remove the GET option, which could record keystrokes in server logs;
   keystrokes are now accepted only in POST requests

-  Use ``html.escape()``, as ``cgi.escape()`` was removed from Python

-  Drop Python 2 support; require Python 3.11 or later and WebOb 1.8.11 or
   later

-  Replace ``setup.py`` with ``pyproject.toml``

-  Add a systemd service unit

-  Link to the source code from the terminal page

-  Update the Apache example for Apache 2.4

-  Document the missing options in the man page and fix its layout

-  Move the project to GitHub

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
