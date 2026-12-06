#!/usr/bin/env bash
# Mafutani SBC Mining Rig bootstrap — Raspberry Pi / SBC
set -e
echo "=== Mafutani SBC Mining Rig Setup ==="
# Install deps
sudo apt-get update -y
sudo apt-get install -y python3 python3-pip python3-venv git
# Clone repos
mkdir -p ~/mafutani-rig && cd ~/mafutani-rig
[ -d Mafutani-main ] || git clone https://github.com/mafu/Mafutani-main.git
[ -d The-Coffee-Protocol ] || git clone https://github.com/mafu/The-Coffee-Protocol.git
[ -d CI-Lib ] || git clone https://github.com/mafu/CI-Lib.git
# Wire CPIP + CI-Lib
cp -r The-Coffee-Protocol/* Mafutani-main/crypto/
cp -r CI-Lib/ci_lib/security/* Mafutani-main/security/
# Python env
cd Mafutani-main
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt 2>/dev/null || true
pip install rich pqcrypto 2>/dev/null || true
echo "=== Setup complete. Run: python app.py ==="
echo "Open compositor: http://localhost:8000/#/desktop"
