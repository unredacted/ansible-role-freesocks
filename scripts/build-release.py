#!/usr/bin/env python3
"""Build the node role's release tarball (README "Releases").

    scripts/build-release.py 2.1.0 [--out dist] [--collections-cache DIR]
                                   [--skip-collections] [--allow-dirty]

Writes, in --out (default dist/):

    ansible-role-freesocks-<version>.tar.gz
    ansible-role-freesocks-<version>.tar.gz.sha256   ("<hex>  <name>\\n")

The tarball has ONE top directory, ansible-role-freesocks-<version>/, holding
the role as committed (tests, CI and release tooling left out), local-run.yml
at its root, RELEASE.json (version, commit, collections), and every collection
the role needs under collections/ansible_collections/, each the Galaxy
artifact pinned in release/collections.json by version AND SHA-256 (nothing is
fetched at run time, and a changed artifact stops the build).

The same commit and lock build the same bytes on any machine: entries are
sorted, owned by 0:0, dated at the commit's time, with normalized modes, and
gzip carries no name or time. That is what lets anyone check a published
tarball against its tag.

--collections-cache DIR reads (and stores) the Galaxy artifacts there, so a
second build needs no network. --skip-collections leaves collections/ out (the
offline layout test only; never for a release). --allow-dirty builds from a
working tree with uncommitted changes (never for a release).
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "ansible-role-freesocks"
VERSION_RE = re.compile(r"^2\.[0-9]+\.[0-9]+$")
# Tracked paths that are not part of a release.
EXCLUDE_PREFIXES = ("tests/", ".github/", "scripts/", "release/")
EXCLUDE_FILES = {".gitignore", ".gitattributes"}
GALAXY = "https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/collections/artifacts/"


def die(msg):
    sys.stderr.write("build-release: %s\n" % msg)
    sys.exit(1)


def git(*args):
    return subprocess.check_output(["git", "-C", ROOT] + list(args)).decode()


def role_files():
    """(path, executable) of every committed file a release carries, from git's
    own mode (100755), not the checkout's."""
    out = []
    for entry in git("ls-files", "-s", "-z").split("\0"):
        if not entry:
            continue
        meta, f = entry.split("\t", 1)
        mode = meta.split(" ")[0]
        if f.startswith(EXCLUDE_PREFIXES) or f in EXCLUDE_FILES:
            continue
        if mode not in ("100644", "100755"):
            die("%s: mode %s (a release carries plain files only)" % (f, mode))
        out.append((f, mode == "100755"))
    return sorted(out)


