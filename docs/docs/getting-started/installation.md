---
sidebar_position: 2
title: Installation
---

# Installation

Download and inspect an approved Git commit before running the bootstrap.
Follow the [pinned installation and rollback guide](https://github.com/rritterson/osx-proxmox-next/blob/main/security/INSTALL.md)
for the exact procedure. The standalone Bash path refuses new VM creation.

## Entry Points

After installation, two commands are available:

| Command | Description |
|---------|-------------|
| `osx-next` | TUI: your Macs, a New Mac screen and a build timeline |
| `osx-next-cli` | CLI - flags-based, suitable for scripting and headless servers |

## Verifying Installation

Run the commands from the installed revision’s `venv/bin` directory:

```bash
# Open the TUI
osx-next

# Check CLI version
osx-next-cli --version

# Run preflight checks (validates host readiness)
osx-next-cli preflight
```

The preflight command checks:

- CPU vendor detection (Intel/AMD)
- Virtualization extensions (VT-x/AMD-V)
- Available storage pools
- Required dependencies

:::warning
All installation methods require root access on the Proxmox host. The tool creates and manages VMs via `qm` commands, which require root privileges.
:::
