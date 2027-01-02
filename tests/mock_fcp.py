#!/usr/bin/env python3
"""Mock FreeSocks Control Plane (FCP) for the role's offline tests.

Implements ONLY the bootstrap contract v2 the role calls, with the same
refusals the real FCP applies (FCP docs/servers.md "Node registration",
"Firewall acknowledgement", "Renaming a node"):

  PUT    /api/v1/admin/servers/{slug}/nodes/by-name/{name}            enroll / observe
  GET    /api/v1/admin/servers/{slug}/nodes/by-name/{name}            the node's view
  POST   /api/v1/admin/servers/{slug}/nodes/by-name/{name}/bootstrap  machine config + secret
  POST   /api/v1/admin/servers/{slug}/nodes/by-name/{name}/applied    applied report (+ firewall)
  POST   /api/v1/admin/servers/{slug}/nodes/by-name/{name}/wiped      the wipe ack
  POST   /api/v1/admin/servers/{slug}/nodes/by-name/{name}/token      the node's token
                                                                       renewing itself
                                                                       (/__renew decides)
  DELETE /api/v1/admin/servers/{slug}/nodes/by-name/{name}            retirement request
  GET    /api/v1/admin/status                                          the status gate
  POST   /api/v1/node-enroll/exchange {code}                           the one-line
                                                                       installer's code
                                                                       for a token (public)
  GET    /__state                                                      test hook
  POST   /__mint {token, scopes, boundary?}                            test hook
  POST   /__renew {mode, status?, code?}                               test hook: what the
                                                                       token renewal answers:
                                                                       young (default), renew
                                                                       (a new token, bounded
                                                                       as the old) or status
  POST   /__scenario {name: ...}                                       test hook: what
                                                                       the next calls answer
  POST   /__port_change {slug, name, port, protocol?}                  test hook: stage a
                                                                       port change on a node
                                                                       (protocol: tcp default)
  POST   /__settle {id}                                                test hook: the change
                                                                       was sent and is seen
  POST   /__rename {slug, from, to}                                    test hook: an admin
                                                                       renamed the node
  POST   /__secret {value}                                             test hook: the node
                                                                       secret bootstrap serves
  POST   /__decide {slug, name, approve}                               test hook: an admin
                                                                       decided a held move
                                                                       (approve: the node
                                                                       moves, a new machine
                                                                       revision)
  POST   /__takeover {slug, name, state?}                              test hook: an admin
                                                                       pressed the button
                                                                       (awaiting_role)
  POST   /__egress {enabled, port?}                                    test hook: the backend
                                                                       provisions WARP egress
                                                                       (Freedom nodes' bootstrap
                                                                       answers carry egress.warp)
  POST   /__dns_redirect {port?}                                       test hook: the bootstrap
                                                                       answers carry dnsRedirect
                                                                       {port} (null without one)
  POST   /__enroll_code {code, slug, mode, name, acmeEmail?,             test hook: an admin
                publicAddress?, state?, token?, extraVars?,            made an enrollment
                contractVersion?}                                      code (state: waiting
                                                                       default, used,
                                                                       expired); its token is
                                                                       minted register-only,
                                                                       bounded to slug + name
  POST   /__adopt {slug, name, mode, publicV4, managementAddress,          test hook: an ADOPTED
                port, machineName, originHostname?, takeover?}                       node (a machine no role
                                                                       run set up); takeover:
                                                                       none (default) or
                                                                       awaiting_role (an admin
                                                                       pressed "Hand this node to
                                                                       the node role")

Scope rules (convex/httpServers.ts `scopeFor`, lib/adminHttp.ts): a by-name GET
takes admin:servers:read, admin:servers:write, admin:edges:register or
admin:servers:manage; every other verb takes write, register or manage. A token
holding the verb's FULL scope (GET: read or write; else write) is unbounded;
every other one (register, and manage too) is confined to its boundary, and a
token with no boundary may act for nothing (403 servers.registration_boundary),
so backend-write automation never reaches the node secret on its own. A token
without any accepted scope gets 401. The boundary is checked against the name
in the path, as FCP does.

The node's view and the bootstrap answer carry `firewall.ports`: the port its
transport serves (443; a WebSocket node's loopback transport is not listed, its
Caddy's 443 is) as `serving`, and the port of every change staged for it and
not yet settled as `pending`, confirmed or not. An applied report with
`firewall.ports` confirms this node's waiting changes whose port AND protocol
it names (an entry without a protocol is TCP only, as FCP reads it); one
without `firewall` confirms nothing. Reports are kept as keys "<port>/<protocol>".

With WARP egress provisioned (`/__egress`), a Freedom node's bootstrap answer
carries `egress: {warp: {port}}` (a Privacy node's never does), and an applied
report may carry `egressWarp: {ready: bool, port: int}`; any other shape is
refused. Reports keep it as `egressWarp` (None when absent).

Any applied report may carry `nodeResolver: {ready: bool, port: int}` (the
node-local resolver); any other shape is refused. Reports keep it as
`nodeResolver` (None when absent).

Every bootstrap answer carries `dnsRedirect`: `{port}` once `/__dns_redirect`
named one, else null (the key is absent under `old_fcp`). Any applied report
may carry `dnsRedirect: {ready: bool, port: int}`; any other shape is refused.
Reports keep it as `dnsRedirect` (None when absent).

Any applied report may carry `routerPortsFree`: the cover-site router ports
nothing listens on, as FCP's contract takes it (a list of at most 200 integers
from 1 to 65535; FCP keeps those of its range). Any other shape is refused.
Reports keep it as `routerPortsFree` (None when absent).

A report of an enrolled node at another management address or public IPv4
is HELD, as FCP holds it (docs/servers.md "A report at another address is held
for an admin"): the view's `pendingEndpoint` carries what was reported and
`current` where the node stays; a report back at the old address drops it, and
`/__decide` settles it. The takeover PUT never holds. Absent under `old_fcp`.

A renamed node answers under its old name too (an alias), its view's `name` is
the new one, and a token bounded to this backend alone gains the new name.

An ADOPTED node (`/__adopt`) is one FCP took over from the backend as it ran:
no role ever ran its machine. Its view carries `takeover: {state,
managementAddress, publicV4}` once an admin handed it over, null before
(`/__takeover {hideInView: true}`: an FCP whose role view has no `takeover`). While the
state is `none`, a role PUT, bootstrap or applied under its name is refused
(409 `servers.node_adopted`); its GET answers. Once an admin hands it to the
node role (`awaiting_role`), FCP accepts a PUT under that name only from the
SAME machine: the same mode, the management address it was adopted with, its
public IPv4 and the machine name the admin entered, case-insensitively (409
`servers.takeover_mismatch` otherwise, nothing changed). The accepted PUT moves the takeover to `enrolled`; bootstrap
then serves the panel node's CURRENT port (the one it was adopted with), and
the first applied report completes it (`done`): from then on it is an
ordinary enrolled node.

Scenarios: `plain` (default: a fresh node reconciles at once, bootstrap serves
a secret, applied leads to machine_ready), `blocked` (registration blocked
with a code), `not_set_up` (PUT refused), `stale_revision` (applied refused),
`needs_admin` (DELETE answers a retirement that needs a decision),
`ready_to_wipe` (DELETE answers ready_to_wipe), `unreachable_bootstrap`
(bootstrap answers 502), `blocked_later` (the node's view turns blocked, as
when FCP cannot verify the applied machine), `not_ready` (applied leaves the
node at machine_applied), `old_fcp` (no `firewall` in the view or the bootstrap
answer, as before the firewall acknowledgement). The secret is only ever in
the bootstrap answer.

The enrollment exchange (FCP docs/servers.md "Installing a node with one
line") reads the code as FCP does (case, spaces and hyphens do not matter, I
and L read as 1, O as 0, the FSE prefix optional) and checks unknown (404),
used (409), expired (410) in that order; a 200 marks the code used and answers
`{enrollContractVersion, vars}` with `Cache-Control: no-store`, the optional
keys absent when the code does not carry them. Scenarios `enroll_rate_limited`
(429 `rate_limit.exceeded` with `details.retryAfterMs`) and
`enroll_unavailable` (503 `node_enroll.unavailable`) and `enroll_wrong_origin`
(421 `node_enroll.wrong_origin`, FCP's message naming its node address) answer
every exchange.
Exchanges are counted in `enroll_exchanges`; the code itself is never kept in
the request log.

Run:  python3 tests/mock_fcp.py [port]     (default 8811)
"""

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ALL_SCOPES = {
    "admin:servers:read",
    "admin:servers:write",
    "admin:servers:manage",
    "admin:edges:register",
    "admin:status:read",
}
# What the node role's routes accept, and which of it is unbounded.
BY_NAME_ACCEPTS = {
    "GET": {"admin:servers:read", "admin:servers:write", "admin:edges:register", "admin:servers:manage"},
    "WRITE": {"admin:servers:write", "admin:edges:register", "admin:servers:manage"},
}
BY_NAME_UNBOUNDED = {
    "GET": {"admin:servers:read", "admin:servers:write"},
    "WRITE": {"admin:servers:write"},
}
BY_NAME = re.compile(
    r"^/api/v1/admin/servers/(?P<slug>[^/]+)/nodes/by-name/(?P<name>[^/]+)(?:/(?P<verb>bootstrap|applied|wiped|token))?$"
)
NODE_NAME = re.compile(r"^[A-Za-z0-9 ._-]{3,30}$")
SECRET = "mock-panel-node-secret"

