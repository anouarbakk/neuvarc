import sys
import os
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
import config as cfg
from flask import Flask, render_template, request, jsonify
from flask_socketio import SocketIO, emit
import json
import requests
import threading
import glob
import time
import subprocess

def get_system_snapshot():
    try:
        mem = open('/proc/meminfo').read()
        cpu = open('/proc/loadavg').read()

        # Top 5 memory consuming processes
        result = subprocess.run(
            ['ps', 'aux', '--sort=-%mem', '--no-headers'],
            capture_output=True, text=True
        )
        top_procs = '\n'.join(result.stdout.strip().split('\n')[:5])

        return f"Memory info:\n{mem[:300]}\nLoad average: {cpu}\nTop processes by RAM:\n{top_procs}"
    except:
        return ""

def watch_triggers():
    print("🔍 Trigger watcher started")
    seen = set()
    while True:
        try:
            triggers = glob.glob('/tmp/novarc_trigger_*')
            if triggers:
                print(f"Found triggers: {triggers}")
            for trigger in triggers:
                if trigger not in seen:
                    seen.add(trigger)
                    with open(trigger, 'r') as f:
                        message = f.read().strip()
                    task_name = os.path.basename(trigger).replace('novarc_trigger_', '')
                    print(f"Emitting notification for {task_name}")
                    socketio.emit('notification', {
                        'type': 'notification',
                        'text': f"🔔 Background task triggered: {task_name}\n{message}"
                    })
                    os.remove(trigger)
                    seen.discard(trigger)
        except Exception as e:
            print(f"Watcher error: {e}")
        time.sleep(5)

sys.path.append(os.path.expanduser("~/neuvarc"))
from supervisor.supervisor import run, is_conversational, answer_conversational, query_model, parse_output, validate, execute, build_rollback, get_action_tier
from supervisor.supervisor import intercept_misrouted_disk_query, intercept_misrouted_file_open
from memory.db import init_db, log_action, get_last_action, get_recent_actions, build_context
from tasks.registry import register_task, list_tasks, cancel_task
from anomaly.daemon import init_daemon, start_daemon, run_scan_once
from anomaly.db import update_anomaly_status, get_recent_anomalies

OLLAMA_URL = "http://192.168.10.1:11434/api/generate"
MODEL = "qwen2.5-coder:7b-instruct"

app = Flask(__name__)
app.config['SECRET_KEY'] = 'neuvarc'
socketio = SocketIO(app, cors_allowed_origins="*")
init_db()
init_daemon(socketio)

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/history')
def history():
    rows = get_recent_actions(20)
    return jsonify([{
        "id": r[0], "timestamp": r[1], "request": r[2],
        "task_class": r[3], "action": r[4], "path": r[5],
        "status": r[8]
    } for r in rows])

@app.route('/api/tasks')
def tasks():
    return jsonify(list_tasks())

@app.route('/api/anomalies')
def anomalies_history():
    rows = get_recent_anomalies(20)
    return jsonify([{
        "id": r[0], "timestamp": r[1], "source": r[2], "severity": r[3],
        "title": r[4], "explanation": r[5], "impact": r[6],
        "fix_summary": r[7], "status": r[9]
    } for r in rows])

@socketio.on('scan_anomalies')
def handle_scan_anomalies():
    """On-demand anomaly scan triggered by user."""
    sid = request.sid
    socketio.emit('response', {'type': 'thinking', 'text': '🔍 Scanning for anomalies...'}, room=sid)
    reports = run_scan_once()
    if not reports:
        socketio.emit('response', {'type': 'success', 'text': '✅ No anomalies detected — system looks healthy.'}, room=sid)
        return
    for report in reports:
        socketio.emit('anomaly', report, room=sid)

