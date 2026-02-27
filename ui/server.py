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
        result = subprocess.run(['ps', 'aux', '--sort=-%mem', '--no-headers'], capture_output=True, text=True)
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
            for trigger in triggers:
                if trigger not in seen:
                    seen.add(trigger)
                    with open(trigger, 'r') as f:
                        message = f.read().strip()
                    task_name = os.path.basename(trigger).replace('novarc_trigger_', '')
                    socketio.emit('notification', {'type': 'notification', 'text': f"🔔 Background task triggered: {task_name}\n{message}"})
                    os.remove(trigger)
                    seen.discard(trigger)
        except Exception as e:
            print(f"Watcher error: {e}")
        time.sleep(5)

sys.path.append(os.path.expanduser("~/neuvarc"))
from supervisor.supervisor import (
    dispatch, validate, execute, get_task_tier, build_rollback,
    resolve_path, find_file, answer_conversational
)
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
    return jsonify([{"id": r[0], "timestamp": r[1], "request": r[2], "task_class": r[3], "action": r[4], "path": r[5], "status": r[8]} for r in rows])

@app.route('/api/tasks')
def tasks():
    return jsonify(list_tasks())

@app.route('/api/anomalies')
def anomalies_history():
    rows = get_recent_anomalies(20)
    return jsonify([{"id": r[0], "timestamp": r[1], "source": r[2], "severity": r[3], "title": r[4], "explanation": r[5], "impact": r[6], "fix_summary": r[7], "status": r[9]} for r in rows])

@socketio.on('scan_anomalies')
def handle_scan_anomalies():
    sid = request.sid
    socketio.emit('response', {'type': 'thinking', 'text': '🔍 Scanning for anomalies...'}, room=sid)
    def do_scan():
        try:
            reports = run_scan_once()
            if not reports:
                socketio.emit('response', {'type': 'success', 'text': '✅ No anomalies detected — system looks healthy.'}, room=sid)
                return
            for report in reports:
                socketio.emit('anomaly', report, room=sid)
        except Exception as e:
            socketio.emit('response', {'type': 'error', 'text': f'Scan error: {e}'}, room=sid)
    threading.Thread(target=do_scan, daemon=True).start()

@socketio.on('anomaly_action')
def handle_anomaly_action(data):
    sid = request.sid
    anomaly_id = data.get('anomaly_id')
    fix_action = data.get('fix_action')
    if not fix_action:
        emit('response', {'type': 'error', 'text': 'No fix action provided'})
        return
    update_anomaly_status(anomaly_id, 'executing')
    parsed = fix_action if isinstance(fix_action, dict) else json.loads(fix_action)

    # Map old-style action to task_id for the new executor
    action = parsed.get('action', '')
    params = parsed.get('parameters', {})
    path = parsed.get('path', '')
    action_to_task = {
        'notify': 'notify', 'top_processes': 'top_processes',
        'disk_usage': 'disk_usage', 'read_proc': 'read_ram',
    }
    task_id = action_to_task.get(action, 'notify')
    if task_id == 'notify' and not params.get('message'):
        params['message'] = f"Anomaly fix: {action}"
    if task_id in ('disk_usage',) and not params.get('path'):
        params['path'] = path or '/'

    valid, reason = validate(task_id, params)
    if not valid:
        emit('response', {'type': 'error', 'text': f'Fix blocked: {reason}'})
        update_anomaly_status(anomaly_id, 'detected')
        return

    def execute_fix():
        result = execute(task_id, params)
        log_action(f"[anomaly fix #{anomaly_id}]", task_id, task_id, params.get('path', ''), params, result, 'completed', None, None)
        update_anomaly_status(anomaly_id, 'resolved')
        socketio.emit('response', {'type': 'success', 'text': f'✅ Fix applied: {result}'}, room=sid)

    threading.Thread(target=execute_fix, daemon=True).start()

def query_model_stream(prompt, system_prompt, sid):
    try:
        response = requests.post(OLLAMA_URL, json={
            "model": MODEL, "system": system_prompt, "prompt": prompt, "stream": True
        }, stream=True, timeout=60)
        socketio.emit('response', {'type': 'stream_start'}, room=sid)
        for line in response.iter_lines():
            if line:
                chunk = json.loads(line)
                token = chunk.get("response", "")
                socketio.emit('response', {'type': 'stream_token', 'token': token}, room=sid)
                if chunk.get("done"):
                    break
        socketio.emit('response', {'type': 'stream_end'}, room=sid)
    except Exception as e:
        socketio.emit('response', {'type': 'error', 'text': str(e)}, room=sid)

def answer_stream(user_input, context, sid):
    system_keywords = ['ram', 'memory', 'cpu', 'process', 'consuming', 'using', 'slow', 'optimis', 'optimiz', 'performance']
    extra = f"\nCurrent system state:\n{get_system_snapshot()}" if any(k in user_input.lower() for k in system_keywords) else ""
    full_prompt = f"{context}{extra}\n\nUser question: {user_input}"
    system = """You are Neuvarc, an AI-native OS agent built on Arch Linux.
You have access to real system data provided above. Use it to give specific, accurate answers.
Be concise and actionable. If you can see which processes are using RAM, name them specifically."""
    query_model_stream(full_prompt, system, sid)

