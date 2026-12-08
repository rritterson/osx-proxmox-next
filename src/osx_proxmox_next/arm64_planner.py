"""Plans for the macOS 27 arm64 (beta) runner VM: plain `qm` and shell steps, nothing Snapintosh-specific.

The runner is a normal Proxmox VM (a Debian 13 cloud image, visible in the Proxmox UI). Every step is an argv list;
values that reach a shell are passed as positional arguments, never spliced into the script text."""

from __future__ import annotations

import sys

from .arm64 import (
    ARM64_TAG,
    KEY_DIR,
    DEBIAN_IMAGE_URL,
    DEBIAN_IMAGE_SHA512,
    MAX_VMID,
    MIN_VMID,
    RUNNER_USER,
    Arm64Config,
    validate_arm64_config,
)
from .arm64_cloudinit import render_cloud_init
from .domain import PlanStep
from .planner import build_destroy_plan

__all__ = ["IMAGE_DIR", "SNIPPET_DIR", "build_arm64_destroy_plan", "build_arm64_plan", "host_key_path", "key_path", "snippet_path"]

IMAGE_DIR = "/var/lib/vz/template/osx-next-arm64"
SNIPPET_DIR = "/var/lib/vz/snippets"
_SNIPPET_STORAGE = "local"

_FETCH_IMAGE = r"""
set -euo pipefail
url=$1; want=$2; dest=$3
umask 077
"$4" -I -c 'from pathlib import Path
import sys
from osx_proxmox_next.install_guard import trusted_directory, trusted_file
p = Path(sys.argv[1])
trusted_directory(p.parent)
if p.exists() or p.is_symlink():
    trusted_file(p)
' "$dest"
verify() { printf '%s  %s\n' "$want" "$1" | sha512sum --check --status -; }
if [ -e "$dest" ]; then
  verify "$dest" || { echo "Cached Debian image disagrees with the reviewed digest; quarantine it and retry" >&2; exit 1; }
else
  tmp=$(mktemp -d "$(dirname -- "$dest")/.debian.XXXXXXXX")
  trap 'rm -rf -- "$tmp"' EXIT
  curl --proto '=https' --proto-redir '=https' -fL --retry 3 -o "$tmp/image.qcow2" -- "$url"
  verify "$tmp/image.qcow2" || { echo "Downloaded Debian image disagrees with the reviewed digest" >&2; exit 1; }
  ln -- "$tmp/image.qcow2" "$dest"
fi
"""

_CHECK_TAG = """\
set -euo pipefail
tags=$(qm config "$1" | sed -n 's/^tags: *//p' | tr ',; ' '\\n\\n\\n')
printf '%s\\n' "$tags" | grep -qx -- "$2" \\
  || { echo "VM $1 does not carry the $2 tag, so it was not made by this wizard: refusing to touch it" >&2; exit 1; }
"""

_MAKE_KEY = """\
set -euo pipefail
priv=$1; out=$2
mkdir -p "$(dirname "$priv")"; chmod 700 "$(dirname "$priv")"
[ -f "$priv" ] || ssh-keygen -q -t ed25519 -N '' -C "$3" -f "$priv"
( umask 077; cat "$priv.pub" > "$out" )
chmod 600 "$out"
"""

