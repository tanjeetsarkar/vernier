"""Shared Pydantic v2 wire contracts for Vernier v2.0 (Core <-> Harness <-> Sandbox).

This package MUST remain free of `omni_bi`, `duckdb`, and `pandera` imports so slim
Harness and Sandbox container images can depend on it directly.
"""

from vernier_contracts.jobs import (
    BatchJob,
    BatchJobStatus,
    CheckpointState,
    RunBudget,
    RunJob,
    RunLoopState,
    SubJob,
    SubJobStatus,
)
from vernier_contracts.principal import (
    INTERNAL_JWT_AUDIENCE,
    INTERNAL_JWT_ISSUER,
    PRINCIPAL_HEADER,
    SERVICE_AUTH_HEADER,
    PrincipalContext,
    Role,
    canonical_args_digest,
)
from vernier_contracts.rpc import (
    InternalActionRequest,
    InternalApprovalCreateRequest,
    InternalApprovalResponse,
    InternalAuditRequest,
    InternalToolRequest,
    InternalToolResponse,
    InternalToolSpec,
    InternalToolsResponse,
    ProjectIntelSnapshot,
    RunCommitRequest,
    RunCommitResponse,
    TokenRefreshResponse,
    TokenReissueRequest,
)
from vernier_contracts.sandbox import (
    SandboxExecRequest,
    SandboxExecResponse,
    SandboxOutputFile,
    WorkspaceFileRef,
)
from vernier_contracts.skills import (
    PluginManifest,
    PluginSourceType,
    PluginStatus,
    SkillOrigin,
    SkillSpec,
    SkillStatus,
    SkillVersion,
    TrustTier,
)

__version__ = "2.0.0"

__all__ = [
    "INTERNAL_JWT_AUDIENCE",
    "INTERNAL_JWT_ISSUER",
    "PRINCIPAL_HEADER",
    "SERVICE_AUTH_HEADER",
    "BatchJob",
    "BatchJobStatus",
    "CheckpointState",
    "InternalActionRequest",
    "InternalApprovalCreateRequest",
    "InternalApprovalResponse",
    "InternalAuditRequest",
    "InternalToolRequest",
    "InternalToolResponse",
    "InternalToolSpec",
    "InternalToolsResponse",
    "PluginManifest",
    "PluginSourceType",
    "PluginStatus",
    "PrincipalContext",
    "ProjectIntelSnapshot",
    "Role",
    "RunBudget",
    "RunCommitRequest",
    "RunCommitResponse",
    "RunJob",
    "RunLoopState",
    "SandboxExecRequest",
    "SandboxExecResponse",
    "SandboxOutputFile",
    "SkillOrigin",
    "SkillSpec",
    "SkillStatus",
    "SkillVersion",
    "SubJob",
    "SubJobStatus",
    "TokenRefreshResponse",
    "TokenReissueRequest",
    "TrustTier",
    "WorkspaceFileRef",
    "__version__",
    "canonical_args_digest",
]
