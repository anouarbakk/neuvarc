"""
supervisor/supervisor.py — Task-dispatch supervisor.

Architecture:
  - Model selects from a predefined task registry + extracts typed params
  - {"task": "none"} → conversation mode in server.py
  - Only safety check: path must be within SAFE_PATHS
"""

import json
import subprocess
import os
import requests
import sys
sys.path.append(os.path.expanduser("~/neuvarc"))
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
from tasks.registry import register_task, list_tasks, cancel_task
from supervisor.snapshots import take_snapshot, prune_snapshots
from memory.db import init_db, log_action, get_last_action, get_recent_actions, build_context
import config as cfg

OLLAMA_URL = cfg.ollama_url()
MODEL = cfg.model()
SAFE_PATHS = cfg.safe_paths()

# ── Task Registry ─────────────────────────────────────────────────────────────

TASKS = {
    "list_dir":      {"desc": "List contents of a directory",                             "params": {"path": "string"},                          "tier": "safe"},
    "open_file":     {"desc": "Open a file or folder with its default application",       "params": {"path": "string"},                          "tier": "safe"},
    "move_file":     {"desc": "Move a file, or delete it by moving to trash",             "params": {"path": "string", "destination": "string"}, "tier": "dangerous"},
    "rename_file":   {"desc": "Rename a file or folder",                                  "params": {"path": "string", "new_name": "string"},    "tier": "dangerous"},
    "mkdir":         {"desc": "Create a new directory",                                   "params": {"path": "string"},                          "tier": "moderate"},
    "disk_usage":    {"desc": "Show disk space usage",                                    "params": {"path": "string"},                          "tier": "safe"},
    "read_ram":      {"desc": "Show current RAM and swap usage",                          "params": {},                                          "tier": "safe"},
    "top_processes": {"desc": "Show top resource-consuming processes",                    "params": {"sort_by": "cpu|ram"},                      "tier": "safe"},
    "open_url":      {"desc": "Open a URL or website in the browser",                     "params": {"url": "string"},                           "tier": "moderate"},
    "notify":        {"desc": "Send a desktop notification",                              "params": {"message": "string"},                       "tier": "safe"},
}

def _build_task_list():
    lines = []
    for task_id, meta in TASKS.items():
        param_str = ", ".join(f"{k}: {v}" for k, v in meta["params"].items())
        param_str = f" | params: {{{param_str}}}" if param_str else ""
        lines.append(f"- {task_id}: {meta['desc']}{param_str}")
    return "\n".join(lines)

DISPATCH_SYSTEM = f"""You are a task dispatcher for an AI OS agent running on Arch Linux.
Given a user request, select the best matching task and extract its parameters.
If no task matches, respond with: {{"task": "none"}}

Available tasks:
{_build_task_list()}

Rules:
- Respond ONLY with a single valid JSON object, no markdown, no explanation
- For path params: always use absolute paths starting with /home/pilot/
- For disk_usage with no specific path: use path "/"
- For top_processes: sort_by must be "cpu" or "ram"
- For open_url: include full URL with https://
- If the request is a question, conversation, or cannot map to a task: {{"task": "none"}}

Examples:
Input: "list my downloads"
Output: {{"task": "list_dir", "params": {{"path": "/home/pilot/Downloads"}}}}

Input: "how much disk space am I using"
Output: {{"task": "disk_usage", "params": {{"path": "/"}}}}

Input: "what is using the most RAM"
Output: {{"task": "top_processes", "params": {{"sort_by": "ram"}}}}

Input: "open youtube"
Output: {{"task": "open_url", "params": {{"url": "https://youtube.com"}}}}

Input: "delete report.pdf"
Output: {{"task": "move_file", "params": {{"path": "/home/pilot/report.pdf", "destination": "/home/pilot/.novarc/trash"}}}}

Input: "how are you"
Output: {{"task": "none"}}

Input: "what did you do earlier"
Output: {{"task": "none"}}"""


# ── Dispatch ──────────────────────────────────────────────────────────────────

def dispatch(user_input: str, context: str = "") -> dict | None:
    """
    Ask the model to select a task and extract params.
    Returns {{"task": ..., "params": ...}} or None on failure.
    Returns {{"task": "none"}} if no task matches.
    """
    prompt = f"{context}\n\nUser request: {user_input}" if context else user_input
    try:
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL,
            "system": DISPATCH_SYSTEM,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.0}
        }, timeout=30)
        raw = response.json()["response"].strip()
        clean = raw.replace("```json", "").replace("```", "").strip()
        return json.loads(clean)
    except Exception as e:
        print(f"[supervisor] dispatch error: {e}")
        return None


