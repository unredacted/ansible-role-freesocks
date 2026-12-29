#!/usr/bin/env python3
"""Offline checks of how a release gets its collections (run by
tests/test_release_layout.yml): scripts/build-release.py building one from a
pinned commit, and scripts/check-release.py checking the result. The commits
come from repositories made here, put where --collections-cache looks.

    tests/release_collections.py SCRATCH_DIR
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.abspath(sys.argv[1])
CACHE = os.path.join(WORK, "cache")
FAKE = os.path.join(WORK, "root")  # stands in for the role's checkout
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
           GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.test",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.test")
FILES = {"README.md": "a collection\n", "galaxy.yml": "left out\n", "COPYING": "license\n",
         "plugins/modules/thing.py": "x = 1\n", "plugins/run.sh": "#!/bin/sh\n"}
LINKS = {"LICENSES/GPL.txt": "../COPYING"}


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(HERE, "..", "scripts", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.ROOT = FAKE
    return mod


build, check = load("build-release"), load("check-release")


def git(path, *args):
    return subprocess.check_output(["git", "-C", path] + list(args), env=ENV).decode().strip()


def commit(path, files, links):
    """A new commit in the repository at path holding exactly these files."""
    if not os.path.isdir(path):
        os.makedirs(path)
        git(path, "init", "-q")
    for old in git(path, "ls-files").splitlines():
        os.unlink(os.path.join(path, old))
    for f, body in files.items():
        full = os.path.join(path, f)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(body)
        os.chmod(full, 0o755 if f.endswith(".sh") else 0o644)
    for f, target in links.items():
        full = os.path.join(path, f)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        os.symlink(target, full)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "c")
    return git(path, "rev-parse", "HEAD")


def pin(commit_id, **changes):
    coll = {"name": "acme.things", "version": "1.2.3", "repository": "https://git.example/acme.things",
            "commit": commit_id, "leave_out": ["galaxy.yml"]}
    coll.update(changes)
    os.makedirs(os.path.join(FAKE, "release", "manifests"), exist_ok=True)
    with open(os.path.join(FAKE, "release", "collections.json"), "w") as f:
        json.dump({"collections": [coll]}, f)


def run(mod, *argv):
    """(exit code, everything it printed) of a script's main()."""
    out, code = io.StringIO(), 0
    sys.argv = [mod.__name__] + list(argv)
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = mod.main() or 0
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


def make(out):
    return run(build, "2.99.0", "--allow-dirty", "--collections-cache", CACHE, "--out", os.path.join(WORK, out))


def expect(ok, what, detail=""):
    if not ok:
        sys.exit("FAILED: %s\n%s" % (what, detail))
    print("ok: %s" % what)


def refused(what, text):
    code, out = make("refused")
    expect(code == 1 and text in out, what, out)


source = os.path.join(CACHE, "acme.things.git")
good = commit(source, FILES, LINKS)
commit(FAKE, {"local-run.yml": "x\n"}, {})

# The file list, written out by hand: links, then directories, then files.
want = [(".", None), ("LICENSES", None), ("LICENSES/GPL.txt", "license\n"), ("plugins", None),
        ("plugins/modules", None), ("plugins/modules/thing.py", "x = 1\n"), ("plugins/run.sh", "#!/bin/sh\n"),
        ("COPYING", "license\n"), ("README.md", "a collection\n")]
listing = json.dumps({"files": [
    {"name": n, "ftype": "dir" if b is None else "file", "chksum_type": None if b is None else "sha256",
     "chksum_sha256": None if b is None else hashlib.sha256(b.encode()).hexdigest(), "format": 1}
    for n, b in want], "format": 1}, indent=1).encode()
manifest = {"collection_info": {"namespace": "acme", "name": "things", "version": "1.2.3"},
            "file_manifest_file": {"name": "FILES.json", "chksum_sha256": hashlib.sha256(listing).hexdigest()}}
pin(good)
with open(os.path.join(FAKE, "release", "manifests", "acme.things.json"), "w") as f:
    json.dump(manifest, f)

code, out = make("good")
expect(code == 0, "a collection is built from its pinned commit", out)
asset = os.path.join(WORK, "good", "ansible-role-freesocks-2.99.0.tar.gz")
base = "ansible-role-freesocks-2.99.0/collections/ansible_collections/acme/things/"
with tarfile.open(asset) as t:
    members = {m.name: m for m in t.getmembers()}
    link = members[base + "LICENSES/GPL.txt"]
    expect(link.isfile() and t.extractfile(link).read() == b"license\n", "a link ships as a copy of its file")
    expect(t.extractfile(base + "FILES.json").read() == listing, "FILES.json is the expected bytes")
    expect(members[base + "plugins/run.sh"].mode == 0o755 and members[base + "README.md"].mode == 0o644,
           "a program stays a program")
    expect(base + "galaxy.yml" not in members, "leave_out is left out")
    release = json.load(t.extractfile("ansible-role-freesocks-2.99.0/RELEASE.json"))
expect(release["collections"] == [{"name": "acme.things", "version": "1.2.3", "commit": good,
                                   "repository": "https://git.example/acme.things"}], "RELEASE.json names the commit")

code, out = run(check, asset)
expect("acme.things" not in out and "collections" not in out, "the checker accepts it", out)


def tampered(what, change, text):
    """The good tarball with its files changed, given to the checker."""
    path = os.path.join(WORK, "tampered", os.path.basename(asset))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with tarfile.open(asset) as t:
        bodies = {m.name: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
    change(bodies)
    with tarfile.open(path, "w:gz") as t:
        for name, body in bodies.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            t.addfile(info, io.BytesIO(body))
    code, out = run(check, path)
    expect(code == 1 and text in out, what, out)


tampered("the checker catches a changed file", lambda b: b.update({base + "README.md": b"other"}), "first README.md")
tampered("the checker catches an added file", lambda b: b.update({base + "plugins/new.py": b"x"}), "first plugins/new.py")
tampered("the checker catches a missing file", lambda b: b.pop(base + "COPYING"), "first COPYING")
tampered("the checker catches a changed FILES.json", lambda b: b.update({base + "FILES.json": listing + b" "}),
         "FILES.json is not the one")
tampered("the checker catches another MANIFEST.json",
         lambda b: b.update({base + "MANIFEST.json": b[base + "MANIFEST.json"] + b" "}), "not the one in release/manifests/")

mismatch = "are not the ones its manifest lists"
pin(commit(source, dict(FILES, **{"README.md": "changed\n"}), LINKS))
refused("a commit with a changed file is refused", mismatch)
pin(commit(source, dict(FILES, **{"plugins/new.py": "y\n"}), LINKS))
refused("a commit with an added file is refused", mismatch)
pin(commit(source, {k: v for k, v in FILES.items() if k != "README.md"}, LINKS))
refused("a commit with a missing file is refused", mismatch)
pin(commit(source, FILES, {"LICENSES/GPL.txt": "../../../etc/passwd"}))
refused("a link out of the collection is refused", "points outside its files")
pin(good, version="1.2.4")
refused("a version the manifest does not name is refused", "its manifest is for acme.things 1.2.3")
for ref in ("main", "1.2.3", good[:12]):
    pin(ref)
    refused("%s instead of a full commit id is refused" % ("a short id" if ref == good[:12] else ref), "not a full commit id")
pin("0" * 40, repository="http://git.example/acme.things")
refused("a repository that is not https is refused", "not an https:// address")