STATE = {
    "scenario": "plain",
    "nodes": {},  # "slug/name" -> intent
    "aliases": {},  # "slug/former" -> "slug/current"
    "requests": [],  # [{method, path}]
    "tokens": {},  # token -> {"scopes": [...], "boundary": {...} | None}
    "secrets_served": 0,
    "port_changes": [],  # [{id, key, port, protocol, state: waiting|confirmed|settled}]
    "applied_reports": [],  # [{name, firewall, egressWarp, routerPortsFree, nodeResolver, dnsRedirect}]
    "egress": None,  # {"port": 40000} while the backend provisions WARP egress
    "dns_redirect": None,  # {"port": N} while the bootstrap answers ask for the redirect
    "confirmations": [],  # [{id, name, port, protocol}]
    "put_bodies": [],  # [{name, machineName}] (what each enrollment PUT carried)
    "enroll_codes": {},  # normalized code -> {state, vars, contractVersion}
    "enroll_exchanges": 0,
    "renew": {"mode": "young"},  # what POST .../token answers (/__renew)
    "renewals": [],  # [{from, to}]
    "last_token": None,  # the bearer of the last by-name request
}

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _enroll_norm(code):
    """FCP's forgiving reading of an enrollment code, or None."""
    s = "".join(ch for ch in str(code).upper() if ch not in " -\t")
    if len(s) == 11 and s.startswith("FSE"):
        s = s[3:]
    s = s.translate(str.maketrans({"I": "1", "L": "1", "O": "0"}))
    if len(s) != 8 or any(ch not in CROCKFORD for ch in s):
        return None
    return s


