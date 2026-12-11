#!/usr/bin/env bash
# Read-only. Reject even unrecognised data before authorising initial DRBD metadata.
set -euo pipefail
case "${1:-}" in
  BDZHA171|BDZHA172|BDZHA173) serial=$1 ;;
  *) echo 'Expected an explicit BDZHA171/172/173 serial' >&2; exit 1 ;;
esac
disk=/dev/disk/by-id/scsi-SQEMU_QEMU_HARDDISK_$serial
device=$(readlink -e "$disk")
test "$device" = "$(readlink -e /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1)"
test "$device" != "$(readlink -e /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi0)"
test "$(lsblk --nodeps -no SERIAL "$disk")" = "$serial"
test "$(lsblk -nr -o TYPE "$disk")" = disk
test -z "$(lsblk -nr -o MOUNTPOINTS "$disk" | tr -d '[:space:]')"
test -z "$(ls -A "/sys/class/block/${device##*/}/holders")"
test -z "$(wipefs --noheadings -o TYPE "$disk")"
bytes=$(blockdev --getsize64 "$disk")
test "$bytes" -eq 34359738368
# Direct reads keep the scan out of the application servers' page caches.
dd if="$disk" iflag=direct bs=4M status=none | cmp -n "$bytes" - /dev/zero
echo "$serial scsi1 $device $bytes bytes fully zero"