# ── Validation ────────────────────────────────────────────────────────────────

def validate(task_id: str, params: dict) -> tuple[bool, str]:
    if task_id in ('disk_usage', 'read_ram', 'top_processes'):
        return True, "OK"
    for key in ("path", "destination"):
        p = params.get(key, "")
        if p and ".novarc/trash" not in p:
            if not any(p.startswith(safe) for safe in SAFE_PATHS):
                return False, f"Path not allowed: {p}"
    return True, "OK"


# ── Execution ─────────────────────────────────────────────────────────────────

def execute(task_id: str, params: dict) -> str:
    try:
        if task_id == "list_dir":
            path = params.get("path", "/home/pilot")
            result = subprocess.run(["ls", "-lh", path], capture_output=True, text=True)
            return result.stdout if result.stdout else result.stderr

        elif task_id == "open_file":
            path = params.get("path", "")
            if not path:
                return "Error: no path provided"
            if not os.path.exists(path):
                return f"Error: '{path}' does not exist"
            subprocess.Popen(["xdg-open", path])
            return f"Opened: {path}"

        elif task_id == "move_file":
            path = params.get("path", "")
            dest = params.get("destination", "")
            if not path or not dest:
                return "Error: path and destination required"
            dest = os.path.abspath(dest)
            result = subprocess.run(["mv", path, dest], capture_output=True, text=True)
            return f"Moved {path} → {dest}" if result.returncode == 0 else result.stderr

        elif task_id == "rename_file":
            path = params.get("path", "")
            new_name = params.get("new_name", "")
            if not path or not new_name:
                return "Error: path and new_name required"
            if not os.path.isabs(new_name):
                new_name = os.path.join(os.path.dirname(path), new_name)
            new_name = os.path.abspath(new_name)
            result = subprocess.run(["mv", path, new_name], capture_output=True, text=True)
            return f"Renamed {path} → {new_name}" if result.returncode == 0 else result.stderr

        elif task_id == "mkdir":
            path = params.get("path", "")
            result = subprocess.run(["mkdir", "-p", path], capture_output=True, text=True)
            return f"Created: {path}" if result.returncode == 0 else result.stderr

        elif task_id == "disk_usage":
            target = params.get("path", "/")
            if not os.path.exists(target):
                return f"Error: path '{target}' does not exist"
            result = subprocess.run(["df", "-h", target], capture_output=True, text=True)
            raw = result.stdout or result.stderr
            try:
                summary = requests.post(OLLAMA_URL, json={
                    "model": MODEL,
                    "system": "Parse this df output and give a clean 2-3 line human readable summary of disk space used, free, and total. No JSON, just plain text.",
                    "prompt": raw, "stream": False
                }, timeout=15)
                return summary.json()["response"]
            except:
                return raw

        elif task_id == "read_ram":
            raw = open("/proc/meminfo").read()[:2000]
            try:
                summary = requests.post(OLLAMA_URL, json={
                    "model": MODEL,
                    "system": "Parse this /proc/meminfo and give a clean 1-2 line human readable summary of RAM and swap usage. No JSON, just plain text.",
                    "prompt": raw, "stream": False
                }, timeout=15)
                return summary.json()["response"]
            except:
                return raw[:500]

        elif task_id == "top_processes":
            sort_by = params.get("sort_by", "cpu")
            sort_flag = "-%cpu" if sort_by == "cpu" else "-%mem"
            result = subprocess.run(
                ["ps", "aux", f"--sort={sort_flag}", "--no-headers"],
                capture_output=True, text=True
            )
            raw = "\n".join(result.stdout.splitlines()[:10])
            try:
                summary = requests.post(OLLAMA_URL, json={
                    "model": MODEL,
                    "system": "Parse this ps output and give a clean human readable summary of the top 5 resource-consuming processes by name, PID, and usage. No JSON, just plain text.",
                    "prompt": raw, "stream": False
                }, timeout=15)
                return summary.json()["response"]
            except:
                return raw

        elif task_id == "open_url":
            url = params.get("url", "")
            if not url:
                return "Error: no URL provided"
            subprocess.Popen(["xdg-open", url])
            return f"Opened: {url}"

        elif task_id == "notify":
            message = params.get("message", "Neuvarc notification")
            subprocess.Popen(["notify-send", "Neuvarc", message])
            return f"Notification sent: {message}"

        else:
            return f"Unknown task: {task_id}"

    except Exception as e:
        return f"Execution error: {str(e)}"


