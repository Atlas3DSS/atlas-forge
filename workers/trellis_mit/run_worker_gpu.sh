#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Standalone out-of-process TRELLIS.2-4B GPU loopback HTTP worker launcher.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TRELLIS_ROOT="${TRELLIS_ROOT:-${HOME}/.local/share/atlas/trellis}"
WORKER_PY="${SCRIPT_DIR}/trellis_server.py"
VENV_PY="${TRELLIS_VENV_PYTHON:-${TRELLIS_ROOT}/.venv-runtime/bin/python}"

if [[ ! -x "${VENV_PY}" ]]; then
  echo "ERROR: Missing TRELLIS.2 runtime venv python: ${VENV_PY}" >&2
  echo "Set TRELLIS_ROOT (or TRELLIS_VENV_PYTHON) to your TRELLIS.2 Python environment." >&2
  exit 1
fi

export PYTHONPATH="${TRELLIS_ROOT}/upstream${PYTHONPATH:+:${PYTHONPATH}}"
export ATTN_BACKEND="${ATTN_BACKEND:-xformers}"
export SPARSE_ATTN_BACKEND="${SPARSE_ATTN_BACKEND:-xformers}"
export OPENCV_IO_ENABLE_OPENEXR="1"
export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-1}"
export HF_HOME="${HF_HOME:-${HOME}/.cache/huggingface}"

exec "${VENV_PY}" -u "${WORKER_PY}" --backend gpu "$@"
