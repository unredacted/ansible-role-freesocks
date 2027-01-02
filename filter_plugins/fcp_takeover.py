"""Filters for taking over a machine an earlier setup runs a node on (tasks/takeover/).

  fcp_takeover_nodes(inspects, install_dir, image_regex, container_name)
      The Remnawave node containers among docker_container_info results, as
      {id, name, image, running, project, working_dir, config_files,
       node_port, role_layout}: never a secret. A node container is one whose
      image matches image_regex or whose name is container_name. role_layout:
      the role's own compose project (its working directory is install_dir
      and its project the name compose gives that directory), which the role's `docker compose up` recreates in place; any other node
      container is in the way of the role's and is removed.
  fcp_takeover_secret(inspects, image_regex, container_name)
      The panel's node secret the node runs with: SECRET_KEY of the RUNNING
      node container (only when exactly one runs), surrounding quotes taken
      off (compose's list syntax keeps them literally), or "".
  fcp_front_hostname(text, kind)
      The origin hostname a front server's configuration serves: nginx (the
      role's configuration: its server_name) or caddy (the Caddyfile's first
      site address), or "" when there is none or more than one.
  fcp_compose_lines(text)
      A compose file's lines, stripped, blank lines and comments dropped, every
      line that names SECRET_KEY cut after the name and every long base64 run
      masked, so two files compare (whatever their indentation or YAML form)
      and a report never carries the secret.
  fcp_compose_text_lines(text)
      The same file line for line as written (comments, blank lines and
      indentation kept, trailing spaces marked), masked the same way: what a
      rewrite of the file changes even when docker compose sees no change.
  fcp_compose_digest(text)
      A SHA-256 of what docker compose reads from the file: its lines with
      trailing spaces, blank lines and whole-line comments dropped,
      indentation and the secret KEPT. Two files with the same digest differ
      only in comments or spacing, so the container need not be recreated;
      a new secret changes it. Holds the secret while it runs: use it no_log.
  fcp_default_route_devs(ipv4_routes, ipv6_routes)
      The interfaces of the default routes, from /proc/net/route and
      /proc/net/ipv6_route (what setup/sysctl.yml asks `ip route` for).
"""

import hashlib
import os
import re

_SITE = re.compile(r"^(?:https://)?([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})(?::[0-9]+)?\s*[,{]")
_SERVER_NAME = re.compile(r"^\s*server_name\s+([^;]+);")
# Any line that names the secret, in any YAML form (`- SECRET_KEY=…`,
# `- "SECRET_KEY=…"`, `SECRET_KEY: …`, `environment: {SECRET_KEY: …}`): kept
# only up to the name. Any long base64 run (a secret on a line of its own, a
# folded value) is masked too.
_SECRET = re.compile(r"SECRET_KEY.*$", re.IGNORECASE)
_LONG_TOKEN = re.compile(r"[A-Za-z0-9+/=_-]{64,}")


def _container(item):
    """A docker_container_info result (or its `container`), or None."""
    if not isinstance(item, dict):
        return None
    c = item.get("container", item)
    return c if isinstance(c, dict) and c.get("Id") else None


def _env(c):
    out = {}
    for pair in (c.get("Config") or {}).get("Env") or []:
        key, _, value = str(pair).partition("=")
        out[key] = value
    return out


def _is_node(c, image_regex, container_name):
    name = str(c.get("Name") or "").lstrip("/")
    image = str((c.get("Config") or {}).get("Image") or "")
    return name == container_name or re.search(image_regex, image) is not None


def _norm(path):
    return os.path.normpath(path) if path else ""


def _unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _project_name(install_dir):
    """The project name `docker compose` gives the role's file: its directory's
    name, lowercased, every character but a-z, 0-9, - and _ dropped."""
    name = re.sub(r"[^a-z0-9_-]", "", os.path.basename(_norm(install_dir)).lower())
    return re.sub(r"^[^a-z0-9]+", "", name)


