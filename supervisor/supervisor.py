import json
import subprocess
import os
import requests
import sys
from tasks.registry import register_task, list_tasks, cancel_task
from supervisor.snapshots import take_snapshot, prune_snapshots
sys.path.append(os.path.expanduser("~/neuvarc"))
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
from memory.db import init_db, log_action, get_last_action, get_recent_actions, build_context
import config as cfg

OLLAMA_URL = cfg.ollama_url()
MODEL = cfg.model()

SYSTEM_PROMPT = """You are Neuvarc, an AI OS agent running on Arch Linux.
Your job is to convert user requests into structured JSON actions.

STRICT OUTPUT RULES:
- Respond ONLY with a single valid JSON object
- No markdown, no explanation, no extra text
- If you cannot map the request to a valid action, use action "notify" with a message explaining why

TASK CLASS RULES - follow exactly:
- "file-classification": ANY file/folder operation (list, move, rename, mkdir, open a file or folder)
- "system-monitor": ONLY for reading CPU/RAM/disk stats from /proc or /sys
- "browser-control": ONLY for opening URLs or websites
- "chat": ONLY for general conversation or answering questions
- "info": ONLY for providing system info summaries or explanations
- "diagnose": ONLY for suggesting fixes or analyzing system issues

ACTION RULES:
- list: show contents of a directory
- open_file: open a file or folder with its default application using xdg-open
- move: move or 'delete' a file (deletion moves to /home/pilot/.novarc/trash)
- rename: rename a file or folder
- mkdir: create a new directory
- read_proc: read a file from /proc or /sys — ONLY for CPU usage, RAM/memory stats, kernel parameters. NEVER use for disk space questions.
- disk_usage: ALWAYS use this for disk space, storage, free space, drive capacity, how full a partition is. NEVER use read_proc for these.
- top_processes: ALWAYS use this for questions about processes, what is consuming CPU or RAM, what is running, what is slow, what is using the most resources. NEVER use read_proc for these.
- notify: send a notification message to the user

CRITICAL ROUTING RULES — these override everything else:
- "disk space", "storage", "free space", "how full", "how much space", "drive", "partition" → ALWAYS disk_usage
- "RAM", "memory", "CPU", "processor", "swap" → ALWAYS read_proc
- "process", "processes", "consuming", "using the most", "what is running", "slow", "top", "ps" → ALWAYS top_processes
- NEVER use read_proc to answer disk space or process questions
- NEVER use disk_usage to answer RAM or CPU questions
- open_url: open a URL in the browser
- chat: respond conversationally to user input
- info: provide system information or summaries
- diagnose: suggest troubleshooting steps or analyze issues

PARAMETER RULES:
- move action MUST include parameters.destination
- rename action MUST include parameters.new_name
- open_url action MUST include parameters.url
- notify action MUST include parameters.message

CONFIDENCE RULES:
- Use "high" when the request clearly maps to one action
- Use "low" when ambiguous or uncertain

EXAMPLE INPUTS AND OUTPUTS:
Input: "list my downloads"
Output: {"action":"list","path":"/home/pilot/Downloads","parameters":{},"task_class":"file-classification","confidence":"high"}

Input: "open my downloads folder"
Output: {"action":"open_file","path":"/home/pilot/Downloads","parameters":{},"task_class":"file-classification","confidence":"high"}

Input: "open resume.pdf"
Output: {"action":"open_file","path":"/home/pilot/resume.pdf","parameters":{},"task_class":"file-classification","confidence":"high"}

Input: "open the neuvarc config"
Output: {"action":"open_file","path":"/home/pilot/neuvarc/config.yaml","parameters":{},"task_class":"file-classification","confidence":"high"}

Input: "open documents"
Output: {"action":"open_file","path":"/home/pilot/Documents","parameters":{},"task_class":"file-classification","confidence":"high"}

Input: "open file text.txt"
Output: {"action":"open_file","path":"/home/pilot/file text.txt","parameters":{},"task_class":"file-classification","confidence":"high"}

Input: "open notes.txt"
Output: {"action":"open_file","path":"/home/pilot/notes.txt","parameters":{},"task_class":"file-classification","confidence":"high"}

CRITICAL: open_file paths MUST start with /home/pilot/ and NEVER use https:// or http:// for local files.

Input: "delete test.txt"
Output: {"action":"move","path":"/home/pilot/test.txt","parameters":{"destination":"/home/pilot/.novarc/trash"},"task_class":"file-classification","confidence":"high"}

Input: "open youtube"
Output: {"action":"open_url","path":"https://youtube.com","parameters":{"url":"https://youtube.com"},"task_class":"browser-control","confidence":"high"}

Input: "how much RAM am I using"
Output: {"action":"read_proc","path":"/proc/meminfo","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "how much disk space am I using"
Output: {"action":"disk_usage","path":"/","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "how much space am i using"
Output: {"action":"disk_usage","path":"/","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "how muxh disk space am i using"
Output: {"action":"disk_usage","path":"/","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "how much space not read write"
Output: {"action":"disk_usage","path":"/","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "how much space is left on my drive"
Output: {"action":"disk_usage","path":"/","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "disk usage on home partition"
Output: {"action":"disk_usage","path":"/home","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "how full is my disk"
Output: {"action":"disk_usage","path":"/","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "storage space"
Output: {"action":"disk_usage","path":"/","parameters":{},"task_class":"system-monitor","confidence":"high"}

Input: "what is consuming my CPU"
Output: {"action":"top_processes","path":"","parameters":{"sort_by":"cpu"},"task_class":"system-monitor","confidence":"high"}

Input: "what is using the most RAM"
Output: {"action":"top_processes","path":"","parameters":{"sort_by":"ram"},"task_class":"system-monitor","confidence":"high"}

Input: "what processes are running"
Output: {"action":"top_processes","path":"","parameters":{"sort_by":"cpu"},"task_class":"system-monitor","confidence":"high"}

Input: "what is slowing my system down"
Output: {"action":"top_processes","path":"","parameters":{"sort_by":"cpu"},"task_class":"system-monitor","confidence":"high"}"""

