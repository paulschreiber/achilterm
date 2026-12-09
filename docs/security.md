Security notes
==============

Who can log in
--------------

Logins made through Achilterm reach SSH from ``localhost``, so tools that
block addresses after failed logins normally ignore them: see
[fail2ban](fail2ban.md) for how to block them. Use strong passwords on every
account that can log in over SSH.

Limits for each client
----------------------

Behind a proxy that adds an ``X-Forwarded-For`` address, as Apache does,
Achilterm limits the terminals that one client can open (see
``--max-sessions-per-client``). A client is the last address that the proxy adds,
or for IPv6, its /64 network (2**64 addresses). An IPv6 client is also counted with
the others in its /48, which may be more than its network: together they can have
twice as many terminals open and start twice as many a minute, and four times as
many requests in progress. A value that isn't an address, such as ``unknown``,
counts as one client for everyone who has such a value. Without the header,
requests aren't limited this way, and only the total applies. People behind one
shared address, as at a company or with a proxy or CDN in front of Apache that
adds no address of its own (see ``mod_remoteip``), share one client's allowance.

The limits keep one visitor from using all the terminals, but not many visitors
together: a few clients with addresses in different /48 networks can still use
them all. Give the terminal a host name of its own, not a path on a site that
runs other applications.

Settings for SSH
----------------

As logins reach SSH from ``localhost``, OpenSSH 9.8 and later counts every
failed web login against ``localhost``, and refuses further logins from it for
some minutes after a few. To avoid that, add this to ``sshd_config``:

    PerSourcePenaltyExemptList 127.0.0.1,::1

That also turns off OpenSSH's own protection against guessed passwords for every
login that comes through Achilterm, and for every other program on the machine
that connects to ``localhost``. Then only Achilterm's limits slow someone down:
3 terminals at once and 6 starts a minute for each client, and 10 terminals in
all. Each terminal allows a few password attempts, so someone with many
addresses, as with IPv6 or a botnet, can still try many passwords. Without a login
at the proxy, anyone who can reach the site can do this, so put one there if
you can, and limit who may log in over SSH from ``localhost``, for example in
``sshd_config``:

    Match Address 127.0.0.1,::1
        AllowUsers alice bob
        PermitRootLogin no

Where Achilterm listens
-----------------------

Achilterm listens on ``127.0.0.1`` and, if the machine has IPv6, ``::1``, which
are the two addresses that ``localhost`` can mean, so that no other program can
take either. It serves plain HTTP. For remote access, use an SSH tunnel or an
HTTPS reverse proxy with access control.

Achilterm won't start if another program already has the port on ``::1``, where
"localhost" may lead a client first. If the machine has no IPv6 when it starts,
it listens on ``127.0.0.1`` only, so restart it after turning IPv6 on.

Other users of the machine
--------------------------

Achilterm logs the address that the proxy reports in ``X-Forwarded-For``, with
the address that connected. Anyone on the machine can reach the port itself and
send that header, with any address in it, so a local user can use up the
allowance of a client they name, or fill the log with other addresses. Local users
can also reach a terminal's page through the proxy, unless you limit that, as in
``Require ip`` in the [Apache example](apache.md). On a machine shared with
people you don't trust, don't leave the port unused while the service is
stopped, and keep its firewall rules to local access only.

The Paste button
----------------

The Paste button sends text to the terminal at once, as if it were typed, and
not as a bracketed paste, so a program can't tell it from typing. Anything
copied from a web page may contain hidden lines, so look at it first in a text
editor before pasting commands into a terminal that is logged in.