# ── Helpers ───────────────────────────────────────────────────────────────────

def get_task_tier(task_id: str) -> str:
    return TASKS.get(task_id, {}).get("tier", "safe")


def build_rollback(task_id: str, params: dict) -> dict | None:
    if task_id == "move_file":
        return {"task": "move_file", "params": {"path": params.get("destination"), "destination": params.get("path")}}
    elif task_id == "rename_file":
        return {"task": "rename_file", "params": {"path": params.get("new_name"), "new_name": params.get("path")}}
    elif task_id == "mkdir":
        return {"task": "rmdir_task", "params": {"path": params.get("path")}}
    return None


def find_file(filename: str, search_root: str = "/home/pilot") -> str | None:
    skip_dirs = {".git", "__pycache__", "node_modules", ".cache", "venv", ".venv"}
    filename_lower = filename.lower()
    try:
        for dirpath, dirnames, filenames in os.walk(search_root):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for fname in filenames:
                if fname.lower() == filename_lower:
                    return os.path.join(dirpath, fname)
    except PermissionError:
        pass
    return None


def resolve_path(task_id: str, params: dict) -> tuple[dict, str | None]:
    if task_id not in ("open_file", "move_file", "rename_file"):
        return params, None
    path = params.get("path", "")
    if path and not os.path.exists(path):
        filename = os.path.basename(path)
        found = find_file(filename)
        if found:
            print(f"[supervisor] fuzzy match: '{filename}' → {found}")
            params = {**params, "path": found}
        else:
            return params, f"Could not find '{filename}' anywhere under /home/pilot"
    return params, None


def answer_conversational(user_input: str) -> str:
    context = build_context(limit=5)
    try:
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL,
            "system": """You are Neuvarc, an AI-native OS agent built on Arch Linux.
You can manage files, monitor system resources, run background tasks, and remember everything you do.
Be concise and friendly.""",
            "prompt": f"{context}\n\nUser question: {user_input}",
            "stream": False
        }, timeout=30)
        return response.json()["response"]
    except Exception:
        return "Could not reach model"


# ── CLI ───────────────────────────────────────────────────────────────────────

def run(user_input: str):
    context = build_context(limit=5)
    result = dispatch(user_input, context)

    if not result or result.get("task") == "none":
        print(f"\n🤖 {answer_conversational(user_input)}")
        return

    task_id = result["task"]
    params = result.get("params", {})

    params, error = resolve_path(task_id, params)
    if error:
        print(f"❌ {error}")
        return

    valid, reason = validate(task_id, params)
    if not valid:
        print(f"🛡️  Blocked: {reason}")
        return

    tier = get_task_tier(task_id)
    print(f"📋 Task: {task_id} | Params: {params} | Tier: {tier}")

    snapshot_name = None
    if tier == "safe":
        out = execute(task_id, params)
        log_action(user_input, task_id, task_id, params.get("path", ""), params, out, "completed", build_rollback(task_id, params))
        print(f"✅ {out}")
    elif tier in ("moderate", "dangerous"):
        if input("Confirm? (y/n): ").strip().lower() == "y":
            if tier == "dangerous":
                snapshot_name, err = take_snapshot(task_id)
                print(f"📸 Snapshot: {snapshot_name}" if snapshot_name else f"⚠️ Snapshot failed: {err}")
            out = execute(task_id, params)
            log_action(user_input, task_id, task_id, params.get("path", ""), params, out, "completed", build_rollback(task_id, params), snapshot_name)
            print(f"✅ {out}")
            if tier == "dangerous":
                prune_snapshots(keep=5)
        else:
            print("❌ Cancelled")


if __name__ == "__main__":
    init_db()
    print("🚀 Neuvarc Supervisor")
    while True:
        try:
            user_input = input("> ").strip()
            if not user_input:
                continue
            if user_input.lower() in ["undo", "undo that"]:
                last = get_last_action()
                if not last:
                    print("Nothing to undo")
                    continue
                rb = json.loads(last[11]) if last[11] else {}
                if rb.get("task"):
                    print(f"✅ {execute(rb['task'], rb.get('params', {}))}")
                else:
                    print("Cannot undo")
            elif user_input.lower() == "history":
                for row in get_recent_actions():
                    print(f"[{row[0]}] {row[1]} | {row[3]} | {row[8]}")
            else:
                run(user_input)
        except KeyboardInterrupt:
            print("\nStopped.")
            break