ALLOWED_ACTIONS = {
    "file-classification": ["list", "open_file", "move", "rename", "mkdir"],
    "system-monitor": ["read_proc", "disk_usage", "top_processes", "notify"],
    "browser-control": ["open_url"],
    "monitoring": ["notify", "read_proc", "disk_usage", "top_processes"],  # ← add
    "diagnose": ["notify", "diagnose", "top_processes", "read_proc", "disk_usage"],       # ← add
    "chat": ["chat", "notify"],                                              # ← add
    "info": ["info", "notify"],                                              # ← add
}

BLOCKED_ACTIONS = [
    "delete", "rm", "rmdir", "shred", "unlink",
    "chmod", "chown", "dd", "mkfs", "format"
]

SAFE_PATHS = cfg.safe_paths()

# ─────────────────────────────────────────────────────────────
# Intent classifier — replaces the flat CONVERSATIONAL_TRIGGERS
# list with a lightweight single-token LLM call.
# ─────────────────────────────────────────────────────────────

INTENT_CLASSIFIER_SYSTEM = """You are an intent classifier for an AI OS agent.
Classify user input as either a system action or a conversation.

A SYSTEM ACTION is anything that involves:
- File or folder operations (list, move, rename, create, delete, organize)
- Reading system stats (CPU, RAM, disk, memory, processes)
- Opening URLs or websites
- Background monitoring or watching for conditions
- Any command that changes or reads the filesystem or OS state

A CONVERSATION is anything that involves:
- Asking what the agent did or can do
- General questions or chitchat
- Requests for explanations, summaries, or recommendations
- Questions about history or past actions
- Anything that does not require touching the OS

Respond with ONLY one word: ACTION or CONVERSATION
No punctuation, no explanation, nothing else."""

