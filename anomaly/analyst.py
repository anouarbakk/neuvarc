"""
anomaly/analyst.py — Threshold detection and LLM-powered analysis.

Flow:
  1. Run collectors
  2. Apply deterministic thresholds to find anomalies
  3. For each anomaly, call Ollama to generate explanation + impact + fix
  4. Return structured AnomalyReport objects
"""
import json
import requests
import os
import sys
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
import config as cfg
from anomaly.collector import collect_all, THRESHOLDS

OLLAMA_URL = cfg.ollama_url()
MODEL = cfg.model()

ANALYST_SYSTEM = """You are a DevOps AI analyst for a Linux system running Arch Linux.
You will be given a detected anomaly with raw metric data.
Respond ONLY with a valid JSON object — no markdown, no explanation outside the JSON.

Required fields:
{
  "title": "short one-line title (max 60 chars)",
  "explanation": "2-3 sentences explaining what is happening and why",
  "impact": "1-2 sentences on what this could cause if left unresolved",
  "fix_summary": "one sentence describing the recommended fix",
  "fix_action": {
    "action": "<neuvarc action name or null if no automated fix>",
    "path": "<path or empty string>",
    "parameters": {},
    "task_class": "<task class>",
    "confidence": "high"
  }
}

Available Neuvarc actions for fixes:
- notify: send a notification (always available as a fallback)
- top_processes: show what is consuming resources
- read_proc: read a /proc file
- disk_usage: show disk usage
- diagnose: provide diagnosis (conversation action, no OS side effects)

For systemd failures, the fix_action should use notify with a message containing the exact
systemctl command to run, since executing systemctl restart requires user approval.

If no automated fix is possible, set fix_action.action to "notify" with a helpful message."""


class AnomalyReport:
    def __init__(self, source, severity, raw_data, title, explanation, impact, fix_summary, fix_action):
        self.source = source
        self.severity = severity
        self.raw_data = raw_data
        self.title = title
        self.explanation = explanation
        self.impact = impact
        self.fix_summary = fix_summary
        self.fix_action = fix_action

    def to_dict(self):
        return {
            "source": self.source,
            "severity": self.severity,
            "title": self.title,
            "explanation": self.explanation,
            "impact": self.impact,
            "fix_summary": self.fix_summary,
            "fix_action": self.fix_action,
        }


def _call_analyst(source, severity, raw_data_str):
    """Ask the model to explain an anomaly and propose a fix."""
    prompt = f"Anomaly source: {source}\nSeverity: {severity}\nRaw data:\n{raw_data_str}"
    try:
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL,
            "system": ANALYST_SYSTEM,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.1}
        }, timeout=30)
        raw = response.json()["response"].strip()
        clean = raw.replace("```json", "").replace("```", "").strip()
        return json.loads(clean)
    except Exception as e:
        # Fallback if model fails — return a basic structured response
        return {
            "title": f"Anomaly detected: {source}",
            "explanation": f"An anomaly was detected in {source}. Model analysis unavailable: {str(e)}",
            "impact": "Unknown — manual investigation recommended.",
            "fix_summary": "Check system manually.",
            "fix_action": {
                "action": "notify",
                "path": "",
                "parameters": {"message": f"Anomaly in {source} — manual check required"},
                "task_class": "system-monitor",
                "confidence": "low"
            }
        }


def _severity_from_pct(pct, warn=85, critical=95):
    if pct >= critical:
        return "critical"
    if pct >= warn:
        return "high"
    if pct >= 70:
        return "medium"
    return "low"


