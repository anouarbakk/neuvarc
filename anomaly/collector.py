"""
anomaly/collector.py — Raw metric collection from all monitored sources.
Returns structured dicts that the detector can threshold-check.
"""
import subprocess
import os
import re
import sys
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
import config as cfg

# ── Thresholds — loaded from config.yaml, with hardcoded fallbacks ────────────
THRESHOLDS = cfg.anomaly_thresholds()

LOG_FILES = [
    "/var/log/syslog",
    "/var/log/messages",
    "/var/log/kern.log",
    "/var/log/auth.log",
]

ERROR_PATTERNS = [
    r"error",
    r"critical",
    r"failed",
    r"oom.?kill",
    r"segfault",
    r"panic",
    r"denied",
    r"timeout",
]


def collect_cpu():
    """Read CPU stats from /proc/stat and /proc/loadavg."""
    try:
        loadavg = open("/proc/loadavg").read().split()
        load1 = float(loadavg[0])
        nproc_result = subprocess.run(["nproc"], capture_output=True, text=True)
        nproc = int(nproc_result.stdout.strip()) if nproc_result.returncode == 0 else 1

        # CPU idle percentage from /proc/stat
        stat = open("/proc/stat").readline().split()
        # Fields: user nice system idle iowait irq softirq steal
        idle = int(stat[4])
        total = sum(int(x) for x in stat[1:])
        idle_pct = (idle / total) * 100 if total else 100
        cpu_pct = 100 - idle_pct

        return {
            "cpu_percent": round(cpu_pct, 1),
            "load_1m": load1,
            "load_per_core": round(load1 / nproc, 2),
            "nproc": nproc,
            "raw_loadavg": " ".join(loadavg[:3]),
        }
    except Exception as e:
        return {"error": str(e)}


def collect_ram():
    """Parse /proc/meminfo for RAM and swap usage."""
    try:
        meminfo = {}
        for line in open("/proc/meminfo"):
            parts = line.split()
            if len(parts) >= 2:
                meminfo[parts[0].rstrip(":")] = int(parts[1])

        total = meminfo.get("MemTotal", 1)
        available = meminfo.get("MemAvailable", total)
        used = total - available
        ram_pct = (used / total) * 100

        swap_total = meminfo.get("SwapTotal", 0)
        swap_free = meminfo.get("SwapFree", swap_total)
        swap_used = swap_total - swap_free
        swap_pct = (swap_used / swap_total * 100) if swap_total > 0 else 0

        return {
            "ram_percent": round(ram_pct, 1),
            "ram_used_mb": round(used / 1024),
            "ram_total_mb": round(total / 1024),
            "swap_percent": round(swap_pct, 1),
            "swap_used_mb": round(swap_used / 1024),
        }
    except Exception as e:
        return {"error": str(e)}


def collect_disk():
    """Run df to get usage on all real mounted filesystems."""
    try:
        result = subprocess.run(
            ["df", "--output=source,target,pcent,used,avail",
             "-x", "tmpfs", "-x", "devtmpfs", "-x", "efivarfs",
             "-x", "squashfs", "-x", "overlay"],
            capture_output=True, text=True
        )
        lines = result.stdout.strip().splitlines()[1:]  # skip header
        mounts = []
        seen_devices = set()
        for line in lines:
            parts = line.split()
            if len(parts) < 5:
                continue
            device = parts[0]
            mount  = parts[1]
            # Skip duplicate devices — same partition mounted multiple places
            if device in seen_devices:
                continue
            seen_devices.add(device)
            # Skip EFI partition — 512MB is standard, will always look full
            if mount in ("/boot/efi", "/boot/EFI", "/efi"):
                continue
            pct_str = parts[2].replace("%", "")
            try:
                pct = float(pct_str)
            except ValueError:
                continue
            mounts.append({
                "device": device,
                "mount":  parts[1],
                "percent": pct,
                "used_kb": int(parts[3]),
                "avail_kb": int(parts[4]),
            })
        return {"mounts": mounts}
    except Exception as e:
        return {"error": str(e)}


def collect_systemd():
    """Find failed systemd units."""
    try:
        result = subprocess.run(
            ["systemctl", "--failed", "--no-legend", "--no-pager"],
            capture_output=True, text=True
        )
        failed = []
        for line in result.stdout.strip().splitlines():
            parts = line.split()
            if parts:
                failed.append(parts[0])
        return {"failed_units": failed}
    except Exception as e:
        return {"error": str(e)}


def collect_network():
    """Check for basic network anomalies via ss and /proc/net/dev."""
    try:
        # Count connections by state
        ss_result = subprocess.run(
            ["ss", "-s"],
            capture_output=True, text=True
        )
        stats = {"raw_ss": ss_result.stdout[:500]}

        # Check for high error rates on interfaces
        net_dev = open("/proc/net/dev").read()
        interfaces = []
        for line in net_dev.splitlines()[2:]:
            parts = line.split()
            if len(parts) < 11:
                continue
            iface = parts[0].rstrip(":")
            rx_errors = int(parts[3])
            tx_errors = int(parts[11]) if len(parts) > 11 else 0
            if rx_errors > 0 or tx_errors > 0:
                interfaces.append({
                    "interface": iface,
                    "rx_errors": rx_errors,
                    "tx_errors": tx_errors,
                })
        stats["interfaces_with_errors"] = interfaces
        return stats
    except Exception as e:
        return {"error": str(e)}


def collect_logs(lines_per_file=50):
    """Scan recent log lines for error patterns."""
    try:
        findings = []
        compiled = [re.compile(p, re.IGNORECASE) for p in ERROR_PATTERNS]

        for log_path in LOG_FILES:
            if not os.path.exists(log_path):
                continue
            try:
                # Read last N lines efficiently
                result = subprocess.run(
                    ["tail", "-n", str(lines_per_file), log_path],
                    capture_output=True, text=True
                )
                for line in result.stdout.splitlines():
                    if any(p.search(line) for p in compiled):
                        findings.append({"file": log_path, "line": line.strip()})
            except PermissionError:
                continue

        # Deduplicate similar lines — keep first occurrence of each unique message
        seen = set()
        deduped = []
        for f in findings:
            key = f["line"][:80]
            if key not in seen:
                seen.add(key)
                deduped.append(f)

        return {"log_errors": deduped[:30]}  # cap at 30 unique errors
    except Exception as e:
        return {"error": str(e)}


def collect_all():
    """Run all collectors and return a unified snapshot."""
    return {
        "cpu":      collect_cpu(),
        "ram":      collect_ram(),
        "disk":     collect_disk(),
        "systemd":  collect_systemd(),
        "network":  collect_network(),
        "logs":     collect_logs(),
    }
