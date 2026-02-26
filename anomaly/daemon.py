"""
anomaly/daemon.py — Background monitoring daemon.

Runs in a thread inside server.py, polls at a configurable interval,
and emits anomaly events to the UI via socketio.

Locking strategy:
- _scan_lock ensures only one scan (daemon or on-demand) runs at a time.
- _pause_event lets run_scan_once() signal the daemon to skip its next poll.
- This prevents Ollama request contention which caused UI hangs.
"""

import time
import threading
import os
import sys
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
import config as cfg
from anomaly.analyst import detect_anomalies
from anomaly.db import log_anomaly, init_anomaly_db

POLL_INTERVAL = cfg.anomaly_poll_interval()
ALERT_SEVERITIES = {"high", "critical"}
DEDUP_WINDOW = 300  # seconds

_seen_anomalies: dict = {}
_socketio = None
_running = False
_scan_lock = threading.Lock()
_pause_event = threading.Event()   # set = daemon should skip current cycle
_dedup_lock = threading.Lock()


def init_daemon(socketio_instance):
    """Call this from server.py after socketio is created."""
    global _socketio
    _socketio = socketio_instance
    init_anomaly_db()


def _should_alert(title: str) -> bool:
    """Suppress re-alerting the same anomaly within DEDUP_WINDOW."""
    now = time.time()
    with _dedup_lock:
        last = _seen_anomalies.get(title, 0)
        if now - last < DEDUP_WINDOW:
            return False
        _seen_anomalies[title] = now
    return True


def _process_reports(reports):
    """Log reports to DB and emit high/critical ones to UI. Returns list of result dicts."""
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
    return results


def run_scan_once():
    """
    On-demand scan triggered by user request.
    Pauses the daemon, waits for any in-progress scan to finish,
    then runs exclusively. Returns list of report dicts for server to emit.
    """
    print("[anomaly] run_scan_once: requesting lock")
    _pause_event.set()  # tell daemon to skip its next cycle
    try:
        with _scan_lock:
            print("[anomaly] run_scan_once: lock acquired, scanning")
            reports = detect_anomalies()
            print(f"[anomaly] run_scan_once: got {len(reports)} reports")
            return _process_reports(reports)
    except Exception as e:
        print(f"[anomaly] run_scan_once error: {e}")
        return []
    finally:
        _pause_event.clear()  # resume daemon
        print("[anomaly] run_scan_once: lock released")


def _daemon_loop():
    global _running
    print(f"[anomaly daemon] started — polling every {POLL_INTERVAL}s")

    # Initial delay before first scan
    for _ in range(int(POLL_INTERVAL)):
        if not _running:
            return
        time.sleep(1)

    while _running:
        if not _pause_event.is_set():
            if _scan_lock.acquire(blocking=False):
                try:
                    print("[anomaly daemon] running background scan")
                    reports = detect_anomalies()
                    _process_reports(reports, emit_to_ui=True)
                    print(f"[anomaly daemon] background scan done — {len(reports)} reports")
                except Exception as e:
                    print(f"[anomaly daemon] scan error: {e}")
                finally:
                    _scan_lock.release()

        # Always sleep full interval between scans
        for _ in range(int(POLL_INTERVAL)):
            if not _running:
                return
            time.sleep(1)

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
