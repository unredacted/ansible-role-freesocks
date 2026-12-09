#!/usr/bin/env python3
"""Static guard of the takeover preview (tests/test_takeover_preview.yml).

A preview must be safe on a live node: no change on the machine, no write to
FCP. This reads the role's task files and fails unless:

  - in tasks/main.yml, every task before the preview is an `assert`, or an
    include_tasks of a file that reads only and calls nothing (no write can
    run first: the kept-token read of the one-line installer), the preview
    is an include_tasks of takeover/preview.yml
    with `apply: {check_mode: true}`, and the very next task is
    `meta: end_host` under the same condition (nothing after it runs);
  - every task the preview can reach (takeover/preview.yml and every file it
    includes, followed recursively) uses only a module that reads: no command,
    shell, raw, script, file, copy, template, package, service or container
    write; the only `uri` is a GET with `check_mode: false` (the node's view).

Run: python3 tests/preview_guard.py <role dir>     (exit 1 with every finding)
"""

import os
import sys

import yaml

READS = {
    "slurp", "stat", "find", "set_fact", "debug", "assert", "fail", "setup",
    "service_facts", "package_facts",
    "community.docker.docker_host_info", "community.docker.docker_container_info",
}
INCLUDES = {"include_tasks", "import_tasks"}
KEYWORDS = {
    "name", "when", "register", "loop", "loop_control", "vars", "become", "no_log", "failed_when",
    "changed_when", "delegate_to", "check_mode", "until", "retries", "delay", "tags", "args",
    "environment", "ignore_errors", "run_once", "block", "rescue", "always", "notify", "with_items",
    "apply", "become_user", "listen",
}


def short(module):
    for prefix in ("ansible.builtin.", "ansible.legacy."):
        if module.startswith(prefix):
            return module[len(prefix):]
    return module


def module_of(task):
    mods = [k for k in task if k not in KEYWORDS]
    return short(mods[0]) if len(mods) == 1 else None


def tasks_in(tasks):
    for t in tasks or []:
        if "block" in t:
            for part in ("block", "rescue", "always"):
                yield from tasks_in(t.get(part))
        else:
            yield t


def load(path):
    with open(path) as f:
        return yaml.safe_load(f) or []


def check_file(role, rel, seen, findings, allow_get=True):
    if rel in seen:
        return
    seen.add(rel)
    path = os.path.join(role, "tasks", rel)
    if not os.path.exists(path):
        findings.append("%s: included by the preview but not found" % rel)
        return
    for t in tasks_in(load(path)):
        mod = module_of(t)
        label = "%s: %r" % (rel, t.get("name"))
        if mod is None:
            findings.append("%s: cannot tell its module" % label)
        elif mod in INCLUDES:
            arg = t[[k for k in t if short(k) == mod][0]]
            target = arg.get("file") if isinstance(arg, dict) else arg
            if "{{" in str(target):
                findings.append("%s: a templated include cannot be checked" % label)
            else:
                check_file(role, target, seen, findings, allow_get)
        elif mod == "uri" and not allow_get:
            findings.append("%s: uri before the preview (nothing may call FCP first)" % label)
        elif mod == "uri":
            args = t[[k for k in t if short(k) == "uri"][0]]
            if str(args.get("method", "GET")).upper() != "GET":
                findings.append("%s: uri %s (a preview only GETs)" % (label, args.get("method")))
            if t.get("check_mode") is not False:
                findings.append("%s: the GET must say check_mode: false (it runs in the preview)" % label)
        elif mod not in READS:
            findings.append("%s: module %s may write" % (label, mod))
        elif t.get("check_mode") is False:
            findings.append("%s: check_mode: false outside the one GET" % label)


def main(role):
    findings = []
    main_tasks = load(os.path.join(role, "tasks", "main.yml"))
    idx = None
    for i, t in enumerate(main_tasks):
        mod = module_of(t)
        if mod in INCLUDES:
            arg = t[[k for k in t if short(k) == mod][0]]
            if isinstance(arg, dict) and arg.get("file") == "takeover/preview.yml":
                idx = i
                if (arg.get("apply") or {}).get("check_mode") is not True:
                    findings.append("main.yml: the preview include must apply check_mode: true")
                break
        if mod in INCLUDES:
            arg = t[[k for k in t if short(k) == mod][0]]
            target = arg.get("file") if isinstance(arg, dict) else arg
            if "{{" in str(target):
                findings.append("main.yml: %r: a templated include before the preview" % t.get("name"))
            else:
                check_file(role, target, set(), findings, allow_get=False)
        elif mod != "assert":
            findings.append("main.yml: %r (%s) runs before the preview" % (t.get("name"), mod))
    if idx is None:
        findings.append("main.yml: no include of takeover/preview.yml")
    else:
        nxt = main_tasks[idx + 1] if idx + 1 < len(main_tasks) else {}
        if module_of(nxt) != "meta" or nxt.get("meta") != "end_host" or nxt.get("when") != main_tasks[idx].get("when"):
            findings.append("main.yml: the task after the preview must be meta: end_host under the same condition")
        check_file(role, "takeover/preview.yml", set(), findings)
    for f in findings:
        print("preview guard: " + f)
    if not findings:
        print("preview guard: the preview reads only (one GET to FCP), and ends the host.")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..")))
