# Repeatable Docker deployment behind existing Nginx

This release supports a **single Query API container on a Linux x86_64 host**. The image contains Python 3.12.11 on a pinned slim base, hash-locked Python dependencies, and the application. It runs as UID/GID `10001` with one Uvicorn process. Deployment YAML and Source Databases are never copied into the image.

The container is not a public entrypoint. Docker publishes it on host loopback only, and the host's existing Nginx instance provides the public HTTPS endpoint. This release does not provide automatic server deployment, Kubernetes resources, high availability, or ARM/multi-architecture images.

## 1. Prerequisites, release selection, and image verification

Prepare:

- An `x86_64` Linux host (`uname -m` prints `x86_64`).
- Docker Engine 24 or newer with the Docker Compose v2 plugin (`docker compose version`). No application Python packages are needed on the host. The optional pre-deployment container smoke command also needs a Python 3 interpreter, but only uses its standard library.
- Permission to run Docker and to read the deployment YAML and Source Database directory, plus `sudo` for the ownership/permission examples.
- Git and curl for the retrieval and health-check commands below, and `ss` (normally from iproute2) for the port-conflict check.
- An existing Nginx HTTPS server whose configuration the operator is authorized to change. Nginx installation and certificate provisioning remain outside this release.
- A public, versioned image in GHCR. The Compose example and these instructions use version `0.1.0`; do not substitute `latest`.
- For a WAL-mode Source Database, an external writer on the same host. SQLite WAL does not support a network filesystem shared between hosts.

Select a Git `vX.Y.Z` tag whose complete **release** Actions run is green, including **Verify anonymous pull and public HTTP**. A tag or pushed image alone is not verified release evidence. The [maintainer release guide](releasing.md) explains the check order and the one-time public GHCR package setting. Use image tag `X.Y.Z` without the Git tag's leading `v`; this guide uses Git tag `v0.1.0` and image tag `0.1.0`. Substitute another verified version consistently in the clone, image, and Compose tag.

Obtain the selected release files without installing application dependencies on the host:

```bash
git clone --depth 1 --branch v0.1.0 \
  https://github.com/wangyongjing0128/localdb-api.git
cd localdb-api
VERSION=0.1.0
IMAGE="ghcr.io/wangyongjing0128/localdb-api:${VERSION}"
```

If release files are supplied through another configuration-management process, use its copy of the same `v0.1.0` files instead. Run subsequent Compose commands from the directory containing `compose.yaml`.

Pull the exact image before configuring the service. Using a new empty `DOCKER_CONFIG` proves that the public image does not rely on an existing registry login:

```bash
ANONYMOUS_DOCKER_CONFIG="$(mktemp -d)"
DOCKER_CONFIG="$ANONYMOUS_DOCKER_CONFIG" docker pull "$IMAGE"
rm -rf "$ANONYMOUS_DOCKER_CONFIG"
docker image inspect \
  --format '{{.Architecture}} {{index .Config.Labels "org.opencontainers.image.version"}} {{index .Config.Labels "org.opencontainers.image.revision"}}' \
  "$IMAGE"
docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$IMAGE"
```

The first inspection must start with `amd64 0.1.0`, followed by the release commit recorded in the successful Actions run. Record the printed `ghcr.io/...@sha256:...` digest as the identity of the verified artifact. Stop if the architecture, version, or source revision does not match the selected release; do not bypass a mismatch with `latest` or a local build.

For an independent pre-deployment check of that pulled image, run the established real-process/public-HTTP smoke test without rebuilding:

```bash
python3 tests/container_smoke.py "$IMAGE"
```

It starts a real container with mounted YAML and live WAL storage and checks non-root execution, denied writes, and Published Query HTTP responses. Anonymous retrieval is sufficient when the GHCR package is public; no registry login or local image build is part of deployment. The checked-in Compose file pins the matching explicit `0.1.0` image tag, so upgrades and rollbacks require editing that tag deliberately.

## 2. Configure the Query API

Create a deployment-only YAML file from the supplied example:

```bash
cp config/example.yaml config.yaml
```

Edit `config.yaml` and set the **container-visible** Source Database path:

```yaml
database:
  path: /data/extend.db
```

Keep each Published Query identifier and fixed, read-only SQL deliberate and reviewed. `/data` is the container mount point, not the host directory. The example publishes `invoice-deletion-ratio`; other host paths or SQL are not embedded in the image. Configuration changes take effect only on a container restart.

