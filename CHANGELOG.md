Changelog
=========

0.30 (December 2026)
--------------------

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
   to ``pyproject.toml`` and move the project to GitHub, and move the guides
   from the README to ``docs``, with a filter, a jail and a logcheck rule for
   fail2ban to copy
