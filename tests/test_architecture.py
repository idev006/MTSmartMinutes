import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_layer_rules():
    code = "from importlinter.cli import lint_imports_command; lint_imports_command()"
    run = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, capture_output=True, encoding="utf-8"
    )
    assert run.returncode == 0, run.stdout + run.stderr


def test_only_config_module_reads_settings():
    readers = {
        path.name
        for path in (ROOT / "src").rglob("*.py")
        if "tomllib" in path.read_text(encoding="utf-8")
    }
    assert readers == {"config.py"}