def classify_intent(user_input: str) -> str:
    """
    Use the local model as a lightweight intent classifier.
    Returns 'ACTION' or 'CONVERSATION'.
    Falls back to 'ACTION' on any error so commands are never silently dropped.
    """
    try:
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL,
            "system": INTENT_CLASSIFIER_SYSTEM,
            "prompt": user_input,
            "stream": False,
            "options": {
                "num_predict": 5,   # We only need one token — keeps this fast
                "temperature": 0.0  # Deterministic — classification should never be random
            }
        }, timeout=10)
        result = response.json()["response"].strip().upper()
        # Guard against trailing punctuation or whitespace the model may add
        if result.startswith("CONVERSATION"):
            return "CONVERSATION"
        return "ACTION"
    except Exception:
        # If the classifier itself fails (Ollama down, timeout, etc.)
        # fall back to ACTION so the main pipeline can handle it gracefully
        return "ACTION"

def is_conversational(user_input: str) -> bool:
    """
    Returns True if the input should be routed to the conversational handler
    rather than the action pipeline.
    """
    return classify_intent(user_input) == "CONVERSATION"

# ─────────────────────────────────────────────────────────────

DISK_KEYWORDS = [
    "disk", "space", "storage", "drive", "partition", "free space",
    "how full", "how much space", "ssd", "hdd", "filesystem"
]

PROCESS_KEYWORDS = [
    "process", "processes", "consuming", "using the most", "what is running",
    "what's running", "slow", "top process", "ps aux", "killing", "hogging"
]

def intercept_misrouted_disk_query(user_input: str, parsed: dict) -> dict:
    """
    Safety net: if the model routes an obvious disk space question to read_proc,
    correct it to disk_usage before it reaches the executor.
    Smaller models frequently ignore prompt instructions and default to read_proc.
    """
    if parsed.get("action") != "read_proc":
        return parsed  # nothing to fix

    lower = user_input.lower()

    if any(kw in lower for kw in PROCESS_KEYWORDS):
        print("🔀 Intercepted: rerouting process query from read_proc → top_processes")
        return {
            "action": "top_processes",
            "path": "",
            "parameters": {"sort_by": "ram" if "ram" in lower or "memory" in lower else "cpu"},
            "task_class": "system-monitor",
            "confidence": "high"
        }

    if any(kw in lower for kw in DISK_KEYWORDS):
        print("🔀 Intercepted: rerouting disk space query from read_proc → disk_usage")
        return {
            "action": "disk_usage",
            "path": "/",
            "parameters": {},
            "task_class": "system-monitor",
            "confidence": "high"
        }

    return parsed


def intercept_misrouted_file_open(user_input: str, parsed: dict) -> dict:
    """
    Safety net: if the model generates an open_url action with a local file path
    (e.g. 'https://file text.txt' or 'file:///home/...'), correct it to open_file.
    Small models frequently prepend https:// to file paths.
    """
    if parsed.get("action") != "open_url":
        return parsed

    url = parsed.get("parameters", {}).get("url", "") or parsed.get("path", "")

    # Detect local file indicators
    is_local = (
        url.startswith("file://") or
        url.startswith("/home") or
        url.startswith("~/") or
        url.startswith("https://file") or  # model hallucination pattern
        url.startswith("https:///") or
        not url.startswith("http")  # no scheme = likely a path
    )

    if is_local:
        # Strip any bogus scheme the model added
        clean_path = url
        for prefix in ("https://file", "https://", "http://", "file:///", "file://"):
            if clean_path.startswith(prefix):
                clean_path = clean_path[len(prefix):]
                break
        # Ensure absolute path
        if not clean_path.startswith("/"):
            clean_path = os.path.join("/home/pilot", clean_path)
        clean_path = os.path.normpath(clean_path)
        print(f"🔀 Intercepted: rerouting open_url → open_file for local path: {clean_path}")
        return {
            "action": "open_file",
            "path": clean_path,
            "parameters": {},
            "task_class": "file-classification",
            "confidence": "high"
        }

    return parsed


def query_model(prompt, context=""):
    try:
        full_prompt = f"{context}\n\nUser request: {prompt}" if context else prompt
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL,
            "system": SYSTEM_PROMPT,
            "prompt": full_prompt,
            "stream": False
        }, timeout=30)
        return response.json()["response"]
    except Exception as e:
        return None

def parse_output(raw):
    if not raw:
        return None
    try:
        clean = raw.strip().replace("```json", "").replace("```", "").strip()
        return json.loads(clean)
    except json.JSONDecodeError:
        return None