Allow the container's group to read the YAML without making it writable:

```bash
sudo chown root:10001 config.yaml
sudo chmod 0640 config.yaml
```

## 3. Mount Source Database, WAL, and shared-memory storage

Set these shell values to the actual external-writer account and host directory. The directory must contain `extend.db`, or use another filename and make `/data/<filename>` match `config.yaml`.

```bash
WRITER=external-writer-account
DATA_DIR=/srv/localdb-data
sudo install -d -o "$WRITER" -g 10001 -m 2750 "$DATA_DIR"
```

The setgid directory makes files created by the writer inherit group `10001`. The writer owns the directory and can create, remove, and update the database and its sidecars. Configure the writer with `umask 027` (or equivalent ACLs) so new files are group-readable but not world-readable. After placing the database there, apply coherent ownership and modes to the database and any current WAL files:

```bash
sudo find "$DATA_DIR" -maxdepth 1 -type f \
  \( -name 'extend.db' -o -name 'extend.db-wal' -o -name 'extend.db-shm' \) \
  -exec chown "$WRITER":10001 {} + \
  -exec chmod 0640 {} +
```

The resulting access boundary is:

- The **external writer** has host write access to the database, `-wal`, `-shm`, and their containing directory. It must retain that access for journal creation, checkpointing, and sidecar replacement.
- The **container** has only read/traversal access through UID/GID `10001`. Compose also bind-mounts the entire directory read-only, so the container cannot write even if host modes are accidentally broadened.
- Other host accounts need no access. If the writer uses a different umask or atomic replacement policy, verify that every replacement database, `-wal`, and `-shm` remains readable by group `10001`.

Mount the **whole directory**, not only `extend.db`. The database, `extend.db-wal`, and `extend.db-shm` are one SQLite storage concern and must come from the same live host directory. Never copy, delete, or restore individual sidecars independently of a SQLite-consistent backup procedure.

For **WAL mode**, SQLite 3.22+ can read through a strictly read-only mount when the `-wal` and `-shm` files already exist. Start the external writer in WAL mode and verify both files exist and are group-readable **before starting or restarting the container**. Do not create empty sidecars manually. If a clean writer shutdown removes them, reopen/initialize WAL through the external writer before starting Query API. A missing or unreadable sidecar is a startup/deployment error; do not solve it by making the container root or its Source Database mount writable, and do not use SQLite's `immutable` mode for a live database.

Rollback-journal databases need only read access for the container, while the external writer still needs directory write access for its journal. In either mode, the Compose `:ro` mount protects all host storage from the container.

## 4. Set the loopback host port

Create `.env` next to `compose.yaml`:

```dotenv
LOCALDB_API_HOST_PORT=8000
LOCALDB_API_CONFIG=./config.yaml
LOCALDB_API_DATA_DIR=/srv/localdb-data
```

Use the actual absolute host directory for `LOCALDB_API_DATA_DIR`. Compose mounts `./config.yaml` relative to the Compose project directory.

The checked-in port mapping is `127.0.0.1:${LOCALDB_API_HOST_PORT:-8000}:8000`. Thus the default is **127.0.0.1:8000**, and setting `LOCALDB_API_HOST_PORT` changes only the host port. Do not prepend `0.0.0.0`, a LAN address, or a public address. Uvicorn listens on container port `8000`; the loopback-only Docker mapping is what prevents direct public access.

Before startup, check whether the selected host port is occupied:

```bash
ss -ltn '( sport = :8000 )'
```

If it is occupied, choose an unused port such as `18000`, update `LOCALDB_API_HOST_PORT`, use that port in the Nginx `proxy_pass`, and substitute it in the loopback health commands below. A Docker bind error such as `address already in use` means startup did not succeed; do not expose another interface to work around it.

Review the resolved mounts and loopback mapping without displaying YAML SQL:

```bash
docker compose config
```

## 5. Start and verify

```bash
docker compose pull
docker compose up --detach
docker compose ps
curl --fail --silent --show-error http://127.0.0.1:8000/healthz
curl --fail --silent --show-error \
  http://127.0.0.1:8000/api/v1/queries/invoice-deletion-ratio
```

The health response is `{"status":"ok"}`. The query response has a numeric `value`, `unit` equal to `percent`, and a UTC `period` in `YYYY-MM` form. `docker compose ps` should report the container as healthy after its start period. Startup fails closed for invalid YAML, unsafe SQL, or unreadable/incomplete SQLite storage; inspect logs and correct the deployment rather than disabling validation.

