# GLAPP MAPE Modernization Plan (v2026 branch)

Status: Phase 1 + Phase 2 executed on branch `v2026`. Phase 3 deferred (to be executed separately).

Original branches (`master`, `dev`, `burlap3`, etc.) are kept intact; all changes live on `v2026`.

## Background / architecture recap

MAPE is the autonomic management component of the GLAPP/SAILS research platform (UZH, ~2016).

Runtime flow (`ch.uzh.glapp.MainLoop`):

1. Read `config.txt` (`sailsServerIP`, `suppressActionToSails`, `prometheusServerIP` fallback).
2. `SailsRetriever.getPrometheusUrl()` -> `GET http://<sails>:1337/host/getPrometheusUrl`,
   response parsed with `str.substring(21, str.length()-8)` (SailsRetriever.java:53).
3. Loop every 5 s:
   - `GET /application/getAppInfo` -> list of apps; keep those with status `deployed`.
   - `GET /policy?app_id=...` -> rules; skip app if none.
   - `MapeUtils.healthiness(appId, 10, 10, 10, false)`:
     - `GET /application/getCellInfo` -> cells (container/organ/host labels).
     - per rule: query Prometheus (`/api/v1/query_range` with `rate(...)` PromQL,
       or `/api/v1/query` for `cost_*` gauges) and compute per-cell healthiness.
     - rule violated if >25% of applicable cells violate; violations -> `MdpTriggerObject`.
   - If violated: `BasicBehaviorMape.MyQLearningFunc("output/<appId>/")` runs a BURLAP
     tabular QLearning episode (gamma=0.99) against `MapeEnvironment`.
   - `MapeEnvironment.currentObservation()` (per RL step) calls `GET /application/getCellInfo`;
     `executeAction()` (reward) optionally POSTs to SAILS (suppressed when
     `suppressActionToSails=true`) and recomputes healthiness after a 15 s sleep.
   - Episode written to `output/<appId>/ql_0`.

Key facts discovered:

- `HttpRequest.GETConnection` retries **forever** (recursive, 5 s sleep) on IOException ->
  without a backend the app hangs in a retry loop instead of crashing.
- `MapeUtils.healthiness` calls `metricName.substring(0, 11)` unconditionally for non-cost
  metrics (MapeUtils.java:420) -> rule metric names must be >= 11 chars.
- Prometheus port is hardcoded to **19090** in `MainLoop` (matches gla-sails
  `config/bootstrap.js` default `PROMETHEUS_PORT=19090`).
- BURLAP `edu.brown.cs.burlap:burlap:3.0.0` is **not on Maven Central**; it is cached in the
  local `~/.m2/repository`. Never wipe `~/.m2`.
- docker-java 2.2.0 is only referenced by `DockerRetriever`, which is not used by the
  MainLoop path (dead code from the swarm era).
- No unit tests exist; `ch.uzh.glapp.Test` is a scratch class.

Sibling repos (parent folder `C:\Users\Adrian\dev\glapp`):

- `gla-sails` - Sails.js 0.12 backend (Mongo + dockerode/swarm). MAPE-relevant endpoints:
  - `GET /application/getAppInfo` -> `{"apps":[...]}` (Application model from Mongo)
  - `GET /application/getCellInfo` -> `{"cells":[...]}` (Cell model, populated organ_id/host)
  - `GET /policy?app_id=` -> `res.ok({rules:[...]})` (Rule model, populated organs)
  - `GET /host/infoMape` -> `res.ok({hosts:[...]})` (queries the **swarm** via dockerode)
  - `GET /host/prometheusUrl` -> `res.ok({prometheusUrl: URL})`
    NOTE: route name differs from what MAPE calls (`/host/getPrometheusUrl`) - see Phase 3.
  - `res.ok(data)` sends raw JSON via `res.jsonx(data)` (no `{status:...}` wrapper).
  - docker-compose: services glasails (1337), glaangular (80), mongo, mape; env
    `SWARM_HOST`, `MONGO_HOST`; swarm TLS certs mounted at `/root/.docker/machine/certs`.
  - Docker Hub image `glapp/gla-sails` still exists (last updated 2016-09-04, ~2.8 GB).
- `metrics-server` - old Sails 0.11 app; per-machine metrics exporter (scraped by Prometheus
  on `:18080` per `docker-swarm-creation/prometheus_template.yml`). Not runnable on modern
  Node; to be replaced by a fake exporter in Phase 3.
- `docker-swarm-creation` - scripts for a multi-cloud Docker Swarm (AWS/DO/Azure/Google via
  docker-machine). Cannot be reproduced without cloud accounts; a local Docker Desktop swarm
  with manually labeled nodes can imitate it.

---

## Phase 1 - Build with OpenJDK 25 (DONE)

