# Review and install a pinned release

This procedure provisions an Intel macOS Tahoe 26 VM for command-line CI using
the existing Proxmox planner. It targets x86-64 Proxmox VE 8 or 9 with QEMU/KVM,
Q35, OVMF and Ceph RBD. The headless profile has not completed a live boot or
upgrade test. Check your macOS license and hardware eligibility before deploying.

Obtain the approved full commit SHA from the reviewed PR or merge record. From a
trusted, administrator-controlled directory on the chosen node, download the
source and inspect it before running the bootstrap.

```bash
git clone https://github.com/rritterson/osx-proxmox-next.git
cd osx-proxmox-next
SHA='<approved 40-character commit SHA>'
git checkout --detach "$SHA"
test "$(git rev-parse HEAD)" = "$SHA"
git show --stat "$SHA"
git show "$SHA:install.sh"
git show "$SHA:requirements.lock"
git show "$SHA:requirements-build.lock"
bash ./install.sh --commit "$SHA" --dry-run
```

Compare the full SHA with the independently reviewed source. The SHA pins source
identity. Approval of that SHA establishes trust. With host approval in hand,
install the required packages from your configured signed Debian and Proxmox
repositories. Typical packages are `git python3 python3-venv ca-certificates
dmg2img gdisk parted dosfstools util-linux` alongside the installed PVE tools
`qm`, `pvesm`, `pvesh` and `qemu-img`. Review the local APT simulation before a
package change. The installer does not invoke APT.

For live installation, use a fresh root-owned clone under a root-owned directory
such as `/root`, with no group or other write access to the checkout or its
ancestors. Check out the approved revision there and run
`bash ./install.sh --commit "$SHA"` as root. The bootstrap disables Git
replacement objects and ignores external Git configuration overrides.
It installs under `/opt/osx-proxmox-next-releases/$SHA`, records the SHA and
tree and dependency lock hashes in `audit.log`, and leaves previous releases in place.
The venv starts from OS-provided ensurepip. Runtime wheels come from `uv.lock`
via `requirements.lock`; build wheels have a separate exact hash lock. Pip checks
both, then installs the archived source with build isolation, network and
dependency resolution disabled. Regenerate the runtime export during dependency
updates with `uv export --frozen --no-dev --no-emit-project --no-header -o requirements.lock`.

## Stage media and review the plan

Set `CLI=/opt/osx-proxmox-next-releases/$SHA/venv/bin/osx-next-cli`. Approve a
local absolute cache path and create it with mode 0700 under trusted, non-writable
ancestors. Plan for the DMG, the converted recovery image, the recovery work
copy, the 128 MiB base OpenCore image and 1 GiB OpenCore work disk. Allow extra
space for downloaded archives and temporary files. Avoid shared writable
directories or root-squashed storage for the cache.

```bash
CACHE=/var/lib/osx-next-assets
"$CLI" preflight
"$CLI" plan --profile headless-ci --vmid "$VMID" --name macos-ci \
  --bridge "$CI_BRIDGE" --vlan "$CI_TAG" --storage "$RBD_STORAGE" --iso-dir "$CACHE"
```

The default profile allocation is 4 vCPUs, 8192 MiB and 100 GiB. The plan lists
the emulated compatibility devices, EFI/boot/recovery disks, exact commands,
storage and network settings. Use the selected node for CPU model detection.
Preflight returns a nonzero status for missing required checks and labels
the live `ignore_msrs` setting as advisory. Post-install needs
`libguestfs-tools` and a working `/dev/fuse` on the selected node.
The installer allocates a guest identity when it runs. Supply approved SMBIOS
values explicitly if the change record requires identical preview and execution
values. Proxmox allocates the NIC address. Record proposed and existing live KVM values separately. Choose an existing
isolated tagged network and confirm the tag, uplink and RBD pool match the
approved host. Verify the effective IPv4 and IPv6 restrictions before connecting
the guest. The PVE firewall flag alone cannot prove isolation.

After approval for local staging, first use `"$CLI" download --macos tahoe
--dest "$CACHE"`. OpenCore is built from the manifest printed in the plan.
Python copies each archive to private staging and verifies the pinned hash on
the copy it extracts. The receipt records the generated image, build recipe,
and bundled EFI input hashes. Quarantine outdated or invalid files before
retrying. The installer preserves previous contents.

Apple recovery uses HTTPS and authenticates the CNKL signature against Apple EFI
ROM public key 1, as documented by OpenCorePkg 1.0.7 `macrecovery.py`. It verifies
the full DMG chunk by chunk before invoking `dmg2img`. The audit receipt binds
the signed chunklist, DMG and locally converted image hashes. The signature
authenticates the image, while the administrator must confirm that the image
and resulting installation are Tahoe. Apple may return different releases
for a board ID over time. Keep the authenticated pair in the trusted cache.

If the Apple CDN fails, obtain the DMG and corresponding signed chunklist via
an administrator-approved source and stage both with the same verification:

```bash
"$CLI" download --macos tahoe --dest "$CACHE" --recovery-only \
  --recovery-dmg /path/to/BaseSystem.dmg --recovery-chunklist /path/to/BaseSystem.chunklist
```

