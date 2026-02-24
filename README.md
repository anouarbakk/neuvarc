Neuvarc

An AI-native operating system layer built on Arch Linux. Talk to your OS in plain language. It listens, acts, remembers, and keeps you safe.


What is Neuvarc?
Neuvarc replaces the traditional desktop metaphor with a conversational interface. Instead of navigating file managers, memorizing commands, or digging through settings — you just describe what you want.
It runs a local AI model as a first-class citizen of the OS. Not a chatbot bolted on top. Not a cloud dependency. A local brain that knows your machine, acts on it, and remembers everything it does.
You: organize my downloads
Neuvarc: Done — moved 23 files into 4 folders by type.

You: what did you just do
Neuvarc: I classified your Downloads folder, grouping PDFs, images, archives, and code files into separate subdirectories.

You: undo that
Neuvarc: Done — restored all 23 files to their original locations.

Architecture
Neuvarc is designed around three principles: local first, deterministic safety, and transparent memory.
Tiered Intelligence
User Input
    ↓
Local Model (fast, private, always available)
    ↓  if confidence low or validation fails
Cloud Model (optional fallback)
    ↓
Supervisor (deterministic gatekeeper)
    ↓
OS Action
The local model handles the vast majority of tasks. Cloud escalation is the exception, not the requirement.
The Supervisor
Every model output passes through a deterministic supervisor before touching the system. Raw LLM output never executes directly. The supervisor:

Parses and validates all model output
Classifies tasks by type and enforces security sandboxes
Detects hallucinations via path validation, command checks, and schema validation
Takes BTRFS snapshots before dangerous actions
Logs everything to a SQLite memory layer

Task Class Sandboxes
Task ClassAllowedBlockedfile-classificationlist, move, rename, mkdirnetwork, delete, execute binariessystem-monitorread /proc, /sys, notifynetwork, write anythingbrowser-controlopen URLsfilesystem writes, system calls
Action Tiers
TierBehaviorSafeExecutes automaticallyModerateShows plan, asks confirmationDangerousTakes BTRFS snapshot, then asks confirmation

Features

Natural language interface — describe what you want, Neuvarc figures out how
Supervised execution — deterministic gatekeeper between AI and OS
Safe trash system — nothing is ever permanently deleted without a recovery path
Full undo — every action is logged with a rollback payload
BTRFS snapshots — full OS-level rollback before dangerous operations
Background tasks — AI generates purpose-built monitoring scripts registered as systemd services
Live notifications — background tasks push alerts to the chat UI when conditions are met
Memory layer — SQLite action log feeds context back to the model so it knows what it did
Response streaming — token-by-token output for a fast, native feel
Web UI — accessible from any device on the local network
Config file — everything configurable from a single config.yaml


Requirements

Arch Linux (or Arch-based distro) with BTRFS filesystem
Python 3.10+
Ollama running locally or on a host machine
A supported model pulled in Ollama (recommended: qwen2.5-coder:7b-instruct or qwen2.5:3b)


Installation
bash# Clone the repo
git clone https://github.com/yourusername/neuvarc.git
cd neuvarc

# Create virtual environment
python -m venv venv
source venv/bin/activate

# Install dependencies
pip install flask flask-socketio requests pyyaml btrfsutil

# Edit config
nano config.yaml
config.yaml
yamlollama:
  host: "192.168.10.1"   # IP of your Ollama host
  port: 11434
  model: "qwen2.5-coder:7b-instruct"

user:
  name: "yourname"
  home: "/home/yourname"
  trash: "/home/yourname/.novarc/trash"

snapshots:
  enabled: true
  keep: 5
  directory: "/.snapshots"

ui:
  port: 5000
  host: "0.0.0.0"
Pull a model
bashollama pull qwen2.5-coder:7b-instruct
Run
bashpython ui/server.py
Open your browser at http://localhost:5000 or http://<your-vm-ip>:5000 from any device on the network.

Usage
File operations
list my downloads
organize my documents folder
move report.pdf to /home/user/work
rename old_project to archive_2025
System monitoring
what s using my RAM
how much disk space do I have left
what s my CPU load
suggest optimisations
Background tasks
notify me when disk usage exceeds 90%
watch my downloads folder for new files
monitor CPU usage and alert me if it spikes
Memory and undo
what did you do recently
why did you do that
undo
undo that
Browser
open youtube
open github
open google maps
go to archlinux.org

Project Structure
neuvarc/
├── config.yaml              # All configuration
├── config.py                # Config loader
├── supervisor/
│   ├── supervisor.py        # Core supervisor and action loop
│   └── snapshots.py         # BTRFS snapshot management
├── memory/
│   └── db.py                # SQLite memory layer
├── tasks/
│   └── registry.py          # Background task generation and systemd registration
└── ui/
    ├── server.py             # Flask + SocketIO server
    └── templates/
        └── index.html        # Chat UI

Roadmap

 Cloud model escalation for low-confidence actions
 Auto-start on boot via systemd user service
 System dashboard panel with live CPU/RAM/disk
 Fine-tuned model trained on Neuvarc-specific tasks
 Plugin system for community-defined task classes
 Opt-in anonymous interaction logging for fine-tuning data collection


Philosophy
Most AI OS projects only work with 500B+ cloud models — making them glorified API wrappers with a Linux skin. Neuvarc is designed from the ground up to work well on modest hardware with a small local model. The cloud is an optional upgrade, not a requirement.
The supervisor being a dumb deterministic script is a feature, not a limitation. Intelligence belongs in the model. Safety belongs in the rules. Keeping them separate means the system is auditable, predictable, and trustworthy.

Contributing
Neuvarc is currently in solo development toward a first public demo. Once the demo is ready it will be fully open sourced. Watch the repo for updates.
