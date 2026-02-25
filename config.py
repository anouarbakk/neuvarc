import yaml
import os
CONFIG_PATH = os.path.expanduser("~/neuvarc/config.yaml")
def load_config():
    with open(CONFIG_PATH, 'r') as f:
        return yaml.safe_load(f)
def get(section, key, default=None):
    try:
        config = load_config()
        return config.get(section, {}).get(key, default)
    except:
        return default
# Convenience accessors
def ollama_url():
    host = get("ollama", "host", "192.168.10.1")
    port = get("ollama", "port", 11434)
    return f"http://{host}:{port}/api/generate"
def model():
    return get("ollama", "model", "qwen2.5-coder:7b-instruct")
def username():
    return get("user", "name", "pilot")
def home():
    return get("user", "home", "/home/pilot")
def trash():
    return get("user", "trash", "/home/pilot/.novarc/trash")
def snapshots_enabled():
    return get("snapshots", "enabled", True)
def snapshots_keep():
    return get("snapshots", "keep", 5)
def snapshots_dir():
    return get("snapshots", "directory", "/.snapshots")
def ui_port():
    return get("ui", "port", 5000)
def ui_host():
    return get("ui", "host", "0.0.0.0")
def memory_limit():
    return get("memory", "context_limit", 5)
def safe_paths():
    return get("supervisor", "safe_paths", ["/home", "/tmp", "/proc", "/sys"])
def cloud_enabled():
    return get("cloud", "enabled", False)
def cloud_api_key():
    return get("cloud", "api_key", "")
def cloud_model():
    return get("cloud", "model", "claude-3-5-haiku-20241022")
def anomaly_poll_interval():
    return get("anomaly", "poll_interval", 60)
def anomaly_thresholds():
    defaults = {
        "cpu_percent":   85.0,
        "ram_percent":   85.0,
        "disk_percent":  85.0,
        "load_per_core": 2.0,
    }
    configured = get("anomaly", "thresholds", {}) or {}
    defaults.update(configured)
    return defaults
