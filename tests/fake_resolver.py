#!/usr/bin/env python3
"""A fake resolver host for tests/test_resolver.yml: `systemctl`, `ss` and `ip`,
one script behind three names on PATH (dispatched on argv[0]).

The host lives in the JSON file $FAKE_RESOLVER_STATE:

  unit       the unbound unit is installed
  enabled    enabled | disabled | masked
  active     unbound runs
  listeners  `ss -Hlntup` lines, printed as they are (unbound's only while it runs)
  others     `ss -Hlntup` lines of other programs, printed always
  ss_fails   ss cannot read the listeners (rc 1)
  v6_route   `ip -6 route show default` prints a route
  calls      every call, appended
"""
import json
import os
import sys

path = os.environ["FAKE_RESOLVER_STATE"]
with open(path) as fh:
    S = json.load(fh)
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
S.setdefault("calls", []).append([name] + args)


def done(rc=0, out="", err=""):
    with open(path, "w") as fh:
        json.dump(S, fh)
    if out:
        sys.stdout.write(out if out.endswith("\n") else out + "\n")
    if err:
        sys.stderr.write(err + "\n")
    sys.exit(rc)


if name == "ss":
    if args != ["-Hlntup"]:
        done(2, err="fake ss: unsupported %s" % args)
    if S.get("ss_fails"):
        done(1, err="Cannot open netlink socket: Operation not permitted")
    lines = list(S.get("others", []))
    if S.get("active"):
        lines += S.get("listeners", [])
    done(0, "\n".join(lines))

if name == "ip":
    done(0, "default via fe80::1 dev eth0" if S.get("v6_route") else "")

if name == "systemctl":
    verb, unit = (args + ["", ""])[:2]
    unit = unit.replace(".service", "")
    if unit != "unbound":
        done(1, err="fake systemctl: unsupported unit %s" % unit)
    if not S.get("unit"):
        done(1 if verb != "is-active" else 3, out="inactive" if verb == "is-active" else "",
             err="Failed to get unit file state for unbound.service: No such file or directory")
    if verb == "is-active":
        done(0 if S.get("active") else 3, "active" if S.get("active") else "inactive")
    if verb == "is-enabled":
        st = S.get("enabled", "disabled")
        done(0 if st == "enabled" else 1, st)
    if verb == "stop":
        S["active"] = False
        done()
    if verb == "start":
        if S.get("enabled") == "masked":
            done(1, err="Failed to start unbound.service: Unit unbound.service is masked.")
        S["active"] = True
        done()
    if verb == "disable":
        S["enabled"] = "disabled"
        done()
    if verb == "mask":
        S["enabled"] = "masked"
        done()
    done(2, err="fake systemctl: unsupported %s" % args)

done(2, err="fake resolver host: unknown tool %s" % name)
