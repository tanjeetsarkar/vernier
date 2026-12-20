# Starter transform scope

All web adapters require the caller's public-web opt-in. They use Vernier's bounded acquisition
pipeline; they do not retry a publisher block through another reader, acquire linked files, or
write canonical entities. Returned raw hashes identify source blobs in the workspace, which can
include provider fields that aren't extracted into statements. Search snippets are never evidence.

| Transform | Supported | Not included |
| --- | --- | --- |
| `sec_edgar` | Exact CIK, recent submissions, and optional latest-filed `Assets`, `Revenues`, and `NetIncomeLoss` US-GAAP USD facts. Set `OMNI_CONTACT_USER_AGENT` with an organization name and contact email. Shared per-domain acquisition throttling is below SEC's 10 requests/second ceiling. | Ticker/name search, historical shards, filing downloads, other XBRL taxonomies/units, comprehensive financial comparisons. Company Facts can exceed the configured HTTP byte cap. |
| `rdap_ct` | One exact ASCII/Punycode domain via IANA's HTTPS RDAP bootstrap and optional crt.sh JSON. Only exact names are emitted, not other names from certificate SANs. A bounded, project-scoped 24-hour in-memory fallback is available for a transient crt.sh failure, never a publisher block. | Domain ownership inference, registration contact details, WHOIS, wildcard/subdomain enumeration, DNS probing, or certificate deployment/validity validation. |
| `healthcare_npi_cms` | Check-digit-validated NPI and type; NPPES professional details and optional CMS Doctors and Clinicians group listings for individual providers. | Name search, facility CMS datasets, exact addresses/contact details, or personal/patient data extraction. |
| `wikidata_academic` | Exact Wikidata REST item (English label/description), OpenAlex author/institution/work ID, and PubMed ESummary PMID. OpenAlex and PubMed require `OPENALEX_API_KEY` and `NCBI_API_KEY` respectively. | SPARQL/name search, citation graph traversal, abstracts/full text, or joining publications to people by name. |
| `local_exiftool` | Read-only metadata from a project-linked JPEG, PNG, TIFF, or WebP `Document` blob (`raw_blob`). ExifTool reads a bounded copy on stdin; no path is accepted. | Writing metadata, arbitrary files, PDF/video/audio, embedded GPS coordinates, serial numbers, or author details. |
| `web_pivot` | Explicit minimized query via the configured search provider; acquire only returned URLs and record blocked outcomes without treating snippets as evidence. | Caller-supplied fetch URLs, automatically sending the selected entity's name/details, or asserting that fetched pages describe the entity. |
