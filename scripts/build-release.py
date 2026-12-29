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
the role needs under collections/ansible_collections/ (nothing is fetched at
run time).

A collection is built from its source repository at the commit
release/collections.json pins, not downloaded from Galaxy. A Galaxy artifact is
the repository's files plus two generated ones: FILES.json, with the SHA-256 of
every file, and MANIFEST.json, with the SHA-256 of FILES.json. The MANIFEST.json
is committed here (release/manifests/<name>.json) and FILES.json is made again
from the commit's files, so one changed, missing or added file stops the build.

The same commit and lock build the same bytes on any machine: entries are
sorted, owned by 0:0, dated at the commit's time, with normalized modes, and
gzip carries no name or time. That is what lets anyone check a published
tarball against its tag.

--collections-cache DIR keeps the fetched commits there (one bare repository
each), so a second build needs no network. --skip-collections leaves collections/ out (the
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
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "ansible-role-freesocks"
VERSION_RE = re.compile(r"^2\.[0-9]+\.[0-9]+$")
# Tracked paths that are not part of a release.
EXCLUDE_PREFIXES = ("tests/", ".github/", "scripts/", "release/")
EXCLUDE_FILES = {".gitignore", ".gitattributes"}
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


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


def fetch(coll, cache):
    """A bare repository holding the commit the lock pins. git checks what it
    receives against the commit id, so only a full id is accepted: a tag or a
    branch can be moved."""
    if not COMMIT_RE.match(coll["commit"]):
        die("%s: %r is not a full commit id" % (coll["name"], coll["commit"]))
    repo = os.path.join(cache, coll["name"] + ".git")
    have = ["git", "-C", repo, "cat-file", "-e", coll["commit"] + "^{commit}"]
    if os.path.isdir(repo) and subprocess.run(have, stderr=subprocess.DEVNULL).returncode == 0:
        return repo
    if not coll["repository"].startswith("https://"):
        die("%s: its repository is not an https:// address" % coll["name"])
    os.makedirs(cache, exist_ok=True)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    for cmd in (["init", "-q", "--bare", repo],
                ["-C", repo, "fetch", "-q", "--depth", "1", "--no-tags", coll["repository"], coll["commit"]]):
        if subprocess.run(["git"] + cmd, env=env).returncode != 0:
            die("%s: could not fetch commit %s from %s" % (coll["name"], coll["commit"], coll["repository"]))
    return repo


def source_files(coll, repo):
    """({path: (bytes, executable)}, the paths that are links) of the pinned
    commit, as git stores them (no checkout, so no filter or line-ending setting
    applies). A symlink becomes a copy of the file it points to: a release holds
    plain files only."""
    def cat(*args):
        return subprocess.check_output(["git", "-C", repo] + list(args))

    files, links = {}, {}
    for entry in cat("ls-tree", "-r", "-z", coll["commit"]).decode().split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, _, blob = meta.split(" ")
        if path in coll["leave_out"]:
            continue
        if mode in ("100644", "100755"):
            files[path] = (cat("cat-file", "blob", blob), mode == "100755")
        elif mode == "120000":
            target = cat("cat-file", "blob", blob).decode()
            links[path] = os.path.normpath(os.path.join(os.path.dirname(path), target))
        else:
            die("%s: %r is neither a file nor a link (mode %s)" % (coll["name"], path, mode))
    for path, target in links.items():
        seen = {path}
        while target in links and target not in seen:
            seen.add(target)
            target = links[target]
        if target not in files or target in links:
            die("%s: link %r points outside its files" % (coll["name"], path))
        files[path] = files[target]
    return files, set(links)


def file_list(files, links):
    """FILES.json for these files, in the order the collections' own published
    artifacts have: in each directory the links, the directories, then the
    files, each by name. So the result is the published file, byte for byte."""
    tree = {}
    for path in files:
        node = tree
        parts = path.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = path

    def entry(name, digest):
        return {"name": name, "ftype": "file" if digest else "dir",
                "chksum_type": "sha256" if digest else None, "chksum_sha256": digest, "format": 1}

    out = [entry(".", None)]

    def walk(node, prefix):
        def rank(name):
            return (0 if node[name] in links else 2) if isinstance(node[name], str) else 1

        for name in sorted(node, key=lambda n: (rank(n), n)):
            if isinstance(node[name], dict):
                out.append(entry(prefix + name, None))
                walk(node[name], prefix + name + "/")
            else:
                out.append(entry(prefix + name, hashlib.sha256(files[node[name]][0]).hexdigest()))

    walk(tree, "")
    return json.dumps({"files": out, "format": 1}, indent=1).encode()


def collection_members(coll, manifest, repo):
    """(path inside the release, bytes, executable) of one collection, checked
    against its committed MANIFEST.json."""
    ns, name = coll["name"].split(".", 1)
    info = json.loads(manifest)
    got = [info["collection_info"][k] for k in ("namespace", "name", "version")]
    if got != [ns, name, coll["version"]]:
        die("%s: its manifest is for %s.%s %s, release/collections.json pins %s"
            % (coll["name"], got[0], got[1], got[2], coll["version"]))
    files, links = source_files(coll, repo)
    listing = file_list(files, links)
    digest = hashlib.sha256(listing).hexdigest()
    if digest != info["file_manifest_file"]["chksum_sha256"]:
        die("%s: the files of commit %s are not the ones its manifest lists (FILES.json SHA-256 %s, expected %s)"
            % (coll["name"], coll["commit"], digest, info["file_manifest_file"]["chksum_sha256"]))
    files["FILES.json"] = (listing, False)
    files["MANIFEST.json"] = (manifest, False)
    base = "collections/ansible_collections/%s/%s/" % (ns, name)
    return [(base + path, body, exe) for path, (body, exe) in files.items()]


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
        with tempfile.TemporaryDirectory() as scratch:
            for coll in lock:
                with open(os.path.join(ROOT, "release", "manifests", coll["name"] + ".json"), "rb") as f:
                    manifest = f.read()
                for path, data, exe in collection_members(coll, manifest, fetch(coll, a.collections_cache or scratch)):
                    put(top + "/" + path, data, exe)
                vendored.append({k: coll[k] for k in ("name", "version", "repository", "commit")})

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
