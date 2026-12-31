"""Unified Python operations CLI groups (`compose`, `k8s`, `cloud`) replacing bash scripts."""

from omni_bi.ops.cloud import cloud_app
from omni_bi.ops.compose import compose_app
from omni_bi.ops.k8s import k8s_app

__all__ = ["cloud_app", "compose_app", "k8s_app"]
