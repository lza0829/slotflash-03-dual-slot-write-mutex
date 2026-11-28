import os
import tempfile

# 必须在导入 app 之前钉死测试库路径（config 在 import 时读环境变量）
_fd, _db_path = tempfile.mkstemp(prefix="slotflash-test-", suffix=".db")
os.close(_fd)
os.environ["SLOTFLASH_DB"] = _db_path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.db import connect


@pytest.fixture(scope="session")
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def fresh_db():
    """每用例重置为标准盘面：两板各 A/B 两槽、两只已校验固件、空总线行。"""
    conn = connect()
    try:
        conn.execute("PRAGMA foreign_keys = OFF")  # 清库重置期间暂挂外键，避免删除顺序约束
        for table in ("flash_orders", "bus_occupancy", "boot_chain", "slots", "boards", "firmwares", "events"):
            conn.execute(f"DELETE FROM {table}")
        ts = "2026-11-28T00:00:00Z"
        conn.execute(
            "INSERT INTO firmwares(id, name, version, digest, verify_state, size_kb, ready_at)"
            " VALUES (1,'modem-core','1.0.0','sha256:t1','已校验',1024,?)", (ts,),
        )
        conn.execute(
            "INSERT INTO firmwares(id, name, version, digest, verify_state, size_kb, ready_at)"
            " VALUES (2,'modem-core','2.0.0','sha256:t2','已校验',2048,?)", (ts,),
        )
        conn.execute("INSERT INTO boards(id, name, active_slot, watchdog_sec) VALUES (1,'edge-t1','A',30)")
        conn.execute("INSERT INTO boards(id, name, active_slot, watchdog_sec) VALUES (2,'edge-t2','B',45)")
        conn.execute("INSERT INTO slots(board_id, slot_key, role, firmware_id, write_state, boot_color)"
                     " VALUES (1,'A','现运行',1,'完好','绿')")
        conn.execute("INSERT INTO slots(board_id, slot_key, role, firmware_id, write_state, boot_color)"
                     " VALUES (1,'B','空闲',NULL,'空','灰')")
        conn.execute("INSERT INTO slots(board_id, slot_key, role, firmware_id, write_state, boot_color)"
                     " VALUES (2,'A','空闲',NULL,'空','灰')")
        conn.execute("INSERT INTO slots(board_id, slot_key, role, firmware_id, write_state, boot_color)"
                     " VALUES (2,'B','现运行',1,'完好','绿')")
        conn.execute("INSERT INTO bus_occupancy(board_id, holder_order_id, generation) VALUES (1,NULL,0)")
        conn.execute("INSERT INTO bus_occupancy(board_id, holder_order_id, generation) VALUES (2,NULL,0)")
        conn.commit()
    finally:
        conn.close()
    yield


def open_order(client, board_id, slot, fw=1):
    return client.post("/api/写闪单", json={"board_id": board_id, "target_slot": slot, "firmware_id": fw})


def get_order(client, oid):
    return next(r for r in client.get("/api/写闪单").json() if r["id"] == oid)


def slot_state(client, board_id, slot_key):
    rows = client.get("/api/闪槽").json()
    return next(r for r in rows if r["board_id"] == board_id and r["slot_key"] == slot_key)


def bus_row(client, board_id):
    return next(r for r in client.get("/api/总线").json() if r["board_id"] == board_id)


def align_bus(client, board_id):
    data = client.get("/api/校验").json()
    return data, next(r for r in data["总线投影"] if r["board_id"] == board_id)
