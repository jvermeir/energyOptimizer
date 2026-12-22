from pathlib import Path

from energyoptimizer.cli import main

ROOT = Path(__file__).resolve().parent.parent


def test_config_command(capsys):
    assert main(["--config", str(ROOT / "config.example.toml"), "config"]) == 0
    out = capsys.readouterr().out
    assert "total: 4.390 kWp" in out


def test_bad_config_path(capsys):
    assert main(["--config", "missing.toml", "config"]) == 2
    assert "error:" in capsys.readouterr().err
