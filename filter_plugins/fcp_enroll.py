"""Filters for the one-line node installer (tasks/providers/fcp/enroll.yml).

FCP's install/node.sh hands the role an enrollment code; the role trades it
for this node's own token (POST /api/v1/node-enroll/exchange, FCP docs/servers.md
"Installing a node with one line") and keeps the token root-only on the machine.
The decisions live here, in plain Python, so they read the same on every
ansible-core the role runs on (Debian 12 ships 2.14, Debian 13 2.19).

  fcp_enroll_code_normalize(code)
      The code as FSE-XXXX-XXXX, read as forgivingly as FCP reads it (case,
      spaces and hyphens do not matter, I and L read as 1, O as 0, the FSE
      prefix is optional), or '' when it is not 8 Crockford base32 characters.
  fcp_enroll_code_sha256(code)
      The SHA-256 (hex) of the normalized code: what the machine keeps to know
      a rerun of the same code, never the code itself. '' for a malformed code.
  fcp_enroll_outcome(result, persisted, code_sha256)
      What the exchange answer means, from the uri result: a mapping
        {action: 'take',  vars: {...}}   a 200: the listed keys only
        {action: 'reuse', vars: {...}}   409 used, and the machine holds the
                                         token this same code was traded for
        {action: 'stop',  message: '...'} anything else: one plain sentence
  fcp_enroll_state(vars, code_sha256)
      The mapping persisted on the machine.
  fcp_enroll_state_parse(b64)
      The persisted mapping from slurp's base64 content, or {} when it is
      missing or not one the role wrote (never an error: a damaged file is the
      same as none).
  fcp_token_renew_outcome(result)
      What FCP's answer to the token renewal (POST .../by-name/{name}/token,
      tasks/providers/fcp/token_renew.yml) means, from the uri result:
        {action: 'take', token: 'fsv1_...'}  a new token: keep it, then use it
        {action: 'keep'}                     young enough: nothing to do
        {action: 'note', message: '...'}     not renewed, nothing wrong (an
                                             FCP without renewal, a node it
                                             does not know yet)
        {action: 'warn', message: '...'}     not renewed: go on with this one
        {action: 'stop', message: '...'}     the token no longer works (401)
  fcp_enroll_state_renewed(persisted, token)
      The persisted mapping with its token replaced (the code's fingerprint
      kept), or {} when there is no complete state to rewrite.
"""

import base64
import hashlib
import json
import math
from collections.abc import Mapping

# The enrollment contract this role release knows.
ENROLL_CONTRACT_VERSION = 1

# The keys the exchange may set (FCP's `vars`). Every other key is ignored.
REQUIRED_KEYS = (
    "fcp_api_url",
    "fcp_api_token",
    "fcp_remnawave_panel_slug",
    "node_mode",
    "node_name",
)
OPTIONAL_KEYS = ("remnawave_caddy_email", "node_public_address")
ALLOWED_KEYS = REQUIRED_KEYS + OPTIONAL_KEYS

STATE_VERSION = 1

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_READS_AS = {"I": "1", "L": "1", "O": "0"}

_MAKE_NEW = "make a new one in FCP (Admin -> Servers, the backend, Add a node)"


def fcp_enroll_code_normalize(code):
    if not isinstance(code, str):
        return ""
    s = "".join(ch for ch in code.upper() if ch not in " \t\r\n-")
    if len(s) == 11 and s.startswith("FSE"):
        s = s[3:]
    s = "".join(_READS_AS.get(ch, ch) for ch in s)
    if len(s) != 8 or any(ch not in _CROCKFORD for ch in s):
        return ""
    return "FSE-%s-%s" % (s[:4], s[4:])


def fcp_enroll_code_sha256(code):
    norm = fcp_enroll_code_normalize(code)
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("ascii")).hexdigest()


def _error(result):
    body = result.get("json") if isinstance(result, Mapping) else None
    if isinstance(body, Mapping) and isinstance(body.get("error"), Mapping):
        return body["error"]
    return {}