def fcp_takeover_nodes(inspects, install_dir, image_regex, container_name="remnanode"):
    nodes = []
    for item in inspects or []:
        c = _container(item)
        if c is None or not _is_node(c, image_regex, container_name):
            continue
        labels = (c.get("Config") or {}).get("Labels") or {}
        env = _env(c)
        port = _unquote(env.get("NODE_PORT") or env.get("APP_PORT") or "")
        working_dir = labels.get("com.docker.compose.project.working_dir", "")
        nodes.append({
            "id": c["Id"][:12],
            "name": str(c.get("Name") or "").lstrip("/"),
            "image": str((c.get("Config") or {}).get("Image") or ""),
            "running": bool((c.get("State") or {}).get("Running")),
            "project": labels.get("com.docker.compose.project", ""),
            "working_dir": working_dir,
            "config_files": [f for f in labels.get("com.docker.compose.project.config_files", "").split(",") if f],
            "node_port": int(port) if port.isdigit() else None,
            # The role's own project: started from the install directory AND
            # under the name compose gives it there (`-p` or a top-level
            # `name:` makes another project, which compose up would not adopt).
            "role_layout": (bool(working_dir) and _norm(working_dir) == _norm(install_dir)
                            and labels.get("com.docker.compose.project", "") == _project_name(install_dir)),
        })
    return nodes


def fcp_takeover_secret(inspects, image_regex, container_name="remnanode"):
    running = []
    for item in inspects or []:
        c = _container(item)
        if c is not None and _is_node(c, image_regex, container_name) and (c.get("State") or {}).get("Running"):
            running.append(c)
    if len(running) != 1:
        return ""
    return _unquote(_env(running[0]).get("SECRET_KEY", ""))


def fcp_front_hostname(text, kind):
    if not text:
        return ""
    names = set()
    for line in str(text).splitlines():
        if kind == "nginx":
            m = _SERVER_NAME.match(line)
            if m:
                names.update(n for n in m.group(1).split() if n not in ("_", "localhost"))
        elif kind == "caddy":
            m = _SITE.match(line)
            if m:
                names.add(m.group(1))
    return names.pop() if len(names) == 1 else ""


