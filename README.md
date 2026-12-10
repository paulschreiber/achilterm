Achilterm
=========

**Achilterm** is a lightweight **UTF-8** web-based terminal.

![Achilterm](https://raw.githubusercontent.com/paulschreiber/achilterm/main/img/achilterm.png)

Achilterm is written in Python, with some AJAX JavaScript on the client
side.

Achilterm is **very simple to install**. It runs on Unix systems such as
Linux and macOS (tested on both), with Python 3.11 or later and WebOb 1.8.11
or later.

Achilterm was forked from Ajaxterm, which was inspired by Anyterm.

Achilterm was developed by Florent Gallaire <fgallaire@gmail.com>

Original source: <https://github.com/fgallaire/achilterm>

About achilterm-ng
------------------

``achilterm-ng`` is a modified version of Achilterm, maintained by Paul
Schreiber since November 2026. It installs the same ``achilterm`` command and
Python module, so don't install it alongside the original ``achilterm``
package. See the [changelog](https://github.com/paulschreiber/achilterm/blob/main/CHANGELOG.md) for what's different.

Source and bug reports: <https://github.com/paulschreiber/achilterm>

Download and install
--------------------

To install the latest release from PyPI into its own virtual environment:

    $ sudo python3 -m venv /opt/achilterm
    $ sudo /opt/achilterm/bin/pip install achilterm-ng
    $ sudo ln -s /opt/achilterm/bin/achilterm /usr/local/bin/achilterm

Running
-------

To run Achilterm after installation:

    $ achilterm

To run Achilterm from the source (this needs WebOb), in the directory that
holds the ``achilterm`` directory:

    $ python3 -m achilterm

Then point your browser to this URL: ``http://localhost:8022/``

The page has no text field, so on a phone the on-screen keyboard doesn't appear:
use a physical keyboard.

As root, Achilterm runs ``/bin/login``; otherwise it runs ``ssh localhost``.
For other commands and settings, see ``achilterm --help`` or
``man achilterm``.

Achilterm runs in the foreground. To keep it running, use
[systemd](https://github.com/paulschreiber/achilterm/blob/main/docs/systemd.md) or your system's service manager. For a temporary server, ``nohup`` works on most
systems, though some still stop it when you log out:

    $ nohup achilterm &

Run it as an unprivileged user rather than root, unless you want it to use
``/bin/login``.

Setting up a server
-------------------

Anyone who can reach Achilterm can try to log in, so run it as a service behind
HTTPS, and read the security notes first:

-  [Run with systemd or in a container](https://github.com/paulschreiber/achilterm/blob/main/docs/systemd.md)
-  [Apache configuration example](https://github.com/paulschreiber/achilterm/blob/main/docs/apache.md)
-  [Security notes](https://github.com/paulschreiber/achilterm/blob/main/docs/security.md): the limits, the settings for SSH and
   what to watch for on a shared machine
-  [Blocking failed logins with fail2ban](https://github.com/paulschreiber/achilterm/blob/main/docs/fail2ban.md), with a filter,
   a jail and a logcheck rule to copy from the ``fail2ban`` and ``logcheck``
   directories

To change the code, see [CONTRIBUTING.md](https://github.com/paulschreiber/achilterm/blob/main/CONTRIBUTING.md). For what changed
in each release, see [CHANGELOG.md](https://github.com/paulschreiber/achilterm/blob/main/CHANGELOG.md).

Compared to Anyterm
-------------------

-  There are no partial updates: each reply is either the whole screen,
   compressed with gzip, or nothing new, which keeps the code simple.

-  Achilterm polls the server for updates, waiting longer and longer, up
   to two seconds, while the screen doesn't change, and sends a key press
   at once. Anyterm instead keeps a request waiting and uses a second
   connection for key presses, which is better when no keys are pressed.

License
-------

Achilterm files are released under the GNU AGPL, version 3 or later.

Achilterm codebase from Ajaxterm by Antony Lesuisse (email: al AT
udev.org), License Public Domain.
