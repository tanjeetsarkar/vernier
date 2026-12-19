from typer.testing import CliRunner

from omni_bi import __version__
from omni_bi.cli import app


def test_version_exits_zero() -> None:
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout
