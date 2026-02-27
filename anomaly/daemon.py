"""
anomaly/daemon.py — Background monitoring daemon.

Runs in a thread inside server.py, polls at a configurable interval,
and emits anomaly events to the UI via socketio.

Fix: _scan_lock ensures daemon and run_scan_once() never call detect_anomalies()
simultaneously, which caused Ollama request contention and UI hangs.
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
DEDUP_WINDOW = 300

_seen_anomalies: dict = {}
_socketio = None
_running = False
_scan_lock = threading.Lock()
_dedup_lock = threading.Lock()
_pause_event = threading.Event()


def init_daemon(socketio_instance):
    global _socketio
    _socketio = socketio_instance
    init_anomaly_db()


def _should_alert(title: str) -> bool:
    now = time.time()
    with _dedup_lock:
        last = _seen_anomalies.get(title, 0)
        if now - last < DEDUP_WINDOW:
            return False
        _seen_anomalies[title] = now
    return True


def _process_reports(reports, emit_to_ui=True):
    """Log all reports to DB. Optionally emit high/critical to UI. Returns result dicts."""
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

        if emit_to_ui and report.severity in ALERT_SEVERITIES and _should_alert(report.title):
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
    On-demand scan triggered by user. Pauses daemon, waits for any
    in-progress scan to finish, then runs exclusively.
    Returns list of report dicts for server to emit.
    """
    _pause_event.set()
    try:
        with _scan_lock:
            reports = detect_anomalies()
            return _process_reports(reports, emit_to_ui=False)
    except Exception as e:
        print(f"[anomaly] run_scan_once error: {e}")
        return []
    finally:
        _pause_event.clear()


def _daemon_loop():
    global _running
    print(f"[anomaly daemon] started — polling every {POLL_INTERVAL}s")

    # Initial sleep so startup doesn't compete with server init
    for _ in range(min(30, int(POLL_INTERVAL))):
        if not _running:
            return
        time.sleep(1)

    while _running:
        if not _pause_event.is_set():
            if _scan_lock.acquire(blocking=False):
                try:
                    reports = detect_anomalies()
                    _process_reports(reports, emit_to_ui=True)
                except Exception as e:
                    print(f"[anomaly daemon] scan error: {e}")
                finally:
                    _scan_lock.release()
            else:
                print("[anomaly daemon] skipping — scan already running")

        for _ in range(int(POLL_INTERVAL)):
            if not _running:
                return
            time.sleep(1)

    print("[anomaly daemon] stopped")


def start_daemon():
    global _running
    _running = True
    t = threading.Thread(target=_daemon_loop, daemon=True)
    t.start()
    return t


def stop_daemon():
    global _running
    _running = False