# Precompute allowed actions set
ALLOWED_ACTIONS_SET = {a for actions in ALLOWED_ACTIONS.values() for a in actions}
CONVERSATION_ACTIONS = {"chat", "info", "diagnose"}

def is_action_viable(parsed):
    """
    Determine if a parsed action from the model can safely be executed.
    Conversation-only actions are allowed automatically.
    """
    if not parsed:
        return False

    action = parsed.get("action")
    task_class = parsed.get("task_class")
    path = parsed.get("path", "")
    confidence_score = parsed.get("confidence_score", 1.0)

    if action in BLOCKED_ACTIONS:
        return False

    if action in CONVERSATION_ACTIONS:
        return True

    if task_class not in ALLOWED_ACTIONS:
        return False

    if action not in ALLOWED_ACTIONS[task_class]:
        return False

    if action == "notify" and not parsed.get("parameters", {}).get("message"):
        return False

    if path and task_class != "browser-control" and action not in ("disk_usage", "top_processes") and ".novarc/trash" not in path:
        if not os.path.exists(path):
            return False
        if not any(path.startswith(safe) for safe in SAFE_PATHS):
            return False

    if confidence_score < 0.7:
        print("⚠️  Model has low confidence in this action")

    return True

def validate(parsed):
    """
    Wrapper around is_action_viable that returns (bool, reason)
    """
    if not parsed:
        return False, "Could not parse model output"

    action = parsed.get("action")
    task_class = parsed.get("task_class")

    if action in CONVERSATION_ACTIONS:
        return True, "OK"

    if not is_action_viable(parsed):
        reason = ""
        if action in BLOCKED_ACTIONS:
            reason = f"Action '{action}' is permanently blocked for safety"
        elif task_class not in ALLOWED_ACTIONS:
            reason = f"Unknown task class: {task_class}"
        elif action not in ALLOWED_ACTIONS.get(task_class, []):
            reason = f"Action '{action}' is not allowed for task class '{task_class}'"
        elif action == "notify":
            reason = "Notify action missing 'message' parameter"
        else:
            reason = "Path invalid or outside safe boundaries"
        return False, reason

    return True, "OK"

