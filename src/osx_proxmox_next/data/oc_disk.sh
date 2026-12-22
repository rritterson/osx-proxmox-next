# shellcheck shell=bash
# Shared with the standalone maintenance script. The guest filesystem is
# parsed by the libguestfs appliance, never by the host filesystem driver.
OC_PID='' OC_MNT='' OC_WORK=''

oc_close() {
  if [[ -n ${OC_PID:-} ]]; then
    if mountpoint -q -- "$OC_MNT"; then
      guestunmount "$OC_MNT" || return 1
    elif kill -0 "$OC_PID" 2>/dev/null; then
      kill "$OC_PID" 2>/dev/null || true
    fi
    wait "$OC_PID" || return 1
    OC_PID=''
  fi
}

oc_cleanup() {
  oc_close || true
  if [[ -n ${OC_WORK:-} ]] && ! mountpoint -q -- "$OC_MNT"; then
    rm -rf --one-file-system -- "$OC_WORK"
  fi
}

oc_stopped() {
  [[ $(qm status "$OC_VMID") == "status: stopped" ]]
}

oc_open() {
  OC_VMID=$1 OC_MODE=$2 OC_WORK='' OC_MNT='' OC_PID=''
  [[ "$OC_VMID" =~ ^[0-9]{3,6}$ ]] || return 1
  oc_stopped || { echo 'The Mac is not stopped, so its OpenCore disk is not touched.' >&2; return 1; }
  { command -v qemu-img && command -v guestmount && command -v guestunmount; } >/dev/null \
    || { echo 'ERROR: qemu-img and libguestfs-tools are required' >&2; return 1; }
  local ref info
  OC_CONFIG=$(qm config "$OC_VMID") || return 1
  ref=$(sed -n '/^\[/q; s/^ide0: \([^,]*\).*/\1/p' <<<"$OC_CONFIG")
  if ! [[ "$ref" =~ ^[A-Za-z0-9_-]+:(($OC_VMID)/)?vm-$OC_VMID-disk-[0-9]+(\.(raw|qcow2))?$ ]]; then
    echo 'ERROR: ide0 is not a supported OpenCore volume owned by this VM' >&2
    return 1
  fi
  OC_PATH=$(pvesm path "$ref") || return 1
  OC_FORMAT=raw
  case "$OC_PATH" in
    rbd:*) ;;
    /dev/zvol/*|/dev/rbd*) [[ -b "$OC_PATH" ]] || return 1 ;;
    /dev/*)
      if lvs "$OC_PATH" >/dev/null 2>&1; then lvchange -ay -K "$OC_PATH" || return 1; fi
      [[ -b "$OC_PATH" ]] || return 1 ;;
    /*.qcow2) [[ -f "$OC_PATH" && ! -L "$OC_PATH" ]] || return 1; OC_FORMAT=qcow2 ;;
    /*.raw) [[ -f "$OC_PATH" && ! -L "$OC_PATH" ]] || return 1 ;;
    *) echo 'ERROR: unsupported OpenCore storage path' >&2; return 1 ;;
  esac
  info=$(qemu-img info -f "$OC_FORMAT" --output=json "$OC_PATH") || return 1
  if ! python3 -I -c '
import json, sys
d = json.load(sys.stdin)
sys.exit(not (0 < d.get("virtual-size", 0) <= 2 * 1024**3
             and not d.get("backing-filename") and not d.get("format-specific", {}).get("data", {}).get("data-file")))
' <<<"$info"; then
    echo 'ERROR: OpenCore image exceeds 2 GiB or has external storage dependencies' >&2
    return 1
  fi

  OC_WORK=$(mktemp -d /tmp/osx-next-efi.XXXXXXXX) || return 1
  OC_MNT="$OC_WORK/efi"
  OC_IMAGE="$OC_WORK/opencore.raw"
  mkdir -- "$OC_MNT" || return 1
  qemu-img convert -f "$OC_FORMAT" -O raw "$OC_PATH" "$OC_IMAGE" || return 1
  LIBGUESTFS_BACKEND=direct guestmount --no-fork "--$OC_MODE" --format=raw -a "$OC_IMAGE" \
    -m /dev/sda1:/:nodev,nosuid,noexec:vfat "$OC_MNT" </dev/null &
  OC_PID=$!
  local i
  for ((i=0; i<60; i++)); do
    if mountpoint -q -- "$OC_MNT"; then
      [[ -f "$OC_MNT/EFI/OC/config.plist" && ! -L "$OC_MNT/EFI/OC/config.plist" ]]
      return
    fi
    kill -0 "$OC_PID" 2>/dev/null || break
    sleep 1
  done
  echo 'ERROR: libguestfs could not open the OpenCore FAT partition' >&2
  return 1
}

oc_commit() {
  oc_close || return 1
  [[ "$OC_MODE" == rw ]] || return 0
  if ! oc_stopped || [[ $(qm config "$OC_VMID") != "$OC_CONFIG" ]]; then
    echo 'ERROR: VM state or disk assignment changed during OpenCore editing' >&2
    return 1
  fi
  # -n opens the existing local volume or librbd image. Do not create a
  # different target. Copy zeros as well so removed EFI files stay removed.
  qemu-img convert -n -S 0 -f raw -O "$OC_FORMAT" "$OC_IMAGE" "$OC_PATH" &&
    qemu-img compare -f raw -F "$OC_FORMAT" "$OC_IMAGE" "$OC_PATH"
}