@socketio.on('message')
def handle_message(data):
    user_input = data.get('message', '').strip()
    sid = request.sid
    if not user_input:
        return

    emit('response', {'type': 'thinking', 'text': '...'})

    # History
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

    # Anomaly scan
    anomaly_triggers = [
        'check for anomal', 'scan system', 'scan for anomal', 'any anomal',
        'system health', 'health check', 'diagnose system', 'anything wrong',
        'system status', 'check system', 'check anomaly', 'anomaly check', 'scan anomaly'
    ]
    if any(t in user_input.lower() for t in anomaly_triggers):
        handle_scan_anomalies()
        return

    # Undo
    if user_input.lower() in ['undo', 'undo that']:
        last = get_last_action()
        if not last:
            emit('response', {'type': 'error', 'text': 'Nothing to undo'})
            return
        rb = json.loads(last[9]) if last[9] else {}
        task_id = rb.get('task')
        params = rb.get('params', {})
        if task_id:
            result = execute(task_id, params)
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

    # Dispatch
    context = build_context(limit=5)
    result = dispatch(user_input, context)

    # No task matched → conversation
    if not result or result.get('task') == 'none':
        answer_stream(user_input, context, sid)
        return

    task_id = result['task']
    params = result.get('params', {})

    # Fuzzy path resolution
    params, error = resolve_path(task_id, params)
    if error:
        emit('response', {'type': 'error', 'text': error})
        return

    valid, reason = validate(task_id, params)
    if not valid:
        emit('response', {'type': 'error', 'text': f'Blocked: {reason}'})
        return

    tier = get_task_tier(task_id)
    path = params.get('path', params.get('url', ''))

    if tier == 'safe':
        out = execute(task_id, params)
        rb = build_rollback(task_id, params)
        log_action(user_input, task_id, task_id, path, params, out, 'completed', rb, None)
        if task_id == 'open_url':
            emit('response', {'type': 'open_url', 'text': f'Opening {params["url"]}', 'url': params['url']})
        elif task_id == 'open_file':
            emit('response', {
                'type': 'open_file_choice',
                'text': f"How would you like to open {os.path.basename(path)}?",
                'path': path, 'task_id': task_id, 'params': params, 'original': user_input
            })
        else:
            emit('response', {'type': 'success', 'text': out, 'action': task_id, 'path': path, 'tier': tier})

    elif tier in ('moderate', 'dangerous'):
        emit('response', {
            'type': 'confirm',
            'text': f"I'm about to {task_id} on {path}. Confirm?",
            'task_id': task_id, 'params': params, 'original': user_input
        })

@socketio.on('open_file_view')
def handle_open_file_view(data):
    path = data.get('path', '')
    if not path or not os.path.exists(path):
        emit('response', {'type': 'error', 'text': f"File not found: {path}"})
        return
    try:
        with open(path, 'r', errors='replace') as f:
            contents = f.read(10000)
        text = f"📄 {os.path.basename(path)}\n\n{contents}"
        if len(contents) == 10000:
            text += "\n\n[truncated]"
        emit('response', {'type': 'success', 'text': text})
    except Exception as e:
        emit('response', {'type': 'error', 'text': f"Could not read file: {e}"})

@socketio.on('open_file_launch')
def handle_open_file_launch(data):
    path = data.get('path', '')
    task_id = data.get('task_id', 'open_file')
    params = data.get('params', {'path': path})
    user_input = data.get('original', '')
    if not path or not os.path.exists(path):
        emit('response', {'type': 'error', 'text': f"File not found: {path}"})
        return
    if not os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        emit('response', {'type': 'error', 'text': "⚠️ No display available — use 'View in UI' instead."})
        return
    out = execute(task_id, params)
    log_action(user_input, task_id, task_id, path, params, out, 'completed', None, None)
    emit('response', {'type': 'success', 'text': out})

@socketio.on('confirm')
def handle_confirm(data):
    if not data.get('confirmed'):
        emit('response', {'type': 'error', 'text': 'Action cancelled'})
        return

    sid = request.sid
    task_id = data.get('task_id')
    params = data.get('params', {})
    user_input = data.get('original', '')

    def execute_confirmed():
        snapshot_name = None
        tier = get_task_tier(task_id)
        if tier == 'dangerous':
            socketio.emit('response', {'type': 'thinking', 'text': '📸 Taking BTRFS snapshot...'}, room=sid)
            try:
                from supervisor.snapshots import take_snapshot, prune_snapshots
                snapshot_name, error = take_snapshot(task_id)
                if snapshot_name:
                    socketio.emit('response', {'type': 'snapshot', 'text': f"📸 Snapshot taken: {snapshot_name}\n💡 Say 'rollback' to revert if anything goes wrong."}, room=sid)
                else:
                    socketio.emit('response', {'type': 'assistant', 'text': f'⚠️ Snapshot skipped: {error}. Proceeding anyway.'}, room=sid)
            except Exception:
                socketio.emit('response', {'type': 'assistant', 'text': '⚠️ Snapshot unavailable. Proceeding anyway.'}, room=sid)

        out = execute(task_id, params)
        rb = build_rollback(task_id, params)
        path = params.get('path', params.get('url', ''))
        log_action(user_input, task_id, task_id, path, params, out, 'completed', rb, snapshot_name)
        socketio.emit('response', {'type': 'success', 'text': out}, room=sid)

        if tier == 'dangerous':
            try:
                from supervisor.snapshots import prune_snapshots
                prune_snapshots(keep=5)
            except:
                pass

    threading.Thread(target=execute_confirmed, daemon=True).start()

def start_watcher():
    threading.Thread(target=watch_triggers, daemon=True).start()

if __name__ == '__main__':
    start_watcher()
    start_daemon()
    socketio.run(app, host=cfg.ui_host(), port=cfg.ui_port(), debug=False)
