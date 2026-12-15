#!/usr/bin/env bash
# dev_env_script (wave 8): a development environment in one go - a virtualenv, the packages, a demo database, the tests.
#   bash scripts/dev_setup.sh          then:  source .venv/bin/activate && uvicorn app.main:create_app --factory --reload
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
"$PY" -m venv .venv
. .venv/bin/activate
pip install -q --upgrade pip
pip install -q -r requirements.txt pytest ruff
[ -f .env ] || cat > .env <<'ENV'
BOT_TOKEN=
ADMIN_IDS=
SECRET_KEY=dev-only-change-me-0123456789abcdef
DB_PATH=data/dev.db
ENV
mkdir -p data
python scripts/seed.py data/dev.db
HUB_DISABLE_TTS=1 pytest -q || true
echo "✅ ready. Run: source .venv/bin/activate && uvicorn app.main:create_app --factory --reload"
