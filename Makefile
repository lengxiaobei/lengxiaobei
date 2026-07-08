.PHONY: setup dev dev-stop backend frontend test check acceptance clean-generated

setup:
	./scripts/setup_dev.sh

dev:
	./scripts/dev_start.sh

dev-stop:
	./scripts/dev_stop.sh

backend:
	./scripts/start_backend.sh

frontend:
	./scripts/start_frontend.sh

test:
	PYTHONDONTWRITEBYTECODE=1 pytest backend/tests -q

check:
	python3 scripts/check_python_syntax.py backend
	cd frontend && ./node_modules/.bin/tsc --noEmit

acceptance:
	python3 scripts/product_acceptance.py

clean-generated:
	find backend scripts -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache data/pytest_cache frontend/dist
