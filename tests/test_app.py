"""Flask 页面/API 测试：覆盖网页演示里的关键操作。"""

import json
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tape_library.app import create_app


@pytest.fixture()
def client():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        app = create_app(data_dir)
        app.config.update(TESTING=True, SEED_DEMO=True, DEMO_MODE=True)
        client = app.test_client()
        yield client, app


def test_pages_render(client):
    c, _ = client
    for url in ("/", "/demo", "/tapes/TAPE-0002", "/tapes/UNKNOWN-TAPE"):
        resp = c.get(url)
        assert resp.status_code == 200, url
    assert "TAPE-0002".encode() in c.get("/tapes/TAPE-0002").data


def test_api_lookup_and_place(client):
    c, _ = client
    resp = c.get("/api/tapes/TAPE-0002")
    assert resp.status_code == 200
    assert resp.json["tape"]["shelf"] == "A-04-03"

    resp = c.post("/api/tapes/place", json={"barcode": "TAPE-0006", "shelf": "E-02-01", "operator": "值班员"})
    assert resp.status_code == 200, resp.json
    resp = c.get("/api/tapes/TAPE-0006")
    assert resp.json["tape"]["shelf"] == "E-02-01"

    resp = c.post("/api/tapes/place", json={"barcode": "TAPE-0006", "shelf": ""})
    assert resp.status_code == 400
    assert "库位" in resp.json["error"]


def test_api_retire_terminal(client):
    c, _ = client
    resp = c.post("/api/tapes/retire", json={"barcode": "TAPE-0005", "note": "介质老化"})
    assert resp.status_code == 200
    resp = c.post("/api/tapes/place", json={"barcode": "TAPE-0005", "shelf": "A-01-01"})
    assert resp.status_code == 400
    assert "退役" in resp.json["error"]
    resp = c.post("/api/tapes/retire", json={"barcode": "NOT-IN-CATALOG"})
    assert resp.status_code == 400


def test_api_segments_and_merge(client):
    c, app = client
    segments = c.get("/api/segments").json
    assert len(segments["segments"]) == 4
    assert len(segments["pairs"]) == 3

    left, right = segments["pairs"][0]["left"], segments["pairs"][0]["right"]
    resp = c.post("/api/segments/merge", json={"left": left, "right": right})
    assert resp.status_code == 200, resp.json
    assert resp.json["result"]["dropped_count"] > 0
    resp = c.get("/api/tapes/TAPE-0003")
    assert resp.json["tape"]["shelf"] == "C-02-03"

    # 不相邻的拦截
    segments = c.get("/api/segments").json
    resp = c.post("/api/segments/merge", json={"left": segments["segments"][0]["id"], "right": segments["segments"][2]["id"]})
    assert resp.status_code == 400


def test_api_merge_failure_returns_409_and_keeps_segments(client):
    c, app = client
    segments = c.get("/api/segments").json
    left, right = segments["pairs"][0]["left"], segments["pairs"][0]["right"]
    before = [s["id"] for s in segments["segments"]]
    c.post("/api/tapes/place", json={"barcode": "TAPE-0006", "shelf": "E-02-01"})
    resp = c.post("/api/segments/merge", json={"left": left, "right": right, "simulate_failure": True})
    assert resp.status_code == 409
    assert resp.json["merge_failed"] is True
    after = [s["id"] for s in c.get("/api/segments").json["segments"]]
    assert after == before
    assert c.get("/api/tapes/TAPE-0006").json["tape"]["shelf"] == "E-02-01"


def test_api_inventory_flow(client):
    c, app = client
    resp = c.post("/api/inventories", json={"operator": "值班员"})
    assert resp.status_code == 200, resp.json
    inv_id = resp.json["inventory"]["id"]
    assert resp.json["url"].endswith(inv_id)

    page = c.get(f"/inventories/{inv_id}")
    assert page.status_code == 200

    # 开始盘点后移架不影响开始目录
    c.post("/api/tapes/place", json={"barcode": "TAPE-0003", "shelf": "C-09-09"})
    lookup = c.get(f"/api/inventories/{inv_id}/lookup/TAPE-0003")
    assert lookup.json["snapshot_shelf"] == "C-02-03"
    assert lookup.json["current"]["shelf"] == "C-09-09"

    check = c.post(f"/api/inventories/{inv_id}/check", json={"barcode": "TAPE-0003", "found": True})
    assert check.json["record"]["result"] == "relocated"

    # 盘点中归并：段文件回收，但开始目录仍可从保护的硬链接读取
    pairs = c.get("/api/segments").json["pairs"]
    resp = c.post("/api/segments/merge", json={"left": pairs[0]["left"], "right": pairs[0]["right"]})
    assert resp.status_code == 200
    assert resp.json["result"]["reclaimed"]

    resp = c.post(f"/api/inventories/{inv_id}/close")
    assert resp.status_code == 200

    resp = c.post(f"/api/inventories/{inv_id}/check", json={"barcode": "TAPE-0001", "found": True})
    assert resp.status_code == 400


def test_api_inventory_lookup_after_close_404(client):
    c, app = client
    inv_id = c.post("/api/inventories", json={"operator": "值班员"}).json["inventory"]["id"]
    c.post(f"/api/inventories/{inv_id}/close")
    resp = c.get(f"/api/inventories/{inv_id}/lookup/TAPE-0001")
    assert resp.status_code == 404


def test_api_unknown_inventory_404(client):
    c, _ = client
    assert c.get("/inventories/inv-bogus").status_code == 404
    assert c.get("/api/inventories/inv-bogus").status_code == 404


def test_demo_reset(client):
    c, app = client
    c.post("/api/tapes/place", json={"barcode": "TAPE-0006", "shelf": "ZZ-01"})
    assert c.get("/api/tapes/TAPE-0006").json["tape"]["shelf"] == "ZZ-01"
    resp = c.post("/api/demo/reset")
    assert resp.status_code == 200
    assert c.get("/api/tapes/TAPE-0006").json["tape"]["shelf"] == "E-01-01"
    assert c.get("/api/summary").json["summary"]["segment_count"] == 4
