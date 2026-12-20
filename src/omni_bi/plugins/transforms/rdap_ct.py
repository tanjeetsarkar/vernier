"""Exact DNS-name RDAP and certificate observations; no wildcard or enumeration."""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from itertools import islice
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, Field

from omni_bi.investigation_models import CanonicalEntity, EntitySchema, RawSnapshot, TransformResult
from omni_bi.net.acquisition import AcquisitionError
from omni_bi.net.egress import EgressError
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.transforms._evidence import Evidence, StrictInput, obj, rows, text

_BOOTSTRAP_URL = "https://data.iana.org/rdap/dns.json"
_RDAP = "RDAP Domain Registration"
_CT = "crt.sh Certificate Transparency"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_CACHE_TTL = 86_400
_CACHE_LIMIT = 64
_MAX_CERTIFICATES = 10
_TIMEOUT_SECONDS = 10


class RdapCtInput(StrictInput):
    domain: str | None = Field(
        default=None,
        min_length=3,
        max_length=254,
        pattern=r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\.?$",
        description="An exact ASCII/Punycode DNS name",
    )
    include_ct: bool = True
    max_certificates: int = Field(default=5, ge=1, le=_MAX_CERTIFICATES)


def _domain(value: object) -> str | None:
    name = text(value).lower().removesuffix(".")
    labels = name.split(".")
    if (
        len(name) > 253
        or len(labels) < 2
        or not all(_LABEL.fullmatch(label) for label in labels)
        or labels[-1].isdigit()
        or labels[-1] in {"local", "localhost", "invalid", "test", "example", "internal", "onion"}
    ):
        return None
    return name


def _rdap_url(bootstrap: object, domain: str) -> str | None:
    services = obj(bootstrap).get("services")
    if not isinstance(services, list):
        return None
    matches: list[tuple[int, str]] = []
    for service in services:
        if not isinstance(service, list) or len(service) != 2:
            continue
        suffixes, urls = service
        if not isinstance(suffixes, list) or not isinstance(urls, list):
            continue
        length = max(
            (
                len(normalized)
                for suffix in suffixes
                if (normalized := text(suffix, 253).lower().strip("."))
                and domain.endswith(f".{normalized}")
            ),
            default=0,
        )
        if not length:
            continue
        for url in urls:
            if not isinstance(url, str):
                continue
            try:
                base = httpx.URL(url)
            except httpx.InvalidURL:
                continue
            if (
                base.scheme == "https"
                and base.host
                and not (base.userinfo or base.query or base.fragment)
            ):
                path = f"{base.path.rstrip('/')}/domain/{domain}"
                matches.append((length, str(base.copy_with(path=path))))
                break
    return max(matches, key=lambda entry: entry[0])[1] if matches else None


@dataclass(frozen=True)
class Certificate:
    id: str
    issuer: str
    not_before: str
    not_after: str


@dataclass(frozen=True)
class CachedCertificates:
    expires_at: float
    records: list[Certificate]
    snapshot: RawSnapshot


