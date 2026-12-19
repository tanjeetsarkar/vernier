# Local SearXNG (`web_search`)

Optional self-hosted [SearXNG](https://docs.searxng.org/) container for Omni-BI's opt-in `web_search` tool. Omni-BI itself does not require Docker; this directory is only needed if you want to run a local SearXNG instance with JSON API enabled.

## Quick start

1. Create `web_search/.env` (gitignored) from `.env.example` with a random secret:

   ```bash
   cp web_search/.env.example web_search/.env
   ```

   Set `SEARXNG_SECRET` to the output of `openssl rand -hex 32`.

2. Start the container:

   ```bash
   docker compose -f web_search/compose.yaml up -d
   ```

3. Verify the health endpoint and JSON search API:

   ```bash
   curl -fsS http://127.0.0.1:8888/healthz
   curl -fsS "http://127.0.0.1:8888/search?q=python+programming&format=json&safesearch=1" | head -c 500
   ```

4. Connect Omni-BI by setting these values in the root `.env`:

   ```dotenv
   WEB_SEARCH_PROVIDER=searxng
   WEB_SEARCH_URL=http://127.0.0.1:8888
   ```

## Notes

- Bound to `127.0.0.1` only (`SEARXNG_HOST_PORT` defaults to `8888`).
- `settings.yml` enables `html` and `json` formats (required by `omni_bi.net.search.SearxngProvider`).
- Stop with `docker compose -f web_search/compose.yaml down`.
