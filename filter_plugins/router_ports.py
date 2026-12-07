"""FCP's cover-site router ports (tasks/setup/router_ports.yml).

FCP's per-name REALITY cover-site router adds a loopback dokodemo-door
inbound on ONE port of a reserved range (FCP lib/backend/sniRouter.ts
`ROUTER_PORT_RANGE`, 10400-10499) to every node of a config profile. A port
taken on a node keeps Xray there from starting, so FCP turns a router on only
once every role-run node reported the port free (`routerPortsFree` in the
applied report).

  router_ports_free(ss_out, lo, hi)
      {ok, free}: the ports lo..hi (sorted ints) no TCP socket listens on, v4
      or v6, any address, from `ss -Htln` output. `ok` is false when a line
      cannot be read: the run then claims nothing (a port read wrong would be
      a node FCP lets a router stop). A port Xray holds for a router already
      on is NOT free: FCP never asks for it again (it is in the profile's
      inbounds, which FCP counts as taken before it reads any report).

  router_reserved_ports(current, lo, hi, own='', warp='')
      {value, covered, warp, kept}: what the role's drop-in sets
      net.ipv4.ip_local_reserved_ports to. The kernel's list as it is now
      (`current`, as `sysctl -n` prints it), less the ports of the range the
      drop-in held back last time (`own`, the drop-in's text: `# range: A-B`)
      that the role added itself (not those it names as `# held back before
      the role came: ...`, so a range that changes never lets go of another's
      reservation), less the WARP proxy port it
      carried for the WARP drop-in when that drop-in no longer holds it
      (`warp`, the WARP drop-in's text: it names the port as the role's
      `# port: N`), then lo..hi. Worked on as sets of ports, so the kernel
      merging ranges never loses an entry; written back as sorted ranges.
      The port the WARP drop-in holds as the role's is in the value too.
      `covered`: the kernel holds all of lo..hi back already. `warp`: that
      WARP port, which this drop-in names (`# warp port: N`) so a later run
      lets it go once WARP is taken down or moves; None when WARP holds none.
      `kept`: the ports of lo..hi held back by someone else (before the role
      came, or recorded so last time), as ranges ('' when none), which the
      drop-in names so a later run never lets them go.

Why the router's drop-in carries the WARP port: both drop-ins set the same
key, the one read last at boot wins (63 after 62), so it must hold the WARP
port too while WARP holds it, and let it go once WARP does.
"""

import re

from ansible.errors import AnsibleFilterError

_ITEM = re.compile(r"^([0-9]+)(?:-([0-9]+))?$")
_PORT = re.compile(r"^[0-9]+$")
_OWN = re.compile(r"(?m)^# range: ([0-9]+)-([0-9]+) *$")
_CARRIED = re.compile(r"(?m)^# warp port: ([0-9]+) *$")
_KEPT = re.compile(r"(?m)^# held back before the role came: ([0-9,-]+) *$")
_WARP_OWNED = re.compile(r"(?m)^# port: ([0-9]+) *$")


def _local_port(line):
    """The local port of one `ss -Htln` line, or None when it cannot be read.

    Columns: State Recv-Q Send-Q Local:Port Peer:Port [Process]. The local
    address is the first field with a colon: 0.0.0.0:22, *:80, [::]:22,
    127.0.0.53%lo:53, [::ffff:127.0.0.1]:10400, [fe80::1%eth0]:123.
    """
    for field in line.split():
        if ":" in field:
            port = field.rsplit(":", 1)[1]
            return int(port) if _PORT.match(port) else None
    return None


def router_ports_free(ss_out, lo, hi):
    lo, hi = int(lo), int(hi)
    held = set()
    for line in str(ss_out or "").splitlines():
        if not line.strip():
            continue
        port = _local_port(line)
        if port is None:
            return {"ok": False, "free": []}
        held.add(port)
    return {"ok": True, "free": [p for p in range(lo, hi + 1) if p not in held]}


def _ports(current):
    out = set()
    for item in str(current or "").replace("\t", ",").replace(" ", ",").split(","):
        item = item.strip()
        if not item:
            continue
        m = _ITEM.match(item)
        if not m:
            # Never rewrite a list that cannot be read: entries would be lost.
            raise AnsibleFilterError("router_reserved_ports: cannot read %r in %r" % (item, current))
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out.update(range(min(a, b), max(a, b) + 1))
    return out


def _ranges(ports):
    out = []
    start = prev = None
    for p in sorted(ports):
        if start is None:
            start = prev = p
        elif p == prev + 1:
            prev = p
        else:
            out.append((start, prev))
            start = prev = p
    if start is not None:
        out.append((start, prev))
    return ",".join(str(a) if a == b else "%d-%d" % (a, b) for a, b in out)


def router_reserved_ports(current, lo, hi, own="", warp=""):
    lo, hi = int(lo), int(hi)
    want = set(range(lo, hi + 1))
    now = _ports(current)
    keep = set(now)
    m = _OWN.search(str(own or ""))
    if m:
        k = _KEPT.search(str(own or ""))
        others = _ports(k.group(1)) if k else set()
        keep -= set(range(int(m.group(1)), int(m.group(2)) + 1)) - others
    w = _WARP_OWNED.search(str(warp or ""))
    warp_now = int(w.group(1)) if w else None
    c = _CARRIED.search(str(own or ""))
    if c and int(c.group(1)) != warp_now:
        keep.discard(int(c.group(1)))
    if warp_now is not None:
        keep.add(warp_now)
    return {
        "value": _ranges(keep | want),
        "covered": want <= now,
        "warp": warp_now,
        "kept": _ranges(keep & want),
    }


class FilterModule(object):
    def filters(self):
        return {
            "router_ports_free": router_ports_free,
            "router_reserved_ports": router_reserved_ports,
        }