Problem: `pom.xml` sets `<source>1.7</source>/<target>1.7</target>`; javac 25 rejects
source/target 7 (minimum 8). No other JDK-25 incompatibilities found (no `sun.*`, no
removed APIs; log4j 1.2.17 and Gson 2.8.9 run fine on 25).

Changes:

1. `pom.xml`: replace compiler `<source>/<target>1.7</source>` block with
   `<maven.compiler.release>8</maven.compiler.release>`.
2. Build with scoop Maven 3.10.3 (already on JDK 25.0.5):
   `~/scoop/apps/maven/current/bin/mvn package`
   -> `target/mainloop-jar-with-dependencies.jar`
3. Smoke test: run the jar without a backend; expected behavior is the infinite
   "Connection could not be established. Retrying in 5 secs." loop, which proves the fat
   jar loads and runs on JDK 25 (BURLAP, Gson, log4j all initialize). Stop with Ctrl-C.

Notes:

- `maven-jar-plugin` 2.4 kept as-is (works under Maven 3.10); bump only if it breaks.
- Do NOT delete `~/.m2` (burlap 3.0.0 lives only there).

## Phase 2 - Mock backend, full MAPE loop (DONE)

Goal: run the complete Monitor->Analyze->Plan cycle without SAILS/Prometheus, with zero
changes to the Java sources. Response shapes mirror the real gla-sails controllers.

Deliverable: `mock-backend/mock_backends.py` (Python 3 stdlib only, no dependencies).

### SAILS mock - 127.0.0.1:1337

| Endpoint | Response |
|---|---|
| `GET /host/getPrometheusUrl` | padded JSON so that `substring(21, len-8)` yields exactly `127.0.0.1` |
| `GET /application/getAppInfo` | `{"apps":[{"id":"app0001","status":"deployed","name":"voting-app"}]}` |
| `GET /policy?app_id=app0001` | `{"rules":[{...}]}` - one rule, metric `process_cpu_seconds_total` (>= 11 chars), operator `1` (greater-than), low `value`, `weight` "1", `organs:[{"id":"organ0001"}]` |
| `GET /application/getCellInfo` | `{"cells":[...]}` - 3 cells (us/eu/asia), each with `id`, `container_id`, `isProxy:false`, `organ_id:{id,name}`, `host:{labels:{provider,region,tier}}` |
| `GET /host/infoMape` | `{"hosts":[...]}` - hosts across providers (amazonec2/digitalocean/azure/google), regions (us/eu/asia), tiers (1/2/3) with the same label structure |

The `getPrometheusUrl` padding: MAPE does `str.substring(21, str.length()-8)`. The mock
serves a 38-char response `{"prometheusUrl":"127.0.0.1        "}`-style payload where the
slice `[21, len-8)` is exactly `127.0.0.1` (9 chars -> total length 21+9+8 = 38). The exact
string is computed in code with an assertion so drift is caught.

### Prometheus mock - 127.0.0.1:19090

| Endpoint | Behavior |
|---|---|
| `GET /api/v1/query_range?query=rate(...)` | matrix result with a few `[timestamp, "value"]` points; CPU values kept **above** the rule threshold so the rule is violated; values vary slightly per request so each loop iteration re-triggers |
| `GET /api/v1/query?query=cost_...` | instant vector result using gauges parsed from `../cost/metrics` (falling back to built-in defaults) |

Response envelopes follow the real Prometheus API shapes expected by the Gson DTOs
(`PrometheusDataObject.data.result[]` with `values` for range, `value` for instant).

### Run instructions

```sh
# terminal 1 - from repo root
python mock-backend/mock_backends.py

# terminal 2 - from repo root
java -jar target/mainloop-jar-with-dependencies.jar
```

`config.txt` (committed on v2026 with mock values):

```
sailsServerIP=127.0.0.1
suppressActionToSails=true
prometheusServerIP=127.0.0.1
```

Expected log sequence per 5 s cycle:

1. `Application status: app0001 deployed`
2. `Stage 1: Get data and compute healthiness value` + per-cell comparisons (not compliant)
3. `Stage 2: Perform MDP` + BURLAP QLearning steps; each RL action prints
   `Move action (...)` (suppressed) and sleeps 15 s (by design, `MapeEnvironment` reward path)
4. `Steps in episode: N`, episode file written to `output/app0001/ql_0`
5. `####### Wait 5 secs before starting next MAPE loop.`

Verification: `output/app0001/ql_0` exists and grows per cycle; no stack traces other than
expected ones.

## Phase 3 - Real SAILS stack (DEFERRED - execute later)

Goal: replace the mocks with the authentic gla-sails backend + real Prometheus.
Patching either repo is allowed (gla-sails preferred; MAPE stays pristine apart from pom).

