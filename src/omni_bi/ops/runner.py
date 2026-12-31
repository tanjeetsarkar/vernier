"""Safe subprocess runner, streaming pipes, secret redaction, and confirmation guards."""

from __future__ import annotations

import os
import secrets
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import typer

from omni_bi.security.secrets import generate_master_key

_SENSITIVE_FLAG_PREFIXES = (
    "--from-literal=",
    "--password=",
    "--api-key=",
    "--token=",
)


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    dry_run: bool = False


class OpsCommandError(RuntimeError):
    """Raised when an external operations command fails or a prerequisite is missing."""


def redact_argv(argv: Sequence[str], redact_values: Sequence[str] = ()) -> str:
    """Format an argv list for display with secret literals masked."""
    secret_set = [v for v in redact_values if v]
    parts: list[str] = []
    for token in argv:
        display = token
        for secret in secret_set:
            if secret in display:
                display = display.replace(secret, "<REDACTED>")
        for prefix in _SENSITIVE_FLAG_PREFIXES:
            if display.startswith(prefix):
                key_part = display[len(prefix) :]
                if "=" in key_part:
                    k, _v = key_part.split("=", 1)
                    display = f"{prefix}{k}=<REDACTED>"
                else:
                    display = f"{prefix}<REDACTED>"
                break
        parts.append(shlex.quote(display))
    return " ".join(parts)


def generate_crypto_secrets() -> dict[str, str]:
    """Generate fresh Fernet, internal JWT, and shared service-auth secrets in memory."""
    return {
        "OMNI_BI_MASTER_KEY": generate_master_key(),
        "INTERNAL_JWT_SECRET": secrets.token_hex(32),
        "INTERNAL_SERVICE_TOKEN": secrets.token_hex(32),
    }


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple `KEY=VALUE` `.env` file without executing shell syntax."""
    if not path.is_file():
        raise OpsCommandError(f"env file not found: {path}")
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def resolve_tool(name: str) -> str | None:
    """Locate a CLI binary on PATH (with `~/.local/bin` fallback for kubectl)."""
    found = shutil.which(name)
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / name
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    return None


def confirm_destructive(
    summary: str,
    items: Sequence[str],
    *,
    assume_yes: bool = False,
    dry_run: bool = False,
) -> bool:
    """Print itemized blast radius and require explicit confirmation for destructive actions."""
    typer.echo(f"\nDESTRUCTIVE ACTION: {summary}")
    if items:
        typer.echo("Resources affected:")
        for item in items:
            typer.echo(f"  - {item}")
    if dry_run:
        typer.echo("[dry-run] confirmation skipped")
        return True
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        raise OpsCommandError(f"{summary} — re-run with --yes in non-interactive shells")
    return typer.confirm("Proceed?", default=False)


class ShellRunner:
    """Executes external CLI tools strictly via argv lists (never `shell=True`)."""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        verbose: bool = False,
        env_overrides: Mapping[str, str] | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.verbose = verbose
        self.env_overrides = dict(env_overrides or {})
        self.recorded: list[tuple[str, ...]] = []

    def require_tools(self, *names: str) -> dict[str, str]:
        """Verify required binaries exist (skipped only when dry-running)."""
        resolved: dict[str, str] = {}
        missing: list[str] = []
        for name in names:
            path = resolve_tool(name)
            if path is None:
                if self.dry_run:
                    resolved[name] = name
                else:
                    missing.append(name)
            else:
                resolved[name] = path
        if missing:
            raise OpsCommandError(
                f"required tool(s) not found in PATH: {', '.join(missing)}"
            )
        return resolved

    def _build_env(self, extra: Mapping[str, str] | None) -> dict[str, str]:
        env = dict(os.environ)
        env.update(self.env_overrides)
        if extra:
            env.update(extra)
        return env

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        capture: bool = False,
        input_bytes: bytes | None = None,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        redact_values: Sequence[str] = (),
    ) -> CommandResult:
        cmd = tuple(str(a) for a in argv)
        self.recorded.append(cmd)
        rendered = redact_argv(cmd, redact_values)
        if self.dry_run:
            typer.echo(f"[dry-run] {rendered}")
            return CommandResult(argv=cmd, returncode=0, dry_run=True)
        if self.verbose:
            typer.echo(f"$ {rendered}")
        proc = subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=capture,
            env=self._build_env(env),
            cwd=str(cwd) if cwd else None,
            check=False,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace") if capture and proc.stdout else ""
        stderr = proc.stderr.decode("utf-8", errors="replace") if capture and proc.stderr else ""
        if check and proc.returncode != 0:
            detail = stderr.strip() or stdout.strip() or f"exit code {proc.returncode}"
            raise OpsCommandError(f"command failed ({rendered}): {detail[:400]}")
        return CommandResult(argv=cmd, returncode=proc.returncode, stdout=stdout, stderr=stderr)

    def pipe(
        self,
        src_argv: Sequence[str],
        dst_argv: Sequence[str],
        *,
        redact_values: Sequence[str] = (),
    ) -> None:
        """Stream stdout of `src_argv` straight into stdin of `dst_argv` (zero temp files)."""
        src_cmd = tuple(str(a) for a in src_argv)
        dst_cmd = tuple(str(a) for a in dst_argv)
        self.recorded.append(src_cmd)
        self.recorded.append(dst_cmd)
        rendered = f"{redact_argv(src_cmd, redact_values)} | {redact_argv(dst_cmd, redact_values)}"
        if self.dry_run:
            typer.echo(f"[dry-run] {rendered}")
            return
        if self.verbose:
            typer.echo(f"$ {rendered}")
        src = subprocess.Popen(src_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert src.stdout is not None
        dst = subprocess.Popen(
            dst_cmd,
            stdin=src.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        src.stdout.close()
        dst_err = (dst.stderr.read().decode("utf-8", errors="replace") if dst.stderr else "").strip()
        dst_rc = dst.wait()
        src_err = (src.stderr.read().decode("utf-8", errors="replace") if src.stderr else "").strip()
        src_rc = src.wait()
        if src_rc != 0 or dst_rc != 0:
            raise OpsCommandError(
                f"pipe failed ({rendered}): src_rc={src_rc} {src_err[:200]} dst_rc={dst_rc} {dst_err[:200]}"
            )


def safe_exec_echo(runner: ShellRunner, msg: str) -> None:
    """Emit a consistent status heading."""
    del runner
    typer.echo(f"==> {msg}")


def format_yaml_block(data: Any) -> str:
    """Serialize values YAML safely."""
    import yaml

    return str(yaml.safe_dump(data, sort_keys=False))
