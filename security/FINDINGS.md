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

**P1** The optional ARM, GPU passthrough, iGPU and third-party driver maintenance
paths did not receive the headless CI hardening. Some discover executable
releases dynamically and perform separate host changes. Keep them out of CI
deployment. Legacy standalone new-VM creation remains disabled pending a
reviewed port or removal of its historical implementation.

**P1** Confirm upstream licensing and macOS terms apply to the intended
distribution and hardware. The PR does not redistribute recovery images.

**P2** Evaluate stronger SIP, SecureBootModel, Vault and scan policy after
baseline Tahoe boot, installation and update acceptance. Consider a staging
builder without privileged kernel filesystem mounts.
