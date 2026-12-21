"""An ephemeral TimescaleDB (testcontainers) shaped by the gw_data models,
seeded with two houses and four logins, a layouts row per house, and an
app with the v2 routers whose database is that container.

The schema comes from `Base.metadata.create_all`, not the alembic chain;
gridworks-data's own suite proves the models match the migration head.
`cached_hourly_data` is a stub with the columns the hourly-electricity
query reads (on journaldb it is a table refreshed by a timescale job).
Set `WEB_BACKEND_TEST_PG_URL` to use an already-running TimescaleDB
instead; without either, the tests self-skip.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import uuid

import bcrypt
from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy import create_engine, insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "timescale/timescaledb-ha:pg18-ts2.25"

# The testcontainers reaper bind-mounts the Docker socket, which Docker
# Desktop on macOS refuses. The fixture stops its own container.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

# api.v2.dependencies builds Settings at import; the suite never reaches
# a broker or the alert-manager, so stand-in values are enough.
for key, value in {
    "BACKEND_JOURNAL_DB_PASSWORD": "x",
    "BACKEND_BACKOFFICE_DB_PASSWORD": "x",
    "BACKEND_ACCESS_TOKEN_SECRET": "test-secret",
    "BACKEND_TSDB_URL": "postgresql+asyncpg://unused",
    "BACKEND_RABBIT_USER": "x",
    "BACKEND_RABBIT_PASSWORD": "x",
    "BACKEND_RABBIT_HOST": "localhost",
    "BACKEND_RABBIT_PORT": "5671",
    "BACKEND_RABBIT_VHOST": "x",
    "BACKEND_RUNNING_LOCALLY": "True",
    "BACKEND_ALERT_MANAGER_URL": "http://localhost:1",
    "BACKEND_ALERT_MANAGER_TOKEN": "x",
    "BACKEND_MAX_READING_POINTS": "50000",
    "BACKEND_PRICE_FORECAST_URL": "http://localhost:1/hw1-isone-price/latest-forecast",
    "BACKEND_SCADA_REPO": "thegridelectric/gridworks-scada",
}.items():
    os.environ.setdefault(key, value)

import httpx  # noqa: E402

import gw_data.db.models  # noqa: E402,F401  (registers every model on Base)
from gw_data.db.models import GNodeSql, HouseOperatingStatusSql, LayoutSql, MessageSql, UserInstallationRoleSql, UserSql  # noqa: E402
from gw_data.db.models._base import Base  # noqa: E402

from api.v2.dependencies import get_db  # noqa: E402
from api.v2.routers import (  # noqa: E402
    flo_recommendation, hourly_electricity, house_price_forecast, installation_summaries, latest_price,
    price_forecast, readings_csv, session, synced_readings_bundle, tou_tariff, weather_forecast,
)

BEECH = "hw1.isone.me.versant.keene.beech"
OAK = "hw1.isone.me.versant.keene.oak"
BEECH_TA_ID = uuid.uuid4()
OAK_TA_ID = uuid.uuid4()
WEATHER = "hw1.isone.weather"
BUNDLE = "us.me.millinocket.raccoon"
# The registry's gw.weather.forecast example, re-timed: three hourly
# emissions of the raccoon bundle, the oldest a day earlier than the rest.
# The last emission is at 002, as the service sends now; the earlier two
# are the 001 rows the journal keeps from before.
FORECAST_VERSIONS = ["001", "001", "002"]
FORECAST_CREATED = [
    datetime(2026, 10, 30, 20, 1, tzinfo=UTC),
    datetime(2026, 10, 31, 19, 1, tzinfo=UTC),
    datetime(2026, 10, 31, 20, 1, tzinfo=UTC),
]
PASSWORD = "pw"
SNAPSHOT_TIME_MS = 1774893120000  # the snapshot.spaceheat.003 sample


class Seed:
    """What the seed put in the database, for the tests to assert against."""

    houses = {BEECH: BEECH_TA_ID, OAK: OAK_TA_ID}
    # username -> (role, house alias or None for every house)
    logins = {
        "sysadmin": ("admin", None),
        "beech-admin": ("admin", BEECH),
        "beech-owner": ("owner", BEECH),
        "beech-viewer": ("viewer", BEECH),
    }


BEECH_SCADA_COMMIT = "e55faa2d3b1c4f6a8d9e0f1a2b3c4d5e6f7a8b9c"
OLD_SCADA_COMMIT = "0123456789abcdef0123456789abcdef01234567-dirty"


def scada_commit(house_alias: str, commit: str, at: datetime) -> dict:
    """A `gw.scada.commit` announcement from the house's scada."""
    return {
        "ScadaAlias": house_alias + ".scada",
        "GitCommit": commit,
        "MessageCreatedMs": int(at.timestamp() * 1000),
        "TypeName": "gw.scada.commit",
        "Version": "000",
    }


