"""Warm Sandbox Pool execution protocol (`vernier-harness` -> `vernier-sandbox`)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class SandboxInlineFile(BaseModel):
    """Brokered workspace file passed over Harness -> Sandbox HTTP (zero S3 creds in Sandbox)."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=256)
    content_b64: str = Field(max_length=10_000_000)


class SandboxExecRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    plugin_id: str = Field(min_length=1)
    bundle_sha256: str = Field(min_length=64, max_length=64)
    command: list[str] = Field(min_length=1)
    skill_rel_dir: str = ""
    inline_files: list[SandboxInlineFile] = Field(default_factory=list)
    env_allowlist: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_output_bytes: int = Field(default=65_536, ge=1024, le=1_048_576)
    return_output_files: bool = False


class SandboxOutputFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    s3_key: str = ""
    sha256: str = Field(min_length=64, max_length=64)
    content_b64: str | None = None


class SandboxExecResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exit_code: int
    stdout: str
    stderr: str
    output_files: list[SandboxOutputFile] = Field(default_factory=list)
    duration_ms: int = Field(ge=0)
    truncated: bool = False


class SandboxBundleInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    bundle_sha256: str = Field(min_length=64, max_length=64)
    cached: bool
    extracted_root: str


class SandboxHealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    active_slots: int = Field(ge=0)
    max_slots: int = Field(ge=1)
    cached_bundles: int = Field(ge=0)