def fcp_compose_lines(text):
    out = []
    for line in str(text or "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        line = _SECRET.sub("SECRET_KEY=<node secret>", line.strip())
        out.append(_LONG_TOKEN.sub("<masked>", line))
    return out


HAND_OVER = ('open the node in FCP (Admin -> Servers), press "Hand this node to the node role", '
             'then run again')


def fcp_takeover_problems(f):
    """What stops a takeover, one sentence each ([] = nothing): the real run
    fails closed on the first of them, the preview lists them all.

    f: operation_mode, takeover, role_machine, given_name, given_mode,
       persisted {node_name, node_mode, ...}, docker {readable, socket, error},
       nodes, front_running, front_server, front_role_config, front_hostname,
       fcp {checked, status, code, message, view} (checked false: FCP was not
       asked yet), origin_hostname (FCP's: the view's, or the bootstrap
       answer's once there is one; "" for a node with no ingress),
       front_node (FCP's answer says the node has an ingress; None: unknown),
       observed {management, public_v4} (what the enrollment would report,
       compared with what FCP's view says it takes the node over from).
    """
    out = []
    docker = f.get("docker") or {}
    if not f.get("role_machine") and docker.get("socket") and not docker.get("readable"):
        out.append("Docker runs here but the role cannot list its containers (%s), so it cannot tell "
                   "whether a node already runs: install python3-docker (or python3-requests) and run again."
                   % (docker.get("error") or "no answer"))
    if not f.get("takeover"):
        return out

    nodes = f.get("nodes") or []
    persisted = f.get("persisted") or {}
    enrolled = bool(persisted.get("node_mode"))  # FCP accepted this machine's enrollment once
    where = ", ".join("%s (%s, %s)" % (n["name"], n["image"], n["working_dir"] or "no compose project")
                      for n in nodes) or "a compose file or purpose an earlier release left"
    if f.get("operation_mode") != "deploy":
        out.append("This machine runs a Remnawave node the role did not set up (%s): take it over with "
                   "operation_mode=deploy first." % where)
    if not enrolled and not f.get("given_name"):
        out.append("This machine runs a Remnawave node the role did not set up (%s): pass "
                   "-e node_name=<the node's name in FCP> (the adopted node's name, never a new one)." % where)
    if not enrolled and not f.get("given_mode"):
        out.append("Pass -e node_mode=<the adopted node's mode in FCP> for the takeover.")
    if not enrolled and not f.get("machine_name"):
        out.append("node_machine_name is empty: FCP takes a node over only from the machine name the admin "
                   "entered when handing it over. Pass -e node_machine_name=<that name> (the node page's "
                   "command carries it).")
    running = [n for n in nodes if n.get("running")]
    if len(running) > 1:
        out.append("More than one node container runs here (%s): stop the ones that are not the adopted "
                   "node first." % ", ".join(n["name"] for n in running))

    front = f.get("front_running") or "none"
    if front == "both":
        out.append("nginx and Caddy both run here: stop the one that does not serve this node first.")
    elif front in ("nginx", "caddy") and front != f.get("front_server"):
        out.append("%s serves this node and remnawave_front_server is %s: a takeover keeps the front server "
                   "that runs. Pass -e remnawave_front_server=%s (move it later, once the node is the role's)."
                   % (front, f.get("front_server"), front))
    elif front == "nginx" and not f.get("front_role_config"):
        out.append("nginx serves this node from a configuration the role did not write (no %s): the role "
                   "would replace it and take a new certificate. Move it to the role's layout first "
                   "(the role's tasks/setup/nginx.yml)." % (f.get("nginx_conf") or "role configuration"))

    fcp = f.get("fcp") or {}
    view = fcp.get("view")
    if fcp.get("checked"):
        name = f.get("given_name") or persisted.get("node_name") or "?"
        if fcp.get("status") == 404:
            out.append('FCP knows no node named "%s" on this backend: a takeover enrolls under the adopted '
                       "node's own name. Check -e node_name (Admin -> Servers)." % name)
        elif fcp.get("status") != 200:
            out.append("FCP did not answer the view of %s: %s %s" % (
                name, fcp.get("code") or "HTTP %s" % fcp.get("status"), fcp.get("message") or ""))
        elif isinstance(view, dict):
            mode = ((view.get("mode") or {}).get("slug")) or ""
            given_mode = f.get("given_mode") or persisted.get("node_mode")
            if given_mode and mode and mode != given_mode:
                out.append('FCP has "%s" serving %s, not %s: pass -e node_mode=%s.' % (name, mode, given_mode, mode))
            if "takeover" not in view and not enrolled:
                out.append('This FCP does not hand adopted nodes to the node role (its view of "%s" carries '
                           "no takeover): it would refuse the enrollment (servers.node_adopted). Update FCP "
                           "first." % name)
            if "takeover" in view and not enrolled:
                t = view.get("takeover") or {}
                if t.get("state") not in ("awaiting_role", "enrolled", "done"):
                    out.append('FCP has not handed "%s" to the node role: %s.' % (name, HAND_OVER))
                # What FCP compares the enrollment against, character for
                # character (its takeoverMismatch); a null publicV4 is not compared.
                obs = f.get("observed") or {}
                theirs = str(t.get("machineName") or "")
                if (t.get("state") == "awaiting_role" and theirs and f.get("machine_name")
                        and theirs.lower() != str(f["machine_name"]).lower()):
                    out.append("FCP takes the node over only from the machine named %s, and this run would "
                               "send %s (servers.takeover_mismatch): set node_machine_name=%s."
                               % (theirs, f["machine_name"], theirs))
                if t.get("state") == "awaiting_role" and obs:
                    for key, ours, var in (("managementAddress", obs.get("management"), "node_management_address"),
                                           ("publicV4", obs.get("public_v4"), "node_public_address")):
                        if t.get(key) and ours != t[key]:
                            out.append("FCP takes the node over only from %s, and this run would report %s "
                                       "(servers.takeover_mismatch): set %s=%s." % (t[key], ours or "none", var, t[key]))
    origin = f.get("origin_hostname") or ""
    front_node = f.get("front_node")
    if front_node is None and fcp.get("checked"):
        front_node = bool(origin)
    if front_node and front in ("nginx", "caddy"):
        have = f.get("front_hostname") or ""
        if not have:
            out.append("%s serves this node, and the role cannot read which name it serves: it would "
                       "not know whether its certificate stays." % front)
        elif origin and have != origin:
            out.append("%s serves %s and FCP's origin name is %s: a takeover keeps the name and its "
                       "certificate. Fix the node's origin name in FCP first." % (front, have, origin))
    if front_node is False and front in ("nginx", "caddy", "both"):
        out.append("A front server (%s) runs here and this node's mode has none: the role would take it "
                   "down. Stop it first if nothing needs it." % front)
    return out


BASE_PACKAGES = ["wget", "gpg", "apt-transport-https", "expect"]
DOCKER_PACKAGES = ["docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin",
                   "docker-compose-plugin", "python3-docker"]


def _running(services, name):
    return (services.get(name) or {}).get("state") == "running"


def fcp_takeover_report(r):
    """The preview's report (takeover/preview.yml): one line each, by section."""
    lines = []
    add = lines.append
    fcp = r.get("fcp") or {}
    view = fcp.get("view") if isinstance(fcp.get("view"), dict) else None
    services = r.get("services") or {}
    packages = set(r.get("packages") or [])
    files = r.get("files") or {}
    st = r.get("settings") or {}
    front = r.get("front") or {}
    mode = r.get("mode") or ((view or {}).get("mode") or {}).get("slug") or ""
    origin = ((view or {}).get("origin") or {}).get("hostname") or ""

    add("PREVIEW of the first deploy of %s (%s): nothing was changed, FCP was only read."
        % (r.get("name") or "<no name>", mode or "<no mode>"))
    if r.get("role_machine"):
        add("Machine: the role has run here before (.applied_revision): an ordinary deploy, no takeover.")
    elif r.get("takeover"):
        add("Machine: runs a Remnawave node the role did not set up: the run TAKES IT OVER under the "
            "adopted node's name.")
    else:
        add("Machine: no node runs here: a fresh deploy.")
    docker = r.get("docker") or {}
    if not docker.get("readable"):
        add("Docker: not readable (%s)." % (docker.get("error") or "not installed"))

    # --- FCP
    if not fcp.get("checked"):
        add("FCP: not asked (no node name).")
    elif view is None:
        add("FCP: no view of the node (%s %s)." % (fcp.get("code") or "HTTP %s" % fcp.get("status"),
                                                  fcp.get("message") or ""))
    else:
        add("FCP: %s serves %s, stage %s, node port %s%s." % (
            view.get("name"), (view.get("mode") or {}).get("slug"), view.get("stage"),
            (view.get("node") or {}).get("port"), ", origin name " + origin if origin else ""))
        if "takeover" not in view:
            add("FCP: its view does not say whether the node was handed to the node role; the real run "
                "finds out at enrollment (servers.node_adopted until it is).")
        elif not view.get("takeover"):
            if r.get("takeover"):
                add('FCP: NOT handed to the node role (press "Hand this node to the node role").')
        else:
            t = view["takeover"]
            add("FCP: takeover %s." % t.get("state"))
    obs = r.get("observed") or {}
    add("Enrollment would report: management address %s, public IPv4 %s%s." % (
        obs.get("management") or "?", obs.get("public_v4") or "?",
        ", IPv6 " + obs["public_v6"] if obs.get("public_v6") else ""))
    t = (view or {}).get("takeover") or {}
    for key, ours, var in (("managementAddress", obs.get("management"), "node_management_address"),
                           ("publicV4", obs.get("public_v4"), "node_public_address")):
        if t.get(key) and ours and t[key] != ours:
            add("  FCP has %s for this node, the run would report %s: FCP refuses it "
                "(servers.takeover_mismatch); set %s=%s." % (t[key], ours, var, t[key]))

    # --- the node container
    nodes = r.get("nodes") or []
    for n in nodes:
        what = ("left to the role's compose, recreated once only if what docker compose reads from its file changes" if n.get("role_layout")
                else "STOPPED AND REMOVED for the role's container (not the role's compose project)")
        add("Node container %s: %s, %s, port %s, from %s: %s." % (
            n["name"], n["image"], "running" if n.get("running") else "stopped", n.get("node_port"),
            n.get("working_dir") or "no compose project", what))
        for cf in n.get("config_files") or []:
            if not n.get("role_layout") and not cf.startswith(r.get("install_dir", "") + "/"):
                add("  its compose file %s is set aside as %s.pre-takeover." % (cf, cf))
    c = dict(r.get("compose") or {})
    now, new = c.get("now") or [], c.get("new") or []
    c["removed"] = [x for x in now if x not in new]
    c["added"] = [x for x in new if x not in now]
    target = "%s/docker-compose.yml" % r.get("install_dir")
    if not c.get("exists"):
        add("Compose: %s is written (no compose file the node runs from could be read), node port %s, "
            "image %s." % (target, c.get("port"), r.get("image")))
    elif not c.get("removed") and not c.get("added"):
        text_now, text_new = c.get("text_now") or [], c.get("text_new") or []
        if text_now == text_new:
            add("Compose: %s is the role's already: unchanged (node port %s)." % (target, c.get("port")))
        else:
            add("Compose: %s is REWRITTEN, comments or spacing only (node port %s): docker compose sees no "
                "change, so the container is left running. Lines that change (secret masked):" % (
                    target, c.get("port")))
            lines.extend("  - " + x for x in text_now if x not in text_new)
            lines.extend("  + " + x for x in text_new if x not in text_now)
    else:
        add("Compose: %s is written%s, node port %s; lines that change (secret masked):" % (
            target, " (now %s)" % c.get("path") if c.get("path") != target else "", c.get("port")))
        lines.extend("  - " + x.strip() for x in c.get("removed") or [])
        lines.extend("  + " + x.strip() for x in c.get("added") or [])
    if nodes or c.get("exists"):
        add("Node secret: the one the node runs with stays when FCP's answer is for the same panel and it "
            "has %s+ days left; otherwise FCP's (decided during the run)." % st.get("secret_days", 30))
        changes = bool(c.get("removed") or c.get("added")) or any(not n.get("role_layout") for n in nodes)
        add("Container: %s." % ("recreated once (open sessions drop once)" if changes
                                else "left running (nothing in its configuration changes), unless the run "
                                     "replaces the node secret (above), which recreates it once"))

    if st.get("xray"):
        add("Xray: the role's own %s is downloaded, checked against its pinned SHA-256 and mounted over the "
            "image's, from %s (remnawave_node_xray_version)." % (st.get("xray"), st.get("xray_dir")))

    # --- firewall
    backend = r.get("firewall_backend") or "auto"
    if backend == "auto":
        backend = ("firewalld" if _running(services, "firewalld.service")
                   else "ufw" if r.get("ufw_enabled")
                   else "nftables" if _running(services, "nftables.service") else "none")
    ports = [("%s/%s" % (p.get("port"), p.get("protocol", "tcp"))) for p in ((view or {}).get("firewall") or {}).get("ports", [])]
    obj = {"ufw": "/etc/ufw/applications.d/freesocks-fcp", "firewalld": "/etc/firewalld/services/freesocks-fcp.xml",
           "nftables": st.get("nftables_file")}.get(backend)
    wired = r.get("nft_wired") or {}
    if backend == "nftables" and not wired.get("tcp"):
        add("Firewall (nftables): the role writes its set file %s, but the ruleset does not accept the set "
            "(no `tcp dport @freesocks_fcp accept` in /etc/nftables.conf or /etc/nftables.d): %s." % (
                obj, "the real run stops there" if r.get("firewall_backend") == "nftables"
                else "nothing is let in and no port is reported, so a port change waits on this node"))
    elif backend == "none":
        add("Firewall: none found: the role writes no rule; FCP's ports (%s) are reported only as far as "
            "fcp_firewall_assume_open vouches." % (", ".join(ports) or "none listed"))
    else:
        add("Firewall (%s): the role's own object %s %s, letting in %s; nothing of yours is touched." % (
            backend, obj, "is updated" if files.get(obj) else "is CREATED", ", ".join(ports) or "what FCP lists"))

    # --- front server
    front_node = bool(origin)
    running = front.get("running")
    if front_node:
        drop = r.get("nginx_dropin") or {}
        restart = running == "nginx" and drop.get("checked") and not (drop.get("exists") and drop.get("same"))
        if running in ("nginx", "caddy"):
            add("Front server: %s runs and is KEPT (%s), serving %s; its configuration is rendered from FCP's "
                "routes (%s) and its certificate %s." % (
                    running, "the role's configuration" if front.get("role_config") else "NOT the role's configuration",
                    front.get("hostname") or "?",
                    ("nginx RESTARTS once, so its open sessions drop once: the role's unit drop-in "
                     "/etc/systemd/system/nginx.service.d/freesocks.conf is %s" % (
                         "written" if not drop.get("exists") else "changed"))
                    if restart else "a reload at most, no session drop",
                    "is kept (same name)" if front.get("certificate") and front.get("hostname") == origin
                    else "is taken anew (none found for %s)" % origin))
        else:
            add("Front server: none runs: %s is installed and takes a certificate for %s." % (
                front.get("server"), origin))
        if st.get("front_tuning") and front.get("server") == "nginx":
            add("Front kernel limits: %s %s." % (st.get("front_sysctl_file"),
                                                 "is rewritten if it differs" if files.get(st.get("front_sysctl_file"))
                                                 else "is WRITTEN (raise only)"))
    elif running in ("nginx", "caddy", "both"):
        add("Front server: %s runs but this mode has none: the run would take it down." % running)
    other = "caddy" if (front_node and front.get("server") == "nginx") else "nginx" if front_node else None
    for name in ([other] if other else ["caddy", "nginx"]):
        if name in packages and running != name:
            add("Front server: %s is installed and not serving: the run %s." % (
                name, "removes it (remnawave_caddy_purge)" if name == "caddy" else "stops and masks it"))

    # --- kernel
    sy = r.get("sysctl") or {}
    k = []
    if st.get("quic_buffers"):
        for key in ("rmem_max", "wmem_max"):
            now = sy.get(key) or ""
            if not now.isdigit() or int(now) < int(st.get("quic_bytes") or 0):
                k.append("%s %s -> %s" % (key, now or "?", st.get("quic_bytes")))
    if st.get("udp_buffers"):
        now = sy.get("rmem_default") or ""
        if not now.isdigit() or int(now) < int(st.get("udp_bytes") or 0):
            k.append("rmem_default %s -> %s" % (now or "?", st.get("udp_bytes")))
    if st.get("bbr"):
        if sy.get("tcp_congestion_control") != "bbr":
            k.append("tcp_congestion_control %s -> bbr" % (sy.get("tcp_congestion_control") or "?"))
        if sy.get("default_qdisc") != "fq":
            k.append("default_qdisc %s -> fq (and fq on the default routes' interfaces)" % (sy.get("default_qdisc") or "?"))
    if st.get("tw_reuse") and sy.get("tcp_tw_reuse") != "1":
        k.append("tcp_tw_reuse %s -> 1" % (sy.get("tcp_tw_reuse") or "?"))
    if st.get("syn_retries") and sy.get("tcp_syn_retries") != str(st.get("syn_retries")):
        k.append("tcp_syn_retries %s -> %s" % (sy.get("tcp_syn_retries") or "?", st.get("syn_retries")))
    add("Kernel: %s." % ("; ".join(k) if k else "already runs as the role sets it"))
    # The drop-in the run writes: the same settings, so the kernel keeps them
    # at the next boot (setup/sysctl.yml "Work out the settings").
    want = {}
    if st.get("quic_buffers"):
        for key in ("rmem_max", "wmem_max"):
            now = sy.get(key) or ""
            want["net.core." + key] = str(max(int(now) if now.isdigit() else 0, int(st.get("quic_bytes") or 0)))
    if st.get("udp_buffers"):
        now = sy.get("rmem_default") or ""
        want["net.core.rmem_default"] = str(max(int(now) if now.isdigit() else 0, int(st.get("udp_bytes") or 0)))
    if st.get("bbr"):
        want.update({"net.core.default_qdisc": "fq", "net.ipv4.tcp_congestion_control": "bbr"})
    if st.get("tw_reuse"):
        want["net.ipv4.tcp_tw_reuse"] = "1"
    if st.get("syn_retries"):
        want["net.ipv4.tcp_syn_retries"] = str(st.get("syn_retries"))
    dropin = r.get("sysctl_dropin")
    has = dict(re.findall(r"(?m)^(net[.][a-z0-9_.]+) = (\S+) *$", dropin or ""))
    if not want:
        add("Kernel drop-in %s: %s." % (st.get("sysctl_file"), "REMOVED (nothing to set)" if dropin is not None
                                        else "none, and none is written"))
    elif dropin is None:
        add("Kernel drop-in %s: WRITTEN (%s), so these hold after a reboot." % (
            st.get("sysctl_file"), ", ".join("%s = %s" % kv for kv in sorted(want.items()))))
    elif has != want:
        add("Kernel drop-in %s: REWRITTEN, so these hold after a reboot: %s." % (st.get("sysctl_file"), "; ".join(
            ["adds %s = %s" % (key, v) for key, v in sorted(want.items()) if has.get(key) != v]
            + ["drops %s" % key for key in sorted(has) if key not in want])))
    else:
        add("Kernel drop-in %s: the role's already." % st.get("sysctl_file"))
    if st.get("bbr"):
        if not files.get(st.get("modules_file")):
            add("Kernel: tcp_bbr is loaded at boot from %s (WRITTEN)." % st.get("modules_file"))
        # Every default route's interface, recorded or not: the run reads each
        # one's qdisc now (setup/sysctl.yml), and one an earlier run gave fq
        # may run fq_codel again after a network change.
        given = set(r.get("qdisc_record_devs") or [])
        devs = ["%s%s" % (d, " (given fq by an earlier run)" if d in given else "")
                for d in (r.get("default_route_devs") or [])]
        if devs:
            add("Kernel: %s (the default routes) get the fq qdisc if they run pfifo_fast, fq_codel or pfifo "
                "(a preview cannot read a qdisc): its queued packets drop once, connections stay up." % (
                    ", ".join(devs)))

    # setup/router_ports.yml: every run, whatever the node serves.
    rp = st.get("router_ports") or []
    if len(rp) == 2:
        add("FCP's router ports %d-%d: held back from outgoing connections (%s, WRITTEN if it differs), "
            "and the ones nothing listens on reported to FCP." % (rp[0], rp[1], st.get("router_sysctl_file")))

    # --- packages
    missing = [p for p in BASE_PACKAGES if p not in packages]
    # setup/docker.yml installs Docker's own packages (and repository) unless
    # `docker compose version` works: the docker CLI AND its Compose v2 plugin.
    bins = r.get("docker_bins") or {}
    has_docker = any(v for k, v in bins.items() if k.endswith("/bin/docker"))
    has_compose = any(v for k, v in bins.items() if k.endswith("/docker-compose"))
    if not (has_docker and has_compose):
        missing += DOCKER_PACKAGES + ["(and Docker's apt repository: no docker CLI with its Compose v2 plugin here)"]
    if front_node and running not in ("nginx", "caddy"):
        missing += ["nginx", "nginx-module-acme"] if front.get("server") == "nginx" else ["caddy"]
    add("Packages: %s." % ("would install " + ", ".join(missing) if missing else "nothing to install"))

    # --- WARP
    warp_in = st.get("warp_package") in packages
    warp_up = _running(services, "warp-svc.service")
    if mode.startswith("freedom-") and st.get("warp") != "off":
        add("WARP egress: decided by FCP's bootstrap answer (egress.warp), which a preview does not ask "
            "for: where FCP asks, %s; where not, %s." % (
                "the client is configured (installed%s)" % (", running" if warp_up else "") if warp_in
                else "%s is INSTALLED from Cloudflare's repository and registered, its port held back "
                     "from outgoing connections" % st.get("warp_package"),
                "an earlier proxy is taken down" if warp_in else "nothing"))
    else:
        add("WARP egress: %s." % ("taken down (stopped, disabled, masked)" if warp_in else "not used"))

    # --- the DNS redirect (setup/dns_redirect.yml)
    add("DNS redirect: decided by FCP's bootstrap answer (dnsRedirect), which a preview does not ask for: "
        "where FCP asks, public UDP 53 goes to the port it names (the role's own nftables table, the "
        "connection-tracking limit raised) unless another program holds it; where not, nothing.")

    problems = r.get("problems") or []
    if problems:
        add("WOULD STOP: %d problem(s):" % len(problems))
        lines.extend("  ! " + p for p in problems)
    else:
        add("Nothing stops the real run: run the same command without freesocks_takeover_preview.")
    return lines


def fcp_compose_text_lines(text):
    out = []
    for line in str(text or "").splitlines():
        masked = _LONG_TOKEN.sub("<masked>", _SECRET.sub("SECRET_KEY=<node secret>", line.rstrip()))
        out.append(masked + (" <trailing spaces>" if line != line.rstrip() else ""))
    return out


def fcp_compose_digest(text):
    kept = [line.rstrip() for line in str(text or "").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    return hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest()


def fcp_default_route_devs(ipv4_routes, ipv6_routes):
    devs = []
    for line in str(ipv4_routes or "").splitlines()[1:]:
        f = line.split()
        if len(f) >= 8 and f[1] == "00000000" and f[7] == "00000000":
            devs.append(f[0])
    for line in str(ipv6_routes or "").splitlines():
        f = line.split()
        if len(f) >= 10 and f[0] == "0" * 32 and f[1] == "00" and f[-1] != "lo":
            devs.append(f[-1])
    return sorted(set(devs))


class FilterModule(object):
    def filters(self):
        return {
            "fcp_takeover_nodes": fcp_takeover_nodes,
            "fcp_takeover_secret": fcp_takeover_secret,
            "fcp_front_hostname": fcp_front_hostname,
            "fcp_compose_lines": fcp_compose_lines,
            "fcp_compose_text_lines": fcp_compose_text_lines,
            "fcp_compose_digest": fcp_compose_digest,
            "fcp_default_route_devs": fcp_default_route_devs,
            "fcp_takeover_problems": fcp_takeover_problems,
            "fcp_takeover_report": fcp_takeover_report,
        }
