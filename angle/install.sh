#!/usr/bin/env bash
# 不需要 sudo；只裝在家目錄
set -euo pipefail
D="$(cd "$(dirname "$0")" && pwd)"; cd "$D"
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
  rm -rf .venv
  python3 -m venv .venv >/dev/null 2>&1 || { echo "少裝 python3-venv，要輸入一次 angle 密碼："; sudo apt-get install -y -q python3-venv; rm -rf .venv; python3 -m venv .venv; }
fi
.venv/bin/pip install -q --only-binary :all: 'bleak==3.1.0'
chmod +x ppg; mkdir -p ~/.local/bin ~/ppg-data; chmod 700 ~/ppg-data; ln -sf "$D/ppg" ~/.local/bin/ppg
loginctl show-user "$USER" -p Linger | grep -q yes || echo "注意：linger 沒開，登出後可能會停止錄製。"
echo "裝好了。"; ~/.local/bin/ppg find
