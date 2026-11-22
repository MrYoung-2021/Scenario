import httpx
import pytest

from schemas.location import LocationProfileSummary, LocationResult
from schemas.retrieval import RetrievedItem, RetrievalResult
from services.location_service import AmapLocationProvider, _load_location_profile


def location_result() -> LocationResult:
    return LocationResult(
        place_id="fake:1",
        display_name="北京市，中国",
        country="中国",
        admin1="北京市",
        latitude=39.9042,
        longitude=116.4074,
        bbox=(39.4, 41.1, 115.4, 117.5),
        source="fake",
    )


@pytest.mark.asyncio
async def test_amap_provider_uses_server_key_and_normalizes_response() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "status": "1",
                "tips": [
                    {
                        "id": "B000A816R6",
                        "name": "天安门广场",
                        "address": "北京市东城区西长安街",
                        "city": ["北京市"],
                        "district": "东城区",
                        "location": "116.397455,39.909187",
                    },
                    {
                        "id": "INVALID",
                        "name": "海外测试地点",
                        "address": "International Test Address",
                        "city": [],
                        "district": "",
                        "location": "150.0,60.0",
                    },
                ],
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = AmapLocationProvider(
        endpoint="https://example.test/v3/assistant/inputtips",
        api_key="server-secret",
        user_agent="ScenarioAgent-Test/1.0",
        timeout_seconds=1,
        minimum_interval_seconds=0,
        client=client,
    )
    try:
        results = await provider.search("天安门", 8)
    finally:
        await client.aclose()

    assert len(results) == 2
    assert results[0].display_name == "天安门广场"
    assert results[0].address == "北京市东城区西长安街"
    assert results[0].admin1 == "北京市"
    assert results[0].admin2 == "东城区"
    assert results[0].source == "amap"
    assert results[1].display_name == "海外测试地点"
    assert results[1].country is None
    assert results[1].admin1 is None
    assert results[1].latitude == 60.0
    assert results[1].longitude == 150.0
    assert requests[0].url.params["key"] == "server-secret"
    assert requests[0].url.params["keywords"] == "天安门"
    assert requests[0].url.params["output"] == "json"
    assert requests[0].url.params["datatype"] == "all"
    assert requests[0].url.path.endswith("/inputtips")


@pytest.mark.asyncio
async def test_location_profile_returns_ai_summary_instead_of_raw_json() -> None:
    class FakeRetriever:
        async def retrieve(self, request):
            return RetrievalResult(items=[RetrievedItem(
                content='{"terrain":"山地","temperature":"10-20C","metadata":{"source":"raw"}}',
                backend="standard",
                category="environment",
                source="环境资料",
                source_id="env-1",
                score=0.9,
                verified=True,
            )])

    captured = {}

    async def summarize(location, season, documents):
        captured["documents"] = documents
        return LocationProfileSummary(
            geography="该地区以山地为主，地势起伏明显，交通通行易受地形制约。",
            climate="当地气温随海拔变化明显，降水和低能见度天气可能影响行动。",
        )

    location = location_result().model_copy(update={"place_id": "amap:test", "source": "amap"})
    profile = await _load_location_profile(
        location,
        "秋",
        retriever=FakeRetriever(),
        summarizer=summarize,
    )

    assert captured["documents"][0].startswith("{")
    assert profile.geography["terrain"].startswith("该地区以山地为主")
    assert profile.climate["seasonal_temperature"].startswith("当地气温")
    assert "{" not in profile.geography["terrain"]
