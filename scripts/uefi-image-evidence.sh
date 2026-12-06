#!/usr/bin/env bash
# Disposable-image-only EFI write/readback/boot evidence harness.
# Writes ONLY to regular files inside a fresh evidence dir; refuses block/char devices.
# NOTE: libbootforge has no image-writer API today; the ESP is populated with mtools.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FIRMWARE="${1:?usage: $0 /path/to/OVMF_CODE.fd OUT_DIR}"
OUT="${2:?usage: $0 /path/to/OVMF_CODE.fd OUT_DIR}"
mkdir -p "$OUT"; OUT="$(cd "$OUT" && pwd)"
log(){ echo "$*" | tee -a "$OUT/evidence.txt"; }
: > "$OUT/evidence.txt"
# Guard: target must be a regular file (or not-yet-existing path) inside $OUT.
guard_target(){
  local t="$1"
  if [[ -e "$t" && ! -f "$t" ]]; then log "REFUSED: $t is not a regular file"; return 1; fi
  case "$(realpath -m "$t")" in "$OUT"/*) ;; *) log "REFUSED: $t outside evidence dir"; return 1;; esac
  return 0
}
boot(){ # $1 image, $2 log
  set +e
  timeout 20 qemu-system-x86_64 -machine q35 -m 256 -display none -monitor none -serial none \
    -debugcon "file:$2" -global isa-debugcon.iobase=0xe9 -net none \
    -drive "if=pflash,format=raw,readonly=on,file=$FIRMWARE" \
    -drive "if=ide,format=raw,file=$1,snapshot=on" -boot order=c >/dev/null 2>>"$OUT/qemu.err"
  set -e
  grep -Fq INFINITEBOOT_UEFI_CERT_OK "$2"
}
"$ROOT/firmware/uefi/build.sh" >/dev/null
EFI="$ROOT/firmware/uefi/out/BOOTX64.EFI"
log "firmware=$FIRMWARE sha256=$(sha256sum "$FIRMWARE" | cut -d' ' -f1)"
log "efi_payload sha256=$(sha256sum "$EFI" | cut -d' ' -f1)"
IMG="$OUT/disk.img"
guard_target "$IMG"
truncate -s 64M "$IMG"; mkfs.fat -F 32 "$IMG" >/dev/null
mmd -i "$IMG" ::/EFI ::/EFI/BOOT
mcopy -i "$IMG" "$EFI" ::/EFI/BOOT/BOOTX64.EFI
mcopy -i "$IMG" ::/EFI/BOOT/BOOTX64.EFI "$OUT/readback.efi"
if cmp -s "$EFI" "$OUT/readback.efi"; then log "PASS readback: payload hash matches"; else log "FAIL readback"; exit 1; fi
PRE="$(sha256sum "$IMG" | cut -d' ' -f1)"; log "image_pre_boot sha256=$PRE"
if boot "$IMG" "$OUT/boot-positive.log"; then log "PASS boot: QEMU+OVMF executed payload (marker found)"; else log "FAIL boot"; exit 1; fi
POST="$(sha256sum "$IMG" | cut -d' ' -f1)"
[[ "$PRE" == "$POST" ]] && log "PASS image unchanged by boot (snapshot=on)" || { log "FAIL image mutated"; exit 1; }
# NEGATIVE 1: wrong target (block device / outside dir) must be refused.
NEG=0
if guard_target /dev/null 2>/dev/null; then log "FAIL neg1: char device accepted"; else log "PASS neg1: char device /dev/null refused"; NEG=$((NEG+1)); fi
if guard_target /tmp/outside.img 2>/dev/null; then log "FAIL neg1b: outside path accepted"; else log "PASS neg1b: path outside evidence dir refused"; NEG=$((NEG+1)); fi
# NEGATIVE 2: interrupted write (payload truncated mid-copy) must be detected.
BAD="$OUT/interrupted.img"; guard_target "$BAD"
truncate -s 64M "$BAD"; mkfs.fat -F 32 "$BAD" >/dev/null; mmd -i "$BAD" ::/EFI ::/EFI/BOOT
head -c $(( $(stat -c%s "$EFI") / 2 )) "$EFI" > "$OUT/partial.efi"
mcopy -i "$BAD" "$OUT/partial.efi" ::/EFI/BOOT/BOOTX64.EFI
mcopy -i "$BAD" ::/EFI/BOOT/BOOTX64.EFI "$OUT/readback-bad.efi"
if cmp -s "$EFI" "$OUT/readback-bad.efi"; then log "FAIL neg2: truncated payload not detected"; else log "PASS neg2: readback hash mismatch detects interrupted write"; NEG=$((NEG+1)); fi
if boot "$BAD" "$OUT/boot-negative.log"; then log "FAIL neg3: truncated image booted"; else log "PASS neg3: truncated image did not emit marker"; NEG=$((NEG+1)); fi
log "interrupted_image sha256=$(sha256sum "$BAD" | cut -d' ' -f1)"
[[ $NEG -eq 4 ]] && log "RESULT: ALL PASS" || { log "RESULT: NEGATIVE FAILURES"; exit 1; }
