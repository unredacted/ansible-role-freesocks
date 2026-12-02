#!/usr/bin/env python3
"""A fake WARP host for tests/test_warp_*.yml: `warp-cli`, `systemctl`, `ss`
and `curl`, one script behind four names on PATH (dispatched on argv[0]).

The host lives in the JSON file $FAKE_WARP_STATE:

  unit           the warp-svc unit is installed
  enabled        enabled | disabled | masked
  active         warp-svc runs
  answers        warp-svc answers warp-cli once it runs
  registered     the node has a WARP registration
  reg_error      warp-cli registration show fails with this instead
  protocol       WireGuard | MASQUE
  mode           warp | proxy
  port           the proxy port
  connected      the client wants to be connected (Always On); it is
                 connected while warp-svc runs and the connection works
  connect_works  a connect reaches WARP
  bind           the address warp-svc's proxy listens on
  owner          the process ss names for the proxy's listener
  others         extra listener lines [{addr, owner}] on any port asked for
  trace          what cdn-cgi/trace says after `warp=` (on | off)
  calls          every call, appended

warp-cli refuses any call without --accept-tos, so a test pins the flag.
"""
import json
import os
import re
import sys

path = os.environ["FAKE_WARP_STATE"]
with open(path) as fh:
    S = json.load(fh)
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
S.setdefault("calls", []).append([name] + args)


def done(rc=0, out="", err=""):
    with open(path, "w") as fh:
        json.dump(S, fh, indent=2)
    if out:
        print(out)
    if err:
        sys.stderr.write(err + "\n")
    sys.exit(rc)


def up():
    return S["unit"] and S["active"] and S.get("answers", True)


def connected():
    return up() and S["connected"] and S["registered"] and S.get("connect_works", True)


def listening(port):
    return connected() and S["mode"] == "proxy" and S["port"] == port


if name == "systemctl":
    unit = "warp-svc"
    verb = args[0] if args else ""
    if verb == "list-unit-files":
        done(0, "warp-svc.service %s enabled" % S["enabled"] if S["unit"] else "")
    if not S["unit"]:
        done(1, err="Failed to get unit file state for warp-svc.service: No such file or directory")
    if verb == "is-enabled":
        done(0 if S["enabled"] == "enabled" else 1, S["enabled"])
    if verb == "is-active":
        done(0 if S["active"] else 3, "active" if S["active"] else "inactive")
    if verb == "unmask":
        if S["enabled"] == "masked":
            S["enabled"] = "disabled"
        done()
    if verb == "mask":
        S["enabled"] = "masked"
        done()
    if verb == "stop":
        S["active"] = False
        done()
    if verb == "disable":
        if S["enabled"] != "masked":
            S["enabled"] = "disabled"
        if "--now" in args:
            S["active"] = False
        done()
    if verb in ("enable", "start"):
        if S["enabled"] == "masked":
            done(1, err="Failed to %s unit: Unit file /etc/systemd/system/%s.service is masked." % (verb, unit))
        if verb == "enable":
            S["enabled"] = "enabled"
        if verb == "start" or "--now" in args:
            S["active"] = True
        done()
    done(2, err="fake systemctl: unsupported %s" % args)

if name == "warp-cli":
    if "--accept-tos" not in args:
        done(1, err="Error: You must accept the Terms of Service (--accept-tos)")
    a = [x for x in args if x != "--accept-tos"]
    if not up():
        done(1, err="Error: Unable to connect to the CloudflareWARP daemon. Maybe the daemon is not running?")
    if a == ["status"]:
        if connected():
            done(0, "Status update: Connected\nNetwork: healthy")
        done(0, "Status update: Disconnected\nReason: Manual Disconnection")
    if a == ["registration", "show"]:
        if S.get("reg_error"):
            done(1, err=S["reg_error"])
        if not S["registered"]:
            done(1, err='Error: Missing registration. Try running: "warp-cli registration new"')
        done(0, "Account type: Free\nDevice ID: 00000000-0000-4000-8000-000000000001")
    if a == ["registration", "new"]:
        if S["registered"]:
            done(1, err="Error: Old registration is still around. Run `warp-cli registration delete` to delete it.")
        S["registered"] = True
        done(0, "Success")
    if a == ["registration", "delete"]:
        S["registered"] = False
        S["connected"] = False
        done(0, "Success")
    if a == ["settings"]:
        mode = "WarpProxy on port %d" % S["port"] if S["mode"] == "proxy" else "Warp"
        done(0, "Merged configuration:\n(default)\tAlways On: %s\n(user set)\tMode: %s\n"
                "(default)\tWARP tunnel protocol: %s" % (str(S["connected"]).lower(), mode, S["protocol"]))
    if a[:3] == ["tunnel", "protocol", "set"] and len(a) == 4 and a[3] in ("WireGuard", "MASQUE"):
        S["protocol"] = a[3]
        done(0, "Success")
    if a == ["mode", "proxy"]:
        S["mode"] = "proxy"
        done(0, "Success")
    if a[:2] == ["proxy", "port"] and len(a) == 3 and a[2].isdigit():
        S["port"] = int(a[2])
        done(0, "Success")
    if a == ["connect"]:
        if not S["registered"]:
            done(1, err="Error: Missing registration.")
        S["connected"] = True
        done(0, "Success")
    if a == ["disconnect"]:
        S["connected"] = False
        done(0, "Success")
    done(2, err="fake warp-cli: unsupported %s" % a)

if name == "ss":
    # ss -ltnHp ['sport = :N']: the proxy's listener, then any others.
    m = re.search(r"sport = :(\d+)", " ".join(args))
    lines = []
    line = 'LISTEN 0      4096      %s:%d      0.0.0.0:*    users:(("%s",pid=4242,fd=17))'
    ports = [int(m.group(1))] if m else [S["port"]]
    for port in ports:
        if listening(port):
            lines.append(line % (S["bind"], port, S.get("owner", "warp-svc")))
        for o in S.get("others", []):
            lines.append(line % (o["addr"], port, o["owner"]))
    done(0, "\n".join(lines))

if name == "curl":
    proxy = args[args.index("-x") + 1] if "-x" in args else ""
    m = re.match(r"^socks5h://127\.0\.0\.1:(\d+)$", proxy)
    if not m or not listening(int(m.group(1))):
        done(7, err="curl: (7) Failed to connect to 127.0.0.1 port %s" % (m.group(1) if m else "?"))
    done(0, "fl=1f1\nh=www.cloudflare.com\nip=203.0.113.9\nvisit_scheme=https\ncolo=ORD\n"
            "http=http/2\nloc=US\ntls=TLSv1.3\nwarp=%s\ngateway=off" % S["trace"])

done(2, err="fake_warp: unknown name %s" % name)
