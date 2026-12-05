#!/usr/bin/env python3
"""A mock Docker Engine API for the role's offline tests (tests/test_image_pull.yml,
tests/test_takeover.yml, tests/test_takeover_preview.yml).

Implements only what the role calls through community.docker: the image pull
(tasks/setup/image_pull.yml: docker_image_info; docker_image pull, tag and
absent) and the takeover of a machine an earlier setup runs a node on
(tasks/takeover/inspect.yml: docker_host_info, docker_container_info;
tasks/setup/takeover_migrate.yml: docker_container absent), answering the way
dockerd does:

  GET    /_ping, /version                   the client's handshake
  GET    /images/json                       the image list (the module filters by tag)
  GET    /images/{name}/json                inspect (404 when absent)
  POST   /images/create?fromImage=&tag=     a pull, answered from the scenario
  POST   /images/{name}/tag?repo=&tag=      tag (the tag moves off any other image)
  DELETE /images/{name}                     untag (the image goes with its last tag)
  GET    /info                              docker_host_info's host part
  GET    /containers/json                   the container list (all=1: stopped ones too)
  GET    /containers/{id or name}/json      inspect (404 when absent)
  POST   /containers/{id}/stop              stop (recorded)
  DELETE /containers/{id}                   remove (recorded; force=1 stops it first)
  GET    /__state                           test hook: the images, every pull, the
                                            containers and every container write
  POST   /__scenario {...}                  test hook: start over with this scenario
  POST   /__container {...}                 test hook: a container appears (as
                                            `docker compose up` would make it)

Every pull is recorded: the reference, where it went (hub, mirror or other),
the user its X-Registry-Auth carried and whether its token was the right one
(the token itself is not kept), the lines of the hosts file that named
registry-1.docker.io or auth.docker.io at that moment, whether they pinned
registry-1.docker.io to IPv4, and what it answered.

Scenario:
  images         ["remnawave/node:3.4.2"]   tags there before the run
  hub            ["429", "429", "ok"]       one outcome per pull from Docker Hub,
  mirror         ["ok"]                     the mirror (a reference that starts
  other          ["ok"]                     with mirror_prefix) and any other
                                            registry; the last one repeats
  mirror_prefix  "mirror.example:5000"
  hub_token      "..."                      a Docker Hub pull that carries a login
                                            must carry this token (401 otherwise)
  containers     [{Name, Image, State?, Env?, Labels?}]
                                            containers there before the run
                                            (State running by default)

Every container write (stop, remove) is kept in `container_ops` as
{op, name}; a test asserts a preview made none, and a takeover one stop and
one remove of the old node.

Outcomes:
  ok             the image is pulled (its progress streamed, chunked like dockerd)
  429            HTTP 429 toomanyrequests before any progress (dockerd's usual answer)
  429-stream     the rate limit as the error line of a progress stream
  429-unpinned   429 unless the hosts file pins registry-1.docker.io to IPv4, else ok
  unknown        HTTP 404 manifest unknown
  down           HTTP 500, as for a mirror that cannot be reached

Run:  python3 tests/mock_docker.py <port> <hosts file>
"""

import base64
import hashlib
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

HOSTS_FILE = sys.argv[2] if len(sys.argv) > 2 else "/etc/hosts"
HUB_NAMES = ("docker.io", "index.docker.io", "registry-1.docker.io")
PINNED_NAMES = ("registry-1.docker.io", "auth.docker.io")
RATE_LIMIT = ("toomanyrequests: You have reached your unauthenticated pull rate limit. "
              "https://www.docker.com/increase-rate-limit")
LOCK = threading.Lock()
STATE = {}


def split_ref(ref):
    """(registry, path, tag) of an image reference, filled in as dockerd does."""
    tag = "latest"
    if ref.rfind(":") > ref.rfind("/"):
        ref, tag = ref.rsplit(":", 1)
    first, _, rest = ref.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        registry, path = first, rest
    else:
        registry, path = "docker.io", ref
    if registry in HUB_NAMES:
        registry = "docker.io"
        if "/" not in path:
            path = "library/" + path
    return registry, path, tag