class RdapCtTransform:
    name = "rdap_ct"
    description = "Look up RDAP registration and certificate evidence for one exact public domain."
    input_schemas: tuple[EntitySchema, ...] = ("Domain", "Organization")
    cache_ttl_seconds = 3600
    version = "1"
    uses_web = True
    InputSchema: type[BaseModel] = RdapCtInput

    def __init__(self) -> None:
        self._ct_cache: OrderedDict[tuple[str, str], CachedCertificates] = OrderedDict()

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: RdapCtInput
    ) -> TransformResult:
        evidence = Evidence(ctx)
        if not evidence.web_allowed():
            return evidence.result
        known = _domain(entity.identifiers.get("domain"))
        if known is None and entity.schema_type == "Domain":
            known = _domain(entity.primary_name)
        domain = _domain(params.domain) if params.domain is not None else known
        if not domain or (known is not None and known != domain):
            evidence.note(
                "Provide one exact domain matching the selected entity's domain, if known."
            )
            return evidence.result
        target: str | None = (
            entity.id if entity.schema_type == "Domain" and known == domain else None
        )
        url: str | None = None
        try:
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                bootstrap = await evidence.public_json(_BOOTSTRAP_URL, "IANA RDAP Bootstrap")
                if bootstrap is None:
                    return evidence.result
                url = _rdap_url(bootstrap[0], domain)
                if url is None:
                    evidence.note(
                        "IANA has no HTTPS RDAP service for this domain's suffix.", level="info"
                    )
                    return evidence.result
                target = await self._registration(evidence, url, domain, target) or target
        except TimeoutError:
            evidence.mark_failure()
            evidence.note("RDAP lookup timed out.")
        if url is not None and params.include_ct:
            await self._certificates(evidence, domain, target, params.max_certificates)
        return evidence.result

    async def _registration(
        self, evidence: Evidence, url: str, domain: str, target: str | None
    ) -> str | None:
        retrieved = await evidence.public_json(url, _RDAP)
        if retrieved is None:
            return None
        body, snapshot = retrieved
        record = obj(body)
        if _domain(record.get("ldhName")) != domain:
            evidence.note("RDAP did not return an exact registered domain match.", level="info")
            return None
        target = target or evidence.candidate("Domain", domain, "domain", domain)
        evidence.statement(target, "domain", domain, _RDAP, snapshot, reliability="A")
        statuses = record.get("status")
        if isinstance(statuses, list):
            for status in statuses[:20]:
                evidence.statement(target, "rdap_status", status, _RDAP, snapshot)
        for event in islice(rows(record.get("events")), 20):
            prop = {
                "registration": "rdap_registration_date",
                "expiration": "rdap_expiration_date",
                "last changed": "rdap_last_changed",
            }.get(text(event.get("eventAction")))
            if prop:
                evidence.statement(target, prop, event.get("eventDate"), _RDAP, snapshot)
        return target

    async def _certificates(
        self, evidence: Evidence, domain: str, target: str | None, limit: int
    ) -> None:
        url = f"https://crt.sh/?{urlencode({'q': domain, 'output': 'json'})}"
        key = (evidence.ctx.project_id, domain)
        try:
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                outcome = await evidence.ctx.acquisition.acquire(url, kind="api")
        except TimeoutError:
            cached = await self._fallback(evidence, key)
        except AcquisitionError as exc:
            transient = str(exc).startswith(
                (
                    "public acquisition timed out",
                    "public acquisition failed",
                    "fetch failed with HTTP 5",
                )
            )
            cached = await self._fallback(evidence, key) if transient else None
        except EgressError:
            cached = None
        else:
            if outcome.blocked is not None:
                self._ct_cache.pop(key, None)
                await evidence.blocked(url, outcome)
                return
            decoded = await evidence.decode_json(outcome.snapshot, _CT)
            if decoded is None:
                return
            body, snapshot = decoded
            if not isinstance(body, list):
                evidence.mark_failure()
                evidence.note("crt.sh returned an unexpected certificate response.")
                return
            cached = CachedCertificates(
                time.monotonic() + _CACHE_TTL, _exact_certs(body, domain), snapshot
            )
            self._ct_cache[key] = cached
            self._ct_cache.move_to_end(key)
            if len(self._ct_cache) > _CACHE_LIMIT:
                self._ct_cache.popitem(last=False)
        if cached is None:
            evidence.mark_failure()
            evidence.note("crt.sh certificates could not be acquired.")
            return
        if cached.records:
            target = target or evidence.candidate("Domain", domain, "domain", domain)
            _certificate_evidence(evidence, target, domain, cached.records[:limit], cached.snapshot)

    async def _fallback(
        self, evidence: Evidence, key: tuple[str, str]
    ) -> CachedCertificates | None:
        cached = self._ct_cache.get(key)
        if cached is None:
            return None
        if cached.expires_at <= time.monotonic() or not await asyncio.to_thread(
            evidence.ctx.blobs.exists, cached.snapshot.sha256
        ):
            self._ct_cache.pop(key, None)
            return None
        self._ct_cache.move_to_end(key)
        evidence.add_snapshot(cached.snapshot)
        evidence.note(
            "crt.sh was temporarily unavailable; using the last public snapshot.", level="info"
        )
        return cached


def _exact_certs(payload: object, domain: str) -> list[Certificate]:
    matches: dict[str, Certificate] = {}
    for row in rows(payload):
        cert_id = text(row.get("id"))
        if not re.fullmatch(r"[0-9]{1,20}", cert_id) or cert_id in matches:
            continue
        names = text(row.get("name_value"), 10_000).splitlines()
        names.append(text(row.get("common_name")))
        if not any(_domain(name) == domain for name in names):
            continue
        matches[cert_id] = Certificate(
            id=cert_id,
            issuer=text(row.get("issuer_name")),
            not_before=text(row.get("not_before"), 50),
            not_after=text(row.get("not_after"), 50),
        )
        if len(matches) == _MAX_CERTIFICATES:
            break
    return list(matches.values())


def _certificate_evidence(
    evidence: Evidence,
    domain_id: str,
    domain: str,
    records: list[Certificate],
    snapshot: RawSnapshot,
) -> None:
    for cert in records:
        certificate = evidence.candidate(
            "Document", f"Certificate {cert.id} for {domain}", "crtsh_id", cert.id
        )
        claims = [
            evidence.statement(certificate, prop, value, _CT, snapshot)
            for prop, value in (
                ("certificate_dns_name", domain),
                ("certificate_issuer", cert.issuer),
                ("certificate_not_before", cert.not_before),
                ("certificate_not_after", cert.not_after),
                ("public_url", f"https://crt.sh/?id={cert.id}"),
            )
        ]
        evidence.link(
            domain_id, certificate, "named_in_certificate", claims, status="verified", confidence=90
        )


PLUGINS = [RdapCtTransform()]
