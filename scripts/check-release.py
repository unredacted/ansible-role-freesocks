#!/usr/bin/env python3
"""Check a release tarball against the one-line installer's contract
(FCP docs/servers.md "Installing a node with one line", README "Releases").

    scripts/check-release.py dist/ansible-role-freesocks-<version>.tar.gz
                             [--version 2.x.y] [--skip-collections]

FCP's install/node.sh downloads ansible-role-freesocks-<version>.tar.gz, checks
its pinned SHA-256, extracts it and runs
ANSIBLE_COLLECTIONS_PATH=<top>/collections ansible-playbook ... <top>/local-run.yml.
So this checks:
  - the .sha256 file beside it names the asset and matches its bytes;
  - the asset name carries a 2.x.y version (and --version, when given);
  - ONE top directory, ansible-role-freesocks-<version>/, and nothing outside it;
  - no absolute path, no "..", nothing but plain files and directories (no
    link, no device), owned by 0:0;
  - local-run.yml at the top directory's root, playing the role in that same
    directory (`role: "{{ playbook_dir }}"`) on localhost, connection local,
    operation_mode deploy;
  - the role itself there (tasks/main.yml, defaults/main.yml, meta/main.yml,
    the enrollment tasks and their filter), RELEASE.json naming the version;
  - collections/ansible_collections/<ns>/<name>/MANIFEST.json for every
    collection release/collections.json pins, the one committed in
    release/manifests/, with exactly the files it lists, unchanged; and the
    collections RELEASE.json lists are exactly those pinned;
  - nothing of the repository's tests, CI or release tooling.
Prints one line per problem and exits 1 when there is any.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "ansible-role-freesocks"
ASSET_RE = re.compile(r"^ansible-role-freesocks-(2\.[0-9]+\.[0-9]+)\.tar\.gz$")
REQUIRED = (
    "local-run.yml",
    "RELEASE.json",
    "tasks/main.yml",
    "defaults/main.yml",
    "meta/main.yml",
    "tasks/providers/fcp/enroll.yml",
    "tasks/providers/fcp/enroll_state.yml",
    "tasks/providers/fcp/token_renew.yml",
    "filter_plugins/fcp_enroll.py",
    "README.md",
    "LICENSE",
)
FORBIDDEN_PREFIXES = ("tests/", ".github/", "scripts/", "release/", ".git/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tarball")
    ap.add_argument("--version", default="")
    ap.add_argument("--skip-collections", action="store_true")
    a = ap.parse_args()
    problems = []
    bad = problems.append

    asset = os.path.basename(a.tarball)
    m = ASSET_RE.match(asset)
    if not m:
        print("%s: not named ansible-role-freesocks-2.x.y.tar.gz" % asset)
        return 1
    version = m.group(1)
    if a.version and a.version != version:
        bad("asset is version %s, expected %s" % (version, a.version))
    top = "%s-%s" % (NAME, version)

    with open(a.tarball, "rb") as f:
        data = f.read()
    digest = hashlib.sha256(data).hexdigest()
    try:
        with open(a.tarball + ".sha256") as f:
            line = f.read()
        if line != "%s  %s\n" % (digest, asset):
            bad(".sha256 says %r, the asset is %s" % (line.strip(), digest))
    except OSError:
        bad("no %s.sha256 beside it" % asset)

    files = {}
    seen = set()
    with tarfile.open(a.tarball, "r:gz") as t:
        for mem in t.getmembers():
            name = mem.name.rstrip("/")
            if name in seen:
                bad("%r appears twice" % mem.name)
            seen.add(name)
            if name.startswith("/") or ".." in name.split("/"):
                bad("unsafe path %r" % mem.name)
                continue
            if name != top and not name.startswith(top + "/"):
                bad("%r is outside the top directory %s/" % (mem.name, top))
                continue
            if not (mem.isfile() or mem.isdir()):
                bad("%r is neither a file nor a directory" % mem.name)
            if mem.uid != 0 or mem.gid != 0:
                bad("%r is not owned by 0:0" % mem.name)
            rel = name[len(top) + 1:]
            if mem.isfile():
                files[rel] = t.extractfile(mem).read()
        if top not in [x.name.rstrip("/") for x in t.getmembers() if x.isdir()]:
            bad("no top directory entry %s/" % top)

    for req in REQUIRED:
        if req not in files:
            bad("%s/%s is missing" % (top, req))
    for rel in files:
        if rel.startswith(FORBIDDEN_PREFIXES):
            bad("%s/%s should not be in a release" % (top, rel))

    if "local-run.yml" in files:
        text = files["local-run.yml"].decode()
        for needle, what in (
            ("hosts: localhost", "targets localhost"),
            ("connection: local", "connection: local"),
            ("operation_mode: deploy", "operation_mode deploy"),
            ('role: "{{ playbook_dir }}"', "plays the role it sits in"),
        ):
            if needle not in text:
                bad("local-run.yml: no `%s` (%s)" % (needle, what))

    release = {}
    if "RELEASE.json" in files:
        release = json.loads(files["RELEASE.json"])
        if release.get("version") != version:
            bad("RELEASE.json names version %r" % release.get("version"))
        if not re.match(r"^[0-9a-f]{40}$", release.get("commit") or ""):
            bad("RELEASE.json names no commit")

    with open(os.path.join(ROOT, "release", "collections.json")) as f:
        lock = json.load(f)["collections"]
    if a.skip_collections:
        if any(r.startswith("collections/") for r in files):
            bad("collections/ present in a --skip-collections build")
    else:
        for coll in lock:
            ns, name = coll["name"].split(".", 1)
            mf = "collections/ansible_collections/%s/%s/MANIFEST.json" % (ns, name)
            if mf not in files:
                bad("%s is not vendored (%s missing)" % (coll["name"], mf))
                continue
            with open(os.path.join(ROOT, "release", "manifests", coll["name"] + ".json"), "rb") as f:
                if files[mf] != f.read():
                    bad("%s: its MANIFEST.json is not the one in release/manifests/" % coll["name"])
            manifest = json.loads(files[mf])
            got = manifest.get("collection_info", {}).get("version")
            if got != coll["version"]:
                bad("%s is vendored at %s, release/collections.json pins %s" % (coll["name"], got, coll["version"]))
            base = mf[:-len("MANIFEST.json")]
            listing = files.get(base + "FILES.json", b"")
            if hashlib.sha256(listing).hexdigest() != manifest.get("file_manifest_file", {}).get("chksum_sha256"):
                bad("%s: its FILES.json is not the one its MANIFEST.json names" % coll["name"])
                continue
            listed = {e["name"]: e["chksum_sha256"] for e in json.loads(listing)["files"] if e["ftype"] == "file"}
            there = {r[len(base):]: hashlib.sha256(files[r]).hexdigest() for r in files
                     if r.startswith(base) and r[len(base):] not in ("MANIFEST.json", "FILES.json")}
            wrong = sorted(n for n in set(listed) | set(there) if listed.get(n) != there.get(n))
            if wrong:
                bad("%s: %d file(s) differ from its FILES.json, first %s" % (coll["name"], len(wrong), wrong[0]))
        keys = ("name", "version", "repository", "commit")
        want = sorted(tuple(c[k] for k in keys) for c in lock)
        listed = sorted(tuple(str(c.get(k)) for k in keys) for c in release.get("collections", []))
        if listed != want:
            bad("RELEASE.json lists collections %s, release/collections.json pins %s" % (listed, want))
        roots = {r.split("/")[2] + "." + r.split("/")[3] for r in files
                 if r.startswith("collections/ansible_collections/") and len(r.split("/")) > 4}
        extra = roots - {c["name"] for c in lock}
        if extra:
            bad("collections vendored but not pinned: %s" % ", ".join(sorted(extra)))

    for p in problems:
        print(p)
    print("%s: %d files, %d problem(s), sha256 %s" % (asset, len(files), len(problems), digest))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