def normalize(ref):
    """The name dockerd lists an image under (RepoTags)."""
    registry, path, tag = split_ref(ref)
    if registry == "docker.io":
        name = path[len("library/"):] if path.startswith("library/") else path
    else:
        name = registry + "/" + path
    return "%s:%s" % (name, tag)


def image_id(ref):
    """The same image whether it came from Docker Hub or through the mirror."""
    prefix = STATE["scenario"]["mirror_prefix"] + "/"
    upstream = ref[len(prefix):] if ref.startswith(prefix) else ref
    return "sha256:" + hashlib.sha256(normalize(upstream).encode()).hexdigest()


def find(name):
    images = STATE["images"]
    if name.startswith("sha256:"):
        return images.get(name)
    tag = normalize(name)
    return next((i for i in images.values() if tag in i["RepoTags"]), None)


def add_tag(iid, tag):
    for i in STATE["images"].values():
        if tag in i["RepoTags"]:
            i["RepoTags"].remove(tag)
    STATE["images"].setdefault(iid, {"Id": iid, "RepoTags": []})["RepoTags"].append(tag)
    STATE["images"] = {k: v for k, v in STATE["images"].items() if v["RepoTags"] or k == iid}


def reset(scenario):
    STATE.clear()
    STATE["scenario"] = {
        "hub": ["ok"], "mirror": ["ok"], "other": ["ok"],
        "mirror_prefix": "mirror.example:5000", "hub_token": None,
    }
    STATE["scenario"].update(scenario)
    STATE.update({"images": {}, "pulls": [], "counts": {"hub": 0, "mirror": 0, "other": 0}, "unknown": [],
                  "containers": {}, "container_ops": []})
    for ref in STATE["scenario"].get("images", []):
        add_tag(image_id(ref), normalize(ref))
    for c in STATE["scenario"].get("containers", []):
        add_container(c)


def add_container(c):
    """A container as dockerd keeps it; its id is derived from its name."""
    name = c["Name"].lstrip("/")
    cid = hashlib.sha256(("container:" + name).encode()).hexdigest()
    STATE["containers"][cid] = {
        "Id": cid, "Name": name, "Image": c["Image"], "State": c.get("State", "running"),
        "Env": list(c.get("Env", [])), "Labels": dict(c.get("Labels", {})),
    }
    return STATE["containers"][cid]


def find_container(ref):
    ref = ref.lstrip("/")
    for c in STATE["containers"].values():
        if c["Id"] == ref or c["Name"] == ref or (len(ref) >= 12 and c["Id"].startswith(ref)):
            return c
    return None


def listed(c):
    """A container as GET /containers/json lists it."""
    return {
        "Id": c["Id"], "Names": ["/" + c["Name"]], "Image": c["Image"], "ImageID": image_id(c["Image"]),
        "Command": "/usr/local/bin/docker-entrypoint.sh", "Created": 1767225600,
        "State": c["State"], "Status": "Up 3 days" if c["State"] == "running" else "Exited (0) 1 day ago",
        "Ports": [], "Labels": c["Labels"], "HostConfig": {"NetworkMode": "host"},
        "NetworkSettings": {"Networks": {}}, "Mounts": [],
    }


def inspected(c):
    """A container as GET /containers/{id}/json answers it."""
    running = c["State"] == "running"
    return {
        "Id": c["Id"], "Name": "/" + c["Name"], "Image": image_id(c["Image"]), "RestartCount": 0,
        "Created": "2026-01-01T00:00:00Z",
        "State": {"Status": c["State"], "Running": running, "Paused": False, "Restarting": False,
                  "Dead": False, "Pid": 4242 if running else 0, "ExitCode": 0,
                  "StartedAt": "2026-01-01T00:00:00Z", "FinishedAt": "0001-01-01T00:00:00Z"},
        "Config": {"Image": c["Image"], "Env": c["Env"], "Labels": c["Labels"], "Hostname": c["Name"]},
        "HostConfig": {"NetworkMode": "host", "RestartPolicy": {"Name": "always", "MaximumRetryCount": 0}},
        "NetworkSettings": {"Networks": {}}, "Mounts": [],
    }