def sample(name: str) -> dict:
    return json.loads((ROOT / "api" / "sema" / "samples" / name).read_text())


FLO = "hw1.flo"
# The slot the registry's flo.recommendation examples answer, and the one before.
FLO_SLOT_S = sample("flo.recommendation.001.json")["OptimalPathList"][0]["StartUnixS"]
FLO_PREVIOUS_SLOT_S = FLO_SLOT_S - 3600


def recommendation(version: str, bidder: str, slot_start_s: int) -> dict:
    """The registry's flo.recommendation example at `version`, re-addressed
    to `bidder` for the slot starting at `slot_start_s`."""
    word = sample(f"flo.recommendation.{version}.json")
    word["BidderAlias"] = bidder
    for path in word["OptimalPathList"]:
        path["StartUnixS"] = slot_start_s
    return word


def flo_recommendations() -> list[tuple[dict, datetime]]:
    """Each recommendation with the time the FLO published it, a quarter
    hour before its slot."""
    return [
        (recommendation(version, bidder, slot), datetime.fromtimestamp(slot, tz=UTC) - timedelta(minutes=15))
        for version, bidder, slot in (
            ("001", BEECH, FLO_SLOT_S),
            ("000", BEECH, FLO_PREVIOUS_SLOT_S),
            ("002", OAK, FLO_SLOT_S),
        )
    ]


def flo_params(bidder: str, slot_start_s: int, version: str = "001", price_forecast_id: str | None = None) -> dict:
    """The registry's flo.params example at `version`, re-addressed to
    `bidder` for the slot starting at `slot_start_s`; a request from 002 on
    names `price_forecast_id`."""
    word = sample(f"flo.params.{version}.json")
    word["GNodeAlias"] = bidder
    word["StartUnixS"] = slot_start_s
    if price_forecast_id is not None:
        word["PriceForecastId"] = price_forecast_id
    return word


PRICE_SERVICE = "hw1.price"
# Two forecasts from the price service: the earlier one is the one oak's
# request for FLO_SLOT_S names; the later one is the newest a house without
# such a request had at that slot.
EARLIER_FORECAST_UID = "3f1c9a2e-7b4d-4c8e-9a1f-2d3e4f5a6b7c"
LATER_FORECAST_UID = "8a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
EARLIER_FORECAST_CREATED = datetime.fromtimestamp(FLO_SLOT_S, tz=UTC) - timedelta(hours=2)
LATER_FORECAST_CREATED = datetime.fromtimestamp(FLO_SLOT_S, tz=UTC) - timedelta(hours=1)


def service_forecast(forecast_uid: str, created: datetime) -> dict:
    """The registry's gw.price.forecast example under `forecast_uid`, built at
    `created`, with 48 hourly slots from the top of the next hour."""
    first_slot_s = int(created.timestamp()) // 3600 * 3600 + 3600
    return {
        **sample("gw.price.forecast.000.json"),
        "ForecastUid": forecast_uid,
        "CreatedMs": int(created.timestamp() * 1000),
        "SlotStartS": [first_slot_s + 3600 * i for i in range(48)],
        "PriceX1000List": [100_000 + 1000 * i for i in range(48)],
    }