The receipt relies on the trusted cache owner and permissions for locally
generated bytes. It is not a signature on the converted image. The installer
checks both receipts and re-authenticates the original recovery pair before
VM creation. Cache provenance does not extend to other files on the node.

## KVM settings and guest security

The installer leaves live KVM settings and `/etc/modprobe.d` untouched. Inspect
`/sys/module/kvm/parameters/ignore_msrs` and relevant effective modprobe options
on the selected node. Upstream reports boot failures on some hosts with
`ignore_msrs=N`. The requirement for this specific host is unverified. If
evidence warrants a separate change request, display the actual current value
and the proposed value `Y`, and record any existing persistent options.
A sysfs write is temporary. A reviewed site-managed drop-in is persistent and
requires its own maintenance plan. Roll back the live change with the saved
value, and individually remove the approved drop-in or restore its preimage.
Do not reload KVM, rebuild every node, or reboot as part of VM creation.

The headless profile enables signed DMG loading, leaves Apple services off,
disables AppleALC and the OpenCore picker tools, and omits QEMU guest agent
configuration. It uses emulated graphics and input for Recovery and keeps
upstream boot compatibility settings. It does not add a physical device,
HA or automatic migration. The inherited OpenCore posture still disables
`SecureBootModel`, leaves `Vault` optional and `ScanPolicy=0`, and uses the
upstream `csr-active-config` value `0x0f67`. The profile does not install
AMFIPass or add Apple ID patches. Verify these choices and actual SIP/AMFI
state in the guest. Stronger policies require a Tahoe boot and update test.

## Installation and acceptance

After the agreed source, identity, storage, network and commands are reviewed
and the administrator approves production apply, recheck the plan from the
selected node. Repeat the same arguments with `apply --execute`. The executor
records the run ID, target node, VM ID, storage, verified artifact hashes,
observed VM-owned volumes and failure reason in a mode 0600 log in the cache.
A creation failure stops subsequent steps. The VM stays stopped and `net0`
starts with `link_down=1` and `firewall=1`.

Check the proposed bridge, VLAN, firewall and upstream routing against the
approved isolation policy. Once the IPv4 and IPv6 controls are in place,
approve connecting and starting the VM separately. In Proxmox hardware settings,
clear **Disconnect** on the existing NIC and verify its firewall, bridge and VLAN
values before starting the VM. If Recovery connectivity is unnecessary, start
with the NIC disconnected.

In the Proxmox VM console, select macOS Recovery in OpenCore. In Disk Utility
select **View → Show All Devices** and select only the new VM's 100 GiB VirtIO
disk. Initialize it as APFS with a GUID partition map, then choose **Reinstall
macOS** and that disk. On the first reboot, stop the VM at its picker, verify
the VM ID and disk mapping, and follow the reviewed `post-install --vmid`
preview. The command stages the existing OpenCore disk through QEMU, including
Ceph RBD, edits its FAT partition inside libguestfs and writes the result back
while the VM is stopped. Only after the write succeeds does it update boot order
and detach recovery. Review any detached volume before cleaning it
up. Resume and complete Setup Assistant. Skip Apple ID. Create a dedicated local
administrator and a separate standard CI account. Enable Remote Login only for
the approved administrator or management accounts and install approved SSH
public keys. Restrict access to the authorized management path.

Verify `sw_vers`, `uname -m`, a normal reboot, SSH from the management path, and
shell and Python execution as the standard user. Apply supported macOS security
updates and repeat boot and access checks. Observe the required IPv4 and IPv6
denials from the guest and allowed egress, including DNS, updates, and future
GitHub operations. Include Proxmox, iDRAC, Ceph, Corosync, directory services,
infrastructure executors and representative trusted segments in the policy
check. Check cluster quorum, Ceph health and existing workload state against
the pre-install capture. Record the acceptance results and artifact provenance
without credentials.

## Recovery, removal and upstream synchronization

Stop at any unexpected state. Use the audit to see whether this run successfully
created the VM. Use `qm config`, cluster inventory and storage inventory to
confirm its identity and disk references before stopping or removing anything.
The installer never destroys a partially created VM automatically. Resolve
attached loops by their exact backing paths and mounts before quarantining
staging copies. If the administrator approves removal, preview
`"$CLI" uninstall --vmid "$VMID"` and use `--execute` only for that verified VM.
Review the exact owned volume set before using `--purge` or deleting unused disks.
Uninstall requires a complete configuration snapshot in
`/var/lib/osx-proxmox-next/snapshots` before running destructive steps.
Installation failure can leave a VM shell, staging images or partial imports.
Review local artifacts for retention and quarantine before retrying.

The bootstrap installs each source revision side by side. Roll back by invoking
the previous approved venv by its exact path. Remove a retired release directory
only after verifying its SHA and confirming no process uses it. There are no
global symlinks to remove. Retain applicable audit logs under the site policy.

To update, fetch upstream into a development checkout, review a new baseline
and pin, regenerate locks if dependencies change, and rerun the Linux tests
and disposable PVE acceptance. Submit changes for review on the fork and
install from the new approved commit. The [findings](FINDINGS.md) track the
remaining gates and compatibility gaps.
