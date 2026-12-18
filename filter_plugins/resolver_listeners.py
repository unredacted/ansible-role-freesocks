"""Who listens on port 53, read from `ss -lntupH` (tasks/setup/resolver.yml).

  resolver_port_holders(lines, port=53)
      The listeners another program holds on `port` at an address the
      node-local resolver needs (127.0.0.1, ::1) or that covers it (0.0.0.0,
      ::, *): "<program> <address>" each. unbound's own are left out, and so
      are systemd-resolved's stubs (127.0.0.53, 127.0.0.54), which take
      nothing from 127.0.0.1.

  resolver_stray_listeners(lines)
      unbound's listeners on any address but 127.0.0.1 and ::1, on any port:
      the resolver must never answer the network.

  resolver_loopback_listeners(lines, port=53)
      unbound's listeners on 127.0.0.1:<port> and [::1]:<port>, sorted.

A line: `udp UNCONN 0 0 127.0.0.1:53 0.0.0.0:* users:(("unbound",pid=7,fd=3))`
(the local address is the fifth field; an interface may follow it as
`%lo`). A line without a program (ss run without the rights to see it) counts
as another program's: it cannot be shown to be unbound's.
"""

import re

_PROG = re.compile(r'users:\(\("([^"]+)"')
_LOOPBACK = {"127.0.0.1", "::1"}
_COVERS = {"0.0.0.0", "::", "*"}


def _parse(lines, port):
    out = []
    for line in lines or []:
        f = str(line).split()
        if len(f) < 5:
            continue
        local = f[4]
        host, _, p = local.rpartition(":")
        if port is not None and p != str(port):
            continue
        host = host.strip("[]").split("%", 1)[0]
        m = _PROG.search(str(line))
        out.append((m.group(1) if m else "", host))
    return out


def resolver_port_holders(lines, port=53):
    held = []
    for prog, host in _parse(lines, port):
        if prog == "unbound":
            continue
        if host in _LOOPBACK or host in _COVERS:
            held.append("%s %s" % (prog or "unknown", host))
    return sorted(set(held))


def resolver_stray_listeners(lines):
    return sorted({h for prog, h in _parse(lines, None) if prog == "unbound" and h not in _LOOPBACK})


def resolver_loopback_listeners(lines, port=53):
    return sorted({h for prog, h in _parse(lines, port) if prog == "unbound" and h in _LOOPBACK})


class FilterModule(object):
    def filters(self):
        return {
            "resolver_port_holders": resolver_port_holders,
            "resolver_stray_listeners": resolver_stray_listeners,
            "resolver_loopback_listeners": resolver_loopback_listeners,
        }