MAKER = "hw1.isone.me.versant.keene"
MARKET = f"e.rt60gate5.{MAKER}"
# The maker clears the slot before the FLO slot and the FLO slot at 000, and
# the slot after at 001, each published eight seconds into its slot.
CLEARED_SLOTS = [FLO_SLOT_S - 3600, FLO_SLOT_S, FLO_SLOT_S + 3600]
CLEARED_VERSIONS = ["000", "000", "001"]


def cleared_price(slot_start_s: int, version: str) -> dict:
    """The registry's latest.price example at `version` for the Keene slot
    starting at `slot_start_s`."""
    return {
        **sample(f"latest.price.{version}.json"),
        "FromGNodeAlias": MAKER,
        "MarketSlotName": f"{MARKET}.{slot_start_s}",
        **({"CreatedMs": slot_start_s * 1000 + 8000} if version == "001" else {}),
    }


def cleared_price_served(slot_start_s: int, version: str) -> dict:
    """`cleared_price` as the latest-prices route serves it: a 000 row
    upgraded to 001, its whole price as one Unknown part."""
    d = cleared_price(slot_start_s, version)
    if version == "000":
        price = d.pop("PriceTimes1000")
        d = {
            **d,
            "PriceX1000": price,
            "Components": [{"Name": "Unknown", "PriceX1000": price, "TypeName": "price.component", "Version": "000"}],
            "Version": "001",
        }
    return d


