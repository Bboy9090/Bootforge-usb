"""Boot It Back (BootForge USB) — Read-Only Forensic USB R3 Descriptor & Anomaly Observer."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from flask import Flask, jsonify, request, send_from_directory
import platform_exclusive

_HEX4 = re.compile(r"^[0-9A-Fa-f]{4}$")


def _extract_pnp_serial(pnp_id: str) -> str | None:
    parts = [p for p in str(pnp_id or "").split("\\") if p]
    if len(parts) < 3:
        return None
    tail = parts[-1].strip()
    # Windows auto-generated bus instance IDs contain '&' (no hardware serial string)
    if not tail or "&" in tail:
        return None
    return tail


def analyze_r3_anomalies(devices: list[dict]) -> dict:
    """Passive USB R3 descriptor & anomaly telemetry (mirrors libbootforge/src/anomaly.rs).

    Findings are evidence, not certainty. Zero writes are performed.
    """
    per_device: list[dict] = []
    counts = {
        "MalformedDescriptors": 0,
        "SuspiciousHidComposite": 0,
        "VendorSpecificOnly": 0,
        "MissingSerial": 0,
    }
    composite_devices = 0

    for dev in devices:
        findings: list[dict] = []
        vid = str(dev.get("vid") or "").strip()
        pid = str(dev.get("pid") or "").strip()
        status = str(dev.get("status") or "").strip().lower()
        pnp_id = str(dev.get("pnp_id") or "")
        dev_class = str(dev.get("class") or "").strip()
        name = str(dev.get("name") or "")
        is_composite = ("MI_" in pnp_id.upper()) or ("composite" in name.lower())
        if is_composite:
            composite_devices += 1

        if (not _HEX4.match(vid) or not _HEX4.match(pid)) or status in ("error", "degraded", "failed", "lost"):
            evidence = []
            if not _HEX4.match(vid) or not _HEX4.match(pid):
                evidence.append("missing or non-standard 16-bit VID/PID descriptor fields")
            if status in ("error", "degraded", "failed", "lost"):
                evidence.append(f"PnP enumeration reported status={dev.get('status')}")
            findings.append({
                "kind": "MalformedDescriptors",
                "severity": "Medium",
                "confidence_percent": 100,
                "evidence": evidence,
            })
            counts["MalformedDescriptors"] += 1

        cls_lower = dev_class.lower()
        if is_composite and ("hid" in cls_lower or "hid" in name.lower() or "keyboard" in name.lower()):
            findings.append({
                "kind": "SuspiciousHidComposite",
                "severity": "Low",
                "confidence_percent": 55,
                "evidence": ["composite USB interface exposes HID alongside sibling functions"],
            })
            counts["SuspiciousHidComposite"] += 1

        if cls_lower in ("", "unknown", "vendor", "other") or "vendor" in cls_lower:
            findings.append({
                "kind": "VendorSpecificOnly",
                "severity": "Info",
                "confidence_percent": 70,
                "evidence": [f"interface class '{dev_class or 'unspecified'}' is vendor-specific or unclassified"],
            })
            counts["VendorSpecificOnly"] += 1

        serial = _extract_pnp_serial(pnp_id)
        if not serial:
            findings.append({
                "kind": "MissingSerial",
                "severity": "Low",
                "confidence_percent": 80,
                "evidence": ["no hardware iSerialNumber string exposed in PnP instance path"],
            })
            counts["MissingSerial"] += 1

        per_device.append({
            "name": name or "Unnamed USB Device",
            "vid": vid or None,
            "pid": pid or None,
            "pnp_id": pnp_id or None,
            "composite": is_composite,
            "serial_present": bool(serial),
            "findings": findings,
        })

    canonical_payload = json.dumps(per_device, sort_keys=True, separators=(",", ":")).encode("utf-8")
    snapshot_sha256 = hashlib.sha256(canonical_payload).hexdigest()
    flagged = sum(1 for row in per_device if row["findings"])

    return {
        "schema": "bootforge.r3.anomaly.v1",
        "disclaimer": "Explainable, passive anomaly findings. Findings are evidence, not certainty.",
        "metrics": {
            "total_devices": len(devices),
            "composite_devices": composite_devices,
            "flagged_devices": flagged,
            "malformed_descriptors": counts["MalformedDescriptors"],
            "suspicious_hid_composite": counts["SuspiciousHidComposite"],
            "vendor_specific_only": counts["VendorSpecificOnly"],
            "missing_serial": counts["MissingSerial"],
            "snapshot_sha256": snapshot_sha256,
        },
        "devices": per_device,
    }


def start_server(port: int, bundle_root: Path, meta: dict):
    app = Flask(__name__)
    ui_dir, assets_dir = bundle_root / "ui", bundle_root / "assets"

    @app.route("/")
    def index():
        return send_from_directory(ui_dir, "index.html")

    @app.route("/assets/<path:f>")
    def assets(f):
        return send_from_directory(assets_dir, f)

    @app.route("/api/health")
    def health():
        return jsonify({
            "ok": True,
            "app": meta["title"],
            "mode": "READ_ONLY_FORENSIC",
            "r3_engine": "bootforge.r3.anomaly.v1",
        })

    @app.route("/api/platform")
    def plat():
        return jsonify(platform_exclusive.get_system_overview())

    @app.route("/api/r3-anomalies")
    def r3_anomalies():
        usb = platform_exclusive.scan_usb_hardware()
        report = analyze_r3_anomalies(usb.get("devices") or [])
        return jsonify({"ok": True, "backend": usb.get("backend"), "policy": "STRICT_READ_ONLY_OBSERVER", **report})

    @app.route("/api/forensic-scan")
    def fscan():
        usb = platform_exclusive.scan_usb_hardware()
        r3 = analyze_r3_anomalies(usb.get("devices") or [])
        return jsonify({
            "usb": usb,
            "storage": platform_exclusive.scan_physical_disks(),
            "r3": r3,
            "policy": "STRICT_READ_ONLY_OBSERVER",
        })

    @app.route("/api/verify-media", methods=["POST"])
    def vmedia():
        b = request.get_json(force=True, silent=True) or {}
        return jsonify(platform_exclusive.verify_file_evidence(b.get("path", "")))

    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
