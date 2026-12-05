# UEFI disposable-image evidence (2026-12-04)

Environment: Linux container, QEMU 8.2.2 (Ubuntu 1:8.2.2+ds-0ubuntu1.20), OVMF_CODE_4M.fd (EDK2, Ubuntu package).
Command: `bash scripts/uefi-image-evidence.sh /usr/share/OVMF/OVMF_CODE_4M.fd <out-dir>`

Scope / honesty notes:
- libbootforge has **no image-writer API** on main; the ESP is populated by `mtools`. This proves the
  payload + image + boot chain in QEMU, not an engine write path.
- Only regular files inside the evidence dir are written; block/char devices and outside paths are refused.
- `boot-negative.log` is empty by design: the truncated payload never emitted the marker.
- Image hashes are not reproducible across runs (mkfs.fat volume ID; PE timestamp in BOOTX64.EFI).
- Physical media writes and real-hardware recovery: NOT verified.
