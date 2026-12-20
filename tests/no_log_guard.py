#!/usr/bin/env python3
"""STRUCTURAL guard: no task may put the enrollment code or an FCP token in
the output (README "Installing a node with one line").

Every task of the role (tasks/**, handlers/**, local-run.yml) is walked,
blocks included (a block's no_log covers what it holds). A task "holds" a
secret when one of the SECRET names below appears in what it runs with: its
module arguments, vars, loop, register, delegate settings, anything but the
keys that only decide whether or how often it runs (name, when, until,
failed_when, changed_when) and an assert's own conditions (`that`), which are
expressions and never print a value. In strings only what Jinja templates
counts (a variable's name in a message is text); the keys of set_fact and vars
count (they set the variable), and so does register. Such a task must carry `no_log: true`
(a literal, not a template), on itself or on a block around it. A `debug`
task may never name one at all, no_log or not.

Usage:  no_log_guard.py [file-or-dir ...]   (default: the role)
Prints one line per offence and exits 1 when there is any, 0 otherwise.
"""

import os
import re
import sys

import yaml

# The enrollment code, the token, and the facts that carry either (the
# renewal's answer and the state file it rewrites included).
SECRET = re.compile(
    r"(?<![A-Za-z0-9_])("
    r"fcp_enroll_code|fcp_api_token|_fcp_headers|"
    r"_fcp_enroll|_fcp_enroll_exchange|_fcp_enroll_persisted|"
    r"_fcp_enroll_state_file|_fcp_enroll_code_norm|"
    r"_fcp_renew|_fcp_renew_answer|_fcp_renew_file|_fcp_renew_state"
    r")(?![A-Za-z0-9_])"
)

# Keys that decide whether or how often a task runs: expressions, never output.
QUIET_KEYS = {"name", "when", "until", "failed_when", "changed_when", "tags", "no_log"}
BLOCK_KEYS = ("block", "rescue", "always")
PLAY_TASK_KEYS = ("pre_tasks", "tasks", "post_tasks", "handlers")
ASSERT_MODULES = {"assert", "ansible.builtin.assert"}
DEBUG_MODULES = {"debug", "ansible.builtin.debug"}


JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.S)
# Keys whose own KEYS are variable names (what a task sets or binds).
NAMING_KEYS = {"set_fact", "ansible.builtin.set_fact", "vars"}


def _text(value, keys_are_names=False):
    """What a value templates: the Jinja in every string (a bare word in a
    message is text, not the variable), and the keys of what a task sets."""
    if isinstance(value, dict):
        out = []
        for k, v in value.items():
            if keys_are_names:
                out.append(str(k))
            out.extend(_text(v))
        return out
    if isinstance(value, list):
        out = []
        for v in value:
            out.extend(_text(v))
        return out
    if isinstance(value, str):
        return JINJA.findall(value)
    return []


def _scan(task_items):
    out = []
    for k, v in task_items.items():
        if k == "register" and isinstance(v, str):
            out.append(v)
        else:
            out.extend(_text(v, keys_are_names=(k in NAMING_KEYS)))
    return out


def _names(strings):
    found = set()
    for s in strings:
        found.update(m.group(1) for m in SECRET.finditer(s))
    return found


def _module(task):
    for k in task:
        if k in ASSERT_MODULES or k in DEBUG_MODULES:
            return k
    return None


def _check_task(task, inherited_no_log, where, offences):
    if not isinstance(task, dict):
        return
    own = task.get("no_log")
    no_log = inherited_no_log or own is True
    if any(k in task for k in BLOCK_KEYS):
        for key in BLOCK_KEYS:
            for i, child in enumerate(task.get(key) or []):
                _check_task(child, no_log, "%s > %s[%d]" % (where, key, i), offences)
        # The block's own keys (vars, when) are checked like a task's.
        rest = {k: v for k, v in task.items() if k not in BLOCK_KEYS}
        names = _names(_scan({k: v for k, v in rest.items() if k not in QUIET_KEYS}))
        if names and not no_log:
            offences.append("%s: a block holding %s without no_log: true" % (where, ", ".join(sorted(names))))
        return

    module = _module(task)
    label = task.get("name") or "(unnamed)"
    scanned = {}
    for k, v in task.items():
        if k in QUIET_KEYS:
            continue
        if module in ASSERT_MODULES and k == module and isinstance(v, dict):
            v = {ak: av for ak, av in v.items() if ak != "that"}
        scanned[k] = v
    names = _names(_scan(scanned))
    if not names:
        return
    if module in DEBUG_MODULES:
        offences.append("%s: debug '%s' names %s" % (where, label, ", ".join(sorted(names))))
    elif not no_log:
        offences.append("%s: '%s' holds %s without no_log: true" % (where, label, ", ".join(sorted(names))))


def check_file(path, offences):
    with open(path) as f:
        docs = list(yaml.safe_load_all(f))
    for doc in docs:
        if not isinstance(doc, list):
            continue
        for i, item in enumerate(doc):
            if isinstance(item, dict) and any(k in item for k in PLAY_TASK_KEYS) and "hosts" in item:
                # A play: its vars hold nothing secret by rule; walk its tasks.
                for key in PLAY_TASK_KEYS:
                    for j, t in enumerate(item.get(key) or []):
                        _check_task(t, item.get("no_log") is True, "%s: play[%d] %s[%d]" % (path, i, key, j), offences)
            else:
                _check_task(item, False, "%s: [%d]" % (path, i), offences)


def targets(args, root):
    if args:
        paths = args
    else:
        paths = [os.path.join(root, "tasks"), os.path.join(root, "handlers"), os.path.join(root, "local-run.yml")]
    for p in paths:
        if os.path.isdir(p):
            for d, _, files in os.walk(p):
                for f in sorted(files):
                    if f.endswith((".yml", ".yaml")):
                        yield os.path.join(d, f)
        elif os.path.exists(p):
            yield p


def main(argv):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    offences = []
    checked = 0
    for path in targets(argv[1:], root):
        check_file(path, offences)
        checked += 1
    for o in offences:
        print(o)
    print("checked %d files, %d offence(s)" % (checked, len(offences)))
    return 1 if offences else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
