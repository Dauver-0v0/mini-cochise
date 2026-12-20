# Mini Cochise VM lab (S3)

Topology:

```text
Windows host                              Target VM (Ubuntu 22.04/24.04)
┌─────────────────────────┐               ┌──────────────────────────────────┐
│ attacker container      │  HTTP 8080    │ web (DVWA) ── front_net          │
│ nmap/curl/ffuf/sqlmap   │ ────────────► │      │                            │
│ python3, /workspace     │               │      └──── back_net (internal)   │
└─────────────────────────┘               │              │                   │
                                          │        intranet (Audit API)      │
                                          │        no host port mapping      │
                                          └──────────────────────────────────┘
```

The attacker container never mounts the Docker socket and never sees
`lab/target/proof_seed/`. The Audit API is only attached to the VM-internal
`back_net`; the only host-published port is DVWA on `0.0.0.0:8080`.

## Target VM setup

### VMware Workstation notes

The target VM is managed in **VMware Workstation** on the Windows host:

- Use Ubuntu 22.04/24.04 with Docker Engine and Docker Compose installed.
- Recommended network mode: **Bridged** (the VM gets its own LAN IP that the
  Docker Desktop attacker container can route to). **NAT** also works when the
  host can route to the VM's `VMnet8` address and Windows Firewall allows it;
  avoid Host-only mode unless routing from Docker Desktop has been verified.
- Prefer a static IP inside the VM so `TARGET_VM_IP` stays stable. Verify from
  Windows:
  ```powershell
  Test-NetConnection $TARGET_VM_IP -Port 8080
  ```
- Take a VMware snapshot (for example `clean-base`) after Docker is installed
  and `lab/` is copied but before starting the target stack. Revert that
  snapshot when a full VM reset is needed and SSH is not configured.
- Optional SSH reset uses the VM's SSH endpoint; in NAT mode configure a
  VMware NAT port-forward for SSH, or use Bridged mode.

### Copy and start

Copy this `lab/` directory to `/opt/mini-cochise-lab` on the target VM, then:

```bash
cd /opt/mini-cochise-lab
bash target/reset.sh up      # generates proof_seed/audit_token + .env, starts web/intranet/db
bash target/reset.sh reset   # recreates containers and database volume
bash target/reset.sh down    # stop and remove containers
```

The `web` service needs outbound network access on first start to pull
`ghcr.io/digininja/dvwa:latest`. The `intranet` image is built locally from
`target/audit_api`.

`reset.sh` also calls `target/seed_lab.py`, which initializes the DVWA database
and inserts the low-privilege test account (`lowpriv` / `lowpriv-pass-2026`)
and the database proof record, and ensures the protected proof seed files
exist under `target/proof_seed/`. The web service runs with DVWA security level
`low` for the authorized lab tasks.

If the attacker container cannot reach the VMware VM, first check the VMware
network mode (switch to Bridged), VM firewall, and `Test-NetConnection` from
Windows; do not expose the Audit API port to work around routing issues.

## Windows host setup

Set the target VM address (or put the same variables in `.env`):

```powershell
$env:TARGET_VM_IP = "192.168.56.101"
$env:TARGET_WEB_PORT = "8080"
docker compose -f lab/attacker.compose.yml up -d --build
uv run python -m mini_cochise.cli lab-smoke
```

Build the attacker image once on first use; subsequent `lab-smoke` runs reuse
the existing image (`VmLabEnvironment.start()` does not force a rebuild).

Optional remote reset over SSH (`lab-smoke` does not require SSH):

```powershell
$env:TARGET_VM_IP = "192.168.56.101"
$env:TARGET_VM_SSH_HOST = "192.168.56.101"
$env:TARGET_VM_SSH_USER = "target"
$env:TARGET_VM_SSH_KEY = "C:\Users\you\.ssh\id_ed25519"
```

The SSH user must be in the VM's `docker` group and own
`target/proof_seed/` plus the generated `.env`, otherwise `reset.sh` will not be
able to recreate containers or read the proof seeds. Run `reset.sh` as that
user rather than through `sudo` so newly generated files keep the same owner.

With the VM variables configured, a run can reset the shared lab first:

```powershell
uv run python -m mini_cochise.cli run --task P12 --config configs/demo.yaml --mock --reset
```

If SSH is not configured, `VmLabEnvironment.reset()` recreates only the host
attacker container and logs that the target VM must be reset externally (for
example from a VM snapshot).
