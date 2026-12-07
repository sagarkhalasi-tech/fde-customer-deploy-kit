import pytest

from fde_kit import __version__
from fde_kit.cli import main


def test_version_is_set():
    assert __version__ == "0.1.0"


def test_cli_prints_help(capsys):
    assert main([]) == 0
    assert "fde-kit" in capsys.readouterr().out


def test_cli_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "0.1.0" in capsys.readouterr().out