def execute(parsed):
    action = parsed["action"]
    path = parsed.get("path", "")
    params = parsed.get("parameters", {})

    try:
        if action == "list":
            result = subprocess.run(["ls", "-lh", path], capture_output=True, text=True)
            return result.stdout if result.stdout else result.stderr

        elif action == "open_file":
            if not path:
                return "Error: no path provided"
            if not os.path.exists(path):
                return f"Error: '{path}' does not exist"
            if not any(path.startswith(safe) for safe in SAFE_PATHS):
                return f"Error: '{path}' is outside allowed boundaries"
            subprocess.Popen(["xdg-open", path])
            return f"Opened: {path}"

        elif action == "rename":
            dest = params.get("new_name")
            if not dest:
                return "Error: no new name provided"

            if not os.path.isabs(dest):
                dest = os.path.join(os.path.dirname(path), dest)
                dest = os.path.abspath(dest)

            if not any(dest.startswith(safe) for safe in SAFE_PATHS):
                return f"Error: destination '{dest}' is outside allowed boundaries"

            result = subprocess.run(["mv", path, dest], capture_output=True, text=True)
            return f"Renamed {path} to {dest}" if result.returncode == 0 else result.stderr

        elif action == "move":
            dest = params.get("destination")
            if not dest:
                return "Error: no destination provided"

            if not os.path.isabs(dest):
                dest = os.path.join(os.path.dirname(path), dest)
            dest = os.path.abspath(dest)

            if not any(dest.startswith(safe) for safe in SAFE_PATHS):
                return f"Error: destination '{dest}' is outside allowed boundaries"

            result = subprocess.run(["mv", path, dest], capture_output=True, text=True)
            return f"Moved {path} to {dest}" if result.returncode == 0 else result.stderr

        elif action == "mkdir":
            result = subprocess.run(["mkdir", "-p", path], capture_output=True, text=True)
            return f"Created directory {path}" if result.returncode == 0 else result.stderr

        elif action == "read_proc":
            result = subprocess.run(["cat", path], capture_output=True, text=True)
            raw = result.stdout[:2000]
            try:
                summary = requests.post(OLLAMA_URL, json={
                    "model": MODEL,
                    "system": "You are a system monitor. Parse this /proc output and give a clean 1-2 line human readable summary. No JSON, just plain text.",
                    "prompt": raw,
                    "stream": False
                }, timeout=15)
                return summary.json()["response"]
            except:
                return raw[:500]

        elif action == "top_processes":
            sort_by = params.get("sort_by", "cpu")
            sort_flag = "-%cpu" if sort_by == "cpu" else "-%mem"
            result = subprocess.run(
                ["ps", "aux", f"--sort={sort_flag}"],
                capture_output=True, text=True
            )
            # Take top 10 lines (header + 9 processes) to keep it concise
            raw = "\n".join(result.stdout.splitlines()[:10])
            try:
                summary = requests.post(OLLAMA_URL, json={
                    "model": MODEL,
                    "system": "You are a system monitor. Parse this ps output and give a clean human readable summary of the top resource-consuming processes. List the top 5 by name, PID, and usage percentage. No JSON, just plain text.",
                    "prompt": raw,
                    "stream": False
                }, timeout=15)
                return summary.json()["response"]
            except:
                return raw

        elif action == "disk_usage":
            # Use the path from the model (defaults to "/" if not set) so the
            # user can ask about specific partitions like /home.
            target = path if path else "/"
            # Validate the target is a real path before passing to df
            if not os.path.exists(target):
                return f"Error: path '{target}' does not exist"
            result = subprocess.run(["df", "-h", target], capture_output=True, text=True)
            raw = result.stdout if result.stdout else result.stderr
            # Ask the model to turn the raw df table into a clean human summary
            try:
                summary = requests.post(OLLAMA_URL, json={
                    "model": MODEL,
                    "system": "You are a system monitor. Parse this df output and give a clean 2-3 line human readable summary of disk space used, free, and total. No JSON, just plain text.",
                    "prompt": raw,
                    "stream": False
                }, timeout=15)
                return summary.json()["response"]
            except:
                return raw

        elif action == "notify":
            message = params.get("message", "Novarc notification")
            subprocess.Popen(["notify-send", "Novarc", message])
            return f"Notification sent: {message}"

        elif action == "open_url":
            url = params.get("url", path)
            subprocess.Popen(["xdg-open", url])
            return f"Opened: {url}"

        else:
            return f"Unknown action: {action}"

    except Exception as e:
        return f"Execution error: {str(e)}"

def get_action_tier(action):
    SAFE_ACTIONS = ["list", "read_proc", "disk_usage", "top_processes", "notify", "open_file"]
    MODERATE_ACTIONS = ["mkdir", "open_url"]
    DANGEROUS_ACTIONS = ["move", "rename"]

    if action in SAFE_ACTIONS:
        return "safe"
    elif action in MODERATE_ACTIONS:
        return "moderate"
    elif action in DANGEROUS_ACTIONS:
        return "dangerous"
    return "unknown"

def build_rollback(parsed):
    action = parsed.get("action")
    path = parsed.get("path", "")
    params = parsed.get("parameters", {})

    if action == "move":
        dest = params.get("destination", "")
        return {
            "action": "move",
            "path": dest,
            "parameters": {"destination": path}
        }
    elif action == "mkdir":
        return {
            "action": "rmdir",
            "path": path,
            "parameters": {}
        }
    elif action == "rename":
        return {
            "action": "rename",
            "path": params.get("new_name", ""),
            "parameters": {"new_name": path}
        }
    return None

def answer_conversational(user_input):
    context = build_context(limit=5)
    try:
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL,
            "system": """You are Neuvarc, an AI-native OS agent built on Arch Linux.
You can:
- Manage files and folders using natural language
- Monitor system resources and notify when conditions are met
- Run background tasks as systemd services
- Remember everything you do and undo actions on request
- Answer questions about what you have done

You are fast, private, and run locally. Be concise and friendly.""",
            "prompt": f"{context}\n\nUser question: {user_input}",
            "stream": False
        }, timeout=30)
        return response.json()["response"]
    except Exception as e:
        return "Could not reach model"

