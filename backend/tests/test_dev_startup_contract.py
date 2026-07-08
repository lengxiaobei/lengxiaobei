from __future__ import annotations

import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_make_dev_runs_real_startup_script_instead_of_printing_instructions():
    makefile = _read("Makefile")

    assert "dev:\n\t./scripts/dev_start.sh" in makefile
    assert "dev-stop:\n\t./scripts/dev_stop.sh" in makefile
    assert "Run in separate terminals" not in makefile


def test_dev_start_script_has_product_readiness_checks_and_logs():
    script = _read("scripts/dev_start.sh")

    assert "/api/health" in script
    assert 'FRONTEND_HOST="${FRONTEND_HOST:-127.0.0.1}"' in script
    assert 'FRONTEND_PORT="${FRONTEND_PORT:-5173}"' in script
    assert 'FRONTEND_URL="${FRONTEND_URL:-http://${FRONTEND_HOST}:${FRONTEND_PORT}}"' in script
    assert 'FRONTEND_PROXY_HEALTH_URL="${FRONTEND_PROXY_HEALTH_URL:-${FRONTEND_URL}/api/health}"' in script
    assert "BACKEND_CORS_ORIGINS" in script
    assert "${FRONTEND_URL},http://localhost:${FRONTEND_PORT}" in script
    assert '["${FRONTEND_URL}"' not in script
    assert "http://localhost:${FRONTEND_PORT}" in script
    assert "frontend can reach backend through" in script
    assert "did not receive VITE_API_BASE" not in script
    assert "data/logs" in script
    assert "data/dev" in script
    assert 'STATE_DIR="${STATE_DIR:-data/dev}"' in script
    assert 'LOG_DIR="${LOG_DIR:-data/logs}"' in script
    assert "scripts/start_detached.py" in script
    assert 'DETACH_PYTHON="${DETACH_PYTHON:-python3}"' in script
    assert "nohup" not in script
    assert "wait_for \"backend\"" in script
    assert "wait_for \"frontend\"" in script
    assert "BACKEND_STARTED=0" in script
    assert "FRONTEND_STARTED=0" in script
    assert 'if [ "$BACKEND_STARTED" -eq 1 ]' in script
    assert 'if [ "$FRONTEND_STARTED" -eq 1 ]' in script
    assert "make dev-stop" in script


def test_frontend_dev_proxy_uses_configured_backend_url():
    config = _read("frontend/vite.config.ts")

    assert 'process.env.VITE_API_BASE || "http://127.0.0.1:8000"' in config
    assert '"/api": apiProxyTarget' in config
    assert '"/api": "http://127.0.0.1:8000"' not in config


def test_dev_startup_scripts_are_valid_bash():
    for script in ("scripts/dev_start.sh", "scripts/dev_stop.sh"):
        result = subprocess.run(
            ["bash", "-n", str(ROOT / script)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr


def test_start_detached_uses_new_session_and_pid_file():
    script = _read("scripts/start_detached.py")

    assert "start_new_session=True" in script
    assert "pid_file.write_text" in script
    assert "subprocess.Popen" in script


def test_acceptance_runs_real_dev_runtime_check():
    script = _read("scripts/product_acceptance_scenarios.py")

    startup_block = script.split('name="startup_workbench"', 1)[1].split("Scenario(", 1)[0]
    assert "scripts/check_dev_runtime.py" in startup_block


def test_dev_runtime_check_uses_temp_state_and_verifies_after_start_returns():
    script = _read("scripts/check_dev_runtime.py")

    assert "TemporaryDirectory" in script
    assert '"STATE_DIR": str(state_dir)' in script
    assert '"LOG_DIR": str(log_dir)' in script
    assert '["bash", "scripts/dev_start.sh"]' in script
    assert '["bash", "scripts/dev_stop.sh"]' in script
    assert "time.sleep(1)" in script
    assert "frontend proxy health" in script


def test_dev_runtime_check_verifies_served_workbench_module():
    script = _read("scripts/check_dev_runtime.py")

    assert "def _assert_dev_workbench" in script
    assert "/src/components/Chat/WorkbenchPanel.tsx" in script
    assert "/src/pages/ChatPage.tsx" in script
    assert "冷小北工作台" in script
    assert "快速派活" in script
    assert "task_contract" in script
    assert "_assert_dev_workbench(frontend_url)" in script
