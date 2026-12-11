# GridWorks Web Back-End

This repo contains the backend services for the [GridWorks Web Front-End](https://github.com/thegridelectric/gridworks-web-frontend), which include:
- A REST API for serving the web frontend (login, data visualization, etc.), running on port 8000 and reading data from PostgreSQL databases
- A Realtime WebSocket gateway for distributing SCADA telemetry to the web frontend's real time dashboards, running on port 8100 and reading the fleet stream from the analytics tap broker over AMQPS

## Setup

```bash
cd ~/gridworks-web-backend
uv sync --frozen
cp template.env .env
chmod 600 .env
nano .env
```

`--frozen` installs the lock as it is. Plain `uv sync` first checks the
lock against `pyproject.toml`, which names the `rerun` group's bruce
package at `../optimal-flexibility`, and fails wherever that checkout is
absent, a deployed box included.

### Fill in credentials

Both services read `BACKEND_*` variables from `.env`. Use `KEY=value` lines (no spaces around `=`).

| Variable | Used by | Meaning |
|----------|---------|---------|
| `BACKEND_JOURNAL_DB_PASSWORD` | API | `journaldb` user password |
| `BACKEND_BACKOFFICE_DB_PASSWORD` | API | `backofficedb` user password |
| `BACKEND_TSDB_URL` | API, Gateway | Read-only `postgresql+asyncpg://` URL of journaldb; the gateway reads the layouts table through it once at start |
| `BACKEND_ACCESS_TOKEN_SECRET` | API | JWT signing key for login tokens (input any string) |
| `BACKEND_RABBIT_USER` | Gateway | Login on the analytics tap broker (`web.gateway`) |
| `BACKEND_RABBIT_PASSWORD` | Gateway | That login's password |
| `BACKEND_RABBIT_HOST` | Gateway | Tap broker host (`hw1-tap.electricity.works`); the connection is AMQPS |
| `BACKEND_RABBIT_PORT` | Gateway | Tap broker AMQPS port (`5671`) |
| `BACKEND_RABBIT_VHOST` | Gateway | Broker vhost (`hw1__1`) |
| `BACKEND_RUNNING_LOCALLY` | API | `true` for local dev |
| `BACKEND_ALERT_MANAGER_URL` | API | Base URL of alert-manager (e.g. `http://localhost:8000`) |
| `BACKEND_ALERT_MANAGER_TOKEN` | API | Bearer token for alert-manager `/alerts-history` |
| `BACKEND_PRICE_FORECAST_URL` | API | The stopgap price service's latest-forecast route, forwarded by `/api/v2/price-forecast/latest` |
| `BACKEND_SCADA_REPO` | API | The GitHub repository the scadas deploy from (`thegridelectric/gridworks-scada`); the summaries route asks it where each scada's commit stands against main |
| `BACKEND_FLO_RERUN` | API | `off` (the default) or `in-process`: mounts the FLO re-run route, which solves a `flo.params` with the bruce package installed beside the API; refused unless `BACKEND_RUNNING_LOCALLY` is `true`, see "The FLO re-run on a laptop" |

### Running as services (best for production on EC2):

```bash
chmod +x deploy/install-services.sh
./deploy/install-services.sh
sudo systemctl start gridworks-api gridworks-gateway
```

**Logs**
```bash
journalctl -u gridworks-api -f
journalctl -u gridworks-gateway -f
```

**Updates**
```bash
cd ~/gridworks-web-backend
git pull --ff-only
uv sync --frozen
sudo systemctl restart gridworks-api gridworks-gateway
```

### Running as standalone processes (best for local development):

```bash
uv run python -m api       # REST API on port 8000
uv run python -m gateway   # gateway server on port 8100
```

### The FLO re-run on a laptop

The visualizer's FLO view can solve an hour again with its penalty tuning
changed and with heat-pump steps forced on or off. The route
(`POST /api/v2/installations/{id}/flo.rerun`) takes a `flo.rerun.request`
(the hour's `flo.params`, its Tuning possibly edited, plus the two step
lists) and answers the `flo.recommendation` bruce gives, so the plot is
the one the journaled word draws with. Production never mounts it; a
laptop does:

```bash
uv sync --group dev --group rerun     # bruce, editable from the sibling optimal-flexibility checkout: what is checked out there is what solves
BACKEND_FLO_RERUN=in-process uv run python -m api   # with BACKEND_RUNNING_LOCALLY=true in .env; a deployed API refuses the setting
```

bruce is not in `uv.lock`: the `rerun` group installs the sibling
`../optimal-flexibility` checkout as an editable path source, so the
branch checked out there is the one that solves, and a `git pull` or
checkout there needs no re-sync. bruce reads `flo.params` at the version
its snapshot vendors; an hour whose journaled word is at another version
answers 422 with bruce's own reason.

bruce caches one transition matrix per tank shape under
`~/.config/bruce/graph_optimizer`; a shape it has not solved is built on
the first re-run when `CAN_COMPUTE_TRANSITION_MATRICES=true` is in the
environment (seconds for a small shape, minutes for a fleet house), and
every re-run after that takes well under a second. Penalty tuning does
not change the shape.

## The image

Every push that changes `api/`, `gateway/`, the lock or the Dockerfile
builds one image for linux/amd64 and linux/arm64, each platform on its
own runner, and pushes it to `ghcr.io/thegridelectric/web-backend`,
tagged `<YYYYMMDD>__<short sha>` (the commit's UTC date and its first
seven hex); a push to `main` also moves `latest`. A branch's image is
what an experiment pins before the branch merges. Pin the dated tag; the
form is

```
docker pull ghcr.io/thegridelectric/web-backend:20261127__a25dfe6
```

The full commit sha is inside the image as the label
`org.opencontainers.image.revision`.

The image runs `python`, and its command picks the process: `-m api` by
default, or `-m gateway`. It has no `.env`: every setting is a `BACKEND_`
environment variable (`template.env` lists them). The FLO re-run solver
is not installed, so `BACKEND_FLO_RERUN` stays `off`.

```
docker run --env-file backend.env -p 8000:8000 ghcr.io/thegridelectric/web-backend:<tag>
docker run --env-file backend.env -p 8100:8100 ghcr.io/thegridelectric/web-backend:<tag> -m gateway
```

To build it locally, with the same tag grammar and a `__dirty` suffix so
it cannot be mistaken for a published image:

```
docker build -t web-backend:$(TZ=UTC git show -s --format=%cd --date=format-local:%Y%m%d)__$(git rev-parse --short=7 HEAD)__dirty .
```

## Tests

```bash
./ci.sh
```

The gate: the snapshots' staging check (`check_staging.py` in each vendored
snapshot, against its seed: both are published-only, so any staging word
fails) and pytest. The vendored snapshots under `api/sema` and `gateway/sema`
are generated: edit the package's `sema_seed_request.yaml` and run
`scripts/regen_sema_snapshot.sh`.

The suite stands up a throwaway TimescaleDB in Docker (testcontainers) and
self-skips when it cannot; `WEB_BACKEND_TEST_PG_URL` points it at a running
database instead.

## nginx

On the EC2 instance, configure nginx to proxy WebSocket traffic to the gateway:

```bash
sudo nano /etc/nginx/sites-available/default
```

Add the following to the `location` block for the API:

```nginx
location ~ ^/realtime/(?<alias>[a-z0-9]+)$ {
    proxy_pass http://127.0.0.1:8100;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_read_timeout 86400;
    proxy_send_timeout 86400;
    proxy_buffering off;
}
```

```bash
sudo systemctl restart nginx
```


