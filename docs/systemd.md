Run with systemd or in a container
==================================

Run in a container
------------------

Don't run Achilterm as a container's first process, because that process has to
collect the processes that terminals leave behind. Use an init such as ``tini``,
as with ``docker run --init``.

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
login (see [fail2ban](fail2ban.md)).

The unit limits the service's files, processes, memory and access to the
system to what the default command, ``ssh``, needs. If you use
``-c`` with a command that needs more, or run as root with ``/bin/login``, relax
``ProtectSystem``, ``ProtectHome``, ``CapabilityBoundingSet``, ``PrivateDevices``
or the ``SystemCallFilter`` lines in the unit. It was tested with a login through
``ssh`` in a system unit. The commented-out ``IPAddressDeny`` and
``IPAddressAllow`` lines refuse every address but ``localhost``, and worked on a
server whose kernel enforced them. Not every kernel or container does, so check
that a connection to another address is refused before relying on them.

The unit expects ``/usr/local/bin/achilterm``. If yours is elsewhere, change
``ExecStart``. To see errors:

    $ sudo journalctl -u achilterm
