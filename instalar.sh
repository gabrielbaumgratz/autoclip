#!/usr/bin/env sh
# AutoClip - instalador para Linux e macOS / installer for Linux and macOS
set -eu
cd "$(dirname "$0")"

dica() {
  if [ "$(uname)" = "Darwin" ]; then echo "brew install $1"; else echo "sudo apt install $2"; fi
}

command -v python3 >/dev/null 2>&1 || { echo "Falta / missing: Python 3.10+ -> $(dica python python3)"; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || { echo "Precisa do Python 3.10+ / Python 3.10+ required"; exit 1; }
command -v ffmpeg >/dev/null 2>&1 || { echo "Falta / missing: FFmpeg -> $(dica ffmpeg ffmpeg)"; exit 1; }
command -v deno >/dev/null 2>&1 || command -v node >/dev/null 2>&1 || \
  echo "Aviso / warning: instale o Deno para links do YouTube / install Deno for YouTube links: https://docs.deno.com/runtime/"

[ -x .venv/bin/python ] || python3 -m venv .venv || { echo "-> sudo apt install python3-venv"; exit 1; }
.venv/bin/python -m pip install --quiet --disable-pip-version-check --upgrade -r requirements.txt
.venv/bin/python configurar.py

echo
echo "Para usar / To use it:"
echo "  .venv/bin/python demo.py"
echo '  .venv/bin/python clipper.py "https://www.youtube.com/watch?v=..."'
