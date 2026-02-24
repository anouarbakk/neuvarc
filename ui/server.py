from flask import Flask, render_template, request, jsonify
from flask_socketio import SocketIO, emit
import sys
import os
sys.path.append(os.path.expanduser("~/novarc"))

from supervisor.supervisor import run, is_conversational, answer_conversational, query_model, parse_output, validate, execute, build_rollback, get_action_tier
from memory.db import init_db, log_action, get_last_action, get_recent_actions, build_context
from tasks.registry import register_task, list_tasks, cancel_task
import json

app = Flask(__name__)
app.config['SECRET_KEY'] = 'novarc'
socketio = SocketIO(app, cors_allowed_origins="*")

init_db()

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

@socketio.on('message')
def handle_message(data):
    user_input = data.get('message', '').strip()
    if not user_input:
        return

    emit('response', {'type': 'thinking', 'text': '...'})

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
        emit('response', {'type': 'thinking', 'text': f'Generating background task script...'})
        success, message = register_task(task_name, user_input)
        emit('response', {'type': 'success' if success else 'error', 'text': message})
        return

    # Conversational
    if is_conversational(user_input):
        answer = answer_conversational(user_input)
        emit('response', {'type': 'assistant', 'text': answer})
        return

    # Action
    context = build_context(limit=5)
    raw = query_model(user_input, context)
    parsed = parse_output(raw)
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
        log_action(user_input, parsed.get('task_class'), action, path, parsed.get('parameters', {}), result, 'completed', rollback)
        emit('response', {'type': 'success', 'text': result, 'action': action, 'path': path, 'tier': tier})
    else:
        emit('response', {
            'type': 'confirm',
            'text': f'I\'m about to {action} on {path}. Confirm?',
            'parsed': parsed,
            'original': user_input
        })

@socketio.on('confirm')
def handle_confirm(data):
    if data.get('confirmed'):
        parsed = data.get('parsed')
        user_input = data.get('original')
        result = execute(parsed)
        rollback = build_rollback(parsed)
        log_action(user_input, parsed.get('task_class'), parsed.get('action'), parsed.get('path', ''), parsed.get('parameters', {}), result, 'completed', rollback)
        emit('response', {'type': 'success', 'text': result})
    else:
        emit('response', {'type': 'error', 'text': 'Action cancelled'})

if __name__ == '__main__':
    socketio.run(app, host='0.0.0.0', port=5000, debug=False)
