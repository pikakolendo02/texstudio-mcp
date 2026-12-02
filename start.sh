#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PORT="${TXS_BRIDGE_PORT:-8766}"
if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]${PORT}$"; then
    echo "txs-bridge is already listening on port ${PORT}; not starting another instance."
    exit 0
fi

exec .venv/bin/python bridge.py
