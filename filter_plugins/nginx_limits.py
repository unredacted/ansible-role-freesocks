"""nginx's workers, connection count and file limit (tasks/setup/nginx.yml).

  nginx_sizing(workers, vcpus, memtotal_mb, max_connections)
      {processes, connections}: `worker_processes` (`auto`, one per vCPU,
      unless `workers` names a number) and each worker's connections: the
      total (max_connections, or 32 per MiB of RAM) over the workers with a
      quarter on top, at least 16384. With fewer workers than vCPUs and no
      max_connections, a worker keeps the share it has at one per vCPU, so
      nginx holds fewer connections in all: a larger share would raise the
      file limit in the unit drop-in, and that RESTARTS nginx and drops every
      open session, where a new worker count alone is a reload.

  nginx_limits(connections, nr_open, dropin_text, tolerance=0.02)
      {connections, nofile}: the worker connections sized from the machine
      and the file limit they need (connections + 4096, within the kernel's
      fs.nr_open). The file limit lives in the role's unit drop-in, whose
      change RESTARTS nginx and drops every open session. RAM as the kernel
      reports it moves by a few MB from boot to boot, which moves the sizing
      by one or two, so a limit the drop-in already holds is KEPT while it is
      at least what is needed and at most `tolerance` above it: the
      connections are then that limit less 4096, so nginx.conf stays as it
      is too. More RAM (or vCPUs) still raises them, and a real drop lowers
      them. A limit the kernel's cap set is never kept this way.
"""

import math
import re

_HEADROOM = 4096
_LIMIT = re.compile(r"(?m)^LimitNOFILE=([0-9]+)\s*$")


def nginx_sizing(workers, vcpus, memtotal_mb, max_connections=""):
    cpus = max(int(vcpus or 1), 1)
    asked = str(workers if workers is not None else "").strip()
    total = str(max_connections if max_connections is not None else "").strip()
    count = int(asked) if asked else cpus
    if total:
        share = int(total) * 1.25 / count
    else:
        share = int(memtotal_mb) * 32 * 1.25 / max(count, cpus)
    return {"processes": str(count) if asked else "auto",
            "connections": max(16384, int(math.ceil(share)))}


def nginx_limits(connections, nr_open, dropin_text, tolerance=0.02):
    conns = int(connections)
    cap = int(nr_open) if str(nr_open or "").strip() else 1048576
    want = min(conns + _HEADROOM, cap)
    m = _LIMIT.search(str(dropin_text or ""))
    if m and want == conns + _HEADROOM:
        have = int(m.group(1))
        if want <= have <= min(cap, int(math.ceil(want * (1 + float(tolerance))))):
            return {"connections": have - _HEADROOM, "nofile": have}
    return {"connections": conns, "nofile": want}


class FilterModule(object):
    def filters(self):
        return {"nginx_limits": nginx_limits, "nginx_sizing": nginx_sizing}
