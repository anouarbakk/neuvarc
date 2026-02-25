import sqlite3
import json
import os
from datetime import datetime
import config as cfg

DB_PATH = os.path.expanduser(cfg.get("memory", "db_path", "~/.novarc/memory.db"))

def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT,
        user_request TEXT,
        task_class TEXT,
        action TEXT,
        path TEXT,
        parameters TEXT,
        result TEXT,
        status TEXT,
        rollback_action TEXT,
        rollback_path TEXT,
        rollback_parameters TEXT,
        snapshot TEXT
    )''')
    conn.commit()
    conn.close()

def log_action(user_request, task_class, action, path, parameters, result, status, rollback=None, snapshot=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''INSERT INTO actions 
        (timestamp, user_request, task_class, action, path, parameters, result, status, rollback_action, rollback_path, rollback_parameters, snapshot)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (
            datetime.now().isoformat(),
            user_request,
            task_class,
            action,
            path,
            json.dumps(parameters),
            result,
            status,
            rollback.get("action") if rollback else None,
            rollback.get("path") if rollback else None,
            json.dumps(rollback.get("parameters", {})) if rollback else None,
            snapshot
        )
    )
    conn.commit()
    conn.close()

def get_last_action():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM actions ORDER BY id DESC LIMIT 1")
    row = c.fetchone()
    conn.close()
    return row

def get_recent_actions(limit=10):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,))
    rows = c.fetchall()
    conn.close()
    return rows

def get_action_by_id(action_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM actions WHERE id = ?", (action_id,))
    row = c.fetchone()
    conn.close()
    return row

def build_context(limit=5):
    rows = get_recent_actions(limit)
    if not rows:
        return "No previous actions."
    
    context = "Recent actions you performed:\n"
    for row in reversed(rows):
        context += f"- [{row[1]}] User asked: '{row[2]}' → {row[3]} | {row[4]} on {row[5]} | status: {row[8]}\n"
    return context
