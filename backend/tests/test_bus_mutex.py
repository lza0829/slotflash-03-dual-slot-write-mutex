"""同板写席互斥复现矩阵（硬锁臂，钉死唯一口径）。

矩阵覆盖：同板后开单 / 收口后再开 / 两人同时开单 / 半截并写脏写席 /
先开单失败回滚后立刻再开 / 放线后投影即时收回（并写延占臂不存在，无到期概念）/
跨板互不影响 / 占用行·世代戳·回执·双席投影卡对账。
"""
import concurrent.futures as cf

from fastapi.testclient import TestClient

from app.main import app
from conftest import open_order, get_order, slot_state, bus_row, align_bus


def test_same_board_second_order_rejected(client):
    """同板后开单：先开单写闪中，后开单整笔驳回；先开单与总线快照分毫不动。"""
    r1 = open_order(client, 1, "A")
    assert r1.status_code == 201
    o1 = r1.json()
    assert o1["status"] == "写闪中" and o1["bus_generation"] == 1

    before_o1 = get_order(client, o1["id"])
    before_bus = bus_row(client, 1)
    before_slot_b = slot_state(client, 1, "B")

    r2 = open_order(client, 1, "B")
    assert r2.status_code == 409
    receipt = r2.json()
    # 后开单回执：持久化的已驳回单，载明占用者与世代戳
    assert receipt["status"] == "已驳回"
    assert receipt["bus_generation"] is None
    assert f"单#{o1['id']}" in receipt["note"] and "世代1" in receipt["note"]

    # 不改先开单、不占新写席、不动总线快照
    assert get_order(client, o1["id"]) == before_o1
    assert bus_row(client, 1)["holder_order_id"] == before_bus["holder_order_id"]
    assert bus_row(client, 1)["generation"] == before_bus["generation"] == 1
    assert slot_state(client, 1, "B")["write_state"] == before_slot_b["write_state"] == "空"
    assert slot_state(client, 1, "B")["firmware_id"] is None

    # 校验屏双席投影卡：占用中、在写席恰一席、双席同写=否；两笔流水可对照
    data, proj = align_bus(client, 1)
    assert data["口径"] == "硬锁：一板一笔未收口"
    assert proj["可否开单"] == "占用中" and proj["holder_order_id"] == o1["id"]
    assert proj["writing_seats"] == 1 and proj["双席同写"] == "否"
    flows = {r["id"]: r["status"] for r in data["写闪近单"]}
    assert flows[o1["id"]] == "写闪中" and flows[receipt["id"]] == "已驳回"


def test_close_then_reopen_generation_advances(client):
    """收口后再开：放线即解放，下一笔占线世代 +1。"""
    o1 = open_order(client, 1, "A").json()
    closed = client.post(f"/api/写闪单/{o1['id']}/收口").json()
    assert closed["status"] == "已完成"
    assert slot_state(client, 1, "A")["write_state"] == "完好"
    bus = bus_row(client, 1)
    assert bus["holder_order_id"] is None and bus["generation"] == 1
    assert bus["可否开单"] == "可开单" and bus["released_at"]

    r2 = open_order(client, 1, "B")
    assert r2.status_code == 201
    assert r2.json()["bus_generation"] == 2
    bus = bus_row(client, 1)
    assert bus["holder_order_id"] == r2.json()["id"] and bus["generation"] == 2


def test_concurrent_openers_single_winner(client):
    """两人同时开单：N 路并发只有一笔占到线，其余全部整笔驳回，世代只 +1。"""
    n = 8

    def attempt(_):
        with TestClient(app) as c:
            return c.post("/api/写闪单", json={"board_id": 1, "target_slot": "A", "firmware_id": 1})

    with cf.ThreadPoolExecutor(max_workers=n) as pool:
        results = list(pool.map(attempt, range(n)))

    wins = [r for r in results if r.status_code == 201]
    loses = [r for r in results if r.status_code == 409]
    assert len(wins) == 1 and len(loses) == n - 1

    winner = wins[0].json()
    orders = client.get("/api/写闪单").json()
    assert [o["status"] for o in orders].count("写闪中") == 1
    assert [o["status"] for o in orders].count("已驳回") == n - 1
    # 驳回回执全部指向唯一持线单与同一个世代戳
    for r in loses:
        body = r.json()
        assert f"单#{winner['id']}" in body["note"] and "世代1" in body["note"]

    bus = bus_row(client, 1)
    assert bus["holder_order_id"] == winner["id"] and bus["generation"] == 1
    _, proj = align_bus(client, 1)
    assert proj["writing_seats"] == 1 and proj["双席同写"] == "否"


