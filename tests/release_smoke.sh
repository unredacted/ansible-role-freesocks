#!/bin/sh
# tests/release_smoke.sh - run a release tarball's local-run.yml the way FCP's
# one-line installer does (install/node.sh), against tests/mock_fcp.py, on the
# ansible-core of the Debian it runs on (12: 2.14, 13: 2.19). For CI containers
# (.github/workflows/ci.yml, release.yml): it must run as root, and it writes
# under /etc/freesocks and /opt/remnanode.
#
#   tests/release_smoke.sh dist/ansible-role-freesocks-<version>.tar.gz
#
# (1) a refused code (expired) stops with FCP's one sentence, before anything
#     is kept on the machine;
# (2) a good code is traded as the first FCP call and the token is kept in a
#     0600 root file in a 0700 directory, without the code; the run goes on
#     into the deploy (takeover inspection with the vendored community.docker)
#     and stops at the node name the mock hands out on purpose (not a name a
#     node can have), so nothing heavier runs in a container;
# (3) the same code again (409 used) goes on with the kept token to the same
#     point;
# the output of every run holds neither the code nor the token.
set -eu

tarball=$1
here=$(cd "$(dirname "$0")" && pwd)
asset=$(basename "$tarball")
version=${asset#ansible-role-freesocks-}
version=${version%.tar.gz}
port=8899
mock="http://127.0.0.1:${port}"
code_ok="FSE-SM0K-E7ST"
code_old="FSE-0LD0-C0DE"
token="fsv1_smoke_token_value"

fail() { echo "SMOKE FAILED: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || fail "run as root (in a CI container)"

# The installer checks the pinned SHA-256 before extracting.
(cd "$(dirname "$tarball")" && sha256sum -c "${asset}.sha256") || fail "sha256"

work=$(mktemp -d)
chmod 0700 "$work"
python3 "$here/mock_fcp.py" "$port" >"$work/mock.log" 2>&1 &
mock_pid=$!
# SMOKE_LOG_DIR: keep the runs' output there (for a failure in CI).
trap 'kill $mock_pid 2>/dev/null || true; [ -z "${SMOKE_LOG_DIR:-}" ] || cp "$work"/*.log "$SMOKE_LOG_DIR"/ 2>/dev/null || true; rm -rf "$work"' EXIT
i=0
until curl -fsS "$mock/__state" >/dev/null 2>&1; do
  i=$((i + 1)); [ $i -lt 50 ] || fail "mock FCP did not start"; sleep 0.2
done

tar -xzf "$tarball" -C "$work"
top="$work/ansible-role-freesocks-$version"
[ -f "$top/local-run.yml" ] || fail "no local-run.yml at the release root"

mint() {
  curl -fsS -X POST -H 'content-type: application/json' "$mock/__enroll_code" -d "$1" >/dev/null
}
# The name is not one a node can have: the run stops at identity.yml, right
# after the enrollment and the takeover inspection.
mint "{\"code\":\"$code_ok\",\"token\":\"$token\",\"slug\":\"panel-a\",\"mode\":\"privacy-reality\",\"name\":\"no!\"}"
mint "{\"code\":\"$code_old\",\"slug\":\"panel-a\",\"mode\":\"privacy-reality\",\"name\":\"late-node-one\",\"state\":\"expired\"}"

run() {  # run <code> <log>
  umask 077
  printf '{"fcp_enroll_code": "%s", "fcp_api_url": "%s"}\n' "$1" "$mock" >"$work/enroll.json"
  chmod 0600 "$work/enroll.json"
  set +e
  ANSIBLE_COLLECTIONS_PATH="$top/collections" ANSIBLE_NOCOLOR=1 \
    ansible-playbook -i localhost, -c local -e @"$work/enroll.json" "$top/local-run.yml" >"$2" 2>&1
  rc=$?
  set -e
  echo "$rc"
}

clean_output() {  # clean_output <log>
  for needle in "$token" SM0K E7ST 0LD0 C0DE; do
    if grep -q -- "$needle" "$1"; then fail "the output holds '$needle' ($1)"; fi
  done
}

state=/etc/freesocks/enroll/fcp.json

# (1)
rc=$(run "$code_old" "$work/run1.log")
[ "$rc" -ne 0 ] || fail "(1) an expired code did not stop the run"
grep -q "This enrollment code expired (a code lasts 30 minutes)" "$work/run1.log" || { cat "$work/run1.log"; fail "(1) no plain sentence"; }
[ ! -e "$state" ] || fail "(1) a refused code left $state"
clean_output "$work/run1.log"
echo "(1) an expired code stops with one sentence, nothing kept"

# (2)
rc=$(run "$code_ok" "$work/run2.log")
[ "$rc" -ne 0 ] || fail "(2) expected the stop at the node name"
grep -q "node_name must be 3 to 30 plain characters" "$work/run2.log" || { cat "$work/run2.log"; fail "(2) did not reach the node name check"; }
[ "$(stat -c '%a %U' "$state")" = "600 root" ] || fail "(2) $state is $(stat -c '%a %U' "$state")"
[ "$(stat -c '%a %U' "$(dirname "$state")")" = "700 root" ] || fail "(2) its directory is $(stat -c '%a %U' "$(dirname "$state")")"
grep -q "\"$token\"" "$state" || fail "(2) the token is not kept"
if grep -qi "sm0k" "$state"; then fail "(2) the code is in $state"; fi
python3 - "$mock" <<'EOF' || fail "(2) the exchange was not the first FCP call"
import json, sys, urllib.request
s = json.load(urllib.request.urlopen(sys.argv[1] + "/__state"))
api = [r for r in s["requests"] if r["path"].startswith("/api/")]
assert api and api[0]["path"] == "/api/v1/node-enroll/exchange", api[:3]
assert s["enroll_exchanges"] == 2, s["enroll_exchanges"]
EOF
clean_output "$work/run2.log"
echo "(2) the code traded first, the token kept 0600 root in 0700, the run went on into the deploy"

# (3)
rc=$(run "$code_ok" "$work/run3.log")
grep -q "going on with the token kept from it" "$work/run3.log" || { cat "$work/run3.log"; fail "(3) the rerun did not reuse the token"; }
grep -q "node_name must be 3 to 30 plain characters" "$work/run3.log" || fail "(3) the rerun did not reach the same point"
clean_output "$work/run3.log"
echo "(3) the same code again goes on with the kept token"

ansible --version | head -1
echo "release smoke passed: $asset"
