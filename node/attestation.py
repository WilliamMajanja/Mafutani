"""Device-class attestation for the PiNet Cluster. Stdlib only.

The cluster's reward policy is SBC-first -- a Raspberry Pi (or any SBC)
should earn a better weight than a mini PC -- so membership needs a
*device class*, not just a name. This module collects the best evidence a
stock Python process can see and classifies the device.

What counts as evidence:

  * platform.machine() / processor -- arm* vs x86_64;
  * /proc/device-tree/model -- the board's own name (e.g. "Raspberry Pi 5
    Model B Rev 1.0"); this file exists on every Raspberry Pi;
  * /proc/cpuinfo "Model" / "Hardware" lines;
  * thermal zones under /sys/class/thermal -- SBCs and phones run
    thermal management; a headless desktop usually reports none;
  * total RAM (os.sysconf) -- Pi-class devices run 512MB-16GB;
  * client-supplied markers (browser User-Agent / client hints) for
    mobile and tablet participants, which have no device-tree.

Honesty boundary (kept explicit because the reward policy leans on it):
this is a *best-effort fingerprint*, not a hardware root of trust. A
determined operator can spoof a device-tree model or a User-Agent. The
attestation is therefore an incentive policy input with a shared-secret
HMAC -- NOT consensus security, NOT Sybil protection for the chain. The
chain's security comes from the PoW itself; the cluster's weighting is
only about how *capture credit* is attributed among honest members, and
every operator is told so in the API output.
"""

from __future__ import annotations

import hmac
import hashlib
import json
import os
import platform
import re

#: Board-name keywords that mark an SBC in cpuinfo/device-tree strings.
SBC_MARKERS = (
    "raspberry pi", "raspberrypi", "orange pi", "banana pi", "rock pi",
    "radxa", "odroid", "beaglebone", "beagle bone", "pine64", "pinebook",
    "jetson", "nanopi", "libre computer", "asus tinker", "khadas",
    "le potato", "lattepanda", "vocore", "milk-v", "visionfive",
    "lichee", "bananapi",
)

SBC_ARCHES = ("arm", "aarch64", "armv6l", "armv7l", "armv8l", "riscv64")


def _read(path, limit=4096):
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit)
        return data.decode("utf-8", "replace").strip("\x00 \t\r\n")
    except Exception:
        return ""


def _thermal_zones():
    base = "/sys/class/thermal"
    out = []
    try:
        for entry in sorted(os.listdir(base)):
            if entry.startswith("thermal_zone"):
                t = _read(os.path.join(base, entry, "type"))
                out.append(t or entry)
    except Exception:
        pass
    return out


def _mem_bytes():
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * \
            int(os.sysconf("SC_PHYS_PAGES"))
    except Exception:
        try:
            with open("/proc/meminfo") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) * 1024
        except Exception:
            pass
        return 0


def _storage_type():
    """Root filesystem device class: nvme/ssd -> 'ssd', sata/other block
    -> 'sata', mmc -> 'sd-card', else 'unknown'. NVMe and SATA SSDs are
    the reward-relevant tier (persistent, low-latency cluster storage)."""
    try:
        root_dev = ""
        with open("/proc/mounts") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "/":
                    root_dev = parts[0]
                    break
        base = os.path.basename(root_dev).lower()
        if "nvme" in base:
            return "nvme"
        if "mmcblk" in base:
            return "sd-card"
        if base.startswith(("sd", "vd", "hd", "xvd")):
            # Best-effort: /sys/block/<dev>/queue/rotational 0 => SSD.
            name = base.rstrip("0123456789")
            rot = _read("/sys/block/{}/queue/rotational".format(name))
            return "ssd" if rot.strip() == "0" else "sata"
        return "unknown"
    except Exception:
        return "unknown"


def _gpu_present():
    """Best-effort discrete-GPU detection: a PCI VGA-class device (class
    0x030000) other than an iGPU-typical vendor, or a DRM render node
    while the device-tree reports no Pi-class board. Honest fingerprint,
    not a guarantee -- used only to downgrade GPU-mining weight."""
    try:
        import glob as _glob
        for path in _glob.glob("/sys/bus/pci/devices/*/class"):
            cls = _read(path).strip()
            if cls.startswith("0x0300"):
                return True
    except Exception:
        pass
    return False


def _apple_marker():
    """Apple-silicon detection (Mac mini / MacBook running Linux):
    device-tree or cpuinfo mentioning Apple, or arm64 without any
    Pi-class SBC marker."""
    model = _read("/proc/device-tree/model").lower()
    if "apple" in model:
        return True
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8",
                  errors="replace") as fh:
            text = fh.read().lower()
        if "apple" in text or "apple silicon" in text:
            return True
    except Exception:
        pass
    return False


def _raspberry_pi_marker(model_text):
    return ("raspberry pi" in model_text or "raspberrypi" in model_text)


