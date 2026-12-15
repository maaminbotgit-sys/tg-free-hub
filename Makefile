# dev_env_script (wave 8)
.PHONY: dev test lint seed run
dev:   ; bash scripts/dev_setup.sh
test:  ; HUB_DISABLE_TTS=1 python -m pytest -q
lint:  ; ruff check app --select F,E9
seed:  ; python scripts/seed.py data/dev.db
run:   ; uvicorn app.main:create_app --factory --reload