def run(user_input):
    if is_conversational(user_input):
        answer = answer_conversational(user_input)
        print(f"\n🤖 {answer}")
        return

    print(f"\nUser: {user_input}")

    context = build_context(limit=5)
    raw = query_model(user_input, context)
    if not raw:
        print("❌ Could not reach model. Check Ollama is running.")
        return

    parsed = parse_output(raw)
    if not parsed:
        print("❌ Could not parse model output. Try rephrasing.")
        return

    # Correct model misrouting before validation
    parsed = intercept_misrouted_disk_query(user_input, parsed)
    parsed = intercept_misrouted_file_open(user_input, parsed)

    valid, reason = validate(parsed)
    if not valid:
        print(f"🛡️  Supervisor blocked: {reason}")
        return

    action = parsed["action"]
    path = parsed.get("path", "")
    tier = get_action_tier(action)

    print(f"📋 Task class : {parsed.get('task_class')}")
    print(f"⚡ Action     : {action}")
    print(f"📁 Path       : {path}")
    print(f"🔒 Tier       : {tier}")

    snapshot_name = None  # initialize before tier checks to avoid NameError

    if tier == "safe":
        result = execute(parsed)
        rollback = build_rollback(parsed)
        log_action(user_input, parsed.get("task_class"), action, path, parsed.get("parameters", {}), result, "completed", rollback)
        print(f"✅ Done: {result}")

    elif tier in ["moderate", "dangerous"]:
        confirm = input("Confirm action? (y/n): ").strip().lower()
        if confirm == "y":
            if tier == "dangerous":
                print(f"📸 Taking BTRFS snapshot before {action}...")
                snapshot_name, error = take_snapshot(action)
                if snapshot_name:
                    print(f"✅ Snapshot taken: {snapshot_name}")
                    print(f"💡 If anything goes wrong type 'rollback' to revert")
                else:
                    print(f"⚠️  Could not take snapshot: {error}")
            result = execute(parsed)
            rollback = build_rollback(parsed)
            log_action(user_input, parsed.get("task_class"), action, path, parsed.get("parameters", {}), result, "completed", rollback, snapshot_name)
            print(f"✅ Done: {result}")
            prune_snapshots(keep=5)
        else:
            log_action(user_input, parsed.get("task_class"), action, path, parsed.get("parameters", {}), "cancelled by user", "cancelled", None)
            print("❌ Action cancelled by user")

if __name__ == "__main__":
    init_db()
    print("🚀 Novarc Supervisor started")
    print("Type your command in natural language. Ctrl+C to exit.\n")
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
                print(f"↩️  Undoing: {last[2]}")
                rollback = {
                    "action": last[9],
                    "path": last[10],
                    "parameters": json.loads(last[11]) if last[11] else {}
                }
                if rollback["action"]:
                    result = execute(rollback)
                    print(f"✅ Undone: {result}")
                else:
                    print("This action cannot be undone")
            elif user_input.lower() == "history":
                rows = get_recent_actions()
                for row in rows:
                    print(f"[{row[0]}] {row[1]} | {row[3]} | {row[4]} | {row[8]}")
            elif user_input.lower().startswith("watch ") or "notify me when" in user_input.lower() or "monitor " in user_input.lower():
                words = user_input.lower().split()
                stopwords = ["notify", "me", "when", "watch", "monitor", "the", "a", "an", "is", "are"]
                task_name = "_".join([w for w in words if w not in stopwords])[:30]
                task_name = ''.join(c for c in task_name if c.isalnum() or c == '_')
                success, message = register_task(task_name, user_input)
                print(f"{'✅' if success else '❌'} {message}")

            elif user_input.lower() == "list tasks":
                tasks = list_tasks()
                if not tasks:
                    print("No background tasks running")
                for t in tasks:
                    print(f"[{t['name']}] {t['request']} | {t['status']} | created: {t['created']}")

            elif user_input.lower().startswith("cancel task "):
                task_name = user_input.lower().replace("cancel task ", "").strip()
                result = cancel_task(task_name)
                print(f"✅ {result}")
            else:
                run(user_input)
        except KeyboardInterrupt:
            print("\n\nNovarc stopped.")
            break