def _take_vars(answer):
    """The listed keys of a 200 answer, or (None, sentence)."""
    if not isinstance(answer, Mapping):
        return None, "FCP's enrollment answer was not JSON: nothing was changed on this machine; run the installer again."
    version = answer.get("enrollContractVersion")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        return None, "FCP's enrollment answer carries no contract version: this FCP and this node role release do not match."
    if version > ENROLL_CONTRACT_VERSION:
        return None, (
            "FCP answered in enrollment contract %d and this node role release knows only %d: "
            "update the release FCP pins, then make a new code (this one is used)." % (version, ENROLL_CONTRACT_VERSION)
        )
    given = answer.get("vars")
    if not isinstance(given, Mapping):
        return None, "FCP's enrollment answer carries no vars: this FCP and this node role release do not match."
    taken = {}
    for key in ALLOWED_KEYS:
        if key not in given or given[key] is None:
            continue
        value = given[key]
        if not isinstance(value, str):
            return None, "FCP's enrollment answer carries a %s that is not text: this FCP and this node role release do not match." % key
        value = value.strip()
        if value:
            taken[key] = value
    missing = [k for k in REQUIRED_KEYS if k not in taken]
    if missing:
        return None, "FCP's enrollment answer lacks %s: this FCP and this node role release do not match." % ", ".join(missing)
    if not taken["fcp_api_url"].startswith(("https://", "http://")):
        return None, "FCP's enrollment answer names no usable FCP address: this FCP and this node role release do not match."
    return taken, None


def _persisted_vars(persisted):
    """The vars of a persisted state when they are complete, else None."""
    if not isinstance(persisted, Mapping):
        return None
    pv = persisted.get("vars")
    if not isinstance(pv, Mapping):
        return None
    out = {k: pv[k] for k in ALLOWED_KEYS if isinstance(pv.get(k), str) and pv[k]}
    if any(k not in out for k in REQUIRED_KEYS):
        return None
    return out


def fcp_enroll_outcome(result, persisted=None, code_sha256=""):
    if not isinstance(result, Mapping):
        result = {}
    try:
        status = int(result.get("status", -1))
    except (TypeError, ValueError):
        status = -1
    err = _error(result)
    code = err.get("code") if isinstance(err.get("code"), str) else ""

    if status == 200:
        taken, problem = _take_vars(result.get("json"))
        if problem:
            return {"action": "stop", "message": problem}
        return {"action": "take", "vars": taken}

    if status == 409 and code in ("node_enroll.used", ""):
        pv = _persisted_vars(persisted)
        same = (
            pv is not None
            and isinstance(code_sha256, str)
            and len(code_sha256) == 64
            and persisted.get("codeSha256") == code_sha256
        )
        if same:
            return {"action": "reuse", "vars": pv}
        return {
            "action": "stop",
            "message": "This enrollment code was used already, and not by an earlier run on this machine: %s." % _MAKE_NEW,
        }

    if status == 404:
        msg = "FCP does not know this enrollment code (mistyped, replaced by a newer code, or its backend was removed): check it, or %s." % _MAKE_NEW
    elif status == 410:
        msg = "This enrollment code expired (a code lasts 30 minutes): %s." % _MAKE_NEW
    elif status == 429:
        details = err.get("details") if isinstance(err.get("details"), Mapping) else {}
        wait = details.get("retryAfterMs")
        if isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait > 0:
            minutes = int(math.ceil(wait / 60000.0))
            msg = "FCP refuses more enrollment attempts from this address for now: run the installer again in %d minute%s." % (
                minutes, "" if minutes == 1 else "s")
        else:
            msg = "FCP refuses more enrollment attempts from this address for now: run the installer again later."
    elif status == 503:
        msg = "This FCP cannot check enrollment codes (it is not set up for them yet): ask its admin, or use With Ansible in FCP."
    elif status == 421:
        # FCP answers enrollment only through its node API origin and says
        # which one (node_enroll.wrong_origin); the code was not looked at.
        said = err.get("message") if isinstance(err.get("message"), str) else ""
        said = " ".join(said.split()).rstrip(".")[:200]
        msg = "FCP answers enrollment only at its node address, not at the one this command used%s: copy the whole command from FCP again (the code was not used)." % (
            (" (FCP says: %s)" % said) if said else "")
    elif status == 400:
        msg = "FCP could not read the enrollment request: this FCP and this node role release do not match."
    elif status <= 0:
        msg = "FCP could not be reached to trade the enrollment code: check this machine's network and run the same command again."
    else:
        msg = "FCP answered the enrollment with HTTP %d%s: run the same command again, or %s." % (
            status, (" (%s)" % code) if code else "", _MAKE_NEW)
    return {"action": "stop", "message": msg}


