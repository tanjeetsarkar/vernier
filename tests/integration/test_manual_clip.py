"""Blocked acquisitions are not documents; user clips supply local, project-scoped evidence."""

import hashlib
from io import BytesIO

import httpx
import pytest
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from omni_bi.services import Services
from tests.helpers import Route

PAYWALL = b"""<html><head><meta property="og:title" content="Rail service study">
<script type="application/ld+json">{"isAccessibleForFree": false}</script></head>
<article><p>Not evidence: privatecanary for this paywall.</p></article></html>"""
CLIP = "<article><p>Clip evidence: ridership increased by fifteen percent.</p></article>"


async def block(client: httpx.AsyncClient, routes: dict[str, Route], project_id: str) -> str:
    url = "https://news.example.com/paywalled-report"
    routes[url] = (200, {"content-type": "text/html"}, PAYWALL)
    response = await client.post(
        "/v1/ingest", json={"project_id": project_id, "plugin": "web_url", "params": {"url": url}}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert not data["documents"]
    [source] = data["blocked_sources"]
    assert source["ui_state"] == "paywall"
    assert source["metadata"]["title"] == "Rail service study"
    assert source["snapshot_sha256"] == hashlib.sha256(PAYWALL).hexdigest()
    return source["id"]


def pdf_clip(buffer: BytesIO) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=240, height=72)
    resources = DictionaryObject()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    resources[NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
    page[NameObject("/Resources")] = resources
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 4 30 Td (Regional transit evidence) Tj ET")
    page.replace_contents(content.flate_encode())
    writer.write(buffer)


async def test_html_clip_resolves_only_in_own_project(
    client: httpx.AsyncClient, services: Services, fetch_routes: dict[str, Route]
) -> None:
    project = (await client.post("/v1/projects", json={})).json()["id"]
    source = await block(client, fetch_routes, project)
    path = f"/v1/projects/{project}"
    fields = {"blocked_source_id": (None, source), "html": (None, CLIP)}
    assert (
        await client.post("/v1/projects/prj_default/manual-clip", files=fields)
    ).status_code == 404
    assert (await client.get("/v1/projects/prj_default/blocked-sources")).json() == []
    assert await services.store.search_documents("privatecanary", project_id=project) == []
    fetch_routes.clear()
    response = await client.post(f"{path}/manual-clip", files=fields)
    assert response.status_code == 200, response.text
    data = response.json()
    doc = data["document"]
    assert data["source"]["ui_state"] == "normal"
    assert data["source"]["resolved_document_id"] == doc["id"]
    clip_hash = hashlib.sha256(CLIP.encode()).hexdigest()
    assert data["source"]["clip_sha256"] == doc["metadata"]["raw_blob"] == clip_hash
    assert doc["metadata"]["acquisition_method"] == "manual_clip"
    assert services.blobs.path_for(clip_hash).read_bytes() == CLIP.encode()
    assert "ridership increased" in doc["content_md"]
    assert [
        hit.doc_id for hit in await services.store.search_documents("ridership", project_id=project)
    ] == [doc["id"]]
    again = await client.post(f"{path}/manual-clip", files=fields)
    assert again.status_code == 200 and again.json()["document"]["id"] == doc["id"]
    second = await client.post(f"{path}/manual-clip", files=fields | {"html": (None, CLIP + "x")})
    assert second.status_code == 409
    assert await services.store.get_document(doc["id"]) is None


@pytest.mark.parametrize("mime", ["application/pdf", "image/png"])
async def test_file_clip_is_validated_and_content_addressed(
    client: httpx.AsyncClient, services: Services, fetch_routes: dict[str, Route], mime: str
) -> None:
    source = await block(client, fetch_routes, "prj_default")
    buffer = BytesIO()
    if mime == "application/pdf":
        pdf_clip(buffer)
        suffix = ".pdf"
    else:
        Image.new("RGB", (40, 20), "white").save(buffer, format="PNG")
        suffix = ".png"
    raw = buffer.getvalue()
    path = "/v1/projects/prj_default"
    response = await client.post(
        f"{path}/manual-clip",
        files={"blocked_source_id": (None, source), "file": ("clip" + suffix, raw, mime)},
    )
    assert response.status_code == 200, response.text
    metadata = response.json()["document"]["metadata"]
    assert metadata["content_type"] == mime and metadata["acquisition_method"] == "manual_clip"
    assert metadata["raw_blob"] == hashlib.sha256(raw).hexdigest()
    assert services.blobs.path_for(metadata["raw_blob"]).read_bytes() == raw
    if mime == "application/pdf":
        assert "Regional transit evidence" in response.json()["document"]["content_md"]
    preview = await client.get(f"{path}/nodes/{source}/thumbnail")
    if mime == "image/png":
        assert preview.status_code == 200
        assert preview.headers["content-type"] == "image/png"
        assert Image.open(BytesIO(preview.content)).size == (40, 20)
    else:
        assert preview.status_code == 404
    assert (await client.get(f"{path}/blocked-sources")).json()[0]["ui_state"] == "normal"


async def test_invalid_clip_does_not_resolve_source(
    client: httpx.AsyncClient, services: Services, fetch_routes: dict[str, Route]
) -> None:
    source = await block(client, fetch_routes, "prj_default")
    services.settings.upload_max_bytes = 100
    path = "/v1/projects/prj_default"
    fields = {"blocked_source_id": (None, source)}
    for raw, status in [(b"%PDF-not-a-pdf", 422), (b"x" * 200, 413), (b"a" * 20_000, 413)]:
        res = await client.post(f"{path}/manual-clip", files=fields | {"file": ("clip.pdf", raw)})
        assert res.status_code == status, res.text
    assert (await client.get(f"{path}/blocked-sources")).json()[0]["ui_state"] == "paywall"
