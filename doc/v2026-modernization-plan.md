# GLAPP MAPE Modernization Plan (v2026 branch)

Status: Phases 1, 2 and 4 executed on branch `v2026` (Phase 4 results at the end). Phase 3 deferred (to be executed separately).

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

---

## Phase 4 - Dependency upgrades (docker-java 3.2.0, gson cleanup, Dockerfile, slf4j)

Goal: move the two flagged dependencies to safe/modern versions and fix the stale build
artifacts that surround them. docker-java is referenced only by `DockerRetriever` (dead code
from the swarm era, not on the MainLoop path), so runtime risk to the MAPE loop is low; the
main work is build hygiene.

Scope:

1. `com.github.docker-java:docker-java` 2.2.0 -> **3.2.0**
2. Remove stale `lib/gson-2.5.jar` (pom already declares gson **2.8.9**; the jar is an
   unreferenced leftover - verified: no build file, Dockerfile or script references `lib/`)
3. Update `Dockerfile` from `java:7` to a Java 8+ base (docker-java 3.x requires Java 8;
   pom already sets `<release>8</release>`, so the java:7 image is already inconsistent)
4. Align slf4j with docker-java 3.2.0: `org.slf4j:slf4j-log4j12` 1.6.6 -> **1.7.36** plus an
   explicit `org.slf4j:slf4j-api` **1.7.36** pin. docker-java 3.2.0 depends on slf4j-api
   1.7.25 (verified in `docker-java-parent-3.2.0.pom`); any 1.7.x binding is API-compatible,
   and 1.7.36 is the final/newest 1.7 release (`slf4j-log4j12` does not exist in slf4j 2.x).
   Binding and API must be pinned to the same version to avoid the SLF4J version-mismatch
   warning. log4j 1.2.17 stays as the backend.

### 4.1 Implementation actions

1. `pom.xml`:
   - bump `com.github.docker-java:docker-java` to `3.2.0`.
   - bump `org.slf4j:slf4j-log4j12` from `1.6.6` to `1.7.36` and add an explicit
     `org.slf4j:slf4j-api` `1.7.36` dependency (binding and API must match exactly;
     docker-java 3.2.0 pulls slf4j-api 1.7.25 transitively).
   - leave `log4j:log4j:1.2.17` and `gson:2.8.9` unchanged.
2. Delete `lib/gson-2.5.jar` (and the `lib/` directory if it becomes empty):
   `git rm lib/gson-2.5.jar`.
3. `Dockerfile`:
   - `FROM java:7` -> `FROM maven:3.8-eclipse-temurin-8` (gives Maven + JDK 8 in one image;
     the old image installed maven via apt anyway).
   - Replace the absolute java-7 binary in `CMD` with plain `java` (on PATH in the temurin
     image): `CMD ["java", "-jar", "target/mainloop-jar-with-dependencies.jar"]`.
4. No Java source changes expected: every docker-java API used in `DockerRetriever.java`
   (`DockerClientConfig.createDefaultConfigBuilder`, `withUri`, `withDockerCertPath`,
   `DockerCmdExecFactoryImpl` + timeout/connection setters, `DockerClientBuilder.getInstance`,
   `infoCmd`, `listImagesCmd`, `listContainersCmd().withShowAll(true)`, and the
   `Info`/`Image`/`Container` getters) still exists in 3.2.0. Fix only if compilation says
   otherwise.

### 4.2 Test cases

Build/dependency checks:

1. `mvn dependency:tree` shows exactly one `docker-java` (3.2.0), no `docker-java-*` 2.x
   artifacts, and a single slf4j version: `slf4j-api` and `slf4j-log4j12` both at 1.7.36
   (docker-java's transitive slf4j-api 1.7.25 must be overridden by the explicit pin).
2. `mvn package` succeeds; `target/mainloop-jar-with-dependencies.jar` is produced.
3. Fat-jar content check: `jar tf target/mainloop-jar-with-dependencies.jar | grep -i gson`
   shows only gson 2.8.9 classes; no `gson-2.5` or duplicate gson packages; docker-java
   transport classes (`com/github/dockerjava/transport/`) are present.

Runtime checks:

4. Phase-2 regression smoke (unchanged behavior): start `mock-backend/mock_backends.py`,
   run `java -jar target/mainloop-jar-with-dependencies.jar`, confirm the documented log
   sequence and `output/app0001/ql_0` growth. (docker-java is off this path, so this proves
   no collateral damage from the pom changes.)
5. `DockerRetriever` smoke: compile-only is sufficient for CI; optionally run
   `java -cp target/mainloop-jar-with-dependencies.jar ch.uzh.glapp.DockerRetriever`
   against a local Docker Desktop swarm (Phase 3.1 setup, certs under `%USERPROFILE%\.docker`)
   and confirm `DOCKER INFO`, image list and container list print without exceptions.
   Note: the hardcoded `https://146.185.138.218:3376` URI in the source is a dead 2016 host;
   point it at the local swarm (or skip) for this test.
6. slf4j binding check: run any class that logs (e.g. the Phase-2 smoke) and confirm no
   `SLF4J: Failed to load class "org.slf4j.impl.StaticLoggerBinder"` / version-mismatch
   warnings; log4j output still appears.

Dockerfile checks:

7. `docker build -t mape-modern .` completes (mvn resolve/verify/package inside the image).
8. `docker run --rm mape-modern` starts, prints config, and enters the expected
   "Connection could not be established. Retrying in 5 secs." loop (no backend in the
   container) - same smoke as Phase 1 step 3, now on JDK 8. Stop with Ctrl-C.

### 4.3 Execution results (2026-12-30, branch v2026)

Environment: Windows 11, Temurin JDK 25.0.5 (local), scoop Maven 3.10.3, Docker Desktop
server 29.10.2 (swarm inactive), Python 3.13.13.

#### Changes made

1. `pom.xml`:
   - `com.github.docker-java:docker-java` 2.2.0 -> **3.2.0**.
   - `org.slf4j:slf4j-api` **1.7.36** added (explicit pin); `slf4j-log4j12` 1.6.6 ->
     **`org.slf4j:slf4j-reload4j:1.7.36`** (see deviation D1); `log4j:log4j:1.2.17`
     **removed** (see deviation D2); `edu.brown.cs.burlap:burlap:3.0.0` now **excludes**
     transitive `log4j:log4j:1.2.14` (see deviation D2).
   - `maven-compiler-plugin` config: `<source>8</source><target>8</target>` **and**
     `<release>8</release>` (see deviation D3).
   - gson 2.8.9 unchanged.
2. `lib/gson-2.5.jar` deleted (`git rm`); `lib/` directory removed (was its only content).
   `.classpath` (untracked) had no reference to it.
3. `Dockerfile`: `FROM java:7` + apt maven -> `FROM maven:3.8-eclipse-temurin-8`;
   `CMD` -> `["java", "-jar", "target/mainloop-jar-with-dependencies.jar"]`.
4. `.dockerignore` added (new, not in original plan): excludes `.git`, `target`, `output`,
   `doc`, `mock-backend`, `cost`, `Example*.txt`, `clickCount.txt`, `*.md`, IDE files from
   the build context (context shrinks from ~28 MB to <0.5 MB; Dockerfile only ADDs
   `pom.xml`, `src`, `config.txt`, none of which are excluded).
5. `src/main/java/ch/uzh/glapp/DockerRetriever.java`: minimal docker-java 3.x migration
   (see deviation D4) - the only Java source change in Phase 4.

#### Deviations from the plan (with rationale)

- **D1 - `slf4j-log4j12:1.7.36` does not exist as a real binding.** Its POM on Maven
  Central is a *relocation* POM: `slf4j-log4j12` 1.7.36 -> `slf4j-reload4j` 1.7.36 (which
  pulls `ch.qos.reload4j:reload4j:1.2.19`). Declaring `slf4j-log4j12:1.7.36` therefore
  silently resolves to `slf4j-reload4j` in the dependency tree. The pom declares
  `slf4j-reload4j:1.7.36` explicitly instead. Test 1's expectation ("slf4j-log4j12 at
  1.7.36") is unachievable as written; the equivalent achieved state is
  `slf4j-api:1.7.36` + `slf4j-reload4j:1.7.36` (binding and API pinned to the same
  version, no mismatch warning - verified in test 6).
- **D2 - `log4j:log4j:1.2.17` removed instead of kept.** reload4j 1.2.19 is the
  security-patched drop-in replacement for log4j 1.x with identical `org.apache.log4j`
  package/API. Keeping log4j 1.2.17 (or burlap's transitive 1.2.14) alongside reload4j
  would put **duplicate `org.apache.log4j` classes** in the fat jar. The only in-repo
  log4j usage is `DockerRetriever`'s `org.apache.log4j.Logger` import (satisfied by
  reload4j) and `log4j.properties` (unchanged, still honored by reload4j). Bonus: this
  retires log4j 1.2.17's known CVEs (e.g. CVE-2019-17571, CVE-2021-4104,
  CVE-2022-23302/23305/23307) from the build.