def fcp_enroll_state(given_vars, code_sha256):
    return {
        "enrollStateVersion": STATE_VERSION,
        "codeSha256": code_sha256,
        "vars": {k: given_vars[k] for k in ALLOWED_KEYS if k in given_vars},
    }


def fcp_enroll_state_parse(b64):
    if not isinstance(b64, str) or not b64:
        return {}
    try:
        data = json.loads(base64.b64decode(b64).decode("utf-8"))
    except Exception:
        return {}
    if not isinstance(data, Mapping) or data.get("enrollStateVersion") != STATE_VERSION:
        return {}
    if _persisted_vars(data) is None:
        return {}
    return {
        "enrollStateVersion": STATE_VERSION,
        "codeSha256": data.get("codeSha256") if isinstance(data.get("codeSha256"), str) else "",
        "vars": _persisted_vars(data),
    }


_NEW_CODE = (
    "make a new install code for this node in FCP (Admin -> Servers, the backend, "
    "Add a node, the same name) and run the installer again"
)


def fcp_token_renew_outcome(result):
    if not isinstance(result, Mapping):
        result = {}
    try:
        status = int(result.get("status", -1))
    except (TypeError, ValueError):
        status = -1
    err = _error(result)
    code = err.get("code") if isinstance(err.get("code"), str) else ""
    body = result.get("json")
    if status == 200 and isinstance(body, Mapping):
        if body.get("renewed") is True:
            token = body.get("token")
            if isinstance(token, str) and token.startswith("fsv1_") and len(token) > 5:
                return {"action": "take", "token": token}
            return {"action": "warn", "message": "FCP renewed this node's token but its answer carries no usable token: going on with the current one."}
        if body.get("renewed") is False:
            return {"action": "keep"}
    if status == 401:
        return {
            "action": "stop",
            "message": "FCP no longer accepts this node's token (it expired or was revoked): %s." % _NEW_CODE,
        }
    if status == 404:
        return {
            "action": "note",
            "message": "FCP did not renew this node's token (an FCP without renewal, or a node it does not know yet): going on with it.",
        }
    if status == 409 and code == "servers.token_replaced":
        return {
            "action": "warn",
            "message": "FCP says a newer token replaced the one this machine keeps, and it stops within a day: %s." % _NEW_CODE,
        }
    if status <= 0:
        what = "could not be reached"
    else:
        what = "answered HTTP %d%s" % (status, (" (%s)" % code) if code else "")
    return {
        "action": "warn",
        "message": "FCP %s when asked to renew this node's token: going on with the current one; the next run tries again." % what,
    }


def fcp_enroll_state_renewed(persisted, token):
    pv = _persisted_vars(persisted)
    if pv is None or not isinstance(token, str) or not token.startswith("fsv1_"):
        return {}
    given = dict(pv)
    given["fcp_api_token"] = token
    code_sha = persisted.get("codeSha256") if isinstance(persisted.get("codeSha256"), str) else ""
    return fcp_enroll_state(given, code_sha)


class FilterModule(object):
    def filters(self):
        return {
            "fcp_enroll_code_normalize": fcp_enroll_code_normalize,
            "fcp_enroll_code_sha256": fcp_enroll_code_sha256,
            "fcp_enroll_outcome": fcp_enroll_outcome,
            "fcp_enroll_state": fcp_enroll_state,
            "fcp_enroll_state_parse": fcp_enroll_state_parse,
            "fcp_token_renew_outcome": fcp_token_renew_outcome,
            "fcp_enroll_state_renewed": fcp_enroll_state_renewed,
        }