def test_rejected_second_order_leaves_no_dirty_seat(client):
    """半截并写脏写席：硬锁下并写臂不存在，后开单留不下任何半截写席。"""
    o1 = open_order(client, 1, "B").json()
    before_a = slot_state(client, 1, "A")

    r2 = open_order(client, 1, "A")
    assert r2.status_code == 409

    # 目标写席保持开单前原样，后开单永不进写闪中、更不可能「先开单仍写闪中、后开单已完好」
    after_a = slot_state(client, 1, "A")
    assert after_a["write_state"] == before_a["write_state"] == "完好"
    assert after_a["firmware_id"] == before_a["firmware_id"] == 1
    o2 = get_order(client, r2.json()["id"])
    assert o2["status"] == "已驳回"
    assert slot_state(client, 1, "B")["write_state"] == "写闪中"
    # 已驳回单是终态：对它收口/判失败都是幂等回现状，翻不成已完成
    assert client.post(f"/api/写闪单/{o2['id']}/收口").json()["status"] == "已驳回"
    assert client.post(f"/api/写闪单/{o2['id']}/失败").json()["status"] == "已驳回"
    assert get_order(client, o1["id"])["status"] == "写闪中"


def test_first_fail_rollback_then_immediate_reopen(client):
    """先开单失败回滚：同事务判败+写席写废+放线；后开单立刻可开，世代 +1。"""
    o1 = open_order(client, 1, "A").json()
    failed = client.post(f"/api/写闪单/{o1['id']}/失败").json()
    assert failed["status"] == "已失败"
    assert slot_state(client, 1, "A")["write_state"] == "写废"
    bus = bus_row(client, 1)
    assert bus["holder_order_id"] is None and bus["generation"] == 1
    assert bus["可否开单"] == "可开单"

    r2 = open_order(client, 1, "A")
    assert r2.status_code == 201
    assert r2.json()["bus_generation"] == 2
    assert slot_state(client, 1, "A")["write_state"] == "写闪中"


def test_projection_retracts_immediately_on_release(client):
    """并写延占到期投影收回：硬锁臂无延占机制，放线后下一次读投影即收回。"""
    o1 = open_order(client, 1, "A").json()
    _, proj = align_bus(client, 1)
    assert proj["可否开单"] == "占用中"

    client.post(f"/api/写闪单/{o1['id']}/收口")
    _, proj = align_bus(client, 1)
    assert proj["可否开单"] == "可开单" and proj["holder_order_id"] is None

    o2 = open_order(client, 1, "A").json()
    client.post(f"/api/写闪单/{o2['id']}/失败")
    bus = bus_row(client, 1)
    assert bus["可否开单"] == "可开单" and bus["holder_order_id"] is None
    # 占用行没有任何延占/到期字段——并写延占臂不在代码路径里
    assert not any("延" in k or "expir" in k.lower() or "extend" in k.lower() for k in bus)


def test_cross_board_not_blocked(client):
    """范围钉在同板：一板占线不挡另一板，各自世代独立。"""
    r1 = open_order(client, 1, "A")
    r2 = open_order(client, 2, "A")
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["bus_generation"] == 1 and r2.json()["bus_generation"] == 1
    assert bus_row(client, 1)["可否开单"] == "占用中"
    assert bus_row(client, 2)["可否开单"] == "占用中"


def test_close_is_idempotent(client):
    """收口幂等：重复收口不重复放线，总线行与单保持一致。"""
    o1 = open_order(client, 1, "A").json()
    client.post(f"/api/写闪单/{o1['id']}/收口")
    again = client.post(f"/api/写闪单/{o1['id']}/收口").json()
    assert again["status"] == "已完成"
    bus = bus_row(client, 1)
    assert bus["holder_order_id"] is None and bus["generation"] == 1


def test_books_reconcile_across_flow(client):
    """对账：占用行、先开单世代戳、后开单回执、双席投影卡全程对得上。"""
    o1 = open_order(client, 1, "A").json()          # 世代1 持线
    r2 = open_order(client, 1, "B")                  # 整笔驳回
    client.post(f"/api/写闪单/{o1['id']}/失败")       # 放线，写席写废
    o3 = open_order(client, 1, "B").json()          # 世代2 持线

    bus = bus_row(client, 1)
    assert bus["holder_order_id"] == o3["id"] and bus["generation"] == 2
    assert get_order(client, o3["id"])["bus_generation"] == bus["generation"]
    assert get_order(client, o1["id"])["bus_generation"] == 1
    assert get_order(client, r2.json()["id"])["status"] == "已驳回"

    data, proj = align_bus(client, 1)
    assert proj["holder_order_id"] == o3["id"] and proj["generation"] == 2
    assert proj["writing_seats"] == 1 and proj["双席同写"] == "否"
    seats = {r["slot_key"]: r["write_state"] for r in data["闪槽投影"] if r["board_id"] == 1}
    assert seats == {"A": "写废", "B": "写闪中"}
    flows = {r["id"]: (r["status"], r["bus_generation"]) for r in data["写闪近单"]}
    assert flows[o1["id"]] == ("已失败", 1)
    assert flows[r2.json()["id"]] == ("已驳回", None)
    assert flows[o3["id"]] == ("写闪中", 2)
