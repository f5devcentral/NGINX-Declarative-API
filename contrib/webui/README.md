# NGINX Declarative API Studio (Web UI v2 — Pure Python)

Lightweight, modern Single-Page Application (SPA) and REST API written **100% in Python** (**FastAPI** + **NiceGUI** + **Redis**) for authoring, validating, persisting, and composing **NGINX Declarative API v5.7** declarations.

## Highlights

- **Pure Python & Lightweight:** Zero Node.js/TypeScript build chain—runs as a single Uvicorn ASGI service combining FastAPI REST endpoints and a reactive NiceGUI SPA.
- **Universal UUID Identity & Rename-Safe Foreign Keys:** Every object across **Output Profiles**, **NGINX Licenses**, **Profiles**, **Deployments**, **Full Composers**, and **Source-of-Truth GitHub profiles** is assigned a unique RFC 4122 UUID upon creation. All cross-object references (`output_id`, `deployment_id`, `license_id`, deployment-to-profile references, and profile-to-profile Source-of-Truth / mTLS references) use UUIDs rather than display names, allowing object names and descriptions to be changed freely without breaking dependencies.
- **Output Profiles (`.output`):** Configure **NGINX Instance Manager** (`nms`, `2.22+`) and **NGINX One Console** (`nginxone`) targets, dynamic modules, and GitOps `synctime`. Stored in Redis under unique UUIDs.
- **NGINX Licenses (`.output.license` — Redis-Only, Never Pushed to GitHub):** Dedicated **NGINX Licenses** section for managing NGINX Plus R33+ JWT subscription licenses and usage reporting settings (`endpoint`, `token`, `ssl_verify`, `grace_period`, `proxy`, `proxy_username`, `proxy_password`) with live JWT payload decoding (`split(".")[1] | @base64d | fromjson`) and `f5_sat` expiration date inspection, expiry warning badges, rename-safe UUID identity, and attachment **by UUID** (`license_id`) in **Saved & Full Composer** so raw JWT tokens are **never** stored in Composer JSONs or synchronized to GitHub.
- **Profiles (Redis-backed):**
  - **Authentication:** Client (`jwt`, `mtls`, `oidc`) and Upstream / Source-of-Truth (`token`: `bearer`, `basic`, `header`, and `mtls`)
  - **Authorization:** JWT claims RBAC with multi-value/regex matching (`401` / `403`)
  - **Rate Limiting:** Shared memory zones and request rates
  - **DNS Resolvers:** Dynamic IPv4/IPv6 resolver profiles
  - **F5 WAF Policies & Log Profiles:** Versioned `app_protect` policies and v5.7 security log profiles (inline JSON paste or Source-of-Truth URL with Upstream/SoT authentication)
  - **TLS:** Reusable TLS certificates and private keys (inline PEM paste or Source-of-Truth URL with Upstream/SoT authentication), strict ASN.1 DER X.509 & PKCS#8/PKCS#1/SEC1 PEM validation that flags unparseable pasted or fetched certificates/keys as errored and blocks saving, live X.509 certificate metadata inspection (`CN`, Subject/Issuer `DN`, `SANs`, Validity, Serial/Signature), `All entries` / `Certificates only` / `Keys only` search filtering in **Available Entries**, and automatic red expired (`cancel`) / yellow expiring-within-15-days (`error`) indicators in both **Available Entries** and the left navigation menu
  - **Cache Profiles:** Shared-memory & disk proxy response caching zones (`.declaration.http.cache[]`)
  - **Log Profiles:** Reusable HTTP and Stream (`layer4`) access/error logging profiles with optional custom `log_format`
  - **NGINX JavaScript (`njs`):** Reusable `njs` ES modules (`.declaration.http.njs_profiles[]`) from inline JavaScript (vertically resizable syntax-highlighted editor / `.js` upload, auto Base64-encoded) or Source-of-Truth URLs with Upstream/SoT authentication, plus built-in **Check with `njs` CLI** validation that tests the full JavaScript code while stripping ES `export` directives (preserving exact line numbers), evaluates test expressions, and inspects `-d` bytecode disassembly ([njs CLI docs](https://nginx.org/en/docs/njs/cli.html))
- **API Gateway Visual Builder (`v5.7`):**
  - Import & validate **OAS 2.0 (Swagger 2.0)**, **OAS 3.0.x**, **OAS 3.1.x**, and **OAS 3.2.x** (YAML, JSON, file upload, or remote GitOps URL)
  - Toggle all v5.7 contract enforcement switches (`enforce_methods`, `enforce_bodies` `njs` JSON Schema validation, `enforce_parameters`, `enforce_response_codes`, `strip_uri`)
  - Attach reusable Redis profiles with per-URI path scoping, custom `njs` hooks (`http`, `servers[]`, and `locations[]`), Developer Portals (`Redocly`, `Backstage`, `ReadMe`), and `Moesif` visibility
- **Reverse Proxy / Load Balancer Visual Builder (`v5.7`):**
  - **Layer 7 HTTP/HTTPS:** Upstream origin pools, weights, cookie stickiness, active health checks, location match modifiers, request/response header manipulation, NGINX JavaScript (`njs`) hooks (`js_content`, `js_header_filter`, `js_body_filter`, `js_periodic`, `js_set`, `js_preload_object`), and Redis profile attachment
- **Stream Servers Visual Builder (`v5.7` — TCP & UDP):**
  - Dedicated **Layer 4 Stream** deployment builder (`.declaration.layer4`) for TCP and UDP applications (databases, Redis, DNS, Syslog, messaging), supporting origin pools, weights, `max_conns`, passive health parameters, TLS over TCP + mTLS, dynamic DNS resolvers, stream snippets, and custom stream log formats
- **Interactive Deployment Layout Graph (`v5.7`):** Open a Sugiyama-layered, crossing-minimized Mermaid-style interactive dependency graph (`account_tree` icon in **Available Entries** or **Layout Graph** button) for any API Gateway, Reverse Proxy / LB, or Stream deployment—zoom in/out with the mouse wheel, pan the canvas and drag nodes with full pan/zoom and node position persistence across clicks and saves, route multi-layer edges cleanly around intermediate boxes without overlaps, resize vertically via the horizontal splitter divider, switch between **Horizontal** (`↔`) and **Vertical** (`↕`) layouts, view non-empty profile descriptions inside boxes, and click any node to edit it below while keeping the graph open.
- **Multi-Repository GitHub Source of Truth (`Source of Truth -> GitHub`):** Configure multiple GitHub repository profiles (Organization, Repository, Personal Access Token, Branch, and optional repository subdirectory—automatically created during the first push if it does not yet exist on the repository) with a 4-stage **Verify Repo & PAT** modal (`Connecting` / `Authentication` / `Checking Branch` / `Checking Subdirectory & Layout`) available during both creation and editing, pull Output Profiles, Profiles, Deployments, and Full Composers into local Redis (with pre-pull repository confirmation and a 4-stage `Connecting` / `Authentication` / `Fetching` / `Importing to Redis` progress modal), track local edits and newly created local objects as needing to be pushed with coloured icons, left-menu badges, and a top-bar GitHub commit reminder button, resync individual modified entries back to their authoritative GitHub copy, and atomically commit & push changes (with a pre-push confirmation modal summarizing the target repository and object counts across Output Profiles, Profiles, Deployments, and Full Composers, followed by a 4-stage `Connecting` / `Authentication` / `Committing` / `Pushing` progress modal with live execution logs, failure evidence, and auto-generated commit messages). **To keep subscription credentials safe, NGINX Licenses strictly reside in local Redis and are never synchronized to GitHub**—Full Composer JSON files reference licenses solely by `license_id` (UUID).
- **Dark & Light Themes + Quick Search, Cloning, Rename-Safe UUID References & Mass Deletion:** Real-time case-insensitive search box in **Available Entries** with one-click clear (plus `All entries` / `Certificates only` / `Keys only` filter on TLS), individual entry selection checkboxes and `Select all` for one-click **mass deletion** across all sections, one-click entry cloning (`(clone #)`), and UUID-based cross-object linking so renaming or updating descriptions never breaks dependencies.

> [!IMPORTANT]
> **NGINX License Security (GitHub Isolation):** Entries created under **NGINX Licenses** (`.output.license`) strictly reside in local **Redis** and are **never synchronized, committed, or pushed to GitHub** in order to keep NGINX Plus JWT license tokens safe. When a **Saved & Full Composer** profile uses a license, the Full Composer JSON stores only the `license_id` UUID reference—never the actual JWT token—and injects `.output.license` dynamically from Redis only when assembling or publishing the runtime declaration.

---

## Screenshots

### Interactive Deployment Layout Graph Builder

Visualize end-to-end deployment topologies, resize the graph and editor split pane, quick-navigate across attached profiles, and edit configurations live below the graph:

<p align="center">
  <img src="docs/1.png" alt="Deployment Layout Graph Builder" width="100%">
</p>

### NGINX JavaScript (`njs`) Profile Editor & CLI Debugger

Author or import reusable `njs` ES modules in a vertically resizable syntax-highlighted editor, inspect the compiled v5.7 declaration snippet in real time, and validate/troubleshoot handlers directly with the standalone `njs` CLI:

<p align="center">
  <img src="docs/2.png" alt="NGINX JavaScript (njs) Profile Editor and njs CLI Debugger" width="100%">
</p>

### TLS Certificate & Private Key Management with Live X.509 Inspection

Filter **Available Entries** across all TLS assets, certificates only, or keys only, validate PEM structures automatically, and inspect decoded X.509 metadata (`CN`, Subject/Issuer `DN`, Validity window, `SANs`, and signature details):

<p align="center">
  <img src="docs/3.png" alt="TLS Certificate Profile Editor and X.509 Certificate Inspector" width="100%">
</p>

---

## REST API Endpoints

Interactive OpenAPI documentation is served automatically at `/docs` and `/redoc`.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/v1/status` | Redis health, latency, and counts of outputs, profiles, and deployments |
| `POST` | `/api/v1/openapi/validate` | Parse and validate OAS `2.0`, `3.0.x`, `3.1.x`, `3.2.x` specs |
| `POST` | `/api/v1/njs/check` | Validate, inspect exported handlers, evaluate test expressions, or disassemble JavaScript source via the standalone `njs` CLI |
| `POST` | `/api/v1/profiles/njs/{profile_id}/check` | Run the standalone `njs` CLI checker against a saved `njs` profile in Redis |
| `GET` / `POST` | `/api/v1/outputs` | List or create Output Profiles in Redis |
| `GET` / `PUT` / `DELETE` | `/api/v1/outputs/{output_id}` | Inspect, update, or delete an Output Profile by unique ID |
| `GET` | `/api/v1/outputs/{output_id}/declaration` | Retrieve the declarative `.output` JSON object (also `/output`) |
| `POST` | `/api/v1/licenses/inspect` | Decode an NGINX Plus JWT license token (`f5_sat`) and inspect its expiration date and claims |
| `GET` / `POST` | `/api/v1/licenses` | List or create NGINX License profiles strictly in local Redis (never pushed to GitHub) |
| `GET` / `PUT` / `DELETE` | `/api/v1/licenses/{license_id}` | Inspect, update, or delete an NGINX License profile in Redis |
| `GET` | `/api/v1/licenses/{license_id}/declaration` | Retrieve the validated `.output.license` JSON object |
| `GET` | `/api/v1/profiles` | List all reusable profiles grouped by category |
| `GET` / `POST` | `/api/v1/profiles/{category}` | List or create profiles in `authentication`, `authorization`, `rate_limit`, `resolvers`, `waf`, `certificates`, `cache`, `logging`, `njs` |
| `GET` / `PUT` / `DELETE` | `/api/v1/profiles/{category}/{profile_id}` | Inspect, update, or delete a reusable profile |
| `GET` / `POST` | `/api/v1/deployments` | List or save `api_gateway`, `reverse_proxy`, or `stream` deployments in Redis |
| `GET` / `PUT` / `DELETE` | `/api/v1/deployments/{deployment_id}` | Inspect, update, or delete a Deployment by unique ID |
| `GET` | `/api/v1/deployments/{deployment_id}/declaration` | Retrieve the compiled `.declaration` JSON section for a Deployment |
| `GET` | `/api/v1/declarations/full?output_id={oid}&deployment_id={did}&license_id={lid}` | Retrieve the complete v5.7 `ConfigDeclaration` JSON (`{"output": ..., "declaration": ...}`) with optional `.output.license` injection ready for `POST /v5.7/config` (also `/api/v1/deployments/{did}/full/{oid}`) |
| `GET` / `POST` | `/api/v1/compositions` | List or save Full Composer entries in Redis (referencing Output Profiles, Deployments, and NGINX Licenses by UUID only) |
| `GET` / `PUT` / `DELETE` | `/api/v1/compositions/{composition_id}` | Inspect, update, or delete a Full Composer entry (metadata excludes raw JWT tokens) |
| `GET` | `/api/v1/compositions/{composition_id}/declaration` | Assemble and retrieve the full v5.7 declarative JSON (with `.output.license` resolved from Redis) |
| `POST` | `/api/v1/declarations/publish` | Compose and publish a full declaration directly to `/v5.7/config` (also available in the Full Composer UI via the **Publish** button and 6-stage `DNS Resolution` / `HTTP(S) Connection` / `Sending` / `Waiting` / `Receiving` / `Results` modal) |
| `GET` / `POST` | `/api/v1/github/profiles` | List or create GitHub Source-of-Truth repository profiles |
| `GET` / `PUT` / `DELETE` | `/api/v1/github/profiles/{profile_id}` | Inspect, update, or delete a GitHub repository profile (PATs masked on read) |
| `POST` | `/api/v1/github/profiles/{profile_id}/verify` | Verify GitHub repository reachability and PAT permissions |
| `POST` | `/api/v1/github/profiles/{profile_id}/pull` | Pull Output Profiles, Profiles, Deployments, and Full Composers from GitHub into Redis |
| `GET` | `/api/v1/github/profiles/{profile_id}/changes` | List locally modified entries since pull and preview the auto-generated Git commit message |
| `POST` | `/api/v1/github/profiles/{profile_id}/push` | Commit and push modified/selected Redis objects to GitHub in an atomic commit |
| `POST` | `/api/v1/github/resync` | Discard local Redis edits on an entry and restore its authoritative version from GitHub |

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
