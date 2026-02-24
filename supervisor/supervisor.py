import json
import subprocess
import os
import requests
import sys
from tasks.registry import register_task, list_tasks, cancel_task
from supervisor.snapshots import take_snapshot, prune_snapshots
sys.path.append(os.path.expanduser("~/novarc"))
from memory.db import init_db, log_action, get_last_action, get_recent_actions, build_context


OLLAMA_URL = "http://192.168.10.1:11434/api/generate"
MODEL = "qwen2.5-coder:7b-instruct"

SYSTEM_PROMPT = """You are Neuvarc, an AI OS agent running on Arch Linux.
Your job is to convert user requests into structured JSON actions.

STRICT OUTPUT RULES:
- Respond ONLY with a single valid JSON object
- No markdown, no explanation, no extra text
- If you cannot map the request to a valid action, use action "notify" with a message explaining why

TASK CLASS RULES - follow exactly:
- "file-classification": ANY file/folder operation (list, move, rename, mkdir)
- "system-monitor": ONLY for reading CPU/RAM/disk stats from /proc or /sys
- "browser-control": ONLY for opening URLs or websites

ACTION RULES:
- list: show contents of a directory
- move: move or 'delete' a file (deletion moves to /home/pilot/.novarc/trash)
- rename: rename a file or folder
- mkdir: create a new directory
- read_proc: read a file from /proc or /sys
- notify: send a notification message to the user
- open_url: open a URL in the browser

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

Input: "delete test.txt"
Output: {"action":"move","path":"/home/pilot/test.txt","parameters":{"destination":"/home/pilot/.novarc/trash"},"task_class":"file-classification","confidence":"high"}

Input: "open youtube"
Output: {"action":"open_url","path":"https://youtube.com","parameters":{"url":"https://youtube.com"},"task_class":"browser-control","confidence":"high"}

Input: "how much RAM am I using"
Output: {"action":"read_proc","path":"/proc/meminfo","parameters":{},"task_class":"system-monitor","confidence":"high"}"""

ALLOWED_ACTIONS = {
    "file-classification": ["list", "move", "rename", "mkdir"],
    "system-monitor": ["read_proc", "notify"],
    "browser-control": ["open_url"]
}

BLOCKED_ACTIONS = [
    "delete", "rm", "rmdir", "shred", "unlink",
    "chmod", "chown", "dd", "mkfs", "format"
]

SAFE_PATHS = [
    "/home", "/tmp", "/proc", "/sys", "/home/pilot/.novarc/trash"
]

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

def validate(parsed):
    if not parsed:
        return False, "Could not parse model output"

    action = parsed.get("action")
    task_class = parsed.get("task_class")
    path = parsed.get("path", "")
    confidence = parsed.get("confidence", "low")

    # Hard blocked actions - never execute regardless of model output
    if action in BLOCKED_ACTIONS:
        return False, f"Action '{action}' is permanently blocked for safety"

    # Validate task class exists
    if task_class not in ALLOWED_ACTIONS:
        return False, f"Unknown task class: {task_class}"

    # Validate action is allowed for this task class
    if action not in ALLOWED_ACTIONS[task_class]:
        return False, f"Action '{action}' is not allowed for task class '{task_class}'"

    # Validate path exists if provided
    if path and not os.path.exists(path) and ".novarc/trash" not in path and task_class != "browser-control":
        return False, f"Path does not exist: {path}"

    # Validate path is within safe boundaries
    if path and not any(path.startswith(safe) for safe in SAFE_PATHS) and task_class != "browser-control":
        return False, f"Path '{path}' is outside allowed boundaries"

    # Flag low confidence for user awareness
    if confidence == "low":
        print("⚠️  Model has low confidence in this action")

    return True, "OK"

def execute(parsed):
    action = parsed["action"]
    path = parsed.get("path", "")
    params = parsed.get("parameters", {})

    try:
        if action == "list":
            result = subprocess.run(["ls", "-lh", path], capture_output=True, text=True)
            return result.stdout if result.stdout else result.stderr

        elif action == "move":
            dest = params.get("destination")
            if not dest:
                return "Error: no destination provided"
            result = subprocess.run(["mv", path, dest], capture_output=True, text=True)
            return f"Moved {path} to {dest}" if result.returncode == 0 else result.stderr

        elif action == "rename":
            dest = params.get("new_name")
            if not dest:
                return "Error: no new name provided"
            result = subprocess.run(["mv", path, dest], capture_output=True, text=True)
            return f"Renamed {path} to {dest}" if result.returncode == 0 else result.stderr

        elif action == "mkdir":
            result = subprocess.run(["mkdir", "-p", path], capture_output=True, text=True)
            return f"Created directory {path}" if result.returncode == 0 else result.stderr

        elif action == "read_proc":
            result = subprocess.run(["cat", path], capture_output=True, text=True)
            raw = result.stdout[:2000]
            # Ask model to summarize the output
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
    SAFE_ACTIONS = ["list", "read_proc", "notify"]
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

CONVERSATIONAL_TRIGGERS = [
    "what did you", "what have you", "did you", "can you explain",
    "why did you", "what was", "tell me", "show me what", "history",
    "what happened", "remind me", "summary", "what can you",
    "who are you", "what are you", "help", "how do you",
    "what is your", "introduce yourself", "capabilities",
    "what do you do", "how can you", "what s consuming",
    "what is consuming", "suggest", "recommend", "optimise",
    "optimize", "why is", "how much", "what s using",
    "what is using", "explain", "analyse", "analyze"
]

def is_conversational(user_input):
    lower = user_input.lower()
    return any(trigger in lower for trigger in CONVERSATIONAL_TRIGGERS)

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

    if tier == "safe":
        result = execute(parsed)
        rollback = build_rollback(parsed)
        log_action(user_input, parsed.get("task_class"), action, path, parsed.get("parameters", {}), result, "completed", rollback)
        print(f"✅ Done: {result}")

    elif tier in ["moderate", "dangerous"]:
        confirm = input("Confirm action? (y/n): ").strip().lower()
        if confirm == "y":
            # Take BTRFS snapshot before dangerous actions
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
            log_action(user_input, parsed.get("task_class"), action, path, parsed.get("parameters", {}), result, "completed", rollback, snapshot_name if tier == "dangerous" else None)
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