def detect_anomalies(snapshot=None):
    """
    Run all collectors, apply thresholds, call LLM for each hit.
    Returns a list of AnomalyReport objects.
    """
    if snapshot is None:
        snapshot = collect_all()

    reports = []

    # ── CPU ───────────────────────────────────────────────────────────────────
    cpu = snapshot.get("cpu", {})
    if "error" not in cpu:
        cpu_pct = cpu.get("cpu_percent", 0)
        load_per_core = cpu.get("load_per_core", 0)
        if cpu_pct >= THRESHOLDS["cpu_percent"] or load_per_core >= THRESHOLDS["load_per_core"]:
            severity = _severity_from_pct(cpu_pct)
            raw_str = f"CPU usage: {cpu_pct}%\nLoad per core: {load_per_core}\nLoad avg: {cpu.get('raw_loadavg')}"
            analysis = _call_analyst("cpu", severity, raw_str)
            reports.append(AnomalyReport(
                source="cpu", severity=severity, raw_data=cpu,
                **{k: analysis.get(k, "") for k in ("title", "explanation", "impact", "fix_summary", "fix_action")}
            ))

    # ── RAM ───────────────────────────────────────────────────────────────────
    ram = snapshot.get("ram", {})
    if "error" not in ram:
        ram_pct = ram.get("ram_percent", 0)
        if ram_pct >= THRESHOLDS["ram_percent"]:
            severity = _severity_from_pct(ram_pct)
            raw_str = (f"RAM used: {ram.get('ram_used_mb')}MB / {ram.get('ram_total_mb')}MB "
                       f"({ram_pct}%)\nSwap used: {ram.get('swap_used_mb')}MB ({ram.get('swap_percent')}%)")
            analysis = _call_analyst("ram", severity, raw_str)
            reports.append(AnomalyReport(
                source="ram", severity=severity, raw_data=ram,
                **{k: analysis.get(k, "") for k in ("title", "explanation", "impact", "fix_summary", "fix_action")}
            ))

    # ── Disk ──────────────────────────────────────────────────────────────────
    disk = snapshot.get("disk", {})
    for mount in disk.get("mounts", []):
        pct = mount.get("percent", 0)
        if pct >= THRESHOLDS["disk_percent"]:
            severity = _severity_from_pct(pct)
            raw_str = (f"Mount: {mount['mount']} ({mount['device']})\n"
                       f"Used: {pct}%\nAvailable: {round(mount['avail_kb']/1024/1024, 1)}GB")
            analysis = _call_analyst("disk", severity, raw_str)
            reports.append(AnomalyReport(
                source="disk", severity=severity, raw_data=mount,
                **{k: analysis.get(k, "") for k in ("title", "explanation", "impact", "fix_summary", "fix_action")}
            ))

    # ── Systemd ───────────────────────────────────────────────────────────────
    systemd = snapshot.get("systemd", {})
    failed_units = systemd.get("failed_units", [])
    if failed_units:
        severity = "high"
        raw_str = f"Failed systemd units:\n" + "\n".join(f"  - {u}" for u in failed_units)
        analysis = _call_analyst("systemd", severity, raw_str)
        reports.append(AnomalyReport(
            source="systemd", severity=severity, raw_data=systemd,
            **{k: analysis.get(k, "") for k in ("title", "explanation", "impact", "fix_summary", "fix_action")}
        ))

    # ── Network ───────────────────────────────────────────────────────────────
    network = snapshot.get("network", {})
    ifaces_with_errors = network.get("interfaces_with_errors", [])
    if ifaces_with_errors:
        severity = "medium"
        raw_str = "Network interfaces with errors:\n"
        for iface in ifaces_with_errors:
            raw_str += f"  {iface['interface']}: rx_errors={iface['rx_errors']} tx_errors={iface['tx_errors']}\n"
        raw_str += f"\n{network.get('raw_ss', '')}"
        analysis = _call_analyst("network", severity, raw_str)
        reports.append(AnomalyReport(
            source="network", severity=severity, raw_data=network,
            **{k: analysis.get(k, "") for k in ("title", "explanation", "impact", "fix_summary", "fix_action")}
        ))

    # ── Logs ──────────────────────────────────────────────────────────────────
    logs = snapshot.get("logs", {})
    log_errors = logs.get("log_errors", [])
    if log_errors:
        # Group by severity keywords
        critical_keywords = ["oom", "panic", "critical", "segfault"]
        has_critical = any(
            any(kw in e["line"].lower() for kw in critical_keywords)
            for e in log_errors
        )
        severity = "critical" if has_critical else "medium"
        sample = "\n".join(f"  [{e['file']}] {e['line']}" for e in log_errors[:10])
        raw_str = f"Recent log errors ({len(log_errors)} unique entries found):\n{sample}"
        analysis = _call_analyst("logs", severity, raw_str)
        reports.append(AnomalyReport(
            source="logs", severity=severity, raw_data={"errors": log_errors},
            **{k: analysis.get(k, "") for k in ("title", "explanation", "impact", "fix_summary", "fix_action")}
        ))

    return reports
