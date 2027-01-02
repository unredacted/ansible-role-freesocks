#!/usr/bin/env python3
"""A fake host for tests/test_dns_redirect.yml: `ss`, `nft`, `systemctl` and
`modprobe`, one script behind four names on PATH (dispatched on argv[0]).

The host lives in the JSON file $FAKE_DNS_REDIRECT_STATE:

  ss           `ss -Hlntup` lines
  ss_fails     ss cannot read the listeners (rc 1)
  nft_refuses  `nft -c` finds the ruleset wrong
  load_fails   the unit's `nft -f` fails; the live table stays as it was
  delete_fails `nft delete table` fails
  live         the live table as `nft list table` prints it ('' when none)
  enabled, active   the redirect's unit
  calls        every call, appended

`systemctl restart` loads the file the unit in $FAKE_DNS_REDIRECT_UNIT_DIR
names in ExecStart, as nft does: only a file that replaces the role's own table
in one transaction is taken.
"""
import json
import os
import re
import sys

TABLE = "table inet freesocks_dns_redirect"
path = os.environ["FAKE_DNS_REDIRECT_STATE"]
with open(path) as fh:
    S = json.load(fh)
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
S.setdefault("calls", []).append(" ".join([name] + args))


def done(rc=0, out="", err=""):
    with open(path, "w") as fh:
        json.dump(S, fh)
    if out:
        sys.stdout.write(out.rstrip("\n") + "\n")
    if err:
        sys.stderr.write(err + "\n")
    sys.exit(rc)


def ruleset(file):
    """The table a ruleset file loads, or None when it is not one transaction."""
    with open(file) as fh:
        text = "".join(line for line in fh if not line.startswith("#"))
    head = "%s\ndelete %s\n" % (TABLE, TABLE)
    if not text.startswith(head + TABLE + " {\n") or text.count("{") != text.count("}"):
        return None
    return re.sub(r"\bcounter\b", "counter packets 0 bytes 0", text[len(head):])


if name == "ss":
    if args != ["-Hlntup"]:
        done(2, err="fake ss: unsupported %s" % args)
    if S.get("ss_fails"):
        done(1, err="Cannot open netlink socket: Operation not permitted")
    done(0, "\n".join(S.get("ss", [])))

if name == "modprobe":
    done(0 if args == ["nf_conntrack"] else 1)

if name == "nft":
    if args[:2] == ["-c", "-f"]:
        if S.get("nft_refuses") or ruleset(args[2]) is None:
            done(1, err="Error: syntax error, unexpected string")
        done()
    if args == ["list"] + TABLE.split():
        if not S.get("live"):
            done(1, err="Error: No such file or directory")
        done(0, S["live"])
    if args == ["delete"] + TABLE.split():
        if S.get("delete_fails"):
            done(1, err="Error: Could not process rule: Operation not permitted")
        S["live"] = ""
        done()
    done(2, err="fake nft: unsupported %s" % args)

if name == "systemctl":
    unit = "freesocks-dns-redirect.service"
    unit_file = os.path.join(os.environ["FAKE_DNS_REDIRECT_UNIT_DIR"], unit)
    if args == ["daemon-reload"]:
        done()
    if args[-1] != unit:
        done(1, err="fake systemctl: unsupported %s" % args)
    if args[0] == "is-enabled":
        done(0 if S.get("enabled") else 1, "enabled" if S.get("enabled") else "disabled")
    if args[0] == "is-active":
        done(0 if S.get("active") else 3, "active" if S.get("active") else "inactive")
    if not os.path.exists(unit_file):
        done(5, err="Unit %s not found." % unit)
    if args[0] == "enable":
        S["enabled"] = True
        done()
    if args[:2] == ["disable", "--now"]:
        S["enabled"] = S["active"] = False
        done()
    if args[0] == "restart":
        with open(unit_file) as fh:
            file = re.search(r"(?m)^ExecStart=/usr/sbin/nft -f (.+)$", fh.read()).group(1)
        loaded = None if S.get("load_fails") else ruleset(file)
        if loaded is None:
            S["active"] = False
            done(1, err="Job for %s failed because the control process exited with error code." % unit)
        S["live"], S["active"] = loaded, True
        done()

done(2, err="fake host: unsupported %s %s" % (name, args))