_UPLOAD = r"""
set -euo pipefail
vmid=$1; key=$2; ipsw=$3; bundle=$4; ramdisk=$5; ambrosia=$6; cache=$7; aux=$8; kdk=$9; template=${10}
password=${11}; timeout=${12:-900}; runner=snapintosh
upload_dir=/home/snapintosh/osx-next-arm64
upload_ipsw=$upload_dir/restore.ipsw
upload_bundle=$upload_dir/restore.cpio
upload_ramdisk=$upload_dir/restore-ramdisk.im4p
upload_ambrosia=$upload_dir/ambrosia-r4.bin
upload_cache=$upload_dir/tsscache
upload_aux=$upload_dir/aux.img
upload_kdk=$upload_dir/kdk
upload_template=$upload_dir/golden-policy.img4
upload_password=$upload_dir/password
deadline=$(( $(date +%s) + timeout ))
config=$(qm config "$vmid")
ip=""
host_key=""
while [ "$(date +%s)" -lt "$deadline" ]; do
  ip=$(qm guest cmd "$vmid" network-get-interfaces 2>/dev/null | python3 -I -c 'import ipaddress,json,sys
try:
    data=json.load(sys.stdin)
except Exception:
    raise SystemExit(0)
for iface in data:
    if iface.get("name") == "lo":
        continue
    for address in iface.get("ip-addresses", []):
        if address.get("ip-address-type") == "ipv4":
            ip = ipaddress.IPv4Address(address["ip-address"])
            if not (ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast):
                print(ip); raise SystemExit(0)
' || true)
  if [ -n "$ip" ]; then
    host_key=$(qm guest exec "$vmid" -- /bin/cat /etc/ssh/ssh_host_ed25519_key.pub 2>/dev/null | \
      python3 -I -c 'import base64,json,sys
try:
    response = json.load(sys.stdin)
    kind, encoded, *_ = response["out-data"].split()
    raw = base64.b64decode(encoded, validate=True)
    if (response["exited"] != 1 or response["exitcode"] != 0 or kind != "ssh-ed25519"
            or len(raw) != 51 or raw[:19] != b"\0\0\0\x0bssh-ed25519\0\0\0 "):
        sys.exit(1)
    print(encoded)
except (KeyError, ValueError):
    sys.exit(1)
' || true)
    [ -z "$host_key" ] || break
  fi
  sleep 5
done
[ -n "$ip" ] && [ -n "$host_key" ] || { echo "No guest-agent address and host key for VM $vmid after $timeout s" >&2; exit 1; }
[ "$(qm config "$vmid")" = "$config" ] || { echo "Runner configuration changed during SSH verification" >&2; exit 1; }
umask 077
tmp=$(mktemp -d /tmp/osx-next-ssh.XXXXXXXX); trap 'rm -rf -- "$tmp"' EXIT
alias="osx-next-runner-$vmid"
printf '%s ssh-ed25519 %s\n' "$alias" "$host_key" > "$tmp/known_hosts"
opts=(-F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes
      -o HostKeyAlias="$alias" -o HostKeyAlgorithms=ssh-ed25519 -o GlobalKnownHostsFile=/dev/null
      -o UserKnownHostsFile="$tmp/known_hosts" -o ConnectTimeout=10)
ssh -i "$key" "${opts[@]}" "$runner@$ip" "mkdir -p $upload_dir && chmod 700 $upload_dir"
[ -z "$ipsw" ] || scp -i "$key" "${opts[@]}" "$ipsw" "$runner@$ip:$upload_ipsw"
[ -z "$bundle" ] || scp -i "$key" "${opts[@]}" "$bundle" "$runner@$ip:$upload_bundle"
[ -z "$ramdisk" ] || scp -i "$key" "${opts[@]}" "$ramdisk" "$runner@$ip:$upload_ramdisk"
[ -z "$ambrosia" ] || scp -i "$key" "${opts[@]}" "$ambrosia" "$runner@$ip:$upload_ambrosia"
if [ -n "$cache" ]; then
  scp -i "$key" "${opts[@]}" -r "$cache" "$runner@$ip:$upload_dir/"
  if [ "$upload_dir/$(basename "$cache")" != "$upload_cache" ]; then
    ssh -i "$key" "${opts[@]}" "$runner@$ip" "rm -rf $upload_cache; mv $upload_dir/$(basename "$cache") $upload_cache"
  fi
fi
[ -z "$aux" ] || scp -i "$key" "${opts[@]}" "$aux" "$runner@$ip:$upload_aux"
if [ -n "$kdk" ]; then
  base=$(basename "$kdk")
  scp -i "$key" "${opts[@]}" -r "$kdk" "$runner@$ip:$upload_dir/"
  if [ "$upload_dir/$base" != "$upload_kdk" ]; then
    ssh -i "$key" "${opts[@]}" "$runner@$ip" "rm -rf $upload_kdk; mv $upload_dir/$base $upload_kdk"
  fi
fi
[ -z "$template" ] || scp -i "$key" "${opts[@]}" "$template" "$runner@$ip:$upload_template"
if [ -n "$password" ]; then
  scp -i "$key" "${opts[@]}" "$password" "$runner@$ip:$upload_password"
  ssh -i "$key" "${opts[@]}" "$runner@$ip" "chmod 600 $upload_password"
fi
echo "uploaded the install inputs to $runner@$ip ($upload_dir)"
"""


_CHECK_SNIPPETS = """\
set -euo pipefail
pvesm status --content snippets | awk 'NR > 1 { print $1 }' | grep -qx "$1" \\
  || { echo "storage $1 does not allow snippets: enable the Snippets content type on it, then run again" >&2; exit 1; }
"""

_WRITE_FILE = 'set -euo pipefail\nprintf "%s" "$1" > "$2"\n'
_WRITE_PRIVATE = 'set -euo pipefail\n( umask 077; printf "%s\\n" "$1" > "$2" )\nchmod 600 "$2"\n'


def snippet_path(vmid: int) -> str:
    return f"{SNIPPET_DIR}/osx-next-arm64-{vmid}.yaml"


def key_path(vmid: int) -> str:
    """The file `qm set --sshkeys` reads the runner's public key from (the CLI takes a path, only the API takes the key)."""
    return f"{SNIPPET_DIR}/osx-next-arm64-{vmid}.pub"


def host_key_path(vmid: int) -> str:
    """The private half of the runner's login key, kept on the Proxmox host: `ssh -i` it to log in."""
    return f"{KEY_DIR}/osx-next-arm64-{vmid}"


def _sh(title: str, script: str, *args: str, risk: str = "safe") -> PlanStep:
    return PlanStep(title=title, argv=["bash", "-c", script, "_", *args], risk=risk)