def _key(slug, name):
    return f"{slug}/{name}"


def _find(slug, name):
    """The node under its name, or under a name it had before a rename."""
    key = _key(slug, name)
    key = STATE["aliases"].get(key, key)
    return STATE["nodes"].get(key), key


# The modes a backend is set up for, as FCP would answer them (shape decides the machine).
MODES = {
    "privacy-reality": {"slug": "privacy-reality", "name": "Privacy-Reality", "shape": {"transport": "reality", "fronting": "direct"}},
    "freedom-reality": {"slug": "freedom-reality", "name": "Freedom-Reality", "shape": {"transport": "reality", "fronting": "edge-l4"}},
    "freedom-xhttp": {"slug": "freedom-xhttp", "name": "Freedom-XHTTP", "shape": {"transport": "xhttp-reality", "fronting": "edge-l4"}},
    "freedom-ws": {"slug": "freedom-ws", "name": "Freedom-WebSocket", "shape": {"transport": "ws", "fronting": "edge-l7"}},
}


def _is_ws(mode):
    return MODES[mode]["shape"]["transport"] == "ws"


def _intent(slug, name, body):
    mode = body.get("mode")
    return {
        "name": name,
        "mode": MODES[mode],
        "registration": {"state": "ready", "code": None, "generation": 1},
        "stage": "registered",
        "delivery": "staged",
        "machineRevision": 1,
        "appliedRevision": None,
        "node": {"uuid": "00000001-0000-4000-8000-000000000000", "port": 2222},
        "origin": {
            "hostname": (f"{name}.origin.example" if _is_ws(mode) else None),
            "dns": ("resolves" if _is_ws(mode) else "none"),
        },
        "retirement": None,
        "updatedAt": "2026-09-19T00:00:00.000Z",
        "_slug": slug,
        # A REALITY transport listens on its public port; a WebSocket one on
        # loopback behind Caddy, whose public port is what the firewall serves.
        "_serving": 443,
        "_observed": body.get("observed"),
        "_label": body.get("label"),
    }


def _firewall(i, key):
    serving = {(i["_serving"], "tcp")} | {tuple(x) for x in i.get("_serving_extra", [])}
    pending = {
        (c["port"], c["protocol"])
        for c in STATE["port_changes"]
        if c["key"] == key and c["state"] in ("waiting", "confirmed") and (c["port"], c["protocol"]) not in serving
    }
    return {
        "ports": [{"port": p, "protocol": pr, "reason": "serving"} for p, pr in sorted(serving)]
        + [{"port": p, "protocol": pr, "reason": "pending"} for p, pr in sorted(pending)]
    }


def _egress_report(body):
    """The applied report's `egressWarp`: None when absent; raises on a bad shape."""
    if "egressWarp" not in body:
        return None
    e = body["egressWarp"]
    if not isinstance(e, dict) or set(e) != {"ready", "port"}:
        raise ValueError("egressWarp")
    if not isinstance(e["ready"], bool):
        raise ValueError("egressWarp.ready")
    if not isinstance(e["port"], int) or isinstance(e["port"], bool):
        raise ValueError("egressWarp.port")
    return e


def _resolver_report(body):
    """The applied report's `nodeResolver`: None when absent; raises on a bad shape."""
    if "nodeResolver" not in body:
        return None
    r = body["nodeResolver"]
    if not isinstance(r, dict) or set(r) != {"ready", "port"}:
        raise ValueError("nodeResolver")
    if not isinstance(r["ready"], bool):
        raise ValueError("nodeResolver.ready")
    if not isinstance(r["port"], int) or isinstance(r["port"], bool) or not 1 <= r["port"] <= 65535:
        raise ValueError("nodeResolver.port")
    return r