- **D3 - compiler config needs `source`/`target` 8 *and* `release` 8.** Phase 1's
  `<release>8</release>` alone works on JDK 9+ but is **ignored on JDK 8** (javac 8 has
  no `--release` flag); the first `docker build` failed with "diamond operator is not
  supported in -source 1.5" because the container's Maven fell back to the 1.5 default.
  Setting all three makes the build work on both toolchains: JDK 25 local uses
  `--release 8`; the JDK 8 container uses `-source 8 -target 8`. Verified: local `mvn
  clean package` and in-image `mvn package` both succeed.
- **D4 - `DockerRetriever.java` required 3.x API migration** (plan anticipated "fix only
  if compilation says otherwise"; compilation and a runtime linkage check said so):
  - `DockerClientConfig.createDefaultConfigBuilder()` ->
    `DefaultDockerClientConfig.createDefaultConfigBuilder()` (static factory moved off
    the interface in 3.x).
  - `.withUri("https://146.185.138.218:3376")` ->
    `.withDockerHost("tcp://146.185.138.218:3376")`. 3.2.0's
    `DefaultDockerClientConfig.checkDockerHostScheme` accepts only `tcp`, `unix`, `npipe`
    (verified by decompiling the 3.2.0 jar: hashCode switch cases 114657/3594632/105028380;
    `https://` throws `DockerClientException: Unsupported protocol scheme`). TLS now comes
    from `withDockerCertPath` + `tcp://` (the classic `DOCKER_HOST=tcp://...:2376` +
    `DOCKER_CERT_PATH` combination). The hardcoded 2016 host/IP is left as-is (dead code;
    see test 5 future work).
  - `com.github.dockerjava.jaxrs.DockerCmdExecFactoryImpl` ->
    `com.github.dockerjava.jaxrs.JerseyDockerCmdExecFactory` (class renamed/moved in 3.x;
    provided by `docker-java-transport-jersey:3.2.0`, which the `docker-java` 3.2.0
    artifact pulls in).
  - `.withReadTimeout(1000)` / `.withConnectTimeout(1000)` **dropped**: the 3.2.0 jersey
    factory exposes only `withConnectionRequestTimeout`, `withMaxTotalConnections`,
    `withMaxPerRouteConnections` (the latter two kept, values unchanged). Behavioral
    note: the 2.x socket read/connect timeouts are no longer configured; if needed they
    must be set at a different layer in 3.x.
  - `config.getUri()` -> `config.getDockerHost()` (returns `java.net.URI` in 3.x).
  - `DockerClientBuilder.getInstance(config).withDockerCmdExecFactory(f).build()` sequence
    unchanged (API still exists; `DockerCmdExecFactory` interface moved to
    `com.github.dockerjava.api.command`).

#### Test case results

| # | Test | Result | Evidence |
|---|------|--------|----------|
| 1 | `mvn dependency:tree` | **PASS** | Exactly one docker-java version: `docker-java`, `-api`, `-core`, `-transport-jersey`, `-transport-netty` all at 3.2.0; no 2.x artifacts. `slf4j-api:1.7.36` + `slf4j-reload4j:1.7.36` -> `reload4j:1.2.19`; no `log4j:log4j` anywhere (burlap's 1.2.14 excluded). Note: `jcl-over-slf4j:1.7.25` remains as a docker-java transitive *bridge* (not an api/binding artifact); 1.7.x-line compatible with api 1.7.36 - accepted. |
| 2 | `mvn package` | **PASS** | `target/mainloop-jar-with-dependencies.jar` produced, 27.7 MB (was 21.9 MB with docker-java 2.2.0; growth = 3.x jersey+netty transports, jackson 2.9.8, guava 19, bouncycastle 1.60, netty 4.1.31, jersey 2.30, httpclient 4.5.11). |
| 3 | Fat-jar content check | **PASS** | `com/google/gson/**`: 204 entries, `META-INF/maven/com.google.code.gson/gson/pom.properties` -> `version=2.8.9`; no gson-2.5 or duplicate gson trees. `com/github/dockerjava/**`: 668 entries incl. `jaxrs/` (jersey transport) and `netty/` (25 entries). Note: 3.2.0 transport classes live under `com/github/dockerjava/{jaxrs,netty}/`, not `com/github/dockerjava/transport/` (that layout is 3.3+/zerodep). `org/apache/log4j/Logger.class` present exactly once (reload4j provider; `META-INF/maven/ch.qos.reload4j/reload4j/` confirms). `org/slf4j/**`: 45 entries incl. `org/slf4j/impl/StaticLoggerBinder.class`. |
| 4 | Phase-2 regression smoke | **PASS** | Mocks + fat jar, 45 s run: 2x `Steps in episode: 1`, `output/app0001/ql_0.episode` written, healthiness values identical to the Phase-2 baseline (-0.7406, -0.7295, ...), `grep -ciE "SLF4J\|Exception\|ERROR"` = **0**. No collateral damage from the pom changes. |
| 5 | DockerRetriever smoke | **PARTIAL - compile + offline runtime linkage PASS; live-daemon run = FUTURE WORK** | Compile: PASS (inside `mvn package`). Runtime linkage: PASS - a scratch harness ran the exact migrated sequence (`DefaultDockerClientConfig.createDefaultConfigBuilder().withDockerHost("tcp://127.0.0.1:3376")` + `JerseyDockerCmdExecFactory().withMaxTotalConnections(100).withMaxPerRouteConnections(10)` + `DockerClientBuilder.getInstance(config).withDockerCmdExecFactory(f).build()`) against the fat jar on JDK 25 -> `client built: com.github.dockerjava.core.DockerClientImpl`, no linkage errors (client construction is lazy; no network touched). Live run of `DockerRetriever.main()` NOT conducted - see prerequisites below. |
| 6 | slf4j binding check | **PASS** | Scratch harness on the fat jar: log4j direct -> `LOG4J-DIRECT-OK` via ConsoleAppender; slf4j -> `SLF4J-VIA-BINDING-OK`, factory = `org.slf4j.impl.Reload4jLoggerFactory` (binding resolves correctly); zero `SLF4J: Failed to load class` / multiple-bindings warnings. Pre-existing quirk observed (NOT Phase-4-related): `log4j.properties`'s RollingFileAppender targets `C:\log4j-application.log` -> `FileNotFoundException: Access is denied` on Windows when log4j initializes (writing to the C:\ root needs admin). Harmless: stdout appender keeps working; the MainLoop path never initializes log4j (test 4 log clean). Future work: point the file appender at a relative/writable path or drop it. |
| 7 | `docker build -t mape-modern .` | **PASS** | Base `maven:3.8-eclipse-temurin-8` pulls fine; `mvn dependency:resolve`, `mvn verify`, `mvn package` all succeed in-image on JDK 8 (first attempt failed on D3; fixed). Image built: `mape-modern:latest`. |
| 8 | `docker run --rm mape-modern` | **PASS** | Container starts on JDK 8, reads `config.txt` (`sailsServerIP=127.0.0.1`), prints `Connection could not be established. Retrying in 5 secs.` + `ConnectException: Connection refused` (no backend in container) - the expected Phase-1-style smoke. Stopped and removed. |

#### Test 5 future work - live DockerRetriever run

Not conducted because every ingredient is 2016-era dead weight or requires host changes:

1. The hardcoded `tcp://146.185.138.218:3376` is a dead 2016 host (and the cert path
   `/home/riccardo/.docker/machine/certs` is another user's Linux path).
2. Local Docker Desktop swarm is **inactive** (`docker info` -> Swarm: inactive); enabling
   it changes host state (`docker swarm init`).
3. docker-java 3.x on Windows would more naturally use the named pipe
   (`npipe:////./pipe/docker_engine`) or a TLS swarm endpoint with certs in
   `%USERPROFILE%\.docker`.

Prerequisites to conduct the live test later:

- Parameterize `DockerRetriever` (env vars or `config.txt`: docker host URI + cert path)
  instead of hardcoded values - small source change, recommended first step.
- Either (a) `docker swarm init` on Docker Desktop, label the node, and mount/copy TLS
  certs (ca.pem/cert.pem/key.pem) to the configured path, or (b) point at the local daemon
  via `npipe:////./pipe/docker_engine` (Windows) / `unix:///var/run/docker.sock` (Linux
  container) - no TLS needed.
- Run `java -cp target/mainloop-jar-with-dependencies.jar ch.uzh.glapp.DockerRetriever`
  and confirm `DOCKER INFO`, image list and container list print without exceptions
  (expect the benign `C:\log4j-application.log` access-denied notice from test 6 if
  running on Windows).

#### Residual notes

- Fat jar grew 21.9 -> 27.7 MB (docker-java 3.2.0 bundles jersey + netty transports).
  If size matters later, exclude `docker-java-transport-netty` (only jersey is used by
  `DockerRetriever`) - not done in Phase 4 to keep the dependency set as-published.
- `burlap:3.0.0` also drags in `junit:4.11`, `jfreechart`, `colt` etc. at compile scope
  (pre-existing; untouched).
- The `docker-java-transport-jersey` 3.2.0 factory no longer supports the 2.x
  read/connect timeout setters (see D4); timeout behavior of the (dead-code)
  DockerRetriever path differs slightly from 2.2.0.
