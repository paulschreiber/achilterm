Blocking failed logins with fail2ban
====================================

Logins made through Achilterm reach SSH from ``localhost``, so tools that
block addresses after failed logins, such as fail2ban, normally ignore them.
Achilterm logs how each terminal ended, with the address that the proxy reports,
whether or not it logs requests (``--log``), so that fail2ban can block the
address instead. ``ssh`` exits with status 255 when it gives up on a login:

    [09/Dec/2026 16:04:11] Terminal for 203.0.113.7 ended with status 255 after 9 s

A terminal that this server closes, because its page closed or went away or the
server stopped, is logged without a status, as ``ssh`` also exits with 255 when it
is ended while logged in:

    [09/Dec/2026 16:04:20] Terminal for 203.0.113.7 was closed after 9 s because the page was closed

Samples to copy
---------------

-  [fail2ban/filter.d/achilterm.conf](../fail2ban/filter.d/achilterm.conf), the
   filter, for ``/etc/fail2ban/filter.d/``. It matches only the first kind of
   line, and only if the terminal lasted less than 1000 s: a failed login is
   quick.

-  [fail2ban/jail.d/achilterm.local](../fail2ban/jail.d/achilterm.local), a jail
   that reads the journal of the service that runs Achilterm, for
   ``/etc/fail2ban/jail.d/``. It bans an address for a day after 3 failed
   terminals in 10 minutes, and for longer each time it comes back.

-  [logcheck/achilterm](../logcheck/achilterm), for
   ``/etc/logcheck/ignore.d.server/``, if you use logcheck. It hides the lines
   for terminals that ended normally or were closed, and leaves the failed
   logins in your reports. Append it to your own ``local-noise`` file instead if
   you keep your rules in one.

Then reload fail2ban and check the jail:

    $ sudo fail2ban-client reload
    $ sudo fail2ban-client status achilterm

The jail needs ``journalflags=0`` when Achilterm runs as its own user, as in
``achilterm.service``: journald keeps the output of services that run as a
regular user in a separate file for that user, and fail2ban reads only the system
files unless told otherwise. Without it the jail starts, but never sees a line.

Behind a proxy or CDN, a ban on the server's firewall doesn't stop the address,
as the connections come from the proxy. Add an action that blocks it at the proxy
too, such as one of fail2ban's ``cloudflare`` actions.

What it catches
---------------

Each terminal allows a few password attempts, so 3 failed terminals are about 9
guesses. This catches only those who let ``ssh`` give up. Someone who closes
the page after each guess is never blocked, and is limited only by the 6
terminals a minute (see the [security notes](security.md)). A rule for
``Terminal for <HOST> was closed after``, with a larger ``maxretry``, counts those
too, but also people who close a page that they are done with, and every
terminal when the server stops, or whose command was killed.

The log names the full IPv6 address, but the limits in the
[security notes](security.md) count a client by its /64. Someone with a /64 can
use a different address for each terminal, and then no address reaches
``maxretry``.

The status is also 255 when ``ssh`` can't reach the server or the connection is lost,
and when someone who logged in ends their session with ``exit 255``, which blocks
only themselves. With ``--command``, the status is the command's own. As the
address comes from ``X-Forwarded-For``, anyone on the machine can name another
address in a request to the port and have it blocked: keep addresses that must
not be blocked in fail2ban's ``ignoreip``.