def _dns_redirect_report(body):
    """The applied report's `dnsRedirect`: None when absent; raises on a bad shape."""
    if "dnsRedirect" not in body:
        return None
    r = body["dnsRedirect"]
    if not isinstance(r, dict) or set(r) != {"ready", "port"}:
        raise ValueError("dnsRedirect")
    if not isinstance(r["ready"], bool):
        raise ValueError("dnsRedirect.ready")
    if not isinstance(r["port"], int) or isinstance(r["port"], bool) or not 1 <= r["port"] <= 65535:
        raise ValueError("dnsRedirect.port")
    return r


def _router_report(body):
    """The applied report's `routerPortsFree`: None when absent; raises on a bad shape."""
    if "routerPortsFree" not in body:
        return None
    r = body["routerPortsFree"]
    if not isinstance(r, list) or len(r) > 200:
        raise ValueError("routerPortsFree")
    for p in r:
        if not isinstance(p, int) or isinstance(p, bool) or not 1 <= p <= 65535:
            raise ValueError("routerPortsFree[]")
    return r


def _takeover_refusal(i, body=None):
    """(status, code, message) when FCP refuses the role on an adopted node, else None."""
    t = i.get("takeover")
    if not t or t["state"] in ("enrolled", "done"):
        return None
    if t["state"] != "awaiting_role":
        return (409, "servers.node_adopted", "This node was adopted: no role runs its machine")
    if body is None:  # bootstrap or applied before the takeover PUT
        return (409, "servers.node_adopted", "Enroll this machine (PUT) before asking for its configuration")
    obs = body.get("observed") or {}
    a = i["_adopted"]
    # FCP's takeoverMismatch: the same mode, the same management address, and
    # the same public IPv4 when the node was adopted with one.
    same_machine = ((obs.get("management") or {}).get("address") == a["managementAddress"]
                    and (not a["publicV4"] or (obs.get("publicIps") or {}).get("v4") == a["publicV4"]))
    # And the machine name the admin entered, case-insensitively (FCP #519).
    named = str(body.get("machineName") or "").lower() == str(a.get("machineName") or "").lower()
    if body.get("mode") != i["mode"]["slug"] or not same_machine or not named:
        return (409, "servers.takeover_mismatch",
                "This registration is not the machine the node was adopted with (mode or addresses differ)")
    return None


def _moved(was, now):
    """FCP's endpointMoved: the management address or public IPv4 differs (v6 aside)."""
    if not was:
        return False
    return ((was.get("management") or {}).get("address") != (now.get("management") or {}).get("address")
            or (was.get("publicIps") or {}).get("v4") != (now.get("publicIps") or {}).get("v4"))


def _pending(was, now):
    """The view's `pendingEndpoint`, as FCP's pendingEndpointView shapes it."""
    def side(o):
        m, ips = o.get("management") or {}, o.get("publicIps") or {}
        return {"managementAddress": m.get("address"), "managementPort": m.get("port"),
                "publicV4": ips.get("v4"), "publicV6": ips.get("v6")}
    return {**side(now), "current": side(was), "at": "2026-12-20T00:00:00.000Z"}


def _view(i, key):
    out = {k: v for k, v in i.items() if not k.startswith("_")}
    if out.get("takeover") and out["takeover"]["state"] == "none":
        out["takeover"] = None  # adopted, never handed over: FCP shows none
    if STATE.get("hide_takeover"):  # an FCP whose role view carries no takeover
        out.pop("takeover", None)
    if STATE["scenario"] != "old_fcp":
        out["firewall"] = _firewall(i, key)
        out.setdefault("pendingEndpoint", None)
    else:
        out.pop("pendingEndpoint", None)  # an FCP from before held moves were in the view
    return out