Read recent logs or follow them with:

```bash
docker compose logs --tail=100 query-api
docker compose logs --follow query-api
```

Logs can contain internal diagnostic paths or SQL and must receive appropriate host access controls. Public HTTP errors remain sanitized.

The Compose service also has a read-only root filesystem, a small writable `/tmp` tmpfs, no Linux capabilities, and `no-new-privileges`. Do not run it as root or add a writable Source Database mount.

## 6. Integrate the existing HTTPS Nginx server

Merge [`docs/deployment/nginx.conf.example`](deployment/nginx.conf.example) into the `server` block that **already terminates HTTPS** for the public hostname. If the host port was changed, update only the loopback port in `proxy_pass` to match.

The snippet preserves request URIs, appends `$proxy_add_x_forwarded_for`, and forwards the scheme. Query API accepts forwarded client addresses only from its immediate loopback proxy hop. Keep the application port loopback-only so external clients cannot bypass Nginx or spoof a trusted proxy hop.

Validate the resulting configuration with the existing Nginx installation and use the host's normal operator-controlled reload process, for example:

```bash
sudo nginx -t
sudo systemctl reload nginx
curl --fail --silent --show-error https://public.example/healthz
```

Replace `public.example` with the configured hostname. These are examples for an existing server, not automated Nginx installation, certificate provisioning, or remote deployment.

## 7. Upgrade deliberately

A single-instance upgrade briefly interrupts service; no high-availability behavior is implied.

1. Record the working image and retain copies of its Compose/YAML configuration. Keep the old image locally until the new version passes verification.

   ```bash
   docker compose images
   cp compose.yaml compose.yaml.pre-upgrade
   cp config.yaml config.yaml.pre-upgrade
   ```

2. Edit `compose.yaml` and replace the explicit `ghcr.io/wangyongjing0128/localdb-api:0.1.0` tag with the reviewed new version. Never use `latest`. Make any version-specific YAML changes separately.
3. Pull and recreate the one service, then verify both health and the Published Query:

   ```bash
   docker compose pull
   docker compose up --detach
   docker compose ps
   docker compose logs --tail=100 query-api
   curl --fail --silent --show-error http://127.0.0.1:8000/healthz
   curl --fail --silent --show-error \
     http://127.0.0.1:8000/api/v1/queries/invoice-deletion-ratio
   ```

4. Verify the existing public HTTPS route as well. Do not remove the previous image or configuration until this verification is complete. Query API performs no database migrations or writes, so an application upgrade does not require modifying the Source Database.

## 8. Roll back deliberately

If the new version fails verification:

1. Restore the exact previous Compose image tag and the compatible YAML from the saved copies:

   ```bash
   cp compose.yaml.pre-upgrade compose.yaml
   cp config.yaml.pre-upgrade config.yaml
   ```

2. Recreate the service with the previous version. If the old image was removed, `docker compose pull` retrieves the same explicit tag before startup.

   ```bash
   docker compose pull
   docker compose up --detach
   docker compose ps
   docker compose logs --tail=100 query-api
   curl --fail --silent --show-error http://127.0.0.1:8000/healthz
   curl --fail --silent --show-error \
     http://127.0.0.1:8000/api/v1/queries/invoice-deletion-ratio
   ```

3. Verify the public HTTPS route. Retain or restore WAL and shared-memory files only through the external writer/SQLite procedures described above; application rollback never reconstructs Source Database storage.

## Maintainer container and release verification

On ordinary pushes and pull requests, GitHub Actions builds the `linux/amd64` image after the Python tests and runs `tests/container_smoke.py`. The smoke test starts the real container with host-mounted YAML and a live WAL-mode Source Database, checks UID/GID `10001`, denied writes and unchanged storage, verifies one application process, and exercises initial and externally updated results through the public HTTP API.

A version-tag release repeats the tests and local image smoke check before GHCR publication. After the push, a separate job with no registry credentials pulls the explicit public version and repeats the artifact checks and HTTP smoke test. See [Publishing a versioned GHCR release](releasing.md) for the maintainer procedure, one-time package visibility step, and required green checks. Neither workflow deploys to a user server.

For a manual maintainer build check on an x86_64 Docker build host (not a deployment requirement):

```bash
docker build --platform linux/amd64 --tag localdb-api:container-smoke .
python3 tests/container_smoke.py localdb-api:container-smoke
```
