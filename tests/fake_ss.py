#!/usr/bin/env python3
"""A fake `ss` for tests/test_router_ports.yml.

Prints the file $FAKE_SS_OUT as `ss -Htln` would. A file whose first line is
`!fail` makes it fail (rc 1) the way an `ss` without netlink access does.
"""
import os
import sys

if sys.argv[1:] != ["-Htln"]:
    sys.stderr.write("fake ss: unsupported %s\n" % sys.argv[1:])
    sys.exit(2)
with open(os.environ["FAKE_SS_OUT"]) as fh:
    out = fh.read()
if out.startswith("!fail"):
    sys.stderr.write("Cannot open netlink socket: Operation not permitted\n")
    sys.exit(1)
sys.stdout.write(out)
