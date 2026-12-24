"""Vernier v1.0 self-hosted security: Fernet secrets, auth modes, and project RBAC."""

from omni_bi.security.auth import AuthPrincipal, Role, get_current_principal
from omni_bi.security.rbac import ROLE_RANK, has_role, require_role
from omni_bi.security.secrets import SecretsCipher, SecretsError, generate_master_key, is_encrypted

__all__ = [
    "ROLE_RANK",
    "AuthPrincipal",
    "Role",
    "SecretsCipher",
    "SecretsError",
    "generate_master_key",
    "get_current_principal",
    "has_role",
    "is_encrypted",
    "require_role",
]
