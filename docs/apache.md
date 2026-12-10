Apache configuration example
============================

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

The virtual host
----------------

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

Limits and headers
------------------

To limit access to known networks, replace ``Require all granted`` with:

    Require ip 192.0.2.0/24

Achilterm's time limits for a request (10 seconds for the headers, then 16 KiB
a second for the body) don't reach a slow visitor behind Apache, which passes a
request on only once it has all its headers. Set Apache's own limits in the
virtual host, for example (``handshake`` needs Apache 2.4.39 or later):

    RequestReadTimeout handshake=5 header=10-20,MinRate=500 body=10-30,MinRate=1000

Achilterm refuses a request body of more than 590,848 bytes, the most that its
page sends (65,536 characters of keys, each as up to 9 bytes). Apache's
default limit is far larger (1 GiB since 2.4.54, none before). To have it
refuse a larger body itself, with a 413, before passing it on, add this inside
the ``<Location>``, or in the virtual host:

    LimitRequestBody 600000

Leave Apache adding the ``X-Forwarded-For`` header, as it does by default.
``ProxyAddHeaders Off`` stops it, so that the limits for each client no longer
apply, and ``RequestHeader set X-Forwarded-For`` replaces the address that
Achilterm counts with whatever you set. The [security notes](security.md) explain
what that address is used for.
