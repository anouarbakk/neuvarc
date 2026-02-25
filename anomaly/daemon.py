"""
anomaly/daemon.py — Background monitoring daemon.

Runs in a thread inside server.py, polls at a configurable interval,
and emits anomaly events to the UI via socketio.
"""
import time
import threading
import os
import sys
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
import config as cfg
from anomaly.analyst import detect_anomalies
from anomaly.db import log_anomaly, init_anomaly_db

# How often to run a full scan (seconds) — loaded from config.yaml
POLL_INTERVAL = cfg.anomaly_poll_interval()

# Severity levels that trigger an immediate UI notification
ALERT_SEVERITIES = {"high", "critical"}

# Track recently seen anomaly titles to avoid spamming the same alert
# Key: title, Value: last_seen timestamp
_seen_anomalies: dict = {}
DEDUP_WINDOW = 300  # seconds — don't re-alert the same anomaly within 5 minutes

_socketio = None
_running = False
_lock = threading.Lock()


def init_daemon(socketio_instance):
    """Call this from server.py after socketio is created."""
    global _socketio
    _socketio = socketio_instance
    init_anomaly_db()


def _should_alert(title: str) -> bool:
    """Deduplicate: suppress re-alerting the same anomaly within DEDUP_WINDOW."""
    now = time.time()
    with _lock:
        last = _seen_anomalies.get(title, 0)
        if now - last < DEDUP_WINDOW:
            return False
        _seen_anomalies[title] = now
    return True


def _run_scan():
    """Run one full anomaly scan and emit results."""
    try:
        reports = detect_anomalies()
        for report in reports:
            # Always log to DB
            anomaly_id = log_anomaly(
                source=report.source,
                severity=report.severity,
                title=report.title,
                explanation=report.explanation,
                impact=report.impact,
                fix_summary=report.fix_summary,
                fix_action=report.fix_action,
            )

            # Only push to UI if severity warrants it and not recently seen
            if report.severity in ALERT_SEVERITIES and _should_alert(report.title):
                if _socketio:
                    _socketio.emit("anomaly", {
                        "id": anomaly_id,
                        "source": report.source,
                        "severity": report.severity,
                        "title": report.title,
                        "explanation": report.explanation,
                        "impact": report.impact,
                        "fix_summary": report.fix_summary,
                        "fix_action": report.fix_action,
                    })
        return reports
    except Exception as e:
        print(f"[anomaly daemon] scan error: {e}")
        return []


def run_scan_once():
    """
    On-demand scan — called when user asks Neuvarc to check for anomalies.
    Returns list of report dicts for the server to emit.
    """
    reports = detect_anomalies()
    results = []
    for report in reports:
        anomaly_id = log_anomaly(
            source=report.source,
            severity=report.severity,
            title=report.title,
            explanation=report.explanation,
            impact=report.impact,
            fix_summary=report.fix_summary,
            fix_action=report.fix_action,
        )
        results.append({"id": anomaly_id, **report.to_dict()})
    return results


def _daemon_loop():
    global _running
    print(f"[anomaly daemon] started — polling every {POLL_INTERVAL}s")
    while _running:
        _run_scan()
        # Sleep in small increments so we can stop quickly
        for _ in range(int(POLL_INTERVAL)):
            if not _running:
                break
            time.sleep(1)
    print("[anomaly daemon] stopped")


def start_daemon():
    """Start the background monitoring thread."""
    global _running
    _running = True
    t = threading.Thread(target=_daemon_loop, daemon=True)
    t.start()
    return t


def stop_daemon():
    global _running
    _running = False