@socketio.on('anomaly_action')
def handle_anomaly_action(data):
    """Execute the proposed fix for an anomaly after user approval."""
    sid = request.sid
    anomaly_id = data.get('anomaly_id')
    fix_action = data.get('fix_action')

    if not fix_action:
        emit('response', {'type': 'error', 'text': 'No fix action provided'})
        return

    update_anomaly_status(anomaly_id, 'executing')

    parsed = fix_action if isinstance(fix_action, dict) else json.loads(fix_action)
    valid, reason = validate(parsed)
    if not valid:
        emit('response', {'type': 'error', 'text': f'Fix blocked by supervisor: {reason}'})
        update_anomaly_status(anomaly_id, 'detected')
        return

    action = parsed.get('action')
    tier = get_action_tier(action)
    snapshot_name = None

    def execute_fix():
        nonlocal snapshot_name
        if tier == 'dangerous':
            socketio.emit('response', {'type': 'thinking', 'text': '📸 Taking BTRFS snapshot...'}, room=sid)
            try:
                from supervisor.snapshots import take_snapshot, prune_snapshots
                snapshot_name, error = take_snapshot(action)
                if snapshot_name:
                    socketio.emit('response', {'type': 'snapshot',
                        'text': f'📸 Snapshot taken: {snapshot_name}'}, room=sid)
            except Exception:
                pass

        result = execute(parsed)
        log_action(f"[anomaly fix #{anomaly_id}]", parsed.get('task_class'), action,
                   parsed.get('path', ''), parsed.get('parameters', {}),
                   result, 'completed', None, snapshot_name)
        update_anomaly_status(anomaly_id, 'resolved')
        socketio.emit('response', {'type': 'success', 'text': f'✅ Fix applied: {result}'}, room=sid)

    threading.Thread(target=execute_fix, daemon=True).start()

def query_model_stream(prompt, system_prompt, sid):
    try:
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL,
            "system": system_prompt,
            "prompt": prompt,
            "stream": True
        }, stream=True, timeout=60)

        full_response = ""
        socketio.emit('response', {'type': 'stream_start'}, room=sid)

        for line in response.iter_lines():
            if line:
                chunk = json.loads(line)
                token = chunk.get("response", "")
                full_response += token
                socketio.emit('response', {'type': 'stream_token', 'token': token}, room=sid)
                if chunk.get("done"):
                    break

        socketio.emit('response', {'type': 'stream_end'}, room=sid)
        return full_response
    except Exception as e:
        socketio.emit('response', {'type': 'error', 'text': str(e)}, room=sid)
        return None

def answer_stream(user_input, context, sid):
    system_keywords = ['ram', 'memory', 'cpu', 'process', 'consuming', 'using', 'slow', 'optimis', 'optimiz', 'performance']

    extra = ""
    if any(k in user_input.lower() for k in system_keywords):
        extra = f"\nCurrent system state:\n{get_system_snapshot()}"

    full_prompt = f"{context}{extra}\n\nUser question: {user_input}"
    system = """You are Neuvarc, an AI-native OS agent built on Arch Linux.
You have access to real system data provided above. Use it to give specific, accurate answers.
Be concise and actionable. If you can see which processes are using RAM, name them specifically."""
    query_model_stream(full_prompt, system, sid)

def find_file(filename: str, search_root: str = "/home/pilot") -> str | None:
    """
    Search for a file by name under search_root.
    Returns the first absolute path found, or None if not found.
    Skips hidden directories and common noise dirs to stay fast.
    """
    skip_dirs = {'.git', '__pycache__', 'node_modules', '.cache', 'venv', '.venv'}
    filename_lower = filename.lower()
    try:
        for dirpath, dirnames, filenames in os.walk(search_root):
            # Prune dirs we don't want to descend into
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for fname in filenames:
                if fname.lower() == filename_lower:
                    return os.path.join(dirpath, fname)
    except PermissionError:
        pass
    return None


def is_local_file_request(user_input: str) -> bool:
    """
    Returns True if the input is asking to open a local file or folder,
    not a website or URL.
    """
    lower = user_input.lower()
    # Known local file/folder indicators
    local_indicators = [
        '.txt', '.pdf', '.png', '.jpg', '.jpeg', '.mp4', '.mp3',
        '.docx', '.xlsx', '.csv', '.py', '.yaml', '.yml', '.json',
        '.sh', '.log', '.conf', '.md', 'folder', 'directory',
        '/home', '~/', 'downloads', 'documents', 'desktop',
        'pictures', 'videos', 'music', 'config', 'neuvarc'
    ]
    # If it contains a file extension or local path keyword, treat as local
    if any(ind in lower for ind in local_indicators):
        return True
    # If it contains a dot but no spaces and looks like a domain, treat as URL
    return False

@socketio.on('message')
def handle_message(data):
    user_input = data.get('message', '').strip()
    sid = request.sid
    if not user_input:
        return

    emit('response', {'type': 'thinking', 'text': '...'})

