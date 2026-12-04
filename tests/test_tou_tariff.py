"""The tou-tariff route answers the fleet tariff in `residential.tou.tariff` wire form."""

from api.sema.types import ResidentialTouTariff

from .conftest import login


async def test_current_tariff_is_the_word(client):
    r = await client.get("/api/v2/tou-tariff/current", headers=await login(client, "beech-viewer"))
    assert r.status_code == 200, r.text
    word = r.json()
    assert word["TypeName"] == "residential.tou.tariff"
    assert word["Version"] == "000"
    tariff = ResidentialTouTariff.from_dict(word)
    assert tariff.timezone_str == "America/New_York"
    assert {s.period for s in tariff.periods} == {"OnPeak", "Shoulder", "OffPeak"}
    assert {p.season for p in tariff.delivery_prices} == {s.name for s in tariff.seasons}
    assert any(h.name == "Thanksgiving Day" for h in tariff.holidays)


async def test_tariff_needs_a_login(client):
    r = await client.get("/api/v2/tou-tariff/current")
    assert r.status_code == 401