def download(url):
    """The bytes at url, over HTTPS only. curl when there is one (it falls back
    from a broken IPv6 route at once, where urllib waits out each address)."""
    if shutil.which("curl"):
        return subprocess.check_output(
            ["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--max-time", "120", url])
    req = urllib.request.Request(url, headers={"User-Agent": "release-build/1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def fetch(coll, cache):
    ns, name = coll["name"].split(".", 1)
    artifact = "%s-%s-%s.tar.gz" % (ns, name, coll["version"])
    data = None
    cached = os.path.join(cache, artifact) if cache else None
    if cached and os.path.exists(cached):
        with open(cached, "rb") as f:
            data = f.read()
    if data is None:
        data = download(GALAXY + artifact)
    got = hashlib.sha256(data).hexdigest()
    if got != coll["sha256"]:
        die("%s: SHA-256 %s, release/collections.json pins %s" % (artifact, got, coll["sha256"]))
    if cached and not os.path.exists(cached):
        os.makedirs(cache, exist_ok=True)
        with open(cached, "wb") as f:
            f.write(data)
    return data


def _safe(coll, name):
    p = os.path.normpath(name)
    if p in (".", "") or p.startswith(("/", "..")) or "/../" in "/" + p + "/":
        die("%s: unsafe path %r in its artifact" % (coll["name"], name))
    return p


def collection_members(coll, data):
    """(path inside the release, bytes or None for a dir, executable) from its
    artifact. A symlink inside the collection (its LICENSES carry some) becomes
    a copy of the file it points to: a release holds plain files only."""
    ns, name = coll["name"].split(".", 1)
    base = "collections/ansible_collections/%s/%s" % (ns, name)
    out, links, contents = [], [], {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        for m in t.getmembers():
            p = _safe(coll, m.name)
            if m.isdir():
                out.append((base + "/" + p, None, False))
            elif m.isfile():
                contents[p] = (t.extractfile(m).read(), bool(m.mode & 0o111))
            elif m.issym():
                links.append((p, _safe(coll, os.path.join(os.path.dirname(p), m.linkname))))
            else:
                die("%s: %r is neither a file, a directory nor a link" % (coll["name"], m.name))
    for p, target in links:
        seen = {p}
        while target not in contents and target in dict(links) and target not in seen:
            seen.add(target)
            target = dict(links)[target]
        if target not in contents:
            die("%s: link %r points outside its files" % (coll["name"], p))
        contents[p] = contents[target]
    for p, (body, exe) in contents.items():
        out.append((base + "/" + p, body, exe))
    return out


def add(tar, path, data, mtime, executable=False):
    info = tarfile.TarInfo(path)
    info.mtime = mtime
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    if data is None:
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        tar.addfile(info)
    else:
        info.size = len(data)
        info.mode = 0o755 if executable else 0o644
        tar.addfile(info, io.BytesIO(data))


def main():
    ap = argparse.ArgumentParser(description="Build the node role's release tarball.")
    ap.add_argument("version", help="2.x.y (the tag without its v)")
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    ap.add_argument("--collections-cache", default="")
    ap.add_argument("--skip-collections", action="store_true")
    ap.add_argument("--allow-dirty", action="store_true")
    a = ap.parse_args()

    if not VERSION_RE.match(a.version):
        die("version must be 2.x.y (got %r)" % a.version)
    if not a.allow_dirty and git("status", "--porcelain", "--untracked-files=no").strip():
        die("the working tree has uncommitted changes (a release is built from a commit)")
    commit = git("rev-parse", "HEAD").strip()
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH") or git("log", "-1", "--format=%ct").strip())

    with open(os.path.join(ROOT, "release", "collections.json")) as f:
        lock = json.load(f)["collections"]

    top = "%s-%s" % (NAME, a.version)
    entries = {}  # path -> (bytes|None, executable)

    def put(path, data, executable=False):
        parts = path.split("/")
        for i in range(1, len(parts)):
            entries.setdefault("/".join(parts[:i]), (None, False))
        entries[path] = (data, executable)

    for f, exe in role_files():
        with open(os.path.join(ROOT, f), "rb") as fh:
            put(top + "/" + f, fh.read(), exe)
    if "%s/local-run.yml" % top not in entries:
        die("local-run.yml is not committed")

    vendored = []
    if not a.skip_collections:
        for coll in lock:
            for path, data, exe in collection_members(coll, fetch(coll, a.collections_cache)):
                if data is None:
                    entries.setdefault(top + "/" + path, (None, False))
                else:
                    put(top + "/" + path, data, exe)
            vendored.append({"name": coll["name"], "version": coll["version"], "sha256": coll["sha256"]})

    release = {"name": NAME, "version": a.version, "commit": commit, "collections": vendored}
    put(top + "/RELEASE.json", (json.dumps(release, indent=2, sort_keys=True) + "\n").encode())

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(entries):
            data, exe = entries[path]
            add(tar, path, data, mtime, exe)
    gz = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz, mtime=0, compresslevel=9) as g:
        g.write(raw.getvalue())

    os.makedirs(a.out, exist_ok=True)
    asset = "%s.tar.gz" % top
    path = os.path.join(a.out, asset)
    with open(path, "wb") as f:
        f.write(gz.getvalue())
    digest = hashlib.sha256(gz.getvalue()).hexdigest()
    with open(path + ".sha256", "w") as f:
        f.write("%s  %s\n" % (digest, asset))
    print("%s\n%s  %s" % (path, digest, asset))


if __name__ == "__main__":
    main()