# History — intercept before intent classifier so it reads from DB not model memory
    if user_input.lower() in ['history', 'show history', 'what have you done', 'recent actions']:
        rows = get_recent_actions(10)
        if not rows:
            emit('response', {'type': 'success', 'text': 'No actions in history yet.'})
            return
        lines = []
        for r in reversed(rows):
            ts = r[1][:19].replace('T', ' ')
            action = r[4] or '—'
            path = r[5] or ''
            status = r[8] or ''
            user_req = r[2] or ''
            short_path = os.path.basename(path.rstrip('/')) or path
            lines.append(f"[{ts}] {action} {short_path} — \"{user_req}\" ({status})")
        emit('response', {'type': 'success', 'text': '\n'.join(lines)})
        return

    # Anomaly scan — check first before intent classifier so it never misroutes
    
    anomaly_triggers = [
        'check for anomal', 'scan system', 'scan for anomal',
        'any anomal', 'system health', 'health check', 'diagnose system',
        'anything wrong', 'system status', 'check system',
        'check anomaly', 'anomaly check', 'scan anomaly',  # ← add
    ]

    if any(t in user_input.lower() for t in anomaly_triggers):
        handle_scan_anomalies()
        return

    # Conversational - use streaming
    if is_conversational(user_input):
        context = build_context(limit=5)
        answer_stream(user_input, context, sid)
        return

    # Undo
    if user_input.lower() in ['undo', 'undo that']:
        last = get_last_action()
        if not last:
            emit('response', {'type': 'error', 'text': 'Nothing to undo'})
            return
        rollback = {
            'action': last[9],
            'path': last[10],
            'parameters': json.loads(last[11]) if last[11] else {}
        }
        if rollback['action']:
            result = execute(rollback)
            emit('response', {'type': 'success', 'text': f'Undone: {result}'})
        else:
            emit('response', {'type': 'error', 'text': 'This action cannot be undone'})
        return

    # Background tasks
    if any(t in user_input.lower() for t in ['notify me when', 'watch ', 'monitor ']):
        words = user_input.lower().split()
        stopwords = ['notify', 'me', 'when', 'watch', 'monitor', 'the', 'a', 'an', 'is', 'are']
        task_name = '_'.join([w for w in words if w not in stopwords])[:30]
        task_name = ''.join(c for c in task_name if c.isalnum() or c == '_')
        emit('response', {'type': 'thinking', 'text': 'Generating background task script...'})
        success, message = register_task(task_name, user_input)
        emit('response', {'type': 'success' if success else 'error', 'text': message})
        return

    # Short circuit URL actions — but NOT for local file requests
    url_triggers = ['open ', 'go to ', 'navigate to ', 'launch ']
    url_map = {
        'youtube': 'https://youtube.com',
        'github': 'https://github.com',
        'google': 'https://google.com',
        'google maps': 'https://maps.google.com',
        'reddit': 'https://reddit.com',
        'twitter': 'https://twitter.com',
        'x.com': 'https://x.com',
    }
    if any(user_input.lower().startswith(t) for t in url_triggers) and not is_local_file_request(user_input):
        target = user_input.lower().split(' ', 1)[1].strip()
        url = url_map.get(target, f'https://{target}' if '.' in target else f'https://www.google.com/search?q={target}')
        emit('response', {'type': 'open_url', 'text': f'Opening {url}', 'url': url})
        return

    # Action pipeline
    context = build_context(limit=5)
    raw = query_model(user_input, context)
    parsed = parse_output(raw)

    # Apply supervisor intercepts (same as CLI run())
    if parsed:
        parsed = intercept_misrouted_disk_query(user_input, parsed)
        parsed = intercept_misrouted_file_open(user_input, parsed)

    # Fuzzy file resolution — if open_file path doesn't exist, search for it
    if parsed and parsed.get('action') == 'open_file':
        path_candidate = parsed.get('path', '')
        if path_candidate and not os.path.exists(path_candidate):
            # Extract just the filename in case model gave a wrong directory
            filename = os.path.basename(path_candidate)
            found = find_file(filename)
            if found:
                print(f"🔍 Fuzzy match: '{filename}' → {found}")
                parsed['path'] = found
            else:
                emit('response', {'type': 'error', 'text': f"Could not find '{filename}' anywhere under /home/pilot"})
                return

    valid, reason = validate(parsed)

    if not valid:
        emit('response', {'type': 'error', 'text': f'Blocked: {reason}'})
        return

    action = parsed['action']
    path = parsed.get('path', '')
    tier = get_action_tier(action)

    if tier == 'safe':
        result = execute(parsed)
        rollback = build_rollback(parsed)
        log_action(user_input, parsed.get('task_class'), action, path, parsed.get('parameters', {}), result, 'completed', rollback, None)
        if action == 'open_url':
            url = parsed.get('parameters', {}).get('url', path)
            emit('response', {'type': 'open_url', 'text': f'Opening {url}', 'url': url})
        elif action == 'open_file':
            # Ask user whether to open in editor or view in UI
            emit('response', {
                'type': 'open_file_choice',
                'text': f"How would you like to open {os.path.basename(path)}?",
                'path': path,
                'parsed': parsed,
                'original': user_input
            })
        else:
            emit('response', {'type': 'success', 'text': result, 'action': action, 'path': path, 'tier': tier})

    elif tier in ['moderate', 'dangerous']:
        emit('response', {
            'type': 'confirm',
            'text': f"I'm about to {action} on {path}. Confirm?",
            'parsed': parsed,
            'original': user_input
        })