def hosts_lines():
    try:
        with open(HOSTS_FILE) as f:
            lines = [ln.split("#", 1)[0].split() for ln in f]
    except OSError:
        return []
    return [" ".join(ln) for ln in lines if len(ln) > 1 and set(ln[1:]) & set(PINNED_NAMES)]


def registry_auth(header):
    if not header:
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))
    except ValueError:
        return {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body=None):
        data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        self.send_response(code)
        self.send_header("Content-Type", "application/json" if body is not None else "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _stream(self, lines):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for line in lines:
            chunk = (json.dumps(line) + "\r\n").encode()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
        self.wfile.write(b"0\r\n\r\n")

    def _request(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        u = urlparse(self.path)
        path = re.sub(r"^/v[0-9.]+(?=/)", "", unquote(u.path))
        return path, {k: v[0] for k, v in parse_qs(u.query).items()}, body

    def _unknown(self, path):
        STATE["unknown"].append("%s %s" % (self.command, path))
        self._send(404, {"message": "mock_docker: not implemented: %s %s" % (self.command, path)})

    def do_HEAD(self):
        self._request()
        self._send(200, b"OK")

    def do_GET(self):
        path, query, _ = self._request()
        with LOCK:
            if path == "/_ping":
                return self._send(200, b"OK")
            if path == "/version":
                return self._send(200, {"ApiVersion": "1.45", "MinAPIVersion": "1.24", "Version": "27.5.1",
                                        "Os": "linux", "Arch": "amd64", "KernelVersion": "6.1.0"})
            if path == "/__state":
                return self._send(200, STATE)
            if path == "/info":
                return self._send(200, {"ID": "MOCK", "Containers": len(STATE["containers"]),
                                        "ServerVersion": "27.5.1", "OperatingSystem": "mock"})
            if path == "/containers/json":
                every = query.get("all") in ("1", "true", "True")
                return self._send(200, [listed(c) for c in STATE["containers"].values()
                                        if every or c["State"] == "running"])
            m = re.match(r"^/containers/(.+)/json$", path)
            if m:
                c = find_container(m.group(1))
                if not c:
                    return self._send(404, {"message": "No such container: %s" % m.group(1)})
                return self._send(200, inspected(c))
            if path == "/images/json":
                return self._send(200, [dict(i, RepoDigests=[], Created=0, Size=0) for i in STATE["images"].values()])
            m = re.match(r"^/images/(.+)/json$", path)
            if m:
                image = find(m.group(1))
                if not image:
                    return self._send(404, {"message": "No such image: %s" % m.group(1)})
                return self._send(200, dict(image, RepoDigests=[], Config={}, Created="2026-01-01T00:00:00Z"))
            self._unknown(path)

    def do_DELETE(self):
        path, query, _ = self._request()
        with LOCK:
            m = re.match(r"^/containers/([^/]+)$", path)
            if m:
                c = find_container(m.group(1))
                if not c:
                    return self._send(404, {"message": "No such container: %s" % m.group(1)})
                if c["State"] == "running" and query.get("force") not in ("1", "true", "True"):
                    return self._send(409, {"message": "cannot remove container %s: container is running: "
                                                       "stop the container before removing or force remove" % c["Name"]})
                STATE["container_ops"].append({"op": "remove", "name": c["Name"]})
                del STATE["containers"][c["Id"]]
                return self._send(204)
            m = re.match(r"^/images/(.+)$", path)
            if not m:
                return self._unknown(path)
            image = find(m.group(1))
            if not image:
                return self._send(404, {"message": "No such image: %s" % m.group(1)})
            tag = normalize(m.group(1))
            image["RepoTags"].remove(tag)
            answer = [{"Untagged": tag}]
            if not image["RepoTags"]:
                del STATE["images"][image["Id"]]
                answer.append({"Deleted": image["Id"]})
            self._send(200, answer)

    def do_POST(self):
        path, query, body = self._request()
        with LOCK:
            if path == "/__scenario":
                reset(json.loads(body or b"{}"))
                return self._send(200, STATE["scenario"])
            if path == "/__container":
                c = add_container(json.loads(body or b"{}"))
                return self._send(200, {"Id": c["Id"]})
            m = re.match(r"^/containers/([^/]+)/stop$", path)
            if m:
                c = find_container(m.group(1))
                if not c:
                    return self._send(404, {"message": "No such container: %s" % m.group(1)})
                STATE["container_ops"].append({"op": "stop", "name": c["Name"]})
                if c["State"] != "running":
                    return self._send(304)
                c["State"] = "exited"
                return self._send(204)
            if path == "/images/create":
                return self._pull(query)
            m = re.match(r"^/images/(.+)/tag$", path)
            if m:
                image = find(m.group(1))
                if not image:
                    return self._send(404, {"message": "No such image: %s" % m.group(1)})
                add_tag(image["Id"], normalize("%s:%s" % (query["repo"], query.get("tag") or "latest")))
                return self._send(201)
            self._unknown(path)

    def _pull(self, query):
        ref = "%s:%s" % (query["fromImage"], query.get("tag") or "latest")
        registry, path, tag = split_ref(ref)
        scenario = STATE["scenario"]
        if ref.startswith(scenario["mirror_prefix"] + "/"):
            kind = "mirror"
        elif registry == "docker.io":
            kind = "hub"
        else:
            kind = "other"
        outcomes = scenario[kind]
        outcome = outcomes[min(STATE["counts"][kind], len(outcomes) - 1)]
        STATE["counts"][kind] += 1
        auth = registry_auth(self.headers.get("X-Registry-Auth"))
        named = hosts_lines()
        pinned = any(re.match(r"^\d+\.\d+\.\d+\.\d+ .*\bregistry-1\.docker\.io\b", ln) for ln in named)
        if outcome == "429-unpinned":
            outcome = "ok" if pinned else "429"
        token_ok = None
        if kind == "hub" and auth is not None and scenario["hub_token"] is not None:
            token_ok = auth.get("password") == scenario["hub_token"]
            if not token_ok:
                outcome = "unauthorized"
        STATE["pulls"].append({
            "ref": normalize(ref), "kind": kind, "user": (auth or {}).get("username"),
            "token_ok": token_ok, "hosts": named, "pinned": pinned, "answer": outcome,
        })
        if outcome == "429":
            return self._send(429, {"message": RATE_LIMIT})
        if outcome == "429-stream":
            return self._stream([{"status": "Pulling from %s" % path, "id": tag},
                                 {"errorDetail": {"message": RATE_LIMIT}, "error": RATE_LIMIT}])
        if outcome == "unknown":
            return self._send(404, {"message": "manifest for %s not found: manifest unknown: manifest unknown" % ref})
        if outcome == "unauthorized":
            return self._send(401, {"message": "Head \"https://registry-1.docker.io/v2/%s/manifests/%s\": "
                                               "unauthorized: incorrect username or password" % (path, tag)})
        if outcome == "down":
            return self._send(500, {"message": "Get \"https://%s/v2/\": dial tcp: connect: connection refused"
                                               % scenario["mirror_prefix"]})
        iid = image_id(ref)
        add_tag(iid, normalize(ref))
        self._stream([{"status": "Pulling from %s" % path, "id": tag},
                      {"status": "Digest: %s" % iid},
                      {"status": "Status: Downloaded newer image for %s" % normalize(ref)}])


if __name__ == "__main__":
    reset({})
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8829
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
