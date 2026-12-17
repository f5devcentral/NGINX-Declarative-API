# NGINX Declarative API Studio (Web UI v2 — Pure Python)

Lightweight, modern Single-Page Application (SPA) and REST API written **100% in Python** (**FastAPI** + **NiceGUI** + **Redis**) for authoring, validating, persisting, and composing **NGINX Declarative API v5.7** declarations.

## Highlights

- **Pure Python & Lightweight:** Zero Node.js/TypeScript build chain—runs as a single Uvicorn ASGI service combining FastAPI REST endpoints and a reactive NiceGUI SPA.
- **Output Profiles (`.output`):** Configure **NGINX Instance Manager** (`nms`, `2.22+`) and **NGINX One Console** (`nginxone`) targets, NGINX Plus subscription licensing, dynamic modules, and GitOps `synctime`. Stored in Redis under unique UUIDs.
- **Profiles (Redis-backed):**
  - **Authentication:** Client (`jwt`, `mtls`, `oidc`) and Upstream / Source-of-Truth (`token`: `bearer`, `basic`, `header`, and `mtls`)
  - **Authorization:** JWT claims RBAC with multi-value/regex matching (`401` / `403`)
  - **Rate Limiting:** Shared memory zones and request rates
  - **DNS Resolvers:** Dynamic IPv4/IPv6 resolver profiles
  - **F5 WAF Policies & Log Profiles:** Versioned `app_protect` policies and v5.7 security log profiles (inline JSON paste or Source-of-Truth URL with Upstream/SoT authentication)
  - **TLS:** Reusable TLS certificates and private keys (inline PEM paste or Source-of-Truth URL with Upstream/SoT authentication)
  - **Cache Profiles:** Shared-memory & disk proxy response caching zones (`.declaration.http.cache[]`)
- **API Gateway Visual Builder (`v5.7`):**
  - Import & validate **OAS 2.0 (Swagger 2.0)**, **OAS 3.0.x**, **OAS 3.1.x**, and **OAS 3.2.x** (YAML, JSON, file upload, or remote GitOps URL)
  - Toggle all v5.7 contract enforcement switches (`enforce_methods`, `enforce_bodies` `njs` JSON Schema validation, `enforce_parameters`, `enforce_response_codes`, `strip_uri`)
  - Attach reusable Redis profiles with per-URI path scoping, Developer Portals (`Redocly`, `Backstage`, `ReadMe`), and `Moesif` visibility
- **Reverse Proxy / Load Balancer Visual Builder (`v5.7`):**
  - **Layer 7 HTTP/HTTPS:** Upstream origin pools, weights, cookie stickiness, active health checks, location match modifiers, request/response header manipulation, and Redis profile attachment
- **Stream Servers Visual Builder (`v5.7` — TCP & UDP):**
  - Dedicated **Layer 4 Stream** deployment builder (`.declaration.layer4`) for TCP and UDP applications (databases, Redis, DNS, Syslog, messaging), supporting origin pools, weights, `max_conns`, passive health parameters, TLS over TCP + mTLS, dynamic DNS resolvers, stream snippets, and custom stream log formats
- **Dark & Light Themes + Contextual Tooltips + Safe Deletion:** High-contrast dual-theme badges, above-element contextual help tooltips across all inputs, confirmation popups before deleting Redis entities, and live top status bar counters.

---

## REST API Endpoints

Interactive OpenAPI documentation is served automatically at `/docs` and `/redoc`.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/v1/status` | Redis health, latency, and counts of outputs, profiles, and deployments |
| `POST` | `/api/v1/openapi/validate` | Parse and validate OAS `2.0`, `3.0.x`, `3.1.x`, `3.2.x` specs |
| `GET` / `POST` | `/api/v1/outputs` | List or create Output Profiles in Redis |
| `GET` / `PUT` / `DELETE` | `/api/v1/outputs/{output_id}` | Inspect, update, or delete an Output Profile by unique ID |
| `GET` | `/api/v1/outputs/{output_id}/declaration` | Retrieve the declarative `.output` JSON object (also `/output`) |
| `GET` | `/api/v1/profiles` | List all reusable profiles grouped by category |
| `GET` / `POST` | `/api/v1/profiles/{category}` | List or create profiles in `authentication`, `authorization`, `rate_limit`, `resolvers`, `waf`, `certificates`, `cache` |
| `GET` / `PUT` / `DELETE` | `/api/v1/profiles/{category}/{profile_id}` | Inspect, update, or delete a reusable profile |
| `GET` / `POST` | `/api/v1/deployments` | List or save `api_gateway`, `reverse_proxy`, or `stream` deployments in Redis |
| `GET` / `PUT` / `DELETE` | `/api/v1/deployments/{deployment_id}` | Inspect, update, or delete a Deployment by unique ID |
| `GET` | `/api/v1/deployments/{deployment_id}/declaration` | Retrieve the compiled `.declaration` JSON section for a Deployment |
| `GET` | `/api/v1/declarations/full?output_id={oid}&deployment_id={did}` | Retrieve the complete v5.7 `ConfigDeclaration` JSON (`{"output": ..., "declaration": ...}`) ready for `POST /v5.7/config` (also `/api/v1/deployments/{did}/full/{oid}`) |
| `POST` | `/api/v1/declarations/publish` | Compose and push a full declaration directly to `/v5.7/config` |

---

## Quickstart

### Run Locally

```bash
cd contrib/webui
pip install -r requirements.txt
REDIS_HOST=localhost REDIS_PORT=6379 uvicorn app.main:app --host 0.0.0.0 --port 8080
```

Open `http://localhost:8080` in Chrome (REST API docs at `http://localhost:8080/docs`).

### Run Automated Tests

```bash
cd contrib/webui
pip install -r requirements.txt pytest pytest-asyncio pytest-cov fakeredis
pytest -v
```

### Build & Run Container

```bash
docker build -t nginx-dapi-webui ./contrib/webui
docker run -p 8080:8080 -e REDIS_HOST=host.docker.internal -e REDIS_PORT=6379 nginx-dapi-webui
```
