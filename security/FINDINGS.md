# Security findings and deployment gates

Baseline `a5366ed8c309dcb55cf019c1f75fefea5fe10655`. The project declares Apache
2.0 in its Python metadata and contribution guide. The standalone Bash header
declares MIT. The baseline has no root LICENSE file. Keep those notices and ask
upstream to clarify redistribution terms. The Apple CNKL verifier adaptation
retains the OpenCorePkg BSD notice in package data.

| Baseline finding | Disposition |
| --- | --- |
| Bootstrap used mutable branches, uncontrolled dependency installs, recursive deletion and overwriteable symlinks | Replaced with a reviewed detached SHA, hash-enforced wheel locks, side-by-side venvs, safe fixed destinations and a read-only preview. |
| Python and standalone provisioning could consume an unverified prebuilt OpenCore ISO | Python builds only from pinned components and checks the final image and manifest before reuse. Standalone VM creation refuses before privileged setup. |
| RestrictEvents could bypass the component manifest and download during a privileged build | Included in the pinned EFI tree. Python no longer downloads or extracts it from the privileged script. |
| Apple chunklist was ignored before privileged conversion | Requires the Apple EFI ROM signature and verifies every chunk. Requires a trusted local receipt and re-authentication on install. |
| Preflight and the standalone installer could install packages or change KVM during setup | Python preflight reports missing packages and live KVM values. New VM creation makes no global KVM changes. The standalone create path refuses. |
| CLI previews could download and write snapshots or logs | Plan and apply preview avoid those mutations. Explicit script export writes only a new path. |
| Automated retry could destroy another VM after a failed create | TUI refuses existing IDs on retry. The live planner checks the cluster ID and storage, and aborts if a create step fails. |

## Independent review follow-up

| Finding | Control |
| --- | --- |
| 1. Ceph post-install | Stage the owned volume through QEMU, write the picker change back, then detach recovery and set the boot order. |
| 2. Guest-writable boot media | Open the expected FAT partition in a libguestfs appliance and check that the VM is stopped before accessing its boot disk. |
| 3. First boot isolation | Provision headless VMs stopped with the NIC disconnected and its firewall flag enabled. Require site verification before connecting it. |
| 4. Archive integrity | Check cache ownership, file type, permissions and link count. Verify and extract a private copy. |
| 5. Bootstrap source binding | Disable replacement refs and external Git overrides. Require a protected checkout and record its tree SHA. |
| 6. OpenCore receipt scope | Bind the image to the third-party manifest, build recipe and bundled EFI inputs. |
| 7. Privileged subprocesses | Use a fixed search path and working directory for root adapter commands and isolate inline Python. |
| 8. Bash cleanup ownership | Clear inherited cleanup handles and remove automatic VM destruction from the error trap. |
| 9. Rollback capture | Require a usable VM configuration and store it in an exclusive private file before destructive operations. |
| 10. Installation and resume instructions | Link release instructions to the release commit and resume GPU setup with the locally reviewed script. |
| 11. Release credentials | Run hash-locked tests in a read-only job before starting either publishing job. |
| 12. Clone NIC policy | Preserve the source NIC options while regenerating its MAC when requested. |
| 13. ARM uploads | Retrieve the VM's SSH host key through its Proxmox guest agent and require a matching key before transferring files. |
| 14. ARM base image | Commit the dated Debian build and SHA-512 digest and verify cached and downloaded copies against that pin. |
| 15. Install audit | Record the run, verified target, observed owned volumes, and bounded failure reason. |
| 16. Preflight status | Exit with failure for required checks. Treat the live KVM setting as advisory. |

## Deployment gates

**P0** Live Tahoe recovery distribution and boot are unverified. The Cloud
test obtained metadata over HTTPS and received HTTP 404 when fetching the
chunklist. A later metadata request received HTTP 403. Verify a complete paired
Apple download from the authorized environment or stage an independently
obtained signed pair via the documented import. No insecure transport fallback
is included. Confirm Tahoe version, reboot and updates on a representative node.

**P0** Production target, current Ceph capacity, effective IPv4/IPv6 isolation,
maintenance conflicts and administrator approvals remain deployment gates. Keep
private infrastructure details in the site change record.

**P1** The generated media receipts depend on the integrity of a root-owned
cache. PVE tooling still mounts the locally built OpenCore image and verified
recovery work copy. A compromised host administrator can forge local receipts.
Artifact download and DMG verification can run before VM creation, but this
change does not introduce privilege separation for every build step.

**P1** Optional GPU, iGPU and third-party driver features still have their own
runtime dependencies and may perform separate host changes. They are outside the
headless CI deployment scope. Legacy standalone new-VM creation remains
disabled pending a reviewed port or removal of its historical implementation.

**P1** Confirm upstream licensing and macOS terms apply to the intended
distribution and hardware. The PR does not redistribute recovery images.

**P2** Evaluate stronger SIP, SecureBootModel, Vault and scan policy after
baseline Tahoe boot, installation and update acceptance. Consider a staging
builder without privileged kernel filesystem mounts.
