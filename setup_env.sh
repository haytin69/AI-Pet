#!/usr/bin/env bash
# OPE-186: Set up Mac mini Python env with mlx-lm + mlx-audio
#
# Run this ON THE MAC MINI (Apple Silicon required — mlx does not run on
# Linux/Intel). Requires macOS + Homebrew.
#
# Usage: bash setup_env.sh

set -euo pipefail

echo "== Checking architecture =="
ARCH=$(uname -m)
if [ "$ARCH" != "arm64" ]; then
  echo "ERROR: mlx requires Apple Silicon (arm64). Detected: $ARCH"
  exit 1
fi
echo "OK: arm64 detected"

echo "== Checking Python 3.11+ =="
if ! command -v python3 &>/dev/null; then
  echo "python3 not found. Install via: brew install python@3.11"
  exit 1
fi
python3 --version

echo "== Creating venv (.venv) =="
python3 -m venv .venv
source .venv/bin/activate

echo "== Upgrading pip =="
pip install --upgrade pip

echo "== Installing mlx-lm + mlx-audio (pinned: 0.4.5 has a circular-import bug in STT) =="
pip install mlx-lm "mlx-audio==0.4.4"

echo "== Installing supporting deps (fastapi, uvicorn, websockets, sounddevice, soundfile) =="
pip install fastapi "uvicorn[standard]" websockets sounddevice soundfile numpy

echo "== Installing Kokoro TTS text-processing chain (misaki + deps) =="
pip install misaki num2words spacy pydub
python -m spacy download en_core_web_sm

echo "== Installing phonemizer-fork (NOT plain phonemizer — it dropped the"
echo "   EspeakWrapper.set_data_path API that misaki's espeak backend needs) =="
pip uninstall -y phonemizer 2>/dev/null || true
pip install phonemizer-fork espeakng_loader

echo "== Checking for espeak-ng (required by phonemizer for G2P) =="
if ! command -v espeak-ng &>/dev/null; then
  if command -v brew &>/dev/null; then
    echo "Installing espeak-ng via Homebrew..."
    brew install espeak-ng
  else
    echo "WARNING: espeak-ng not found and Homebrew not available. Install manually: brew install espeak-ng"
  fi
else
  echo "OK: espeak-ng already installed"
fi

echo "== Checking for ffmpeg (required for mp3/flac/ogg audio I/O) =="
if ! command -v ffmpeg &>/dev/null; then
  if command -v brew &>/dev/null; then
    echo "Installing ffmpeg via Homebrew..."
    brew install ffmpeg
  else
    echo "WARNING: ffmpeg not found and Homebrew not available. Install manually: brew install ffmpeg"
  fi
else
  echo "OK: ffmpeg already installed"
fi

echo "== Installing webrtcvad (needs setuptools<81 — newer setuptools dropped"
echo "   pkg_resources, which webrtcvad still imports) =="
pip install "setuptools<81" webrtcvad

echo "== Installing zeroconf (mDNS/Bonjour service registration for OPE-192) =="
pip install zeroconf

echo "== Env setup complete. Activate with: source .venv/bin/activate =="
