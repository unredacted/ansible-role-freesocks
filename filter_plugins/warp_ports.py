"""The ports the kernel holds back from outgoing connections, with the WARP
proxy's port among them (tasks/setup/warp_configure.yml).

  warp_reserved_ports(current, port, previous='')
      {value, covered, owned}: `value` is what the role's drop-in sets
      net.ipv4.ip_local_reserved_ports to: the kernel's list as it is now
      (`current`, as `sysctl -n` prints it: ports and ranges, comma
      separated), less `port` and less `previous`, then `port`. `previous`
      is the port an earlier run held back itself (the drop-in names it only
      then). So a list someone else set is kept, and a port the role no
      longer uses is let go, but never one that was held back before the role
      came. `covered` says whether the kernel holds `port` back already, alone
      or in a range; `owned` whether the role is the one holding it (it held
      it last time, or nothing held it before).

The proxy port sits in the kernel's range for outgoing ports (15000-64000 on
the nodes). Held back, no outgoing connection (Xray's included) can take it
while warp-svc is down, which would keep the proxy from starting.
"""

import re

_ITEM = re.compile(r"^([0-9]+)(?:-([0-9]+))?$")


def _items(current):
    return [x.strip() for x in str(current or "").replace("\t", ",").split(",") if x.strip()]


def warp_reserved_ports(current, port, previous=""):
    port = int(port)
    drop = {str(port)}
    held_before = False
    if str(previous or "").strip().isdigit():
        drop.add(str(int(previous)))
        held_before = int(previous) == port
    items = _items(current)
    covered = False
    for item in items:
        m = _ITEM.match(item)
        if m and int(m.group(1)) <= port <= int(m.group(2) or m.group(1)):
            covered = True
    kept = []
    for item in items:
        if item not in drop and item not in kept:
            kept.append(item)
    owned = held_before or not covered
    return {"value": ",".join(kept + [str(port)]), "covered": covered, "owned": owned}


class FilterModule(object):
    def filters(self):
        return {"warp_reserved_ports": warp_reserved_ports}
