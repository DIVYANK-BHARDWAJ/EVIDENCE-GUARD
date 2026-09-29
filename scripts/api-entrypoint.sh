#!/bin/sh
set -e
if ! python -c "import facenet_pytorch" >/dev/null 2>&1; then
  echo "Installing facenet-pytorch for operator Face ID"
  pip install --no-cache-dir --no-deps "facenet-pytorch==2.6.0"
fi
exec uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
