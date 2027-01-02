"""The public port 53 redirect (tasks/setup/dns_redirect.yml).

FCP names a port in the bootstrap answer (`dnsRedirect: {port}`), and the role
redirects public UDP/53 to it with an nftables table of its own.

  dns_redirect_port(asked)
      The port FCP named, as an int from 1 to 65535, or 0 when `asked` names
      none that can be read.

  dns_redirect_holders(lines)
      {ok, holders}: who listens on UDP 53 at an address other than loopback,
      "<program> <address>" each, from `ss -Hlntup` lines. A wildcard
      (0.0.0.0, ::, *) counts, and so does a specific address: the redirect
      takes the queries for every local address away from whoever holds one.
      TCP does not count (only UDP is redirected). `ok` is false when a line
      cannot be read: nothing is claimed then.
      (filter_plugins/resolver_listeners.py asks another question: who is in
      the way of a resolver on loopback. It leaves specific addresses out.)

  dns_redirect_live(text, port)
      Whether `nft list table` output holds both rules for `port`: the one
      redirect, and the drop of what is sent straight to the port.
"""

import ipaddress
import re

_PROG = re.compile(r'users:\(\("([^"]+)"')


def dns_redirect_port(asked):
    port = asked.get("port") if isinstance(asked, dict) else None
    if isinstance(port, bool) or not re.match(r"^[0-9]{1,5}$", str(port)):
        return 0
    port = int(port)
    return port if 1 <= port <= 65535 else 0


def _host_port(local):
    """(address, port) of ss's local address: 0.0.0.0:53, *:53, [::]:53,
    127.0.0.53%lo:53, [fe80::1%eth0]:53, [fe80::1]%eth0:53. ValueError when it
    cannot be read."""
    host, sep, port = local.rpartition(":")
    if not sep or not port.isdigit():
        raise ValueError(local)
    return re.sub(r"%[^\]]*", "", host).strip("[]"), int(port)


def _is_loopback(host):
    if host == "*":
        return False
    addr = ipaddress.ip_address(host)
    mapped = getattr(addr, "ipv4_mapped", None)
    return (mapped or addr).is_loopback


def dns_redirect_holders(lines):
    held = set()
    for line in lines or []:
        line = str(line)
        if not line.strip():
            continue
        f = line.split()
        try:
            if f[0] == "tcp":
                continue
            if f[0] != "udp":
                raise ValueError(line)
            host, port = _host_port(f[4])
            if port != 53 or _is_loopback(host):
                continue
        except (IndexError, ValueError):
            return {"ok": False, "holders": []}
        m = _PROG.search(line)
        held.add("%s %s" % (m.group(1) if m else "unknown", host))
    return {"ok": True, "holders": sorted(held)}


def dns_redirect_live(text, port):
    rules = [" ".join(line.split()) for line in str(text or "").splitlines()]
    public = 'iifname != "lo" fib daddr type local udp dport '
    redirects = [r for r in rules if " redirect " in r]
    drop = re.compile("^" + re.escape(public) + r"%d (counter packets \d+ bytes \d+ )?drop\b" % int(port))
    return redirects == [public + "53 redirect to :%d" % int(port)] and any(drop.match(r) for r in rules)


class FilterModule(object):
    def filters(self):
        return {
            "dns_redirect_port": dns_redirect_port,
            "dns_redirect_holders": dns_redirect_holders,
            "dns_redirect_live": dns_redirect_live,
        }