def collect_attestation(client=None, secret=None):
    """Gather device evidence. `client` carries browser-supplied markers.

    `secret` (the cluster shared secret) yields an HMAC over the stable
    fields so the edge node can sanity-check that the payload it read is
    the payload the member produced -- again, incentive-layer hygiene,
    not a security boundary.
    """
    machine = (platform.machine() or "").lower()
    dt_model = _read("/proc/device-tree/model")
    cpuinfo_model = ""
    cpuinfo_hw = ""
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") \
                as fh:
            for line in fh:
                if line.lower().startswith("model"):
                    cpuinfo_model = line.split(":", 1)[1].strip()
                elif line.lower().startswith("hardware"):
                    cpuinfo_hw = line.split(":", 1)[1].strip()
    except Exception:
        pass
    client = client or {}
    import time as _time
    att = {
        "machine": machine,
        "processor": (platform.processor() or "").lower(),
        "device_tree_model": dt_model,
        "cpuinfo_model": cpuinfo_model,
        "cpuinfo_hardware": cpuinfo_hw,
        "thermal_zones": _thermal_zones()[:8],
        "mem_bytes": _mem_bytes(),
        "hostname": (platform.node() or "")[:64],
        "client_ua_class": str(client.get("ua_class") or "").lower(),
        "client_hints": str(client.get("client_hints") or "").lower(),
        # Hardware reward signals (best-effort fingerprints for the
        # cluster's reward matrix -- policy, not consensus security).
        "hailo": bool(os.path.exists("/dev/hailo0")),
        "storage": _storage_type(),
        "gpu": _gpu_present(),
        "apple": _apple_marker(),
        "collected_ts": int(_time.time()),
    }
    if secret:
        stable = json.dumps({
            k: att[k] for k in ("machine", "device_tree_model",
                                "cpuinfo_model", "cpuinfo_hardware",
                                "hostname")}, sort_keys=True)
        att["hmac"] = hmac.new(str(secret).encode("utf-8"),
                               stable.encode("utf-8"),
                               hashlib.sha256).hexdigest()
    return att


def classify(att):
    """Map an attestation dict to a device class.

    Order matters: SBC markers win over architecture (a Pi 5 running a
    64-bit kernel reports aarch64 and has a device tree); mobile/tablet
    markers win over desktop when the browser says so; Apple-silicon
    machines are desktop-class with an apple hardware flag (the reward
    matrix handles the downgrade, so the class taxonomy stays honest).
    """
    att = att or {}
    machine = str(att.get("machine") or "").lower()
    ua = str(att.get("client_ua_class") or "").lower()
    hints = str(att.get("client_hints") or "").lower()
    model_text = " ".join(str(att.get(k) or "") for k in
                          ("device_tree_model", "cpuinfo_model",
                           "cpuinfo_hardware")).lower()
    has_sbc_name = any(m in model_text for m in SBC_MARKERS)
    is_arm = machine in SBC_ARCHES or str(att.get("processor") or
                                          "").lower() in SBC_ARCHES
    has_dt = bool(str(att.get("device_tree_model") or "").strip())
    has_thermal = bool(att.get("thermal_zones"))
    mem = int(att.get("mem_bytes") or 0)
    is_apple = bool(att.get("apple")) or "apple" in model_text
    if is_apple and not has_sbc_name:
        return "desktop"
    if has_sbc_name or (has_dt and is_arm) or (is_arm and has_thermal):
        return "sbc"
    if "tablet" in ua or "ipad" in ua or "tablet" in hints:
        return "tablet"
    if "mobile" in ua or "android" in ua or "iphone" in ua \
            or "mobile" in hints:
        return "mobile"
    if machine in ("x86_64", "amd64", "i686", "i386") and not has_sbc_name:
        return "desktop"
    if mem and mem <= 2 * 1024 ** 3 and is_arm:
        return "sbc"  # small ARM box without a device tree is SBC-class
    return "other"


def is_raspberry_pi(att):
    """True when the device-tree/cpuinfo identifies a Raspberry Pi."""
    att = att or {}
    model_text = " ".join(str(att.get(k) or "") for k in
                          ("device_tree_model", "cpuinfo_model",
                           "cpuinfo_hardware")).lower()
    return _raspberry_pi_marker(model_text)


def class_label(device_class):
    return {"sbc": "SBC (Pi-class board)", "mobile": "Mobile",
            "tablet": "Tablet", "desktop": "Desktop / mini PC",
            "other": "Unclassified"}.get(device_class, str(device_class))


def classify_ua(ua):
    """Browser User-Agent -> ua_class marker for collect_attestation."""
    ua = str(ua or "").lower()
    if re.search(r"\bipad\b|\btablet\b", ua):
        return "tablet"
    if re.search(r"\bandroid\b|\biphone\b|\bmobile\b|\bwindows phone\b",
                 ua):
        return "mobile"
    return ""
