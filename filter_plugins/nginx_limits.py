"""nginx's per-worker connection count and file limit (tasks/setup/nginx.yml).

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
        return {"nginx_limits": nginx_limits}
