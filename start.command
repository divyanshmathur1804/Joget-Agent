#!/bin/bash
# Joget Agent for Mac and Linux. Double-click on a Mac, or run ./start.command
cd "$(dirname "$0")" || exit 1

stop() { echo; echo "$1"; read -r -p "Press Enter to close." _; exit 1; }

PYTHON=$(command -v python3) || stop "Python 3.10 or newer is needed: https://www.python.org/downloads/"
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || stop "Python 3.10 or newer is needed: https://www.python.org/downloads/"

[ -x .venv/bin/python ] || { echo "Setting up for the first time..."; "$PYTHON" -m venv .venv || stop "Could not create .venv."; }

# Install again only when requirements.txt has changed (after a git pull, for example).
if ! cmp -s requirements.txt .venv/installed.txt; then
  echo "Installing..."
  .venv/bin/python -m pip install --quiet -r requirements.txt || stop "Install failed. Check your internet connection."
  cp requirements.txt .venv/installed.txt
fi

if ! grep -qsE '^(ANTHROPIC|OPENAI)_API_KEY=.' .env; then
  read -r -p "Which AI key do you have? 1 = Claude, 2 = OpenAI: " choice
  case "$choice" in
    1) name=ANTHROPIC_API_KEY ;;
    2) name=OPENAI_API_KEY ;;
    *) stop "Type 1 or 2." ;;
  esac
  echo "Paste the key and press Enter. It stays hidden and is saved in .env on this computer."
  read -r -s key
  [ -n "$key" ] || stop "No key entered."
  (umask 077; printf '\n%s=%s\n' "$name" "$key" >> .env)
fi

echo "Joget Agent is at http://127.0.0.1:8000 . Connect your VPN if the project needs it."
echo "Keep this window open. Press Ctrl+C to stop."
(sleep 3; .venv/bin/python -m webbrowser "http://127.0.0.1:8000" >/dev/null 2>&1) &
.venv/bin/python web.py || stop "The app stopped. Is it already running in another window?"
