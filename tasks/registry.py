import os
import json
import subprocess
import requests
from datetime import datetime

TASKS_DIR = os.path.expanduser("~/.novarc/tasks")
OLLAMA_URL = "http://192.168.10.1:11434/api/generate"
MODEL = "qwen2.5-coder:7b-instruct"

SCRIPT_SYSTEM_PROMPT = """You are Novarc, an AI OS agent. Generate a Python monitoring script.
The script must:
- Run in an infinite loop with a sleep interval
- Check a condition
- When condition is met, write a file to /tmp/novarc_trigger_TASKNAME with the message
- Never use network calls
- Never modify files outside /home, /tmp, /proc, /sys
- Be completely self contained, no imports outside standard library
Respond ONLY with raw Python code, no markdown, no explanation."""

def init_tasks():
    os.makedirs(TASKS_DIR, exist_ok=True)

def generate_script(task_name, user_request):
    try:
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL,
            "system": SCRIPT_SYSTEM_PROMPT,
            "prompt": f"Task name: {task_name}\nUser request: {user_request}\nGenerate the monitoring script.",
            "stream": False
        }, timeout=60)
        return response.json()["response"]
    except Exception as e:
        return None

def validate_script(script_content):
    BLOCKED_PATTERNS = [
        "import requests", "import urllib", "import http",
        "import socket", "os.system",
        "eval(", "exec(", "shutil.rmtree", "__import__"
    ]
    for pattern in BLOCKED_PATTERNS:
        if pattern in script_content:
            return False, f"Blocked pattern found: {pattern}"

    # Check for used but unimported modules
    REQUIRED_IMPORTS = {
        "shutil": "import shutil",
        "subprocess": "subprocess",
        "json": "import json",
        "pathlib": "import pathlib"
    }
    for module, import_stmt in REQUIRED_IMPORTS.items():
        if module in script_content and import_stmt not in script_content:
            return False, f"Script uses '{module}' but does not import it"

    return True, "OK"

def save_script(task_name, script_content):
    script_path = os.path.join(TASKS_DIR, f"{task_name}.py")
    with open(script_path, "w") as f:
        f.write(script_content)
    os.chmod(script_path, 0o755)
    return script_path

def register_systemd_service(task_name, script_path):
    service_content = f"""[Unit]
Description=Novarc background task: {task_name}
After=multi-user.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 {script_path}
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""
    service_dir = os.path.expanduser("~/.config/systemd/user")
    os.makedirs(service_dir, exist_ok=True)
    service_path = os.path.join(service_dir, f"novarc-{task_name}.service")

    with open(service_path, "w") as f:
        f.write(service_content)

    subprocess.run(["systemctl", "--user", "daemon-reload"])
    subprocess.run(["systemctl", "--user", "enable", f"novarc-{task_name}"])
    subprocess.run(["systemctl", "--user", "start", f"novarc-{task_name}"])
    return service_path

def register_task(task_name, user_request):
    print(f"🔧 Generating script for: {user_request}")
    init_tasks()

    script = generate_script(task_name, user_request)
    if not script:
        return False, "Could not generate script"

    # Strip markdown if model added it
    script = script.replace("```python", "").replace("```", "").strip()

    valid, reason = validate_script(script)
    if not valid:
        return False, f"Script validation failed: {reason}"

    print(f"📋 Generated script:\n{script}\n")
    confirm = input("Register this script as a background task? (y/n): ").strip().lower()
    if confirm != "y":
        return False, "Cancelled by user"

    script_path = save_script(task_name, script)
    service_path = register_systemd_service(task_name, script_path)

    # Save task metadata
    meta = {
        "name": task_name,
        "request": user_request,
        "script": script_path,
        "service": service_path,
        "created": datetime.now().isoformat(),
        "status": "running"
    }
    meta_path = os.path.join(TASKS_DIR, f"{task_name}.json")
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)

    return True, f"Task '{task_name}' registered and running"

def list_tasks():
    init_tasks()
    tasks = []
    for f in os.listdir(TASKS_DIR):
        if f.endswith(".json"):
            with open(os.path.join(TASKS_DIR, f)) as fp:
                tasks.append(json.load(fp))
    return tasks

def cancel_task(task_name):
    subprocess.run(["systemctl", "--user", "stop", f"novarc-{task_name}"])
    subprocess.run(["systemctl", "--user", "disable", f"novarc-{task_name}"])

    service_path = os.path.expanduser(f"~/.config/systemd/user/novarc-{task_name}.service")
    if os.path.exists(service_path):
        os.remove(service_path)

    meta_path = os.path.join(TASKS_DIR, f"{task_name}.json")
    if os.path.exists(meta_path):
        os.remove(meta_path)

    subprocess.run(["systemctl", "--user", "daemon-reload"])
    return f"Task '{task_name}' cancelled and removed"
