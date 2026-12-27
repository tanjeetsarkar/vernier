"""Warm Sandbox Pool execution protocol (`vernier-harness` -> `vernier-sandbox`)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class WorkspaceFileRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=256)
    s3_key: str = Field(min_length=1, max_length=512)


class SandboxExecRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    plugin_id: str = Field(min_length=1)
    bundle_sha256: str = Field(min_length=64, max_length=64)
    command: list[str] = Field(min_length=1)
    skill_rel_dir: str = ""
    workspace_files: list[WorkspaceFileRef] = Field(default_factory=list)
    env_allowlist: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_output_bytes: int = Field(default=65_536, ge=1024, le=1_048_576)


class SandboxOutputFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    s3_key: str
    sha256: str = Field(min_length=64, max_length=64)


class SandboxExecResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exit_code: int
    stdout: str
    stderr: str
    output_files: list[SandboxOutputFile] = Field(default_factory=list)
    duration_ms: int = Field(ge=0)
    truncated: bool = False