@socketio.on('open_file_view')
def handle_open_file_view(data):
    """Serve file contents directly in the UI."""
    path = data.get('path', '')
    if not path or not os.path.exists(path):
        emit('response', {'type': 'error', 'text': f"File not found: {path}"})
        return
    try:
        with open(path, 'r', errors='replace') as f:
            contents = f.read(10000)  # cap at 10k chars
        truncated = len(contents) == 10000
        text = f"📄 {os.path.basename(path)}\n\n{contents}"
        if truncated:
            text += "\n\n[truncated — file too large to display fully]"
        emit('response', {'type': 'success', 'text': text})
    except Exception as e:
        emit('response', {'type': 'error', 'text': f"Could not read file: {str(e)}"})

@socketio.on('open_file_launch')
def handle_open_file_launch(data):
    """Open file in the system text editor via xdg-open."""
    path = data.get('path', '')
    parsed = data.get('parsed')
    user_input = data.get('original', '')
    if not path or not os.path.exists(path):
        emit('response', {'type': 'error', 'text': f"File not found: {path}"})
        return
    if not os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        emit('response', {'type': 'error', 'text': "⚠️ No display available — cannot open editor remotely. Use 'View in UI' instead."})
        return
    result = execute(parsed)
    rollback = build_rollback(parsed)
    log_action(user_input, parsed.get('task_class'), 'open_file', path, {}, result, 'completed', rollback, None)
    emit('response', {'type': 'success', 'text': result})


@socketio.on('confirm')
def handle_confirm(data):
    if data.get('confirmed'):
        sid = request.sid
        parsed = data.get('parsed')
        user_input = data.get('original')

        def execute_confirmed():
            action = parsed.get('action')
            tier = get_action_tier(action)
            snapshot_name = None

            if tier == 'dangerous':
                socketio.emit('response', {'type': 'thinking', 'text': '📸 Taking BTRFS snapshot...'}, room=sid)
                try:
                    from supervisor.snapshots import take_snapshot, prune_snapshots
                    snapshot_name, error = take_snapshot(action)
                    if snapshot_name:
                        socketio.emit('response', {
                            'type': 'snapshot',
                            'text': f"📸 Snapshot taken: {snapshot_name}\n💡 Say 'rollback' to revert your entire OS if anything goes wrong."
                        }, room=sid)
                    else:
                        socketio.emit('response', {'type': 'assistant', 'text': f'⚠️ Snapshot skipped: {error}. Proceeding anyway.'}, room=sid)
                        snapshot_name = None
                except Exception as e:
                    snapshot_name = None
                    socketio.emit('response', {'type': 'assistant', 'text': '⚠️ Snapshot unavailable. Proceeding anyway.'}, room=sid)

            result = execute(parsed)
            rollback = build_rollback(parsed)
            log_action(user_input, parsed.get('task_class'), action, parsed.get('path', ''), parsed.get('parameters', {}), result, 'completed', rollback, snapshot_name)
            socketio.emit('response', {'type': 'success', 'text': result}, room=sid)

            if tier == 'dangerous':
                try:
                    from supervisor.snapshots import prune_snapshots
                    prune_snapshots(keep=5)
                except:
                    pass

        thread = threading.Thread(target=execute_confirmed)
        thread.daemon = True
        thread.start()
    else:
        emit('response', {'type': 'error', 'text': 'Action cancelled'})

def start_watcher():
    watcher_thread = threading.Thread(target=watch_triggers)
    watcher_thread.daemon = True
    watcher_thread.start()

if __name__ == '__main__':
    start_watcher()
    #start_daemon()
    socketio.run(app, host=cfg.ui_host(), port=cfg.ui_port(), debug=False)
