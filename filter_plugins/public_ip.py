"""Whether an address is one FCP takes as public (tasks/setup/public_addresses.yml).

  fcp_public_address(value, family)
      True when `value` is an IP literal of `family` ('v4' or 'v6') that FCP's
      own check (convex/lib/edges/ip.ts isPublicIpLiteral) accepts: the
      role refuses the run instead of reporting an address FCP answers with
      400 `validation` ("publicIps.v6 must be a public IPv6 address").

      v4: not 0/8, 10/8, 127/8, 100.64/10, 169.254/16, 172.16/12,
          192.168/16, 198.18/15, nor 224/3 (multicast and reserved).
      v6: not 0000::/8 (::, ::1, IPv4-mapped), fc00::/7 (unique local, a
          ULA such as fd00::), fe80::/10 (link-local), nor ff00::/8
          (multicast). A zone (fe80::1%eth0) or brackets are allowed around
          the literal, as FCP reads it.
"""

import ipaddress


def fcp_public_address(value, family):
    text = str(value or "").strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    text = text.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    if family == "v4":
        if ip.version != 4:
            return False
        a, b = ip.packed[0], ip.packed[1]
        return not (
            a in (0, 10, 127)
            or (a == 100 and 64 <= b <= 127)
            or (a == 169 and b == 254)
            or (a == 172 and 16 <= b <= 31)
            or (a == 192 and b == 168)
            or (a == 198 and b in (18, 19))
            or a >= 224
        )
    if family == "v6":
        if ip.version != 6:
            return False
        first = int.from_bytes(ip.packed[0:2], "big")
        return not (
            first < 0x0100
            or (first & 0xFE00) == 0xFC00
            or (first & 0xFFC0) == 0xFE80
            or (first & 0xFF00) == 0xFF00
        )
    return False


class FilterModule(object):
    def filters(self):
        return {"fcp_public_address": fcp_public_address}