def _firewall_report(body):
    """The applied report's `firewall`: None when absent, else its ports; raises on a bad shape."""
    if "firewall" not in body:
        return None
    fw = body["firewall"]
    if not isinstance(fw, dict) or not isinstance(fw.get("ports"), list) or len(fw["ports"]) > 64:
        raise ValueError("firewall")
    ports = []
    for p in fw["ports"]:
        if not isinstance(p, dict) or p.get("protocol", "tcp") not in ("tcp", "udp"):
            raise ValueError("firewall.ports.protocol")
        port = p.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("firewall.ports.port")
        ports.append(f"{port}/{p.get('protocol', 'tcp')}")
    return ports


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("[mock-fcp] %s\n" % (fmt % args))

    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status, code, message, details=None):
        err = {"code": code, "message": message}
        if details is not None:
            err["details"] = details
        self._send(status, {"error": err})

    def _body(self):
        n = int(self.headers.get("content-length") or 0)
        return json.loads(self.rfile.read(n).decode() or "{}") if n else {}

    def _token(self):
        auth = self.headers.get("authorization") or ""
        if not auth.startswith("Bearer fsv1_"):
            return None, None
        token = auth[len("Bearer "):]
        reg = STATE["tokens"].get(token)
        # An unminted test token holds every scope (the fleet token and more).
        return token, (reg if reg else {"scopes": sorted(ALL_SCOPES), "boundary": None})

    def _auth(self, scopes):
        """401 without an fsv1_ bearer holding one of the scopes (FCP answers 401 for both)."""
        token, reg = self._token()
        if not token or not (set(reg["scopes"]) & set(scopes)):
            self._error(401, "auth.unauthenticated", "Authentication required")
            return False
        return True

    def _auth_by_name(self, slug, name):
        """The node role's routes: the verb's scopes, then the registration boundary."""
        kind = "GET" if self.command == "GET" else "WRITE"
        if not self._auth(BY_NAME_ACCEPTS[kind]):
            return False
        token, reg = self._token()
        STATE["last_token"] = token
        if set(reg["scopes"]) & BY_NAME_UNBOUNDED[kind]:
            return True
        b = reg.get("boundary") or {"backendSlugs": []}
        if slug not in b.get("backendSlugs", []) or (b.get("nodeNames") and name not in b["nodeNames"]):
            self._error(403, "servers.registration_boundary", "This token may not act for that node")
            return False
        return True

    def _record(self):
        STATE["requests"].append({"method": self.command, "path": self.path})

    # --- routes -------------------------------------------------------------------

    def do_GET(self):
        self._record()
        if self.path == "/__state":
            return self._send(200, STATE)
        if self.path == "/api/v1/admin/status":
            if not self._auth({"admin:status:read"}):
                return
            slugs = sorted({i["_slug"] for i in STATE["nodes"].values()})
            return self._send(200, {"users": {}, "backendDrift": 0, "backends": [{"slug": s, "healthy": True} for s in slugs]})
        m = BY_NAME.match(self.path)
        if m and not m.group("verb"):
            if not self._auth_by_name(m.group("slug"), m.group("name")):
                return
            i, key = _find(m.group("slug"), m.group("name"))
            if not i:
                return self._error(404, "not_found", "Not found")
            if STATE["scenario"] == "blocked_later":
                # FCP blocked the node while verifying the applied machine.
                i["registration"] = {**i["registration"], "state": "blocked", "code": "servers.node_offline"}
            return self._send(200, _view(i, key))
        self._error(404, "not_found", self.path)

    def do_PUT(self):
        self._record()
        m = BY_NAME.match(self.path)
        if not m or m.group("verb"):
            return self._error(404, "not_found", self.path)
        slug, name = m.group("slug"), m.group("name")
        if not self._auth_by_name(slug, name):
            return
        body = self._body()
        if STATE["scenario"] == "not_set_up":
            return self._error(409, "servers.panel_not_set_up", "Set up this panel in Servers first")
        if int(body.get("roleContractVersion") or 0) < 2:
            return self._error(409, "servers.contract_version", "This panel expects role contract v2")
        if body.get("mode") not in MODES:
            return self._error(409, "servers.mode_unknown", "This backend is not set up for that mode")
        if not NODE_NAME.match(name):
            return self._error(400, "validation", "name")
        obs = body.get("observed") or {}
        mgmt = obs.get("management") or {}
        if not mgmt.get("address") or not isinstance(mgmt.get("port"), int):
            return self._error(400, "validation", "observed.management")
        STATE["put_bodies"].append({"name": name, "machineName": body.get("machineName")})
        i, key = _find(slug, name)
        if i:
            refused = _takeover_refusal(i, body)
            if refused:
                return self._error(*refused)
            taking_over = bool(i.get("takeover") and i["takeover"]["state"] == "awaiting_role")
            if taking_over:
                i["takeover"]["state"] = "enrolled"
            if i["mode"]["slug"] != body.get("mode"):
                return self._error(409, "servers.mode_change_needs_admin", "A node keeps its mode")
            if i["retirement"]:
                return self._error(409, "servers.node_retiring", "This node is being retired")
            # FCP's enroll: a report at another address is HELD for an admin;
            # the rest is taken, the endpoint stays. Back at the old one, the
            # hold drops.
            if not taking_over and _moved(i.get("_observed"), obs):
                i["pendingEndpoint"] = _pending(i["_observed"], obs)
                obs = {**obs, "management": i["_observed"]["management"],
                       "publicIps": i["_observed"].get("publicIps") or {}}
            else:
                i["pendingEndpoint"] = None
            i["_observed"] = obs
            i["registration"]["generation"] += 1
        else:
            i = _intent(slug, name, body)
            STATE["nodes"][key] = i
        if STATE["scenario"] == "blocked":
            i["registration"] = {"state": "blocked", "code": "servers.origin_name_taken", "generation": 1}
        return self._send(200, _view(i, key))

    def do_DELETE(self):
        self._record()
        m = BY_NAME.match(self.path)
        if not m or m.group("verb"):
            return self._error(404, "not_found", self.path)
        slug, name = m.group("slug"), m.group("name")
        if not self._auth_by_name(slug, name):
            return
        i, key = _find(slug, name)
        if not i:
            return self._error(404, "not_found", "Not found")
        stage = "needs_admin" if STATE["scenario"] == "needs_admin" else "ready_to_wipe"
        i["retirement"] = {"stage": stage, "code": None}
        i["delivery"] = "retiring"
        return self._send(200, _view(i, key))

    def _hooks(self):
        """Test hooks; True when the request was one."""
        if self.path == "/__mint":
            body = self._body()
            token, scopes = body.get("token"), body.get("scopes")
            if not (isinstance(token, str) and token.startswith("fsv1_") and isinstance(scopes, list)):
                self._error(400, "validation", "__mint needs {token, scopes}")
                return True
            STATE["tokens"][token] = {"scopes": scopes, "boundary": body.get("boundary")}
            self._send(200, {"ok": True})
            return True
        if self.path == "/__renew":
            body = self._body()
            STATE["renew"] = {"mode": body.get("mode") or "young", "status": body.get("status"), "code": body.get("code")}
            self._send(200, {"ok": True})
            return True
        if self.path == "/__enroll_code":
            body = self._body()
            norm = _enroll_norm(body.get("code") or "")
            if not norm or body.get("mode") not in MODES or not body.get("slug") or not body.get("name"):
                self._error(400, "validation", "__enroll_code needs {code, slug, mode, name}")
                return True
            # Never derived from the code: a test looks for the code in what the
            # role wrote and printed, and must not find it through the token.
            token = body.get("token") or ("fsv1_enrolled_%d" % (len(STATE["enroll_codes"]) + 1))
            STATE["tokens"][token] = {
                "scopes": ["admin:edges:register"],
                "boundary": {"backendSlugs": [body["slug"]], "nodeNames": [body["name"]]},
            }
            given = {
                "fcp_api_url": body.get("fcpApiUrl") or "http://%s" % self.headers.get("host"),
                "fcp_api_token": token,
                "fcp_remnawave_panel_slug": body["slug"],
                "node_mode": body["mode"],
                "node_name": body["name"],
            }
            if body.get("acmeEmail"):
                given["remnawave_caddy_email"] = body["acmeEmail"]
            if body.get("publicAddress"):
                given["node_public_address"] = body["publicAddress"]
            given.update(body.get("extraVars") or {})
            STATE["enroll_codes"][norm] = {
                "state": body.get("state") or "waiting",
                "vars": given,
                "contractVersion": int(body.get("contractVersion") or 1),
            }
            self._send(200, {"ok": True})
            return True
        if self.path == "/__scenario":
            STATE["scenario"] = (self._body().get("name") or "plain")
            self._send(200, {"ok": True, "scenario": STATE["scenario"]})
            return True
        if self.path == "/__port_change":
            body = self._body()
            i, key = _find(body.get("slug"), body.get("name"))
            if not i:
                self._error(404, "not_found", "no such node")
                return True
            change = {
                "id": len(STATE["port_changes"]) + 1,
                "key": key,
                "port": int(body["port"]),
                "protocol": body.get("protocol") or "tcp",
                "state": "waiting",
            }
            STATE["port_changes"].append(change)
            self._send(200, change)
            return True
        if self.path == "/__settle":
            cid = int(self._body().get("id") or 0)
            for c in STATE["port_changes"]:
                if c["id"] == cid:
                    c["state"] = "settled"
                    node = STATE["nodes"][c["key"]]
                    if c["protocol"] == "tcp":
                        node["_serving"] = c["port"]
                    else:  # a UDP transport added beside the TCP one (Hysteria 2 beside REALITY)
                        node.setdefault("_serving_extra", []).append([c["port"], c["protocol"]])
                    self._send(200, c)
                    return True
            self._error(404, "not_found", "no such change")
            return True
        if self.path == "/__egress":
            body = self._body()
            STATE["egress"] = {"port": int(body.get("port") or 40000)} if body.get("enabled") else None
            self._send(200, {"ok": True, "egress": STATE["egress"]})
            return True
        if self.path == "/__dns_redirect":
            body = self._body()
            STATE["dns_redirect"] = {"port": body["port"]} if "port" in body else None
            self._send(200, {"ok": True, "dnsRedirect": STATE["dns_redirect"]})
            return True
        if self.path == "/__adopt":
            body = self._body()
            slug, name, mode = body.get("slug"), body.get("name"), body.get("mode")
            i = _intent(slug, name, {"mode": mode, "observed": None})
            i.update({
                "stage": "live", "delivery": "live", "machineRevision": 4, "appliedRevision": None,
                "node": {"uuid": "00000002-0000-4000-8000-000000000000", "port": int(body.get("port") or 2222)},
                # What the view says of the takeover: its state and what the
                # role's run must report (FCP's takeoverView).
                "takeover": {"state": body.get("takeover") or "none",
                             "managementAddress": body.get("managementAddress"),
                             "publicV4": body.get("publicV4")},
                "_adopted": {"publicV4": body.get("publicV4"), "managementAddress": body.get("managementAddress"),
                             "machineName": body.get("machineName")},
            })
            if _is_ws(mode):
                i["origin"] = {"hostname": body.get("originHostname"), "dns": "resolves"}
            STATE["nodes"][_key(slug, name)] = i
            self._send(200, _view(i, _key(slug, name)))
            return True
        if self.path == "/__secret":
            STATE["secret"] = self._body().get("value")
            self._send(200, {"ok": True})
            return True
        if self.path == "/__decide":
            body = self._body()
            i, _ = _find(body.get("slug"), body.get("name"))
            if not i or not i.get("pendingEndpoint"):
                return self._error(409, "servers.no_pending_endpoint", "No new address is waiting")
            p = i["pendingEndpoint"]
            if body.get("approve"):
                i["_observed"] = {**(i["_observed"] or {}),
                                  "management": {"address": p["managementAddress"], "port": p["managementPort"]},
                                  "publicIps": {k: v for k, v in (("v4", p["publicV4"]), ("v6", p["publicV6"])) if v}}
                i["machineRevision"] += 1  # FCP's movedEndpoint: a new machine revision
            i["pendingEndpoint"] = None
            return self._send(200, {"approved": bool(body.get("approve"))})
        if self.path == "/__takeover":
            body = self._body()
            i, _ = _find(body.get("slug"), body.get("name"))
            if not i or not i.get("takeover"):
                self._error(404, "not_found", "no such adopted node")
                return True
            i["takeover"]["state"] = body.get("state") or "awaiting_role"
            STATE["hide_takeover"] = bool(body.get("hideInView"))
            self._send(200, i["takeover"])
            return True
        if self.path == "/__rename":
            body = self._body()
            slug, old, new = body.get("slug"), body.get("from"), body.get("to")
            i, old_key = _find(slug, old)
            if not i:
                self._error(404, "not_found", "no such node")
                return True
            new_key = _key(slug, new)
            STATE["nodes"][new_key] = STATE["nodes"].pop(old_key)
            i["name"] = new
            for former, current in list(STATE["aliases"].items()):
                if current == old_key:
                    STATE["aliases"][former] = new_key
            STATE["aliases"][old_key] = new_key
            for c in STATE["port_changes"]:
                if c["key"] == old_key:
                    c["key"] = new_key
            # A token bounded to this backend alone gains the new name; one
            # spanning several backends keeps acting under the old name only.
            for reg in STATE["tokens"].values():
                b = reg.get("boundary") or {}
                if b.get("backendSlugs") == [slug] and old in (b.get("nodeNames") or []):
                    b["nodeNames"].append(new)
            self._send(200, {"ok": True})
            return True
        return False

    def _exchange(self):
        """POST /api/v1/node-enroll/exchange: public, the code is the credential."""
        STATE["enroll_exchanges"] += 1
        if STATE["scenario"] == "enroll_rate_limited":
            return self._error(429, "rate_limit.exceeded", "Too many requests", {"retryAfterMs": 1500000})
        if STATE["scenario"] == "enroll_unavailable":
            return self._error(503, "node_enroll.unavailable", "Enrollment codes are not set up")
        if STATE["scenario"] == "enroll_wrong_origin":
            # FCP's wrongOrigin (httpNodeEnroll.ts): a request that did not come
            # through the node API origin; the code is not looked at, so not used.
            return self._error(421, "node_enroll.wrong_origin",
                               "Use the node address this FCP shows: https://nodes.fcp.example")
        try:
            body = self._body()
        except ValueError:
            return self._error(400, "validation", "Not JSON")
        if not isinstance(body, dict) or not isinstance(body.get("code"), str):
            return self._error(400, "validation", "code is required")
        entry = STATE["enroll_codes"].get(_enroll_norm(body["code"]) or "")
        if not entry:
            return self._error(404, "node_enroll.unknown", "No such enrollment code")
        if entry["state"] == "used":
            return self._error(409, "node_enroll.used", "This enrollment code was used already")
        if entry["state"] == "expired":
            return self._error(410, "node_enroll.expired", "This enrollment code expired")
        entry["state"] = "used"
        data = json.dumps({"enrollContractVersion": entry["contractVersion"], "vars": entry["vars"]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("cache-control", "no-store")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self._record()
        if self._hooks():
            return
        if self.path == "/api/v1/node-enroll/exchange":
            return self._exchange()
        m = BY_NAME.match(self.path)
        if not m or not m.group("verb"):
            return self._error(404, "not_found", self.path)
        slug, name, verb = m.group("slug"), m.group("name"), m.group("verb")
        if not self._auth_by_name(slug, name):
            return
        i, key = _find(slug, name)
        if not i:
            return self._error(404, "not_found", "Not found")
        if verb == "token":
            r = STATE["renew"]
            if r["mode"] == "status":
                return self._error(int(r.get("status") or 500), r.get("code") or "server.error", "refused")
            if r["mode"] == "young":
                return self._send(200, {"renewed": False, "expiresAt": "2027-01-01T00:00:00.000Z"})
            old, reg = self._token()
            new = "fsv1_renewed_%d" % (len(STATE["renewals"]) + 1)
            STATE["tokens"][new] = dict(reg)
            STATE["renewals"].append({"from": old, "to": new})
            return self._send(200, {"renewed": True, "token": new, "expiresAt": "2028-01-01T00:00:00.000Z"})
        if verb in ("bootstrap", "applied"):
            refused = _takeover_refusal(i)
            if refused:
                return self._error(*refused)
        if verb == "bootstrap":
            if STATE["scenario"] == "unreachable_bootstrap":
                return self._error(502, "backend.panel_read_failed", "The panel could not be read")
            STATE["secrets_served"] += 1
            if i["stage"] == "registered":
                i["stage"] = "bootstrap_available"
            ingress = (
                {
                    "hostname": i["origin"]["hostname"],
                    "externalPort": 443,
                    # The mode's own route, then its encrypted twin's: FCP hands the
                    # twin's route out whenever the mode has a twin, from a node's
                    # first run (FCP docs/servers.md "A node serving the encrypted twin").
                    "routes": [{"path": "/ws", "port": 8443}, {"path": "/wse", "port": 8444}],
                }
                if _is_ws(i["mode"]["slug"])
                else None
            )
            answer = {
                "machineRevision": i["machineRevision"],
                "secretKey": STATE.get("secret") or SECRET,
                "node": {"port": i["node"]["port"], "name": i["name"], "mode": i["mode"]},
                "ingress": ingress,
                "origin": i["origin"],
            }
            if STATE["scenario"] != "old_fcp":
                answer["firewall"] = _firewall(i, key)
                answer["dnsRedirect"] = STATE["dns_redirect"]
            if STATE["egress"] and i["mode"]["slug"].startswith("freedom-"):
                answer["egress"] = {"warp": {"port": STATE["egress"]["port"]}}
            return self._send(200, answer)
        if verb == "applied":
            body = self._body()
            try:
                reported = _firewall_report(body)
                egress_warp = _egress_report(body)
                router_free = _router_report(body)
                node_resolver = _resolver_report(body)
                dns_redirect = _dns_redirect_report(body)
            except ValueError as e:
                return self._error(400, "validation", f"The applied report is not usable: {e}")
            if i["retirement"]:
                return self._error(409, "servers.node_retiring", "This node is being retired")
            rev = int(body.get("appliedRevision") or 0)
            if STATE["scenario"] == "stale_revision" or rev < i["machineRevision"]:
                return self._error(409, "servers.revision_stale", "Run the role again")
            if rev > i["machineRevision"]:
                return self._error(409, "servers.revision_unknown", "Never served")
            if body.get("nodeStarted") is not True:
                return self._error(400, "validation", "nodeStarted")
            STATE["applied_reports"].append(
                {"name": i["name"], "firewall": reported, "egressWarp": egress_warp, "routerPortsFree": router_free,
                 "nodeResolver": node_resolver, "dnsRedirect": dns_redirect}
            )
            # The firewall report holds whatever the revision (a re-report too).
            for c in STATE["port_changes"]:
                if c["key"] == key and c["state"] == "waiting" and reported is not None and f"{c['port']}/{c['protocol']}" in reported:
                    c["state"] = "confirmed"
                    STATE["confirmations"].append({"id": c["id"], "name": i["name"], "port": c["port"], "protocol": c["protocol"]})
            i["appliedRevision"] = rev
            if i.get("takeover") and i["takeover"]["state"] == "enrolled":
                i["takeover"]["state"] = "done"  # the first applied report completes the takeover
            if i["stage"] in ("registered", "bootstrap_available"):
                i["stage"] = "machine_applied"
            if i["stage"] == "machine_applied" and STATE["scenario"] != "not_ready":
                i["stage"] = "machine_ready"
            return self._send(200, _view(i, key))
        if verb == "wiped":
            r = i["retirement"]
            if not r:
                return self._error(409, "servers.not_retiring", "This node is not being retired")
            if r["stage"] not in ("ready_to_wipe", "wiped", "retired"):
                return self._error(409, "servers.retirement_stage", "Not ready to wipe")
            r["stage"] = "retired"
            i["registration"]["state"] = "retired"
            return self._send(200, {"stage": "retired"})
        self._error(404, "not_found", self.path)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8811
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
