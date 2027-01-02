# ansible-role-freesocks

[![CI](https://github.com/unredacted/ansible-role-freesocks/actions/workflows/ci.yml/badge.svg)](https://github.com/unredacted/ansible-role-freesocks/actions/workflows/ci.yml)

An Ansible role that bootstraps a [FreeSocks](https://freesocks.org/) proxy node (a Remnawave / Xray-core node) and enrolls it with the [FreeSocks Control Plane](https://freesocks.org/) (FCP).

**Version 2 does one thing: the machine.** It installs Docker and the node container, a front server (nginx, or Caddy) and a decoy site when the mode wants one, a local Cloudflare WARP egress proxy on a Freedom node when FCP asks for one, a DNS resolver on loopback, lets in the ports FCP lists for the node, and tells FCP "here I am". FCP owns everything on the backend (the profile, its transports, the mode groups, the addresses), the origin DNS record of a WebSocket node, the fronting (Cloudflare, Fastly, L4 edges) and the release to members. The role never talks to the backend: the node secret comes from FCP with the machine configuration. This is the bootstrap contract v2 (FCP `docs/servers.md`, "Node lifecycle").

Version 1 (Outline, hostname rotation, backend-to-backend migration, the role writing the backend) lives on the `v1` tag.

## Modes

A node serves one **connection mode**: one of the modes the backend was set up for in FCP (Admin -> Servers, "Set up this backend"). The role is told the mode (`node_mode`) and nothing else about the shape: FCP's bootstrap answer says whether a front server and which routes are wanted.

| Mode (the defaults) | What the machine runs                                       | What FCP does after                                 |
| ------------------- | ----------------------------------------------------------- | --------------------------------------------------- |
| `privacy-reality`   | REALITY on 443                                              | creates its addresses for members, tests, releases  |
| `freedom-reality`   | REALITY on 443, reached through an L4 edge                  | an L4 edge in front of it                           |
| `freedom-xhttp`     | XHTTP under REALITY on 443, reached through an L4 edge      | an L4 edge in front of it                           |
| `freedom-ws`        | WebSocket on loopback behind the front server (TLS for the origin name) | origin DNS record, an L7 edge (Cloudflare or Fastly) |

A node never reaches a member before an operator approves it in Admin -> Servers. A backend that already has nodes is adopted in FCP, never re-bootstrapped. The role runs on a **new** machine, on one it set up before, or, once an admin hands an adopted node over in FCP, on that node's machine ([Taking over an adopted node](#4-taking-over-an-adopted-node)).

## Requirements

- Debian 12 or 13, Python 3, ports **80 and 443 free** on a node whose mode runs a front server (HTTP-01 on 80, TLS on 443)
- Controller: ansible-core >= 2.14 and the collections in `requirements.yml` (the [one-line installer](#installing-a-node-with-one-line) needs neither: it brings both):
  ```sh
  ansible-galaxy collection install -r requirements.yml
  ```
- In FCP: the panel registered under Backend servers, **Set up this panel** done (Admin -> Servers), and a token for the role (below).
- A host firewall the role can keep its rules in (ufw, firewalld or nftables), or none: see [Firewall](#firewall). SSH, the node API port (2222) and port 80 on a front node stay yours to open. With `node_address_interface` set, the role keeps the node API port to that interface (see [The node API port](#the-node-api-port)).

## Installing a node with one line

On a fresh Debian 12 or 13 server, as root, with the command FCP shows when you add a node (Admin -> Servers, the backend, **Add a node**):

```sh
curl -fsSL https://fcp.example.org/install/node.sh | sudo sh -s -- FSE-XXXX-XXXX
```

`FSE-XXXX-XXXX` is an enrollment code: it is single use, lasts 30 minutes, and is tied to the backend, the node's mode and name, and optionally the ACME email and the machine's public IPv4. FCP's script installs Debian's own `ansible-core` (and `python3-requests`, which the role needs to read a Docker that is already on the machine), downloads a pinned [release](#releases) of this role (checking its SHA-256), and runs the release's `local-run.yml` on the machine itself. The code is handed over in a root-only file, never on a command line.

The role then:

1. **Trades the code for this node's own token.** Its first call to FCP is `POST /api/v1/node-enroll/exchange`. The answer carries the token (`admin:edges:register`, bounded to this backend and node name), the panel slug, the node's name and mode, and the optional email and address. Only those keys are taken.
2. **Keeps the token root-only**, before any other call to FCP: `/etc/freesocks/enroll/fcp.json` (0600, in a 0700 directory) holds the token, the vars it came with, FCP's address, and the SHA-256 of the code, never the code itself.
3. **Deploys the node** as in [Deploy](#2-deploy), with what FCP's answer said.

Running the same command again, after a run that stopped, is fine: FCP answers that the code was used, and the role recognizes the code it traded and goes on with the kept token. Any other refusal stops the run with one sentence:

| FCP says               | What to do                                                           |
| ---------------------- | -------------------------------------------------------------------- |
| unknown code (404)     | Check it, or make a new one (a newer code for the node replaces it)  |
| used (409), elsewhere  | Make a new one                                                       |
| expired (410)          | Make a new one (a code lasts 30 minutes)                             |
| too many tries (429)   | Run it again after the wait the message names                        |
| not set up (503)       | FCP has no enrollment set up: ask its admin, or use With Ansible     |

Later runs on the machine need no code: the kept token is used, with the ACME email and public address FCP gave with the code (a value passed with `-e` wins).

```sh
ansible-playbook -i localhost, -c local /path/to/ansible-role-freesocks-<version>/local-run.yml -e operation_mode=update
```

The code and the token never reach the output: every task that holds one carries `no_log`, and a structural test (`tests/no_log_guard.py`) fails on any that does not. A `wipe` removes the kept token once FCP has retired the node. Revoking the token in FCP (Tokens) cuts the machine off like any token.

### The kept token renews itself

The token the code was traded for expires a year after FCP minted it. Each `deploy` or `update` run that uses the kept token first asks FCP to renew it (`POST .../nodes/by-name/{name}/token`, FCP `docs/servers.md` "The node's token"), before any other call:

- A token younger than 30 days is left alone.
- An older one is replaced by a new one that expires a year later. The role writes it to `fcp.json` (0600, the rest of the file kept) and only then uses it. FCP keeps the old token working until the new one is first used, then a day more, so a run that stops in between goes on with the old one next time.
- FCP no longer accepts the token (401: it expired or was revoked): the run stops. Make a new install code for the node (the same name) and run the installer again.
- Anything else (an FCP without renewal, a node FCP does not know yet, FCP unreachable): the run notes or warns and goes on with the current token; the next run tries again.

A node whose role has not run for about eleven months is flagged on FCP's Tokens page and in its alerts before its token ends: run `operation_mode=update` on it. A token given in the inventory (`fcp_api_token`, the vault) is never renewed: the role cannot rewrite a vault.

## Quick start

### 1. A token

The role only uses its node's own routes (`/api/v1/admin/servers/{slug}/nodes/by-name/{name}`, FCP `docs/servers.md` "Node registration (contract v2)"). Either the fleet token (`admin:servers:write`, which reads the node's view too) or, better, an `admin:edges:register` token minted with a registration boundary: this backend and this node name (the inventory host name, unless you pass `node_name`). `admin:servers:manage` is no role token: FCP bounds it like the register scope, so on its own it acts for no node and never reaches the node secret. From the control plane (through the deployer container, never a bare `bunx`):

```bash
docker compose -f docker-compose.stack.yml --env-file .env.beta run --rm --no-deps --entrypoint bash deployer -c 'export CONVEX_SELF_HOSTED_ADMIN_KEY="$(grep "|" /keys/admin_key | tail -n1 | tr -d "[:space:]")" && bunx convex run adminApi:mintAutomationToken '"'"'{"scopes":["admin:edges:register"],"registerBackendSlugs":["remnawave-primary"],"registerNodeNames":["quiet-falcon-nest"]}'"'"''
```

Vault it as `fcp_api_token`. Add `admin:status:read` to its scopes if you turn on `fcp_status_gate`.

How long a vaulted token works (FCP `docs/servers.md` "Token lifetime"):

- **The fleet token** (`admin:servers:write`, or any scope but `admin:edges:register`) stops working when the admin who minted it is deactivated. Minted on FCP's Tokens page it expires within a year (FCP refuses a longer expiry for an admin scope); `mintAutomationToken` may mint one with no expiry. Before deactivating an admin, FCP's dialog names the tokens that stop with them: make new ones first.
- **A node's register token** (`admin:edges:register`, bounded) outlives the admin who minted it. Its expiry is optional and the role does not renew a vaulted one: give it one you will see coming, or none.
- FCP's Tokens page and its alerts flag every token used in the last 30 days that expires within 30 days, or that stopped with its maker. Mint a new one, vault it, and run again.

### 2. Deploy

```yaml
# group_vars/nodes.yml
fcp_api_url: "https://fcp.example.org"
fcp_api_token: "{{ vault_fcp_api_token }}"
fcp_remnawave_panel_slug: "remnawave-primary"
remnawave_caddy_email: "ops@example.org"
```

```sh
# a direct node
ansible-playbook playbook.yml -e target=node1 -e operation_mode=deploy -e node_mode=privacy-reality

# a WebSocket node (FCP makes its origin name; or set node_origin_hostname)
ansible-playbook playbook.yml -e target=node2 -e operation_mode=deploy -e node_mode=freedom-ws

# an edge-fronted REALITY node on a tailnet: the backend dials the overlay address, edges dial the public one
ansible-playbook playbook.yml -e target=node3 -e operation_mode=deploy -e node_mode=freedom-reality \
  -e node_address_interface=tailscale0 -e node_public_address=203.0.113.7
```

The run persists the node's name on the machine first, enrolls the node, fetches its machine configuration and secret, lets in the ports FCP lists for it, starts the container (and the front server when FCP declared an ingress, taking the other one out of the way, or takes both out of the way when it declared none), reports the applied revision and which ports the firewall lets in, and waits for FCP to find the machine ready. Then, in FCP: **Edges -> Protect a node** for an edge-fronted mode, and **Servers -> the node -> Approve and activate**.

A new node is named after its inventory host: the host `node1-relay-site` becomes the node `node1-relay-site` in FCP, unless `-e node_name=...` says otherwise. The name is taken as it is, never rewritten: a host name that is not 3 to 30 lowercase letters and digits with single hyphens between them (an address, a dotted name, uppercase, a longer one) stops the first run with a message asking for `-e node_name=...`. The role never makes a name up.

Running `deploy` again is how a machine change FCP made (a route, a port) is applied: the role reports only what it observes; FCP owns the settings. A run that stopped halfway resumes against the same node: the name and mode are read back from the machine, so later runs need neither. The mode is written only once FCP has accepted it, so a mode the backend is not set up for is corrected by running again with the right one.

A node an admin renamed in FCP keeps answering under its old name. The role follows the rename: the run goes on under the new name, the machine carries it (`.node_name`, the old one kept in `.node_former_names`), and an inventory that still says the old name resolves to the new one. A token bounded to several backends keeps acting under the old name only (FCP extends a boundary to the new name only for a token bounded to this backend alone); the run then goes on under the old name and says so.

A machine deployed before modes existed carries a purpose instead (`direct`, `front`, `relay`). Its mode is derived from `fcp_legacy_purpose_modes` (`privacy-reality`, `freedom-ws`, `freedom-reality`) and written on the first v2 run, so such a node stays deployable; pass `-e node_mode=...` when the backend names those modes otherwise.

### 3. Update, wipe

```sh
ansible-playbook playbook.yml -e target=node1 -e operation_mode=update   # pull the image again, re-report
ansible-playbook playbook.yml -e target=node1 -e operation_mode=wipe     # retire
```

`update` pulls `remnawave_node_image` again even when the machine has it, so a tag that moved brings its new image. The node container is recreated, dropping every open session, only for a change it runs: the container runs another image than the reference names now, the compose file's settings changed (a new image reference, a new secret, a new setting), or `-e force_reinstall_remnawave=true`. An `update` (or a repeat `deploy`) with nothing new leaves the running container alone, and the run says which and why.

If the run reports the node at another address than FCP has (a re-IP, a rebuilt host, a switch to `node_address_interface`), FCP holds the move for an admin and the backend keeps dialing the old address. The run then stops before it touches the node container, naming both addresses: approve the move in FCP (**Servers -> the node -> Approve the new address**, or **Reject** if the machine did not move), then run again.

A repeat `deploy` (or `update`) leaves the node's secret alone. FCP serves a new one on every run (the panel mints a new node certificate on each request), and writing it out would recreate the container and drop every open session. The node keeps the one it has while it is for the same panel CA and JWT key and its certificate (three years) has started and has at least `remnawave_node_secret_min_days` left; otherwise, or with `-e remnawave_node_rotate_secret=true` (or `force_reinstall_remnawave`), it gets FCP's new one and the container is recreated. The run says which, and why, never the secret.

`wipe` asks FCP to retire the node. A node that was ever live (or has anything of it still out there) stops the run until an operator decides its retirement in Servers; afterwards FCP tears down what it made, the machine is cleaned up, and FCP is told.

### 4. Taking over an adopted node

An **adopted** node is one FCP took over from the backend as it ran: a machine set up by the v1 role or by hand, which the v2 role never ran. FCP refuses the role there (`servers.node_adopted`) until an admin hands the node over. The takeover then brings the machine under the role, with the same setup as every other node: compose layout, firewall rules, front server configuration, kernel settings and WARP egress.

1. **In FCP**, open the node (Admin -> Servers) and press **Hand this node to the node role**. FCP then accepts the role's enrollment under the node's existing name, and only from the same machine in the same mode: the management address and public IPv4 it was adopted with (`servers.takeover_mismatch` otherwise, and nothing changes). The node page shows the addresses it expects.
2. **Preview** the run. It changes nothing on the machine, restarts nothing and makes no write to FCP:
   ```sh
   ansible-playbook playbook.yml -e target=node4 -e operation_mode=deploy \
     -e node_name=amber-tide-reef -e node_mode=freedom-ws -e node_machine_name=node4.example.org \
     -e node_management_address=100.64.0.9 -e freesocks_takeover_preview=true
   ```
   The preview lists what the real run would do:
   - which node container is stopped and removed, and which compose file is set aside;
   - the compose lines that change (the node secret masked), the node port and the image, including a rewrite that changes only comments or spacing;
   - whether the container is recreated: only when what docker compose reads from the file changes, or the node runs from another compose project (a comment a newer template adds rewrites the file but leaves the container running);
   - the role's firewall object and the ports it lets in (with nftables, whether the ruleset accepts the role's set);
   - the front server and its certificate, and whether nginx restarts (a new or changed unit drop-in drops its sessions once) or only reloads;
   - the kernel settings, whether the role's drop-in is written or rewritten so they hold after a reboot, the BBR boot module file, and the default routes' interfaces that get the fq qdisc (a preview cannot read a qdisc, so it names them; their queued packets drop once, connections stay up);
   - the packages it would install (Docker's, unless the docker CLI and its Compose v2 plugin are there);
   - whether WARP egress applies, and what the DNS redirect would do if FCP asks for it.

   It ends with whatever would stop the real run, or with "Nothing stops the real run". Use the same values in both runs, as the node page's command gives them: `node_name` (the adopted node's name in FCP, never a new one), `node_mode` (its mode), `node_machine_name` (the machine name entered when handing it over, compared case-insensitively), and `node_management_address` (character for character) with `node_public_address` when FCP names one.
3. **Run it** with the same command, without `freesocks_takeover_preview`. Before anything changes, the run checks:
   - the name and mode are given;
   - one node container runs;
   - the front server that runs is the one `remnawave_front_server` names;
   - FCP knows the node and its view says it was handed over (an FCP whose view of the node carries no `takeover` predates this and cannot take a node over);
   - the management address and public IPv4 this run would report are the ones FCP takes the node over from (character for character), and a machine name is sent (FCP compares it with the one entered in FCP);
   - the origin name that front server serves is FCP's.

   It then enrolls the machine (FCP's first applied report completes the takeover) and keeps the node's settings:
   - **Port.** The node port FCP's bootstrap answer names (the panel node's current one).
   - **Firewall confirmations.** FCP moves the node's waiting port-change confirmations to the role at enrollment; the first applied report's ports confirm them, as for any node the role runs.
   - **Secret.** The node's own secret, while it is for the same panel and still valid.
   - **Front server.** nginx where nginx runs (never swapped to Caddy), or Caddy where Caddy runs (pass `-e remnawave_front_server=caddy` for that run), with its certificate, as long as the origin name is the same. nginx must run from the role's configuration (`/etc/nginx/freesocks/nginx.conf`, as the role's nginx tasks, `tasks/setup/nginx.yml`, write it). An nginx set up some other way stops the run: it would need a new configuration and a new certificate.
   - **Container.** After the new image is pulled, a node container that is not the role's compose project (another directory, another project name, `docker run`) is stopped and removed, and its compose file is set aside as `<file>.pre-takeover`, so two nodes never bind the same port. The role's container then comes up from `/opt/remnanode/docker-compose.yml`. A container already in `/opt/remnanode` (the role's compose project) is recreated only when what docker compose reads from its file changes (the image, the port, the secret, any setting); a file that differs in comments or spacing only is rewritten and the container left running. A recreated container drops its open sessions once.
4. **Check the node page** in FCP: the takeover is done, the stage is back at machine ready or later, and no port change is waiting on the node. From then on the machine is the role's (`.applied_revision`), and later runs are ordinary deploys and updates.

To go back by hand before the first run finished: stop the role's container (`docker compose -f /opt/remnanode/docker-compose.yml down`), then run `docker compose -f <file>.pre-takeover -p <project> up -d`.

## Firewall

FCP moves a transport to another port only once every node serving it says its firewall lets the new port in (FCP `docs/servers.md` "Firewall acknowledgement"). The node's view and the bootstrap answer list `firewall.ports` (`{port, protocol, reason}`, `protocol` being `tcp` or `udp`): each port the node serves (`serving`) and each port a staged change waits for on this node (`pending`). On every `deploy` and `update` run the role lets each listed port in, with its own protocol and from anywhere, before the node starts and before it reports, then names in the applied report the ports it can stand behind. That report is what confirms a waiting change.

**A port is a port and a protocol.** 443/udp (Hysteria 2) and 443/tcp (REALITY) are two entries everywhere: what FCP lists, what the role opens, what it closes, what it protects and what it reports. An entry FCP lists without a protocol is TCP; a protocol the role cannot open (neither `tcp` nor `udp`) is left out, said so, and never reported, so its change keeps waiting.

The applied report (`POST …/applied`) carries exactly what is open after the run, each entry naming its protocol:

```json
{"appliedRevision": 7, "nodeStarted": true,
 "firewall": {"ports": [{"port": 443, "protocol": "tcp"}, {"port": 443, "protocol": "udp"}]}}
```

FCP confirms a UDP requirement only from an entry that names `udp` (it reads an entry without a protocol as TCP only). The entries are sorted by port, then protocol, one per (port, protocol).

**Where the rules go** (`fcp_firewall_backend`). The role keeps one object in the host firewall and never touches anything else: no rule of yours, no default policy, and it never installs, enables, starts or flushes a firewall.

| Backend     | What the role owns                                                                                          |
| ----------- | ----------------------------------------------------------------------------------------------------------- |
| `ufw`       | The application profile `freesocks-fcp` (`/etc/ufw/applications.d/`; one entry per protocol, `ports=443,8443/tcp\|443/udp`, which ufw expands to one rule tuple each) and the one rule `ufw allow freesocks-fcp`. On an inactive ufw the rule waits for it. |
| `firewalld` | The service `freesocks-fcp` (`/etc/firewalld/services/`; `<port protocol="tcp\|udp" port="…"/>`) in `fcp_firewall_firewalld_zone` (default: the default zone), permanent and runtime. A change to the list reloads firewalld. |
| `nftables`  | The sets `freesocks_fcp` (TCP) and `freesocks_fcp_udp` (UDP) in `fcp_firewall_nftables_file`, which your ruleset includes once (below). The role rewrites the file and the live sets in one transaction, never reloading your ruleset. |
| `none`      | Nothing.                                                                                                    |
| `auto`      | The default: firewalld if it runs, else ufw if it is active, else nftables if `nftables.service` is active, else `none`. |

An `accept` in a table of the role's own would not get past your input chain's drop, so with nftables the sets live in your table. Wire them once, then load the ruleset (the role writes the file first, so it exists before you include it):

```
table inet filter {
    include "/etc/nftables.d/freesocks-fcp.nft"
    chain input {
        type filter hook input priority filter; policy drop;
        ...
        tcp dport @freesocks_fcp accept
        udp dport @freesocks_fcp_udp accept
    }
}
```

A set counts as wired only when a chain on the input hook of that table holds exactly `tcp dport @freesocks_fcp accept` (UDP: `udp dport @freesocks_fcp_udp accept`; a counter allowed); a mention anywhere else (a drop, a chain off the hook) does not. Each set counts on its own. An explicit `nftables` whose ruleset does not use the TCP set stops the run and says how to wire it, and so does one that does not use the UDP set once FCP lists a UDP port for the node; under `auto` the role reports nothing for an unwired set instead (TCP ports are still reported when only the UDP set is unwired).

**Upgrading a ruleset wired for TCP only.** Run the role once with this release: it rewrites the file with both sets, and a ruleset that only lets `@freesocks_fcp` in keeps working for TCP. Then add `udp dport @freesocks_fcp_udp accept` to the input chain and reload (the include now brings the UDP set). Until you do, a UDP port FCP lists is neither let in nor reported, and FCP keeps waiting on this node; with `fcp_firewall_backend: nftables` the run stops and says what to add.

**Closing.** A port FCP no longer lists (the old port once a change is sent) leaves the role's object, by port and protocol: FCP dropping 443/udp closes 443/udp and leaves 443/tcp. SSH (22 and `ansible_port`) and the node API port (both TCP) and `fcp_firewall_protected_ports` never do, and an empty list from FCP is taken as a gap, not as "close everything". `wipe` empties the object (protected ports kept).

**Switching backends.** The machine records which backends hold the role's rules (`/opt/remnanode/.firewall_backends`). When the backend changes (you set another, or `auto` now finds another firewall), the object in the old one is pruned on every run as FCP stops listing its ports, never added to, and forgotten once empty; `wipe` empties it too. A stopped firewalld is remembered and pruned once it runs again.

**What the report claims.** A listed port is reported open when the role's own rule took effect, or when you vouch for it (`fcp_firewall_assume_open`). With `none` (or nothing found by `auto`) the role opened nothing, and a firewall it cannot see, such as a provider's, may still drop a port: it reports only what you vouch for, and otherwise leaves `firewall` out of the report and says that the change waits on this node. Behind a provider firewall that filters (a cloud security group) set `fcp_firewall_provider_filter: true`: the role still opens its own rules but reports only what `fcp_firewall_assume_open` vouches for. A change staged while a run reports waits for the next run, which the run says.

| Variable                        | Default                              | What                                                                                   |
| ------------------------------- | ------------------------------------ | -------------------------------------------------------------------------------------- |
| `fcp_firewall_backend`          | `auto`                               | `auto`, `ufw`, `firewalld`, `nftables` or `none`                                       |
| `fcp_firewall_assume_open`      | `false`                              | What you vouch is open: `true` (every listed port), a list of ports, or `false`. A port is `{port: 443, protocol: udp}`, `'443/udp'` or a bare number (TCP): `[443, {port: 443, protocol: udp}]`, or from the command line `-e fcp_firewall_assume_open=443,443/udp` |
| `fcp_firewall_provider_filter`  | `false`                              | A provider firewall also filters the machine: report only what is vouched for          |
| `fcp_firewall_protected_ports`  | `[]`                                 | Ports never closed on the role's account, besides SSH and the node API port; as for `fcp_firewall_assume_open` (a bare number is TCP) |
| `fcp_firewall_firewalld_zone`   | the default zone                     | The firewalld zone the role's service goes in                                          |
| `fcp_firewall_nftables_table`   | `inet filter`                        | The family and table your input chain is in                                            |
| `fcp_firewall_nftables_file`    | `/etc/nftables.d/freesocks-fcp.nft`  | The role's set file (both sets)                                                        |

No firewall rule the role writes logs anything (the no-log posture of `remnawave_node_nftables_logging`).

### Upgrading: port changes wait on older nodes

A role that predates this release sends no `firewall` in its applied report, and FCP confirms nothing from such a report. So **until every node serving a transport runs this release, an FCP port change on that transport waits**, and the Servers page ("Port changes") names the node it waits on. Run `deploy` (or `update`) with this release on those nodes before changing a port; a node no role runs (adopted) is confirmed by an admin on the Servers page. Against an FCP that predates the firewall acknowledgement (no `firewall` in its answers) the role leaves the host firewall alone and reports nothing about it.

The same holds for UDP: a release of the role before UDP support skips every entry that is not TCP, so it neither opens a UDP port nor reports one. A UDP transport (Hysteria 2) added on a node waits until that node runs a release with UDP support.

## The node API port

The node binds its API (FCP's node port, 2222 by default) on every address: Remnawave has no listen-address setting. The API asks for the panel's client certificate, so nobody without it can use it, but a TLS server on that port asking for a client certificate is a recognisable mark of a proxy node to anyone scanning, and its TLS and HTTP code answers before any check.

When the panel reaches the node over an interface (`node_address_interface`, for example `tailscale0`), the role keeps the port to that interface and loopback (`remnawave_node_api_guard`, default `auto`):

- an nftables table of its own, `inet freesocks_node_api`, with one rule on the input hook (priority `filter - 20`): `tcp dport <node port> iifname != { "lo", "<interface>" } drop`. A drop holds in any table whatever your firewall accepts, so this works with every `fcp_firewall_backend`, `none` included;
- the ruleset in `remnawave_node_api_guard_file` (`/etc/freesocks/node-api-guard.nft`), checked with `nft -c` before it is written, and replacing the table in one transaction;
- the unit `freesocks-node-api-guard.service`, which loads it at boot before Docker starts the node, and again after `nftables.service` starts or restarts (a ruleset that begins with `flush ruleset` would otherwise take it away). A `nft flush ruleset` by hand removes it until the next run or boot.

It is written before the node starts, and a run checks the live table afterwards. `auto` with no `node_address_interface` (the panel dials the public address) and `off` take an earlier run's table, file and unit away; `on` without an interface stops the run. `wipe` removes it.

## Kernel settings

Before the node starts, the role writes one sysctl drop-in of its own (`node_sysctl_file`, `/etc/sysctl.d/60-freesocks-node.conf`) and applies it at once; the kernel loads it again at boot. Nothing else in `/etc/sysctl.d` is touched, apart from the front limits drop-in of a node with nginx in front (see [Front server](#front-server-caddy-or-nginx)), whose keys are different.

- **QUIC buffers** (`node_quic_buffers`, on by default). A QUIC transport (Hysteria 2 on UDP) asks for larger socket buffers than the kernel's default limit (about 208 KiB) allows, and drops datagrams under load without them. The role raises `net.core.rmem_max` and `net.core.wmem_max` to `node_quic_buffer_bytes` (16 MiB, quic-go's recommendation). It only ever raises: a larger limit the machine already has is written as it is.
- **Default UDP receive buffer** (`node_udp_buffers`, on by default). A program that does not ask for a socket buffer size gets `net.core.rmem_default`, about 208 KiB. The WARP client's MASQUE tunnel and the systemd-resolved stub listener never ask, and drop datagrams whenever they fall a few milliseconds behind (`ss -uamp` shows them as `d<count>` in `skmem`). The role raises `net.core.rmem_default` to `node_udp_buffer_bytes` (4 MiB). TCP sizes its own buffers from `tcp_rmem` and is not affected. It only ever raises. A program that is already running keeps its old buffer until it opens the socket again (a restart).
- **BBR** (`node_tcp_bbr`, on by default): `net.ipv4.tcp_congestion_control = bbr` and `net.core.default_qdisc = fq`, with `tcp_bbr` loaded now and at boot (`/etc/modules-load.d/freesocks-node.conf`). It covers every TCP transport: the node container and the front server use the host's network, so the host's setting is theirs. A kernel that offers no BBR (read from `net.ipv4.tcp_available_congestion_control` after loading the module) stops the run with a message; set `node_tcp_bbr: false` on such a machine. The run stops rather than skipping so that a node is never thought to run BBR when it does not.
  - **fq at once.** The kernel only uses `default_qdisc` when it makes a qdisc, so an interface that is up would keep its own until a reboot. The role gives fq to the interfaces of the default routes (IPv4 and IPv6) in the same run: `tc qdisc replace dev <if> root fq`, or `root mq` on a multiqueue interface so each queue gets fq. Packets queued on the interface at that moment are dropped once. An interface whose qdisc is not a kernel default (`pfifo_fast`, `fq_codel`, `pfifo`, or what `default_qdisc` was) is left alone and named in the run's output; so is one whose qdisc was attached by hand (a handle other than `0:`, which may carry options and filters), and one `tc` could not read.
  - **Turning it off.** `node_tcp_bbr: false` puts back what the kernel ran before the role first turned BBR on: the two values are read from the kernel at that moment (on a stock machine the distribution's default, usually `cubic` and `fq_codel`) and kept in `node_sysctl_previous_file`. The role sets them again, hands the interfaces it changed back to that qdisc, and removes the record and the module file. `tcp_bbr` stays loaded until the next boot, unused. A machine an earlier release of the role already gave BBR has no record of what came before: nothing is invented, turning it off there only removes the settings from the drop-in (the run says so), and the kernel takes its own defaults at the next boot.

- **TIME_WAIT reuse** (`node_tcp_tw_reuse`, on by default): `net.ipv4.tcp_tw_reuse = 1`, so new outgoing connections may reuse sockets waiting in TIME_WAIT (the kernel's default, `2`, allows it on loopback only). A REALITY transport opens a connection to its target for every handshake, to borrow the target's answer, and closes it; each such socket then waits 60 s in TIME_WAIT on the node. Toward one target address and port, the node can therefore hold only about one handshake per local port per minute: with the common range `15000-64000`, about 800 handshakes a second. Past that, `connect()` spends kernel CPU looking for a free port, handshakes stall, and clients retry, which adds handshakes. Reuse is safe for outgoing connections with TCP timestamps on (the kernel default). Turning it off removes the line from the drop-in; the kernel keeps `1` until the next boot.
- **Giving up on dead addresses** (`node_tcp_syn_retries`, `2` by default): `net.ipv4.tcp_syn_retries`, how often an outgoing connection that gets no answer asks again before it fails. The waits double from one second, so `2` gives up after 7 s. Xray tries a destination five times, cuts each try at 16 s and does not notice that the member has left, so with the kernel's `6` a dead address holds a session for about 80 s; with `2` it is about 37 s. It frees memory, not CPU. It covers every outgoing connection of the machine; a site behind a very lossy path can fail where it would have connected late (`3` gives up after 15 s). Empty leaves the kernel's own value alone.

Each run compares what the kernel runs with the drop-in and applies it again when they differ; a second run changes nothing. With all five off the drop-in (and the module file) is removed; the buffer sizes, TIME_WAIT reuse and the retries stay as they are until the next boot. `wipe` leaves all of it: harmless on a machine without the node.

| Variable                   | Default                                    | What                                                    |
| -------------------------- | ------------------------------------------ | ------------------------------------------------------- |
| `node_quic_buffers`        | `true`                                     | Raise the socket buffer limits for QUIC                 |
| `node_quic_buffer_bytes`   | `16777216`                                 | The limit for `net.core.rmem_max` and `wmem_max`        |
| `node_udp_buffers`         | `true`                                     | Raise the default socket receive buffer                 |
| `node_udp_buffer_bytes`    | `4194304`                                  | The size for `net.core.rmem_default`                    |
| `node_tcp_bbr`             | `true`                                     | BBR congestion control with the fq qdisc                |
| `node_tcp_tw_reuse`        | `true`                                     | Reuse TIME_WAIT sockets for outgoing connections        |
| `node_tcp_syn_retries`     | `2`                                        | Retries of an outgoing connection that gets no answer (1 to 6; empty: the kernel's) |
| `node_sysctl_file`         | `/etc/sysctl.d/60-freesocks-node.conf`     | The role's drop-in                                      |
| `node_sysctl_modules_file` | `/etc/modules-load.d/freesocks-node.conf`  | Loads `tcp_bbr` at boot (with `node_tcp_bbr`)           |
| `node_sysctl_previous_file` | `/etc/sysctl.d/60-freesocks-node.previous` | What the kernel ran before BBR (not loaded at boot)     |

## Front server: Caddy or nginx

A mode with an ingress (`freedom-ws`) puts a front server on the node: it ends TLS for the origin name with a certificate it takes itself (HTTP-01 on port 80), proxies each route FCP declared to its loopback inbound, and serves the [decoy site](#decoy-site) on every other path and Host. `remnawave_front_server` picks it:

- **`nginx`** (the default): nginx and its ACME module (`nginx-module-acme`) from nginx.org's stable repository, pinned over Debian's and added to unattended-upgrades, so its security releases install by themselves. The role's configuration is its own file (`remnawave_nginx_conf`, `/etc/nginx/freesocks/nginx.conf`) and the unit reads it through a drop-in that also confines the service (no new privileges, a read-only system, only the capabilities it needs); the package's `/etc/nginx/nginx.conf` is never edited, so an upgrade never stops at a configuration question, and an upgrade swaps the binary without dropping open sessions. A reload starts new workers and lets the old ones finish their sessions for up to `remnawave_nginx_worker_shutdown_timeout`.
- **`caddy`**: Caddy from its apt repository, `/etc/caddy/Caddyfile`. The default until 2026-11-17.

**The encrypted twin's route.** A mode that has an encrypted twin in FCP (VLESS Encryption inside the stream, so the CDN in front sees ciphertext only; FCP `docs/servers.md` "A mode's encrypted twin") puts a second route in the node's ingress, beside the mode's own: the twin's path to its own loopback port (for example `/wse` to `127.0.0.1:8444`). FCP hands it out from the node's first run, whenever the mode has a twin, so the front server is ready before the twin is switched on for the node in Admin -> Servers; switching it on or off needs no further run. A node whose last run came before its mode got the twin needs one `update` run to pick the route up. Until the twin is on for the node the path has nothing behind it, and the front server answers it as a dead upstream (502). The route is not a machine setting: nothing is approved again for it, and no port is opened for it (the twin listens on loopback only).

Switching a node from one to the other stops the old one (its open sessions drop), starts the new one and takes a new certificate for the origin name (Let's Encrypt allows five for the same name a week). The one a node does not run is stopped and its configuration removed; nginx is also masked there, because its package starts a stopped nginx on every upgrade. Caddy is removed entirely (`remnawave_caddy_purge`, on by default): the package purged with its user, ACME account and certificates, logs and configuration, and its apt repository and key.

**Upgrading from a Caddy default.** A node that runs Caddy because Caddy was the default moves to nginx on its next deploy or update: its sessions drop once, nginx takes a new certificate and Caddy is purged. To keep a node on Caddy, set `remnawave_front_server: caddy` for it.

**Sized for growth (nginx).** Every limit follows the machine, so more RAM or vCPUs raise them on the next run:

- connections: 32 per MiB of RAM in all (about 1M on 32 GiB; the sessions' own memory runs out well before), over one worker per vCPU with a quarter on top (`remnawave_nginx_max_connections` sets the total instead);
- each session reaches Xray from one of `remnawave_nginx_loopback_sources` loopback addresses (64): from a single address the host's ephemeral port range caps one inbound at about 49k sessions whatever the machine has;
- nginx moves `remnawave_nginx_relay_buffer_kb` (16 KiB) at a time between the edge and Xray, a full TLS record: with nginx's own default of 4 KiB a WebSocket download costs about twice the nginx CPU a GB (loopback test). A session can hold two such buffers;
- the kernel (`remnawave_front_kernel_tuning`, one drop-in `remnawave_front_sysctl_file` that only ever raises): listen and device backlogs, TIME_WAIT and orphan sockets, `tcp_mem` as shares of RAM (`remnawave_front_tcp_mem_percent`, 12.5/18.75/25 %) and the connection-tracking table (`remnawave_front_conntrack_per_mb`, 64 per MiB).

**Certificate and key exchange.** An ECDSA P-384 key (`remnawave_nginx_acme_key`, named in the configuration, not left to the module's default of P-256). Key exchange offers hybrid `X25519MLKEM768` first, then X25519, P-384 and P-521, and no P-256 (`remnawave_nginx_ecdh_curve`); this follows the NSA's December 2026 advisory (P-384 or stronger as the classical fallback). Caddy, where it runs, gets the same (`key_type p384` and the same curves). The ACME module answers HTTP-01 on port 80, keeps its account and certificates in `remnawave_nginx_acme_state_dir` (0700) and renews by itself. The applied report's `certificateReady` is whether the port serves a certificate for the origin name, looked for for up to a minute after a start.

**Logs.** No access log; the error log only at `crit` (`remnawave_nginx_error_log_level`): below that nginx writes the client's address into its error lines.

## Decoy site

Every non-transport path and Host gets the decoy: what anyone who probes `https://<origin or edge name>/` sees. This repository is public, so it ships **no decoy of its own**: anything generated from code published here can be read and fingerprinted by the people it is meant to fool.

- **No kit** (`remnawave_decoy_kit` empty, the default): the front server's own stock page, copied from its package (`/usr/share/nginx/html/index.html` with nginx, `/usr/share/caddy/index.html` with Caddy; `remnawave_decoy_stock_page` overrides). Countless fresh installs serve exactly that page.
- **A kit**, kept in private inventory: `remnawave_decoy_kit` is a directory of templates on the controller, and the playbook provides a filter named `decoy_kit` (in the `filter_plugins` directory next to the playbook, which Ansible loads by itself). `'<reference>' | decoy_kit` returns `{site: {...}, pages: [{template, dest, vars}]}`; the role renders each `template` from the kit to `dest` under the web root, with `site` and `page` (that page's `vars`) in scope. `dest` must be a relative path inside the web root and the pages must include `index.html`; a `404.html` becomes nginx's not-found page. Don't name a page variable after a dict method (`items`, `keys`, `values`): Jinja's `page.items` is the method.

The reference is picked at random once per machine and kept in `/opt/remnanode/.decoy_ref`, never derived from the node's name: the same site on every run and after a rename, another one on another machine (as far as the kit varies it). Files the site does not have (the maintenance page of earlier releases, another kit's pages) are removed.

## Members' addresses

Nothing on a node logs or lists members' addresses. FCP's config profile turns off Xray's logs and its online-address list, and the role gives the node container no added capability: the node software needs `NET_ADMIN` for that list. It needs it for two other things, which are off too:

- **Firewall plugins** (the panel's ingress and egress filters and torrent blocker). FCP uses none of them.
- **Closing a removed key's open connections.** A key that is disabled or deleted is refused on its next connection; one that is already open lasts until either side closes it, or Xray restarts.

Online counts in the panel and FCP come from traffic and keep working. A node deployed by an earlier release loses the capability on its next `deploy` or `update`, which recreates the container once.

**Behind a front server** a member's address never reaches the node's Xray at all. With nginx in front, every route clears each header in `remnawave_caddy_strip_request_headers` (`proxy_set_header <name> ""`, `grpc_set_header` for gRPC) and nothing adds one, so Xray sees every member as a loopback address. On a node whose mode runs Caddy, every route's `reverse_proxy` removes each request header in `remnawave_caddy_strip_request_headers` before the request goes to the loopback inbound, WebSocket upgrades included: Caddy proxies the upgrade request like any other and applies `header_up` to it. The default list holds every header an edge or a client may put the address in (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`, `True-Client-IP`, the edges' own client-IP headers, and the like). An edge strips what it can, but some add a header their own configuration cannot remove, so Caddy is the last place to drop it. A new name is one more line in the list; the render test fails if the default loses one it requires.

`X-Forwarded-For` goes too, including the one Caddy sets itself (the edge server's address: the Caddyfile trusts no proxy), so Xray sees every member as `127.0.0.1`. `X-Forwarded-Proto`, `X-Forwarded-Host` and `Via` stay; they carry no address. The Caddyfile sets no `trusted_proxies` or `client_ip_headers`, and even with them nothing would pass: `header_up` runs after Caddy sets its `X-Forwarded-*` headers. Caddy itself still receives the headers (it ends TLS), and writes no access log on a node (the Caddyfile has no `log` directive).

**Checking a node.** On the node, capture what reaches the transport's loopback port (the `reverse_proxy` port in `/etc/caddy/Caddyfile`, 8443 here):

```sh
tcpdump -i lo -A -s 0 -l 'tcp dst port 8443'
```

From another machine, send a WebSocket upgrade through the edge to the transport's path, with an address header of your own on top (192.0.2.1). curl prints `101`, then times out (it does not speak WebSocket):

```sh
curl -s --http1.1 --max-time 5 -o /dev/null -w '%{http_code}\n' \
  -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' \
  -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' -H 'X-Real-IP: 192.0.2.1' \
  https://front.example.org/ws
```

The capture shows the `GET /ws` upgrade with `Host`, `Upgrade`, `Connection`, `Sec-WebSocket-*`, `X-Forwarded-Proto`, `X-Forwarded-Host`, `Via` and whatever the edge adds that carries no address, and no header with an address in it: not your public address, not 192.0.2.1, no `X-Forwarded-For`. A capture without the `GET` is on the wrong port.

## Pulling the node image

Docker Hub limits anonymous pulls per IPv4 address and per IPv6 /64, and a machine often shares its /64 with its neighbours: the pull can be refused (`429 toomanyrequests`) over IPv6 while the machine's own IPv4 still has plenty. An image already on the machine is not pulled again (`update` and `force_reinstall_remnawave` do pull it). Otherwise the role tries, in order:

1. **A mirror** (`remnawave_docker_hub_mirror`), when set: a pull-through cache of Docker Hub, given as an image prefix (`mirror.example.org`, `registry.example.org/dockerhub`). The image is pulled through it and tagged under its own name, so compose finds it; the mirror's name is not kept. A mirror that fails hands over to Docker Hub. It is asked anonymously, or with root's own `docker login` for it.
2. **The registry**, logged in when `remnawave_docker_hub_username` and `remnawave_docker_hub_token` are set (a Docker Hub access token, read-only and public repositories only, vaulted): pulls then count against the account's own, higher limit. While the registry answers 429 the role waits `remnawave_node_image_pull_backoff` (10, 30, then 60 seconds) before each retry; any other failure (a wrong token, a tag that does not exist) stops the run at once.
3. **Docker Hub over IPv4**, the last resort (`remnawave_docker_hub_ipv4_fallback`): still 429 after the retries, the role pins `registry-1.docker.io` and `auth.docker.io` to their IPv4 addresses in `/etc/hosts` and pulls once more. The pin is removed right after, whether the pull worked or not.

If all of that fails, the run stops and says what to set. The login is written, for the pull only, to a Docker config under `/run` (tmpfs, `0600` in a `0700` directory) that is removed afterwards; root's own Docker config is never touched, and the token never appears in the output. A run stopped in the middle of a pull leaves the pin or that config behind for the next run (or `wipe`) to remove before anything else. The mirror, the login and the pin are Docker Hub's: an image on another registry is pulled with the retries alone.

| Variable                            | Default                                | What                                                                                    |
| ----------------------------------- | -------------------------------------- | --------------------------------------------------------------------------------------- |
| `remnawave_docker_hub_username`     |                                        | A Docker Hub account for the pull; set together with the token                          |
| `remnawave_docker_hub_token`        |                                        | Its access token (vault)                                                                |
| `remnawave_docker_hub_mirror`       |                                        | A pull-through cache of Docker Hub, as an image prefix: `host[:port][/path]`            |
| `remnawave_node_image_pull_backoff` | `[10, 30, 60]`                         | Seconds to wait before each retry while the registry answers 429, one retry per entry   |
| `remnawave_docker_hub_ipv4_fallback`| `true`                                 | Last resort: pull once more with Docker Hub pinned to IPv4                              |
| `remnawave_docker_hub_ipv4_names`   | `registry-1.docker.io`, `auth.docker.io` | The names the IPv4 pin covers                                                          |

## The node's own Xray

The node image bundles an Xray, and a transport can need a newer one before Remnawave ships it (FCP's DNS tunnel needs 26.12.22 or later; the 3.4.6 image has 26.11.9). `remnawave_node_xray_version` gives **one node** an Xray of the role's own. It is empty by default, and the compose file then renders exactly as it does without this setting, so no container is recreated by upgrading the role.

```sh
ansible-playbook playbook.yml -e target=node1 -e operation_mode=update -e remnawave_node_xray_version=26.12.31
```

Keep it in the node's host vars afterwards: a run without it goes back to the image's Xray.

- **It drops connections once.** Setting the version, changing it or emptying it changes the compose file, so the container is recreated and every open session drops. Do it node by node. Every transport of that node then runs on this Xray, not only the one that needed it.
- **What is fetched** (`tasks/setup/node_xray.yml`): the official release zip from XTLS, checked against the SHA-256 in `remnawave_node_xray_releases` for the machine's architecture (amd64 or arm64). A version that is not in that list stops the run at once. Only `xray` is taken out of the zip; the image's geo files stay.
- **Checked before it is used**: the binary must run on the machine and name the version asked for. It then goes to its own directory (`/opt/remnanode/xray/<version>/xray`) and is mounted read-only over `/usr/local/bin/xray`, which the image's `rw-core` links to. If the download, the SHA-256 or that check fails, the run stops before the compose file is written, and the node keeps running as it was.
- **Cleaned up**: once the container is up, releases the node no longer runs are removed. `wipe` removes them all.

The image's own way to do this (`CUSTOM_CORE_URL`) is not used: it checks nothing and deletes the old Xray before it downloads the new one.

**Adding a release.** Put its two SHA-256 in `remnawave_node_xray_releases` (`Xray-linux-64.zip` and `Xray-linux-arm64-v8a.zip` on the release page). `.github/workflows/image-scan.yml` downloads each listed release, checks both hashes, runs it and scans it for known CVEs, daily and on every change.

| Variable                       | Default                         | What                                                          |
| ------------------------------ | ------------------------------- | ------------------------------------------------------------- |
| `remnawave_node_xray_version`  |                                 | A release in the list below; empty: the image's own Xray      |
| `remnawave_node_xray_releases` | `26.12.31`                      | The releases it may name, each with its `amd64` and `arm64` SHA-256 |
| `remnawave_node_xray_url`      | XTLS's GitHub releases          | Where they are downloaded from (`<url>/v<version>/<zip>`)     |
| `remnawave_node_xray_dir`      | `/opt/remnanode/xray`           | Where they are kept                                           |

## WARP egress (Freedom nodes)

FCP can send chosen sites (by default all of Google, YouTube included) from a Freedom node out through Cloudflare WARP rather than the node's own address, which those sites flag as a datacenter. FCP owns the Xray routing in the panel's profile (FCP `docs/servers.md`, "Egress routes"); the role only provides the local proxy, and only where FCP's bootstrap answer carries `egress: {warp: {port}}` (a Freedom node of a backend FCP provisions it for; the port is 40000).

- **Set up** (`tasks/setup/warp.yml`, after the node starts): Cloudflare's `cloudflare-warp` client from its signed apt repository (the key fetched again every run, since Cloudflare extends its expiry under the same fingerprint, and checked against `freesocks_warp_signing_key_fingerprints`; added to unattended-upgrades), `warp-svc` confined by a unit drop-in, one free registration per node (made once: `registration new` only when `registration show` reports none), the MASQUE tunnel, local proxy mode on FCP's port, connected (Always On, so it reconnects after a reboot). Before the package is installed or `warp-svc` (re)started (`tasks/setup/warp_port_hold.yml`), the port is held back from the kernel's outgoing ports (`net.ipv4.ip_local_reserved_ports`, in the drop-in `freesocks_warp_sysctl_file`): the nodes hand out outgoing ports from 15000 to 64000, so without it an outgoing connection (Xray's included) could take the port while `warp-svc` is down and keep the proxy from starting. The kernel's list is kept, with the port added; a port an earlier run held back is let go, but never one that was held back before the role came (the drop-in names the port as the role's only when the role is the one holding it). Each step reads first, so a second run changes nothing.
- **Checked**: the port must be `warp-svc`'s and listen on `127.0.0.1` alone (a SOCKS proxy on a public address would be an open proxy): otherwise `warp-svc` is stopped and the run stops. Then `https://www.cloudflare.com/cdn-cgi/trace` through the proxy must say `warp=on`. The applied report answers `egressWarp: {ready, port}`; a proxy that is up but not through WARP is reported not ready and the run goes on. FCP turns the route on for a backend only once every Freedom node of it reported ready at its current revision.
- **Taken down** (`tasks/setup/warp_absent.yml`) where FCP stops asking, or with `freesocks_warp_egress: off`: disconnected, stopped, disabled and masked (the package's postinst starts it on every upgrade). Only a client the role set up is touched (its unit drop-in marks it): a WARP client installed for anything else is left alone, on a take-down and on a wipe. The package and the registration stay, so a later run brings it back on the same registration. The held-back port's drop-in is removed (the kernel keeps the port back until the next boot). With `off` where FCP asks, the report says ready false.
- **Wipe** deletes the registration at Cloudflare and purges the package, its repository, key and state, and the held-back port's drop-in.

The firewall is unchanged: the proxy listens on loopback and needs no inbound port.

| Variable                                  | Default                                      | What                                                       |
| ----------------------------------------- | -------------------------------------------- | ---------------------------------------------------------- |
| `freesocks_warp_egress`                   | `auto`                                       | `auto` follows FCP's bootstrap answer; `off` never sets it up |
| `freesocks_warp_package`                  | `cloudflare-warp`                            | The client package                                         |
| `freesocks_warp_signing_key_fingerprints` | Cloudflare's package key                     | The keys the repository may be signed with                 |
| `freesocks_warp_check_url`                | `https://www.cloudflare.com/cdn-cgi/trace`   | Must answer `warp=on` through the proxy                    |
| `freesocks_warp_check_tries` / `_delay`   | `12` / `5`                                   | Waiting for the connection and the check                   |
| `freesocks_warp_limit_nofile`             | `1048576`                                    | Files `warp-svc` may hold open (one per routed connection) |
| `freesocks_warp_sysctl_file`              | `/etc/sysctl.d/62-freesocks-warp.conf`       | The drop-in that holds the proxy port back from outgoing connections |

## Node-local DNS resolver

Every node runs its own DNS resolver, so members' DNS and Freedom's own lookups can be answered on the node rather than by a public resolver. FCP owns the Xray side: a DNS outbound that takes members' port-53 queries and the profile's `dns` section for Freedom's lookups (FCP `docs/servers.md`). It turns them on for a backend only once every node of it has reported the resolver ready at its current revision. Until then nothing uses it. The node's own system resolver (systemd-resolved, `/etc/resolv.conf`) is left as it is.

- **Set up** (`tasks/setup/resolver.yml`, after the node starts, before the report): first the run reads who listens on port 53. If another program holds it on `127.0.0.1`, `::1` or every address, the resolver is not set up, the report says it is not ready, and the run goes on (systemd-resolved's `127.0.0.53` and `127.0.0.54` stubs take nothing from it). Then the DNSSEC root anchor (`dns-root-data`; Debian's unbound does not start without it), the role's config `freesocks_node_resolver_conf` written before the package so its first start already listens on loopback only, `unbound`, and `unbound-resolvconf` masked (where resolvconf is installed it would make unbound the machine's own resolver). unbound listens on `127.0.0.1:53` and `[::1]:53`, resolves recursively from the root, validates DNSSEC, keeps no query log, asks over IPv6 only when the machine has a default IPv6 route, and drops answers that point at loopback, private, link-local or overlay addresses (`freesocks_node_resolver_private_addresses`), so a public name cannot point Freedom at the node itself.
- **Checked** (`tasks/setup/resolver_check.yml`): unbound must run, listen on `127.0.0.1:53`, nowhere but loopback (a listener on any other address stops unbound and the run), and answer an A query for `freesocks_node_resolver_probe_name`. The applied report answers `nodeResolver: {ready, port}`; a resolver that runs but does not answer is reported not ready and the run goes on.
- **Taken down** (`tasks/setup/resolver_absent.yml`) with `freesocks_node_resolver: off`: stopped, disabled and masked (the package's postinst starts it on every upgrade). The report says ready false. Only an unbound the role set up is touched (its config marks it). The package and the config stay.
- **Wipe** purges `unbound` and removes the role's config (`dns-root-data` stays: other programs read it).

The firewall is unchanged: the resolver listens on loopback and needs no inbound port.

| Variable                                       | Default                                       | What                                                    |
| ---------------------------------------------- | --------------------------------------------- | ------------------------------------------------------- |
| `freesocks_node_resolver`                      | `on`                                          | `off` never sets it up, and takes down one a run set up |
| `freesocks_node_resolver_conf`                 | `/etc/unbound/unbound.conf.d/freesocks.conf`  | The role's unbound config                               |
| `freesocks_node_resolver_msg_cache` / `_rrset_cache` | `64m` / `128m`                          | unbound's caches                                        |
| `freesocks_node_resolver_max_threads`          | `4`                                           | Threads: one per vCPU, at most this many                |
| `freesocks_node_resolver_private_addresses`    | loopback, private, link-local, CGNAT, ULA     | Answers carrying these addresses are dropped            |
| `freesocks_node_resolver_probe_name`           | `example.com`                                 | Asked for before the run reports the resolver ready     |
| `freesocks_node_resolver_probe_tries` / `_delay` | `6` / `5`                                   | Waiting for the answer                                  |

## Public DNS redirect

FCP can run a last-resort tunnel that carries a member's traffic inside DNS queries, for places where only DNS still gets through. Recursive resolvers send those queries to the node on UDP 53, and Xray listens on a high port. Where FCP's bootstrap answer carries `dnsRedirect: {port}`, the role redirects one to the other (`tasks/setup/dns_redirect.yml`, after the node and the resolver, before the report). FCP owns the rest: the domain's records, the inbound and the members' links.

- **The rule**: an nftables table of the role's own, `inet freesocks_dns_redirect`. UDP 53 that arrives from outside for any address of the machine, IPv4 or IPv6, goes to the port. Loopback is never touched, so the [node-local resolver](#node-local-dns-resolver) keeps its port 53, and neither is the machine's outgoing DNS. What is sent straight to the port is dropped. The rules log nothing.
- **Loaded** now and at every boot by `freesocks-dns-redirect.service`, before Docker and again after `nftables.service` starts or restarts, like [the node API guard](#the-node-api-port). The ruleset is checked with `nft -c` and replaces the table in one transaction. Each run reads the live table and loads it again when it is gone or out of date.
- **Connection tracking**: each query from another source port takes an entry, and a full table drops new connections of every kind. The role raises `net.netfilter.nf_conntrack_max` to `freesocks_dns_redirect_conntrack_per_mb` entries per MiB of RAM (64, as on a front node), never lowers it, and loads `nf_conntrack` at boot before sysctl sets the limit.
- **Refused** where another program holds UDP 53 on any address but loopback, a single address included, where the listeners cannot be read, or where FCP names a port below 1024 (direct traffic to it would be dropped, and those ports belong to other transports).
- **Reported** as `dnsRedirect: {ready, port}` in the applied report. Ready means that the redirect is in place, not that anything listens on the port yet: FCP adds the inbound after it. Whatever goes wrong is reported as not ready, the redirect is taken down, and the run goes on: the node's other transports never depend on it.
- **Taken down** (`tasks/setup/dns_redirect_absent.yml`) where FCP stops asking (`dnsRedirect` null or absent) and on `wipe`: the table, the unit and the files. The kernel keeps the raised limit until the next boot.

**Firewalls.** The redirect comes before the host firewall, which therefore sees the high port: that is the UDP port FCP lists for the node, let in as in [Firewall](#firewall). A firewall in front of the machine (a cloud security group) sees port 53: let UDP 53 in there. The report cannot tell you about that one.

| Variable                                  | Default                                            | What                                            |
| ----------------------------------------- | -------------------------------------------------- | ----------------------------------------------- |
| `freesocks_dns_redirect_file`             | `/etc/freesocks/dns-redirect.nft`                  | The ruleset                                     |
| `freesocks_dns_redirect_unit` / `_unit_dir` | `freesocks-dns-redirect.service`, `/etc/systemd/system` | The unit that loads it at boot             |
| `freesocks_dns_redirect_conntrack_per_mb` | `64`                                               | Connection-tracking entries per MiB of RAM      |
| `freesocks_dns_redirect_sysctl_file`      | `/etc/sysctl.d/64-freesocks-dns-redirect.conf`     | The drop-in with the limit (read after the front's) |
| `freesocks_dns_redirect_modules_file`     | `/etc/modules-load.d/freesocks-dns-redirect.conf`  | Loads `nf_conntrack` at boot                    |

## Cover-site router ports

FCP's per-name REALITY cover-site router (FCP `docs/edges.md`, "A list with a site per name") adds a loopback inbound on one port of a reserved range, 10400-10499, to **every** node of a config profile. If that port is taken on a node, Xray cannot bind it and stops there, so FCP turns a router on only once every node the role runs has reported the port free on its current machine revision. Every deploy and update (`tasks/setup/router_ports.yml`, after the node and the WARP proxy are up, before the report):

- **Held back** from the kernel's outgoing ports (`net.ipv4.ip_local_reserved_ports`, in the drop-in `freesocks_router_sysctl_file`), so no outgoing connection takes a router port as its source port. The nodes usually hand out outgoing ports above the range (from 15000 with the front's tuning, 32768 by default), but nothing guarantees it. The kernel's list is kept, with the range added; it is worked on as a set of ports, so ranges the kernel merged are never lost. Ports of the range that were held back before the role came are named in the drop-in and never let go, even if the range changes. The drop-in is read after the WARP one at boot and sets the whole list, so it also carries the WARP proxy port while the WARP drop-in holds it as the role's, and lets it go once WARP is taken down or moves. Applied when it changes or when the kernel does not hold the whole range back.
- **Reported**: the ports of the range no TCP socket listens on (`ss -Htln`: IPv4 and IPv6, any address), sorted, as `routerPortsFree` in the applied report. A port a router already on holds is not free, and FCP never asks for it (it counts the profile's inbounds, the router's among them, as taken before it reads any report). When `ss` fails or prints a line the role cannot read, the report says nothing about these ports and FCP waits for another run.
- **Wipe** removes the drop-in; the kernel keeps the range back until the next boot.

| Variable                                          | Default                                   | What                                         |
| ------------------------------------------------- | ----------------------------------------- | -------------------------------------------- |
| `freesocks_router_port_min` / `_max`              | `10400` / `10499`                         | FCP's router range (`ROUTER_PORT_RANGE`)     |
| `freesocks_router_sysctl_file`                    | `/etc/sysctl.d/63-freesocks-router.conf`  | The drop-in that holds the range back        |

## Variables

| Variable                              | Default                | What                                                                      |
| ------------------------------------- | ---------------------- | ------------------------------------------------------------------------- |
| `operation_mode`                      |                        | `deploy`, `update` or `wipe`                                              |
| `freesocks_takeover_preview`          | `false`                | With `deploy`: report what the run would change and what would stop it, changing nothing (check mode, one GET to FCP). See [Taking over an adopted node](#4-taking-over-an-adopted-node) |
| `node_mode`                           | persisted              | The connection mode it serves (set up in FCP); taken at the first deploy   |
| `fcp_legacy_purpose_modes`            | the built-in modes     | The mode a machine's `direct`/`front`/`relay` purpose becomes              |
| `node_name`                           | `inventory_hostname`   | The panel node name (3 to 30 plain characters); persisted in `.node_name`. Taken from the inventory host only when it is a DNS label (lowercase letters, digits, single hyphens), else the run stops and asks for it |
| `node_machine_name`                   | `inventory_hostname`   | Sent at enrollment so FCP shows operators which machine a node is; never shown to members; empty = not sent |
| `node_label`                          | from the name          | The DNS label of a managed origin name (WebSocket)                        |
| `node_address_interface`              |                        | The interface whose address the panel dials (e.g. `tailscale0`); also the only interface the node API port answers on (`remnawave_node_api_guard`) |
| `remnawave_node_api_guard`            | `auto`                 | `auto` (on when `node_address_interface` is set), `on` or `off`. See [The node API port](#the-node-api-port) |
| `node_management_address`             |                        | Or the name the panel dials                                               |
| `node_public_address`                 | default route          | The public IPv4 (members, the origin record, edges); set it behind NAT    |
| `node_publish_ipv6`                   | `false`                | Report the v6 for the origin record (WebSocket)                           |
| `node_origin_hostname`                |                        | The origin name when FCP does not manage the zone (WebSocket)             |
| `fcp_api_url`, `fcp_api_token`        |                        | FCP and its token (vault); with neither token nor code, the token an enrollment kept on the machine (renewed by each run, [above](#the-kept-token-renews-itself)) |
| `fcp_enroll_code`                     |                        | An enrollment code (the one-line installer passes it); traded for the token, never kept |
| `fcp_enroll_state_dir` / `_file` / `_owner` | `/etc/freesocks/enroll`, `…/fcp.json`, `root` | Where the enrollment keeps the token (0700 / 0600) |
| `fcp_remnawave_panel_slug`            | `remnawave-primary`    | The panel's slug in FCP                                                   |
| `fcp_wait_machine_ready`              | `true`                 | Wait for FCP's verification after the applied report                      |
| `fcp_status_gate`                     | `false`                | At the end, wait for the node's own view to be healthy, then the backend row (`admin:status:read`) |
| `fcp_firewall_*`                      |                        | See [Firewall](#firewall)                                                  |
| `node_quic_buffers`, `node_tcp_bbr`, … |                       | See [Kernel settings](#kernel-settings)                                   |
| `freesocks_warp_*`                    |                        | See [WARP egress](#warp-egress-freedom-nodes)                             |
| `fcp_registration_retries` / `_delay` | `60` / `5`             | Polling the node's view                                                   |
| `remnawave_node_image`                | `remnawave/node:3.4.6` | The node container                                                        |
| `remnawave_node_xray_*`               |                        | An Xray newer than the image's, per node. See [The node's own Xray](#the-nodes-own-xray) |
| `freesocks_dns_redirect_*`            |                        | See [Public DNS redirect](#public-dns-redirect)                           |
| `remnawave_node_rotate_secret`        | `false`                | Write FCP's new node secret even though the node's own is still good (recreates the container) |
| `remnawave_node_secret_min_days`      | `30`                   | The node's secret is replaced when its certificate has fewer days left    |
| `remnawave_docker_hub_*`, `remnawave_node_image_pull_backoff` |  | See [Pulling the node image](#pulling-the-node-image)                 |
| `remnawave_caddy_email`               |                        | ACME registration (a mode with a front server, nginx or Caddy)           |
| `remnawave_caddy_listen_port`         | `443`                  |                                                                           |
| `remnawave_decoy_root`                | `/var/www/decoy`       |                                                                           |
| `remnawave_decoy_kit`                 |                        | A private decoy kit's template directory; empty: the stock page. See [Decoy site](#decoy-site) |
| `remnawave_decoy_stock_page`          |                        | The page served without a kit; empty: the front server's own              |
| `remnawave_caddy_strip_request_headers` | the client-address headers | Request headers the front server removes before a route reaches Xray, one name per line; see [Members' addresses](#members-addresses) |
| `remnawave_front_server`              | `nginx`                | `nginx` or `caddy`; see [Front server](#front-server-caddy-or-nginx)       |
| `remnawave_caddy_purge`               | `true`                 | Remove Caddy entirely where it is not the front server                    |
| `remnawave_nginx_max_connections`     | 32 per MiB of RAM      | Connections nginx can hold in all                                         |
| `remnawave_nginx_loopback_sources`    | `64`                   | Loopback addresses nginx reaches Xray from                                |
| `remnawave_nginx_relay_buffer_kb`     | `16`                   | KiB nginx moves at a time between the edge and Xray (4 to 64)             |
| `remnawave_nginx_tunnel_timeout`      | `2m`                   | How long a WebSocket session may stay silent both ways before nginx closes it |
| `remnawave_nginx_stream_timeout`      | `1h`                   | How long an XHTTP or gRPC stream may stay silent                          |
| `remnawave_nginx_worker_shutdown_timeout` | `10m`              | How long old workers keep sessions after a reload or upgrade              |
| `remnawave_nginx_error_log_level`     | `crit`                 | Lower levels write client addresses                                       |
| `remnawave_nginx_*` (others)          |                        | Configuration path, signing key, ACME directory and state, resolvers, backlog |
| `remnawave_front_kernel_tuning`       | `true`                 | Raise the kernel's connection limits on an nginx node                     |
| `remnawave_front_tcp_mem_percent` / `_conntrack_per_mb` | `[12.5, 18.75, 25]` / `64` | `tcp_mem` and connection tracking from RAM          |

## What the role writes on the machine

With the one-line installer, `/etc/freesocks/enroll/fcp.json` (0600 in a 0700 directory, root's: the node's FCP token, its vars and the code's SHA-256). `/opt/remnanode/docker-compose.yml` (0640, carries the node secret; after a takeover, the old node's compose file set aside as `<file>.pre-takeover`, 0600), `.node_name` (written before the first FCP call), `.node_mode` (written once FCP accepted it), `.node_former_names` (after a rename), `.firewall_backends` (which firewalls hold the role's rules), `.applied_revision`; with `remnawave_node_xray_version` set, that Xray in `/opt/remnanode/xray/<version>/`; `/etc/logrotate.d/remnanode`; when the mode runs a front server the decoy under `/var/www/decoy` (the stock page, or a kit's site from a reference picked at random once per machine and kept in `/opt/remnanode/.decoy_ref`, never from the node's name); with Caddy `/etc/caddy/Caddyfile` and and Caddy's state, data and config directories (`/var/lib/caddy`, its `.local/share/caddy` and `.config/caddy`, owned by `caddy`), made before Caddy starts in case an earlier install left the `caddy` user without its home; with nginx the nginx.org key, repository, pin (`/etc/apt/preferences.d/99freesocks-nginx`) and unattended-upgrades origin (`/etc/apt/apt.conf.d/52freesocks-nginx`), `/etc/nginx/freesocks/nginx.conf`, the unit drop-in `/etc/systemd/system/nginx.service.d/freesocks.conf`, the ACME state under `/var/lib/nginx-acme` and the kernel drop-in `/etc/sysctl.d/61-freesocks-front.conf`; for the length of a pull only, the Docker Hub login under `/run/remnanode-docker` and the IPv4 pin in `/etc/hosts`; the role's firewall object (the ufw profile `freesocks-fcp`, the firewalld service `freesocks-fcp`, or the nftables set file); on a Freedom node FCP asked for WARP egress, Cloudflare's key, repository (`/etc/apt/sources.list.d/cloudflare-client.list`) and unattended-upgrades origin (`/etc/apt/apt.conf.d/52freesocks-warp`), the `cloudflare-warp` package with its state in `/var/lib/cloudflare-warp`, the unit drop-in `/etc/systemd/system/warp-svc.service.d/freesocks.conf` and the held-back port's drop-in `/etc/sysctl.d/62-freesocks-warp.conf`; the drop-in that holds FCP's router ports back, `/etc/sysctl.d/63-freesocks-router.conf`; the node-local resolver's `unbound` and `dns-root-data` packages, its config `/etc/unbound/unbound.conf.d/freesocks.conf` and the masked `unbound-resolvconf` unit; with `node_address_interface` set, the node API guard `/etc/freesocks/node-api-guard.nft`, its unit `/etc/systemd/system/freesocks-node-api-guard.service` and the nftables package; where FCP asked for the DNS redirect, `/etc/freesocks/dns-redirect.nft`, its unit `/etc/systemd/system/freesocks-dns-redirect.service`, `/etc/sysctl.d/64-freesocks-dns-redirect.conf`, `/etc/modules-load.d/freesocks-dns-redirect.conf` and the nftables package; the sysctl drop-in `/etc/sysctl.d/60-freesocks-node.conf` (and, with `node_tcp_bbr`, `/etc/modules-load.d/freesocks-node.conf` and the record `/etc/sysctl.d/60-freesocks-node.previous`). The node's country lives in FCP (the node's Settings), not here.

## Testing

```sh
tests/run.sh
```

Offline: the bootstrap contract against `tests/mock_fcp.py` (`test_register.yml`: enrollment, the firewall report and a port change waiting on the node, renames, FCP's scope rules, the status gate), the retirement contract (`test_wipe.yml`), each firewall backend against a fake host firewall (`test_firewall.yml`, `tests/fake_firewall.py`: what the role renders and runs, idempotence, pruning only its own object, `none` with and without vouching, and every port by port and protocol: UDP beside TCP in each backend, a ruleset wired for TCP only, protected ports, vouching for UDP), the kernel settings against a fake `sysctl` (`test_sysctl.yml`: the QUIC buffers raised and never lowered, applied again when the kernel lost them, TIME_WAIT reuse on by default and applied again when the kernel lost it, BBR and fq on the live interfaces by default, the earlier values put back when it is turned off, a kernel without BBR), the name and mode resolution including a new node named after its inventory host (or refused when the host name is not a DNS label) and a machine that carries a legacy purpose or a former name (`test_identity.yml`), the Caddyfile render (every route removes the client-address headers, nothing trusts a proxy; `caddy validate` and `caddy adapt` when Caddy is installed), the nginx render (`test_nginx_conf_render.yml`: default server, ACME, routes and gRPC, the loopback spread, every client-address header cleared, no access log; `nginx -t` when nginx and its ACME module are installed) and the compose render, the node secret kept across runs (`test_node_secret.yml`, throwaway secrets from `tests/make_node_secret.py`: a repeat run with a new served secret leaves the file unchanged; rotation asked, another panel, an ending, not-yet-valid or foreign certificate or an unreadable secret replace it), the decoy (`test_decoy.yml` with the test-only kit in `tests/decoy-kit` and `tests/filter_plugins`, `tests/decoy_site_check.py`: the stock page alone without a kit, the kit's pages with `site` and `page`, no part of the node's name, nothing from another host and no broken link, the same site on every run and after a rename, another on another machine, an earlier decoy's files removed, a page outside the web root refused), the front kernel limits against a fake `sysctl` (`test_front_sysctl.yml`, `tests/fake_sysctl.py`: raised from RAM, never lowered, applied once), the management address resolution, the WARP egress proxy against a fake host (`test_warp_egress.yml`, `tests/fake_warp.py` behind `warp-cli`, `systemctl`, `ss` and `curl`: one registration, MASQUE and the port before proxy mode, the port held back from outgoing connections (`tests/fake_sysctl.py`), idempotence, a masked node brought back, a public or foreign listener refused with `warp-svc` stopped, `warp=off` reported not ready, the take-down) and its report (`test_warp_report.yml`: `egress` kept from the bootstrap answer, `egressWarp` sent with JSON types, never for a Privacy node), FCP's router ports (`test_router_ports.yml`, `tests/fake_ss.py` and `tests/fake_sysctl.py`: `ss` output read for IPv4, IPv6, wildcard and held ports, an unreadable line no claim; the range held back beside another list, the WARP port carried and let go, idempotence; `routerPortsFree` sent sorted to the mock FCP, left out without a claim), the public DNS redirect (`test_dns_redirect.yml`, `tests/fake_dns_redirect.py` behind `ss`, `nft`, `systemctl` and `modprobe`: set up, a second run that changes nothing, a flushed ruleset loaded again, another port, connection tracking never lowered, UDP 53 held elsewhere, a load that fails and a ruleset nft refuses all reported not ready with nothing left behind, the take-down; `dnsRedirect` sent with JSON types; what the kernel does with the rules is not covered), the node's own Xray against a local web server (`test_node_xray.yml`: each architecture's zip, a wrong SHA-256, another version and a binary that does not run stopped with the one in place untouched, an unset version rendering the compose file as before, old releases removed; Docker recreating the container is not covered), the image pull against a mock Docker API (`test_image_pull.yml`, `tests/mock_docker.py`: the mirror, the login, the retries while the registry answers 429, the IPv4 pin and its removal, a failure that stops at once). Taking over an adopted node: `test_takeover.yml` runs against the mock FCP's takeover rules and the mock Docker API's containers. It covers:
- a node not handed over, stopped before any write, and an FCP that refuses its enrollment, each naming the button;
- a takeover without a name;
- nginx kept, and another origin name refused;
- another machine refused (`servers.takeover_mismatch`);
- the same machine enrolled, with the panel node's port and its own secret kept, the old container removed once and its compose file set aside, and the takeover completed by the first applied report;
- the next run an ordinary deploy;
- a v1-era layout taken over in place.

`test_takeover_preview.yml` runs the whole role in a preview on a scratch machine. It checks:
- the report (compose, container, firewall, front, kernel, packages, WARP);
- that FCP got only GETs, Docker got no container write, and no file under the machine changed;
- a static guard (`tests/preview_guard.py`): every task the preview reaches only reads, the one `uri` is a GET, and nothing after the preview runs. A `command` planted in an included file is caught. The image pull test needs `community.docker` (`requirements.yml`) and the `requests` library in the Python that runs Ansible. CI runs the same, with Caddy and nginx (with its ACME module) installed.

The one-line installer's part: `test_enroll.yml` runs the enrollment against the mock FCP's exchange (`/api/v1/node-enroll/exchange`). It covers:
- a loosely typed code traded as the first FCP call, FCP's vars taken (and nothing it does not list), the token kept 0600 in 0700 with the code's SHA-256 and never the code;
- the optional email and address absent;
- the same code again (409 used) going on with the kept token;
- each refusal (used elsewhere, unknown, expired, a newer contract, rate limited, not set up, unreachable, malformed, not a deploy) stopping with one sentence that holds no code and writing nothing;
- a later run taking the kept token and the kept optional settings (a value given on the run wins), and a damaged file ignored;
- the `no_log` guard (`tests/no_log_guard.py`) over the role, and over `tests/no_log_guard_bad.yml`, whose every bad task it must catch;
- the output of a run, a rerun and a refusal at `-vvv` holding neither the code nor the token.

`test_token_renew.yml` runs the kept token's renewal against the mock FCP's `POST .../by-name/{name}/token` (`/__renew` decides the answer). It covers:
- a node FCP does not know yet (404) and a young token, both leaving the token and the file alone;
- a renewal written 0600 with the rest of the state (the code's SHA-256 kept), then used by the next call;
- 409 replaced, a 500 and an unreachable FCP warning and going on with the current token;
- 401 stopping with one sentence that names a new install code;
- a damaged state file not rewritten, the current token kept;
- structurally: only a kept token renews, in deploy and update, after the enrollment and before any other FCP call, and the new token is written before it is used;
- the output of a renewal at `-vvv` holding neither token.

`test_release_layout.yml` builds the release tarball without its collections and checks it against the contract (`scripts/check-release.py`), and that two builds are the same bytes. Its `tests/release_collections.py` checks, against repositories it makes itself, that a collection is built from its pinned commit and that a changed, missing or added file is refused.

Debian's own ansible-core: CI's `debian` job runs the whole suite on Debian 12 (ansible-core 2.14) and 13 (2.19) with the collections from the release tarball, then the tarball's `local-run.yml` the way the installer runs it (`tests/release_smoke.sh`). Locally, in a container:

```sh
docker run --rm -v "$PWD:/src:ro" debian:bookworm bash -c 'apt-get update -q && apt-get install -y -q --no-install-recommends ansible-core python3-requests git >/dev/null && cp -a /src /w && cd /w && git config --global --add safe.directory /w && python3 scripts/build-release.py 2.0.0 --out /tmp/r && tar -xzf /tmp/r/*.tar.gz -C /tmp/r && ANSIBLE_COLLECTIONS_PATH=/tmp/r/ansible-role-freesocks-2.0.0/collections tests/run.sh'
```

## Releases

A release is what the one-line installer downloads: `ansible-role-freesocks-<version>.tar.gz` on the GitHub release `v<version>` (`v2.x.y`), with `ansible-role-freesocks-<version>.tar.gz.sha256` beside it. The tarball has one top directory, `ansible-role-freesocks-<version>/`: the role, `local-run.yml` at its root, `RELEASE.json` (version, commit, collections), and the collections the role needs under `collections/` (community.docker 3.x, the line that still runs on ansible-core 2.14), each built from its GitHub repository at the commit `release/collections.json` pins. Neither the build nor a run on a node downloads anything from Galaxy.

`release/manifests/<name>.json` is each collection's `MANIFEST.json`. It holds the SHA-256 of the collection's file list, `FILES.json`, which holds the SHA-256 of every file. The build makes the file list again from the commit, and `scripts/check-release.py` checks the tarball the same way, so a changed, missing or added file stops both. To move a collection to a new version:
1. In `release/collections.json`, set `version`, the full `commit` id of the version's tag, and `leave_out` (the files its `galaxy.yml` lists under `build_ignore`, and `galaxy.yml` itself).
2. In its `release/manifests/` file, set `version` and anything else that changed in `galaxy.yml`.
3. Read the changes between the two commits, then run the build. It stops and prints the new file list's SHA-256: put that in `file_manifest_file.chksum_sha256` and build again.

Pushing a tag `v2.x.y` runs `.github/workflows/release.yml`: it builds the tarball, checks it (`scripts/check-release.py`) and that a second build is the same bytes, runs the tarball's `local-run.yml` on Debian 12 and 13 (`tests/release_smoke.sh`), then publishes the release. FCP pins the version and the SHA-256 (`src/shared/nodeRoleRelease.ts`); nothing else in FCP names a version.

The build is reproducible: the same commit builds the same bytes anywhere, so a published tarball can be checked against its tag.

```sh
scripts/build-release.py 2.1.0          # dist/ansible-role-freesocks-2.1.0.tar.gz and .sha256
scripts/check-release.py dist/ansible-role-freesocks-2.1.0.tar.gz --version 2.1.0
```

## License

GPL-3.0-only

## Author Information

lunarthegrey, Unredacted Inc
