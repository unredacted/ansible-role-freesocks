#!/usr/bin/env python3
"""A fake DNS server for tests/test_resolver.yml: answers every query on
127.0.0.1:<port> (UDP) with one A record (mode `answer`), NXDOMAIN (`nxdomain`)
or nothing (`silent`), until killed.

  fake_dns_server.py <port> <mode>
"""
import socket
import struct
import sys

port, mode = int(sys.argv[1]), sys.argv[2]
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", port))
while True:
    data, peer = s.recvfrom(4096)
    if mode == "silent" or len(data) < 12:
        continue
    qid = data[:2]
    question = data[12:]
    if mode == "nxdomain":
        s.sendto(qid + struct.pack("!HHHHH", 0x8183, 1, 0, 0, 0) + question, peer)
        continue
    answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + bytes([192, 0, 2, 1])
    s.sendto(qid + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0) + question + answer, peer)
