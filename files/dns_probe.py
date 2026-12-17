#!/usr/bin/env python3
"""Ask one DNS server for one A record over UDP (tasks/setup/resolver_check.yml).

  dns_probe.py <server> <port> <name>

Exit 0 when the server answers the query it was asked (same id, a response)
with NOERROR and at least one answer record; 1 otherwise, with the reason on
stdout. No library: python3's standard one only, so it runs on any node.
"""

import os
import socket
import struct
import sys


def query(name):
    qid = struct.unpack("!H", os.urandom(2))[0]
    header = struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0)  # recursion desired
    qname = b"".join(
        struct.pack("!B", len(label)) + label for label in name.strip(".").encode("idna").split(b".")
    ) + b"\x00"
    return qid, header + qname + struct.pack("!HH", 1, 1)  # A, IN


def main(argv):
    if len(argv) != 4:
        print("usage: dns_probe.py <server> <port> <name>")
        return 1
    server, port, name = argv[1], int(argv[2]), argv[3]
    qid, packet = query(name)
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    s = socket.socket(family, socket.SOCK_DGRAM)
    s.settimeout(5)
    try:
        s.sendto(packet, (server, port))
        data, _ = s.recvfrom(4096)
    except OSError as e:
        print("no answer: %s" % e)
        return 1
    finally:
        s.close()
    if len(data) < 12:
        print("short answer")
        return 1
    rid, flags, _qd, an, _ns, _ar = struct.unpack("!HHHHHH", data[:12])
    if rid != qid or not flags & 0x8000:
        print("not an answer to the query")
        return 1
    rcode = flags & 0x000F
    if rcode != 0:
        print("rcode %d" % rcode)
        return 1
    if an == 0:
        print("no answer records")
        return 1
    print("answered: %d record(s)" % an)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
