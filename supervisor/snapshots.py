import os
import btrfsutil
import subprocess
from datetime import datetime
import sys
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
import config as cfg

SNAPSHOTS_DIR = cfg.snapshots_dir()

def is_btrfs(path="/"):
    try:
        return btrfsutil.is_subvolume(path)
    except:
        return False

def take_snapshot(action_name):
    try:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snapshot_name = f"Pre-Neuvarc-{action_name}-{timestamp}"

        result = subprocess.run(
            ["sudo", "/usr/local/bin/neuvarc-snapshot", snapshot_name],
            capture_output=True, text=True, timeout=15
        )

        if result.returncode == 0:
            return snapshot_name, None
        else:
            return None, result.stderr.strip()
    except subprocess.TimeoutExpired:
        return None, "Snapshot timed out"
    except Exception as e:
        return None, str(e)

def list_snapshots():
    try:
        snapshots = []
        for entry in os.listdir(SNAPSHOTS_DIR):
            if entry.startswith("Pre-Neuvarc"):
                snapshots.append(entry)
        return sorted(snapshots)
    except:
        return []

def delete_snapshot(snapshot_name):
    snapshot_path = os.path.join(SNAPSHOTS_DIR, snapshot_name)
    try:
        btrfsutil.delete_subvolume(snapshot_path)
        return True
    except:
        return False

def prune_snapshots(keep=None):
    if keep is None:
        keep = cfg.snapshots_keep()
    snapshots = list_snapshots()
    if len(snapshots) <= keep:
        return
    for s in snapshots[keep:]:
        delete_snapshot(s)
