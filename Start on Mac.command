#!/bin/bash
# Installs everything the first time, then starts the agent. Safe to run again.
cd "$(dirname "$0")" || exit 1
MODEL="qwen3:4b"
URL="http://127.0.0.1:8484"
# Kept outside this folder, so replacing the folder with a newer version loses nothing.
export INTERNAGENT_DATA_DIR="${INTERNAGENT_DATA_DIR:-$HOME/InternshipAgentData}"
export INTERNAGENT_DEFAULT_AI_MODEL="${INTERNAGENT_DEFAULT_AI_MODEL:-$MODEL}"

stop() { echo; echo "$1"; echo; read -r -p "Press Return to close. "; exit 1; }

if curl -fs -o /dev/null --max-time 2 "$URL"; then
  echo "The agent is already running."; open "$URL"; exit 0
fi

PYTHON=""
for p in python3.13 python3.12 python3.11 python3.14 python3; do
  if command -v "$p" >/dev/null && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then PYTHON="$p"; break; fi
done
[ -n "$PYTHON" ] || stop "Please install Python from https://www.python.org/downloads/ and then open this file again."
command -v ollama >/dev/null || [ -d /Applications/Ollama.app ] || stop "Please install Ollama from https://ollama.com/download, open it once, and then open this file again."

# The import fails after the folder was moved or renamed. Installing again repairs it.
if ! cmp -s pyproject.toml .venv/installed.toml || ! .venv/bin/python -c "import internagent, playwright" 2>/dev/null; then
  echo "Installing. This happens once and takes a few minutes."
  "$PYTHON" -m venv .venv || stop "Python could not create its folder here. Move this folder to your home folder and try again."
  .venv/bin/python -m pip install --quiet --disable-pip-version-check -e ".[claude]" || stop "The installation failed. Check the internet connection and try again."
  .venv/bin/python -m playwright install chromium || stop "The browser could not be downloaded. Check the internet connection and try again."
  cp pyproject.toml .venv/installed.toml
fi

OLLAMA="$(command -v ollama || echo /Applications/Ollama.app/Contents/Resources/ollama)"
if ! "$OLLAMA" list >/dev/null 2>&1; then
  open -a Ollama 2>/dev/null
  for _ in $(seq 20); do "$OLLAMA" list >/dev/null 2>&1 && break; sleep 1; done
fi
"$OLLAMA" list >/dev/null 2>&1 || stop "Ollama is not running. Open the Ollama app, then open this file again."
if ! "$OLLAMA" show "$INTERNAGENT_DEFAULT_AI_MODEL" >/dev/null 2>&1; then
  echo "Downloading the AI model (about 2.5 GB, once)."
  "$OLLAMA" pull "$INTERNAGENT_DEFAULT_AI_MODEL" || stop "The AI model could not be downloaded. Try again."
fi

mkdir -p "$INTERNAGENT_DATA_DIR"
TOKEN="$(.venv/bin/python -m internagent.cli token)" || stop "The agent could not start."
echo
echo "  Address:      $URL"
echo "  Login token:  $TOKEN"
echo
echo "  Your data is in: $INTERNAGENT_DATA_DIR"
echo "  Keep this window open. Close it to stop the agent."
echo
(for _ in $(seq 60); do curl -fs -o /dev/null --max-time 2 "$URL" && { open "$URL"; break; }; sleep 1; done) &
exec caffeinate -i .venv/bin/python -m internagent.cli serve