### 3.1 Local swarm

1. `docker swarm init` (Docker Desktop).
2. Label the node to imitate cloud hosts, e.g.:
   `docker node update --label-add provider=amazonec2 --label-add region=us --label-add tier=2 <node>`
   (add more nodes/labels as needed so `DockerService.getHostInfo` returns a usable host set;
   MAPE expects labels `provider` in {amazonec2,digitalocean,azure,google}, `region` in
   {us,eu,asia}, `tier` in {1,2,3}).
3. Verify dockerode can reach the swarm: Docker Desktop exposes the swarm API on
   `localhost:3376` with TLS certs under `%USERPROFILE%\.docker`; the 2016 sails image
   expects certs at `/root/.docker/machine/certs` (mount accordingly).

### 3.2 SAILS + Mongo

1. Run `glapp/gla-sails` image (or rebuild from `../gla-sails` on a `node:6`-era base if the
   2016 image is rotting) together with `mongo:3.2` (old `sails-mongo` driver vs modern
   Mongo is a known risk - pin 3.2).
2. Env: `SWARM_HOST=<desktop-ip>:3376`, `MONGO_HOST=mongo`, `PROMETHEUS_URL=127.0.0.1:19090`
   (bootstrap.js default port is already 19090).
3. Seed Mongo with the Phase-2 dataset (same IDs) - Application (`status:"deployed"`),
   Organ, Cell (with `container_id`, `isProxy:false`, host/organ refs), Rule, Host - via
   `docker exec -it <mongo> mongosh` (or `mongo` shell on 3.2). Sails model attribute names
   are the Mongo field names (camelCase as in `api/models/*.js`).

### 3.3 Metrics pipeline

1. Real Prometheus: `prom/prometheus` image, config scraped from
   `../docker-swarm-creation/prometheus_template.yml` (replace MACHINE_x targets),
   host port mapping **19090:9090** (MAPE hardcodes 19090).
2. Replace the un-runnable 2016 `metrics-server` with a tiny fake exporter (Python/Go)
   serving the series MAPE queries:
   - `process_cpu_seconds_total{id="/docker/<container_id>"}` (and any other rule metrics)
   - `cost_<provider>_<region>_tier<n>` gauges (from `cost/metrics`)
   - optionally `click_count_us` / `click_count_eu` if click rules are seeded.
   Scrape it via a static_configs job.

### 3.4 Known mismatches to fix (patch gla-sails or MAPE)

1. **Route name**: MAPE calls `/host/getPrometheusUrl`; gla-sails routes
   `GET /host/prometheusUrl` (routes.js:74). Add an alias route in gla-sails
   (`'GET /host/getPrometheusUrl': 'HostController.getPrometheusUrl'`) - smallest change.
2. **Response parse**: MAPE does `str.substring(21, str.length()-8)` on the response.
   Current controller returns `{"prometheusUrl":"<host>:<port>"}` via `res.ok` -> raw JSON,
   which does not satisfy that slice. Either:
   - patch `HostController.getPrometheusUrl` to return a payload whose `[21, len-8)` slice is
     the bare Prometheus **IP** (MAPE appends `:19090` itself), or
   - patch `SailsRetriever.getPrometheusUrl` to parse JSON properly (cleaner long-term, but
     touches MAPE).
   Decide during execution; keep MAPE changes minimal.
3. **Host label source**: confirm `infrastructure.getHostInfo` reads the node labels added in
   3.1 (vs docker-machine env vars from 2016); adapt labels or patch the parser if needed.

### 3.5 Cutover + verification

1. Point MAPE at the real stack: `config.txt` -> `sailsServerIP=127.0.0.1` (published port)
   or `SAILS_HOST` env; keep `suppressActionToSails=true` first (read-only against the real
   backend), then test one real `move` action only if a real cell exists.
2. Verify the same log sequence as Phase 2, but with data served by real SAILS/Prometheus.
3. Fallback: if dockerode/TLS or image rot proves unworkable, keep the Phase-2 mocks
   (they remain runnable at any time) and document the blocker.

### Phase 3 risk register

- 2016 `glapp/gla-sails` image may not run on modern Docker Desktop (old base OS, kernel
  assumptions) -> rebuild from source on `node:6`/`node:4` image.
- `sails-mongo` 0.12 + `mongo:3.2` auth/wire-protocol issues -> use `--noauth`, legacy creds.
- dockerode 2.x TLS handshake with Docker Desktop certs (SAN mismatch: certs are issued for
  the Docker Desktop VM, connect via `localhost`/`gateway.docker.internal`).
- `nodegit` 0.14 native build fails on modern toolchains if rebuilding from source ->
  stub `require("nodegit")` (only used by app-deploy-from-git flow, not by MAPE endpoints).