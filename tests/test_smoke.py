"""Run the real entrypoint with synthetic HTTP data and legacy Windows stdout."""
import shutil
import subprocess
import sys
from pathlib import Path


def test_cli_socket_smoke_with_cp1252_stdout():
    executable = shutil.which('mm')
    assert executable, 'The package entrypoint must be installed (uv sync).'
    script = Path(__file__).resolve().parents[1] / 'scripts' / 'smoke.py'
    code = (
        "import runpy, sys; sys.stdout.reconfigure(encoding='cp1252'); "
        f"sys.argv=['smoke.py', '--executable', {executable!r}]; "
        f"runpy.run_path({str(script)!r}, run_name='__main__')"
    )
    result = subprocess.run([sys.executable, '-I', '-c', code], capture_output=True,
                            text=True, encoding='utf-8', timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Installed CLI socket smoke: PASS' in result.stdout
