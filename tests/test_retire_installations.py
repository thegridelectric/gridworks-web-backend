"""The house list and the data-access check against the g_nodes projection:
roles keyed by the TerminalAsset GNodeId, nothing about a person in any
response."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
import uuid

from fastapi import HTTPException
from gw_data.db.models import GNodeSql, MessageSql
import pytest
from sqlalchemy import create_engine, delete, insert

from api.v2.dependencies import decode_token
from api.v2.shared_queries import verify_data_access

from .conftest import BEECH, BEECH_SCADA_COMMIT, BEECH_TA_ID, OAK, OAK_TA_ID, SNAPSHOT_TIME_MS, Seed, login, sample

PERSON_FIELDS = {"Address", "PrimaryContact", "SecondaryContact", "HardwareLayout", "SpaceheatParameters"}


async def test_sysadmin_sees_every_house_keyed_by_ta(client):
    r = await client.get("/api/v2/installations/*/summaries", headers=await login(client, "sysadmin"))
    assert r.status_code == 200, r.text
    houses = {h["GNodeAlias"]: h for h in r.json()}
    assert set(houses) == set(Seed.houses)
    beech, oak = houses[BEECH], houses[OAK]
    assert beech["TaGNodeId"] == str(BEECH_TA_ID)
    assert oak["TaGNodeId"] == str(OAK_TA_ID)
    assert beech["Role"] == "Admin"
    assert beech["DisplayName"] == "Beech"
    for h in (beech, oak):
        assert not PERSON_FIELDS & set(h)
        assert h["TypeName"] == "gw.house.summary"
        assert h["Layout"]["TypeName"] == "layout.lite"
        assert isinstance(h["SendTimeMs"], int)
    assert beech["LatestSnapshotTime"] == datetime.fromtimestamp(SNAPSHOT_TIME_MS / 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert "LatestSnapshotTime" not in oak  # the dict form omits a null field


async def test_summaries_read_the_layout_from_layouts_by_ta(client):
    """The layout is the house's layouts row, keyed by the TA GNodeId: beech
    has no layout.lite in messages at all, and oak's layouts row disagrees
    with the layout.lite in messages."""
    r = await client.get("/api/v2/installations/*/summaries", headers=await login(client, "sysadmin"))
    assert r.status_code == 200, r.text
    houses = {h["GNodeAlias"]: h for h in r.json()}
    assert houses[BEECH]["Layout"]["Version"] == "012"
    assert houses[BEECH]["Layout"]["SystemMode"] == "Heating"
    assert houses[OAK]["Layout"]["Version"] == "016"
    assert "SystemMode" not in houses[OAK]["Layout"]


async def test_summaries_nest_the_operating_status_row(client):
    """The operating status is the house's house_operating_status row, the
    word verbatim; a house without a row has a null OperatingStatus."""
    r = await client.get("/api/v2/installations/*/summaries", headers=await login(client, "sysadmin"))
    assert r.status_code == 200, r.text
    houses = {h["GNodeAlias"]: h for h in r.json()}
    status = houses[BEECH]["OperatingStatus"]
    assert status["TypeName"] == "gw.house.operating.status"
    assert status["ScadaAlias"] == BEECH + ".scada"
    assert status["TopState"] == "Auto"
    assert "OperatingStatus" not in houses[OAK]
    assert "SystemMode" not in houses[BEECH] and "MainAutoState" not in houses[BEECH]


async def test_summaries_state_the_scadas_newest_announced_commit(client, github):
    """ScadaCommit is the newest gw.scada.commit the house's scada sent, and
    ScadaCommitStanding where it stands against main; a house whose scada
    announced none has neither."""
    r = await client.get("/api/v2/installations/*/summaries", headers=await login(client, "sysadmin"))
    assert r.status_code == 200, r.text
    houses = {h["GNodeAlias"]: h for h in r.json()}
    assert houses[BEECH]["Version"] == "005"
    assert houses[BEECH]["ScadaCommit"] == BEECH_SCADA_COMMIT
    assert houses[BEECH]["ScadaCommitStanding"] == "OnMainHead"
    assert "ScadaCommit" not in houses[OAK]
    assert "ScadaCommitStanding" not in houses[OAK]
    assert github.calls == [BEECH_SCADA_COMMIT]


async def test_summaries_ask_github_once_per_commit_across_requests(client, github):
    """The standing is cached, so a second request makes no GitHub call."""
    headers = await login(client, "sysadmin")
    await client.get("/api/v2/installations/*/summaries", headers=headers)
    await client.get("/api/v2/installations/*/summaries", headers=headers)
    assert github.calls == [BEECH_SCADA_COMMIT]


OAK_TWINS = (OAK + "1", OAK + "2")
TWIN_SNAPSHOT_TIME_MS = {OAK_TWINS[0]: SNAPSHOT_TIME_MS + 60_000, OAK_TWINS[1]: SNAPSHOT_TIME_MS + 120_000}


@pytest.fixture
def oak_twins(pg_url: str) -> Iterator[None]:
    """Two more houses, oak1 and oak2, whose aliases begin with oak's, and
    one snapshot from each one's scada. Oak's own scada has sent none."""
    sent = datetime.now(tz=UTC) - timedelta(minutes=1)
    ta_ids = [uuid.uuid4() for _ in OAK_TWINS]
    message_ids = [uuid.uuid4() for _ in OAK_TWINS]
    engine = create_engine(pg_url)
    with engine.begin() as conn:
        conn.execute(insert(GNodeSql), [
            {"id": ta_id, "alias": alias + ".ta", "base_class": "TerminalAsset",
             "g_node_class": "TerminalAsset", "status": "Active",
             "display_name": alias.split(".")[-1].capitalize()}
            for ta_id, alias in zip(ta_ids, OAK_TWINS, strict=True)
        ])
        conn.execute(insert(MessageSql), [
            {"id": message_id, "timestamp": sent, "from_alias": alias + ".scada", "persisted_at": sent,
             "message_type_name": "snapshot.spaceheat",
             "payload": {**sample("snapshot.spaceheat.003.json"), "SnapshotTimeUnixMs": TWIN_SNAPSHOT_TIME_MS[alias]}}
            for message_id, alias in zip(message_ids, OAK_TWINS, strict=True)
        ])
    try:
        yield
    finally:
        with engine.begin() as conn:
            conn.execute(delete(MessageSql).where(MessageSql.id.in_(message_ids)))
            conn.execute(delete(GNodeSql).where(GNodeSql.id.in_(ta_ids)))
        engine.dispose()


async def test_a_snapshot_is_its_own_houses_and_no_other(client, oak_twins):
    """A house's snapshot is the one its own scada sent. Houses whose aliases
    begin with another's give that other house neither a snapshot nor a
    second row."""
    r = await client.get("/api/v2/installations/*/summaries", headers=await login(client, "sysadmin"))
    assert r.status_code == 200, r.text
    assert sorted(h["GNodeAlias"] for h in r.json()) == sorted([*Seed.houses, *OAK_TWINS])
    houses = {h["GNodeAlias"]: h for h in r.json()}
    assert "LatestSnapshotTime" not in houses[OAK]
    for alias in OAK_TWINS:
        assert houses[alias]["LatestSnapshotTime"] == datetime.fromtimestamp(
            TWIN_SNAPSHOT_TIME_MS[alias] / 1000, tz=UTC
        ).strftime("%Y-%m-%dT%H:%M:%SZ")


async def test_owner_sees_only_their_house(client):
    r = await client.get("/api/v2/installations/*/summaries", headers=await login(client, "beech-owner"))
    assert r.status_code == 200, r.text
    assert [(h["GNodeAlias"], h["Role"]) for h in r.json()] == [(BEECH, "Owner")]


async def test_session_sys_admin_is_an_admin_role_on_every_house(client):
    for username, is_admin in (("sysadmin", True), ("beech-owner", False)):
        token = (await login(client, username))["Authorization"].removeprefix("Bearer ")
        assert decode_token(token)["adm"] is is_admin


@pytest.mark.parametrize("username,house,age_days,allowed", [
    ("beech-admin", BEECH, 0, True),
    ("beech-admin", OAK, 11, False),
    ("beech-viewer", BEECH, 0, False),
    ("beech-viewer", BEECH, 11, True),
    ("beech-owner", OAK, 11, False),
    ("sysadmin", OAK, 0, True),
])
async def test_verify_data_access(db_session, username, house, age_days, allowed):
    effective = datetime.now(tz=UTC) - timedelta(days=age_days)
    async with db_session() as db:
        if allowed:
            await verify_data_access(db, username, house, effective)
        else:
            with pytest.raises(HTTPException) as e:
                await verify_data_access(db, username, house, effective)
            assert e.value.status_code == 404


@pytest.mark.parametrize("house,start_ago,allowed", [
    (BEECH, timedelta(hours=5), True),
    (BEECH, timedelta(hours=5, minutes=10), False),
    (BEECH, timedelta(days=11), False),
    (BEECH, None, False),
    (OAK, timedelta(hours=1), False),
])
async def test_an_owner_sees_only_the_last_hours(db_session, house, start_ago, allowed):
    """None is a route that is not behind the visualizer. The window's end
    never opens it: an owner does not get a viewer's data from before ten
    days ago."""
    now = datetime.now(tz=UTC)
    owner_start = None if start_ago is None else now - start_ago
    async with db_session() as db:
        for end in (now, now - timedelta(days=11)):
            if allowed:
                await verify_data_access(db, "beech-owner", house, end, owner_start)
            else:
                with pytest.raises(HTTPException) as e:
                    await verify_data_access(db, "beech-owner", house, end, owner_start)
                assert e.value.status_code == 404


async def test_hourly_electricity_joins_roles_through_the_ta(client):
    end = datetime.now(tz=UTC)
    start = end - timedelta(days=5)
    params = {"start": start.isoformat(), "end": end.isoformat()}
    both = f"/api/v2/installations/{BEECH},{OAK}/hourly.electricity"

    r = await client.get(both, params=params, headers=await login(client, "sysadmin"))
    assert r.status_code == 200, r.text
    assert [row[1:] for row in r.json()] == [[4.0, 50.0]]

    r = await client.get(both, params=params, headers=await login(client, "beech-admin"))
    assert [row[1:] for row in r.json()] == [[1.5, 40.0]]

    # A viewer sees nothing newer than ten days.
    r = await client.get(both, params=params, headers=await login(client, "beech-viewer"))
    assert r.json() == []
    old = {"start": (end - timedelta(days=30)).isoformat(), "end": (end - timedelta(days=11)).isoformat()}
    r = await client.get(both, params=old, headers=await login(client, "beech-viewer"))
    assert [row[1:] for row in r.json()] == [[3.0, 30.0]]

    # An owner has no hourly data, not even what a viewer can see.
    for window in (params, old):
        r = await client.get(both, params=window, headers=await login(client, "beech-owner"))
        assert r.json() == []