def forecast_emission(created: datetime, version: str = "001") -> dict:
    """The registry's gw.weather.forecast example at `version`, emitted at
    `created` on slices starting the next hour."""
    first_slice = (created + timedelta(hours=1)).replace(minute=0, second=0)
    return {
        **sample(f"gw.weather.forecast.{version}.json"),
        "MessageCreatedMs": int(created.timestamp() * 1000),
        "FirstSliceStart": first_slice.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def seed(engine) -> None:
    now = datetime.now(tz=UTC)
    with engine.begin() as conn:
        for alias, ta_id in Seed.houses.items():
            house = alias.split(".")[-1]
            conn.execute(insert(GNodeSql), [
                {"id": uuid.uuid4(), "alias": alias, "base_class": "LeafTransactiveNode",
                 "g_node_class": "LeafTransactiveNode", "status": "Active",
                 "display_name": house.capitalize()},
                {"id": ta_id, "alias": alias + ".ta", "base_class": "TerminalAsset",
                 "g_node_class": "TerminalAsset", "status": "Active",
                 "display_name": house.capitalize()},
            ])
        for username, (role, house_alias) in Seed.logins.items():
            user_id = uuid.uuid4()
            conn.execute(insert(UserSql), {
                "id": user_id, "username": username, "is_active": True,
                "hashed_password": bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt()).decode(),
            })
            conn.execute(insert(UserInstallationRoleSql), {
                "user_id": user_id, "role": role,
                "ta_g_node_id": Seed.houses[house_alias] if house_alias else None,
            })
        # Both houses have a layouts row: beech's is 012, oak's is 016, the
        # version the fleet sends. Only beech has a snapshot. The one layout.lite in messages is oak's and
        # is 012, so a reader that scans messages for the layout disagrees
        # with one that reads the layouts row.
        layout = sample("layout.lite.012.json")
        layout_016 = sample("layout.lite.016.json")
        snapshot = sample("snapshot.spaceheat.003.json")
        layouts = {BEECH: layout, OAK: layout_016}
        conn.execute(insert(LayoutSql), [
            {"ta_g_node_id": Seed.houses[alias], "terminal_asset_alias": alias + ".ta",
             "from_alias": alias + ".scada", "type_name": payload["TypeName"],
             "version": payload["Version"], "payload": payload,
             "message_id": None, "sent_at": now - timedelta(hours=2)}
            for alias, payload in layouts.items()
        ])
        # Only beech has an operating status row, sent by its scada.
        status = {**sample("gw.house.operating.status.000.json"), "ScadaAlias": BEECH + ".scada"}
        conn.execute(insert(HouseOperatingStatusSql), {
            "ta_g_node_id": BEECH_TA_ID, "terminal_asset_alias": BEECH + ".ta",
            "scada_alias": BEECH + ".scada", "source": "scada",
            "type_name": status["TypeName"], "version": status["Version"], "payload": status,
            "message_id": None,
            "created_at": datetime.fromtimestamp(status["CreatedMs"] / 1000, tz=UTC),
        })
        # Beech's scada announced its commit twice (a restart on newer code);
        # the newest announcement is the one the summary states. Oak's scada
        # announced none.
        rows = [
            (BEECH, "snapshot.spaceheat", snapshot, now - timedelta(minutes=5)),
            (OAK, "layout.lite", layout, now - timedelta(hours=1)),
            (BEECH, "gw.scada.commit", scada_commit(BEECH, OLD_SCADA_COMMIT, now - timedelta(days=3)), now - timedelta(days=3)),
            (BEECH, "gw.scada.commit", scada_commit(BEECH, BEECH_SCADA_COMMIT, now - timedelta(hours=3)), now - timedelta(hours=3)),
        ]
        conn.execute(insert(MessageSql), [
            {"id": uuid.uuid4(), "timestamp": ts, "from_alias": alias + ".scada",
             "persisted_at": ts, "message_type_name": type_name, "payload": payload}
            for alias, type_name, payload, ts in rows
        ])
        # The weather service's raccoon bundle record and three of its
        # emissions; the other bundle record the registry names never emits.
        bundle = sample("gw.weather.forecast.bundle.gt.002.json")
        other_bundle = {**bundle, "Name": "us.me.millinocket.bobcat", "Id": str(uuid.uuid4())}
        weather_rows = [
            ("gw.weather.forecast.bundle.gt", bundle, FORECAST_CREATED[0] - timedelta(days=1)),
            ("gw.weather.forecast.bundle.gt", other_bundle, FORECAST_CREATED[0] - timedelta(days=1)),
        ] + [
            ("gw.weather.forecast", forecast_emission(at, version), at)
            for at, version in zip(FORECAST_CREATED, FORECAST_VERSIONS, strict=True)
        ]
        conn.execute(insert(MessageSql), [
            {"id": uuid.uuid4(), "timestamp": ts, "from_alias": WEATHER,
             "persisted_at": ts, "message_type_name": type_name, "payload": payload}
            for type_name, payload, ts in weather_rows
        ])
        # The FLO service's recommendations: beech's for one slot at 001 and
        # for the slot before at 000, oak's for the same slot at 002.
        conn.execute(insert(MessageSql), [
            {"id": uuid.uuid4(), "timestamp": ts, "from_alias": FLO,
             "persisted_at": ts, "message_type_name": "flo.recommendation", "payload": payload}
            for payload, ts in flo_recommendations()
        ])
        # The LTNs' requests for the slot, sent a quarter hour before it:
        # beech's at 001, which names no forecast; oak's at 003, naming the
        # earlier forecast. The slot before has none.
        ts = datetime.fromtimestamp(FLO_SLOT_S, tz=UTC) - timedelta(minutes=15)
        conn.execute(insert(MessageSql), [
            {"id": uuid.uuid4(), "timestamp": ts, "from_alias": alias,
             "persisted_at": ts, "message_type_name": "flo.params", "payload": payload}
            for alias, payload in (
                (BEECH, flo_params(BEECH, FLO_SLOT_S)),
                (OAK, flo_params(OAK, FLO_SLOT_S, "005", EARLIER_FORECAST_UID)),
            )
        ])
        # The price service's two forecasts before the slot.
        conn.execute(insert(MessageSql), [
            {"id": uuid.uuid4(), "timestamp": created, "from_alias": PRICE_SERVICE,
             "persisted_at": created, "message_type_name": "gw.price.forecast",
             "payload": service_forecast(forecast_uid, created)}
            for forecast_uid, created in (
                (EARLIER_FORECAST_UID, EARLIER_FORECAST_CREATED),
                (LATER_FORECAST_UID, LATER_FORECAST_CREATED),
            )
        ])
        # The maker's cleared prices around the FLO slot.
        conn.execute(insert(MessageSql), [
            {"id": uuid.uuid4(), "timestamp": datetime.fromtimestamp(slot + 8, tz=UTC), "from_alias": MAKER,
             "persisted_at": datetime.fromtimestamp(slot + 8, tz=UTC), "message_type_name": "latest.price",
             "payload": cleared_price(slot, version)}
            for slot, version in zip(CLEARED_SLOTS, CLEARED_VERSIONS, strict=True)
        ])
        conn.execute(text(
            "CREATE TABLE gridworks.cached_hourly_data ("
            "terminal_asset_alias text, time_bucket timestamptz, "
            "hp_kwh_el float, total_usd_per_mwh float)"
        ))
        bucket = (now - timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
        conn.execute(text(
            "INSERT INTO gridworks.cached_hourly_data VALUES "
            "(:beech, :t, 1.5, 40.0), (:oak, :t, 2.5, 50.0), (:beech, :old, 3.0, 30.0)"
        ), {"beech": BEECH + ".ta", "oak": OAK + ".ta", "t": bucket, "old": bucket - timedelta(days=18)})


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    """A psycopg2 (sync) URL to the seeded database."""
    override = os.environ.get("WEB_BACKEND_TEST_PG_URL")
    if override:
        yield override
        return
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:
        pytest.skip("testcontainers not installed")
    try:
        pg = PostgresContainer(IMAGE, driver="psycopg2", username="gw_admin", password="gw_admin", dbname="tsdb")
        pg.start()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"could not start a testcontainers TimescaleDB: {e}")
    try:
        url = pg.get_connection_url()
        eng = create_engine(url, isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            c.execute(text("CREATE SCHEMA IF NOT EXISTS gridworks"))
            # the bundle's time-weighted averages (time_weight, interpolated_average)
            c.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb_toolkit"))
        Base.metadata.create_all(eng)
        seed(eng)
        eng.dispose()
        yield url
    finally:
        pg.stop()


@pytest.fixture
def app(pg_url: str) -> FastAPI:
    engine = create_async_engine(async_url(pg_url))
    maker = async_sessionmaker(bind=engine, expire_on_commit=False)

    async def test_db():
        async with maker() as s:
            yield s

    app = FastAPI()
    for router in (
        installation_summaries.router, session.router, hourly_electricity.router, readings_csv.router,
        synced_readings_bundle.router, price_forecast.router, tou_tariff.router, weather_forecast.router,
        flo_recommendation.router, house_price_forecast.router, latest_price.router,
    ):
        app.include_router(router)
    app.dependency_overrides[get_db] = test_db
    return app


@pytest.fixture
async def client(app: FastAPI):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


def async_url(pg_url: str) -> str:
    return pg_url.replace("postgresql+psycopg2://", "postgresql+asyncpg://")


@pytest.fixture
def db_session(pg_url: str):
    """An async session on the seeded database for calling query helpers directly."""
    engine = create_async_engine(async_url(pg_url))
    return async_sessionmaker(bind=engine, expire_on_commit=False)


async def login(client: httpx.AsyncClient, username: str) -> dict[str, str]:
    r = await client.post("/api/v2/sessions", data={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


class GitHubStub:
    """Stands in for httpx.AsyncClient in the commit-standing resolver: a
    compare call for a commit answers with the status set for it, 404 for
    a commit it has no answer for, or raises `error`."""

    statuses: dict[str, str] = {}
    error: Exception | None = None
    calls: list[str] = []

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url: str, headers: dict | None = None) -> httpx.Response:
        commit = url.rsplit("...", 1)[1]
        GitHubStub.calls.append(commit)
        if GitHubStub.error is not None:
            raise GitHubStub.error
        status = GitHubStub.statuses.get(commit)
        if status is None:
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(200, json={"status": status})


@pytest.fixture(autouse=True)
def github(monkeypatch) -> type[GitHubStub]:
    """Every test asks the stub, never GitHub; beech's commit is main's head
    unless a test says otherwise. The resolver's cache starts empty."""
    from api.v2 import commit_standing
    from api.v2.routers import installation_summaries

    GitHubStub.statuses = {BEECH_SCADA_COMMIT: "identical"}
    GitHubStub.error = None
    GitHubStub.calls = []
    monkeypatch.setattr(commit_standing, "AsyncClient", GitHubStub)
    monkeypatch.setattr(installation_summaries, "commit_standings", None)
    return GitHubStub
