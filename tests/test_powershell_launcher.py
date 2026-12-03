"""The shipped Chinese launcher must parse in Windows PowerShell 5.1."""
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_chinese_launcher_has_explicit_utf8_signature():
    data = (ROOT / 'start-agentarts.ps1').read_bytes()
    assert data.startswith(b'\xef\xbb\xbf'), 'Windows PowerShell 5.1 needs UTF-8 BOM for Chinese scripts'


@pytest.mark.skipif(os.name != 'nt', reason='Windows PowerShell 5.1 is Windows-only')
def test_launcher_parses_in_windows_powershell_51():
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = (ROOT / 'start-agentarts.ps1').as_posix().replace("'", "''")
    code = ("$t=$null; $e=$null; "
            f"[System.Management.Automation.Language.Parser]::ParseFile('{script}',[ref]$t,[ref]$e) | Out-Null; "
            "if ($e.Count) { exit 1 }; exit 0")
    result = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', code],
                            capture_output=True, timeout=20)
    assert result.returncode == 0, 'Windows PowerShell 5.1 rejected the startup script'


@pytest.mark.skipif(os.name != 'nt', reason='Windows PowerShell 5.1 is Windows-only')
def test_windows_powershell_defaults_reach_environment_preflight(tmp_path):
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = tmp_path / 'start-agentarts.ps1'
    script.write_bytes((ROOT / 'start-agentarts.ps1').read_bytes())
    escaped = script.as_posix().replace("'", "''")
    code = (f"try {{ & '{escaped}' -CheckOnly }} catch {{ "
            "if ($_.Exception.Message -like '*Python*') { exit 0 }; exit 1 }; exit 1")
    result = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', code],
                            capture_output=True, timeout=20)
    assert result.returncode == 0, 'Default project path failed before environment preflight'
