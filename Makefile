.PHONY: setup dev backend frontend test check sync clean-generated

setup:
	./scripts/setup_dev.sh

dev:
	@echo "Run in separate terminals: make backend | make frontend"

backend:
	./scripts/start_backend.sh

frontend:
	./scripts/start_frontend.sh

test:
	PYTHONDONTWRITEBYTECODE=1 pytest backend/tests -q

check:
	python3 scripts/check_python_syntax.py backend
	cd frontend && ./node_modules/.bin/tsc --noEmit

sync:
	python3 scripts/sync_all_services.py

clean-generated:
	find backend scripts -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache data/pytest_cache frontend/dist