def _net0(config: Arm64Config) -> str:
    tag = f",tag={config.vlan}" if config.vlan else ""
    return f"virtio,bridge={config.bridge}{tag}"


def build_arm64_plan(config: Arm64Config) -> list[PlanStep]:
    issues = validate_arm64_config(config)
    if issues:
        raise ValueError(f"Invalid arm64 config: {'; '.join(issues)}")
    vmid = str(config.vmid)
    image = f"{IMAGE_DIR}/{DEBIAN_IMAGE_URL.rsplit('/', 1)[1]}"
    # --vga std: the Proxmox console is the VM's VGA, where osx-console puts the guest desktop; --serial0 stays for qm terminal
    create = [
        "qm", "create", vmid, "--name", config.name, "--memory", str(config.memory_mb),
        "--cores", str(config.cores), "--cpu", "host", "--ostype", "l26", "--machine", "q35",
        "--scsihw", "virtio-scsi-single", "--net0", _net0(config), "--serial0", "socket", "--vga", "std",
        "--agent", "enabled=1", "--tags", ARM64_TAG, "--onboot", "0",
    ]
    if config.cpu_units:
        create += ["--cpuunits", str(config.cpu_units)]
    cloud = ["qm", "set", vmid, "--ide2", f"{config.storage}:cloudinit", "--boot", "order=scsi0",
             "--ciuser", RUNNER_USER, "--ipconfig0", "ip=dhcp",
             "--cicustom", f"vendor=local:snippets/osx-next-arm64-{vmid}.yaml",
             "--sshkeys", key_path(config.vmid)]
    steps = [
        _sh("Check snippet storage", _CHECK_SNIPPETS, _SNIPPET_STORAGE),
        PlanStep(title="Make the image folder", argv=["mkdir", "-p", IMAGE_DIR]),
        _sh("Fetch the Debian 13 cloud image", _FETCH_IMAGE, DEBIAN_IMAGE_URL, DEBIAN_IMAGE_SHA512, image, sys.executable),
        PlanStep(title="Create the runner VM", argv=create),
        PlanStep(title="Import the disk", argv=[
            "qm", "set", vmid, "--scsi0", f"{config.storage}:0,import-from={image},discard=on,ssd=1,iothread=1"]),
        PlanStep(title="Grow the disk", argv=["qm", "resize", vmid, "scsi0", f"{config.disk_gb}G"]),
        _sh("Write the cloud-init file", _WRITE_FILE, render_cloud_init(config), snippet_path(config.vmid)),
    ]
    if config.ssh_public_key:
        steps.append(_sh("Write the SSH key file", _WRITE_PRIVATE, config.ssh_public_key, key_path(config.vmid)))
    else:   # every runner gets a login: a key made here, its private half stays in KEY_DIR on the host
        steps.append(_sh("Make the runner's SSH key", _MAKE_KEY, host_key_path(config.vmid), key_path(config.vmid),
                         f"osx-next-arm64-{config.vmid}"))
    steps.append(PlanStep(title="Set up cloud-init", argv=cloud))
    if config.gpu_pci:
        steps.append(PlanStep(title="Pass the GPU to the runner",
                              argv=["qm", "set", vmid, "--hostpci0", f"{config.gpu_pci},pcie=1"], risk="warn"))
    steps.append(PlanStep(title="Start the runner", argv=["qm", "start", vmid]))
    if (config.ipsw_file or config.bundle_file or config.ramdisk_file or config.restore_ambrosia_file
            or config.cache_dir or config.aux_file or config.kdk_dir or config.template_file or config.password_file):
        if config.ssh_public_key:
            steps.append(_sh("Make the upload key", _MAKE_KEY, host_key_path(config.vmid), key_path(config.vmid),
                             f"osx-next-arm64-{config.vmid}"))
        steps.append(_sh("Upload the install inputs", _UPLOAD, vmid, host_key_path(config.vmid),
                         config.ipsw_file, config.bundle_file, config.ramdisk_file, config.restore_ambrosia_file,
                         config.cache_dir, config.aux_file, config.kdk_dir, config.template_file,
                         config.password_file, "900"))
    return steps


def build_arm64_destroy_plan(vmid: int) -> list[PlanStep]:
    """The existing destroy plan with its disks purged, plus the runner's cloud-init file and the cached image."""
    if not MIN_VMID <= vmid <= MAX_VMID:
        raise ValueError(f"VMID must be between {MIN_VMID} and {MAX_VMID}.")
    return [_sh("Check the VM is a runner made by this wizard", _CHECK_TAG, str(vmid), ARM64_TAG),
            *build_destroy_plan(vmid, purge=True),
            PlanStep(title="Remove the cloud-init files", argv=["rm", "-f", snippet_path(vmid), key_path(vmid),
                                                               host_key_path(vmid), f"{host_key_path(vmid)}.pub"], risk="warn"),
            PlanStep(title="Remove the downloaded image", argv=["rm", "-rf", IMAGE_DIR], risk="warn")]
