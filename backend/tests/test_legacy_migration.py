"""历史脏库迁移：现场已出现的「同板两笔都进写闪中」必须收敛到一板一笔。"""
import sqlite3

from app.db import init_schema

LEGACY_SCHEMA = """
CREATE TABLE firmwares (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL,
  digest TEXT NOT NULL, verify_state TEXT NOT NULL, size_kb INTEGER NOT NULL DEFAULT 0,
  ready_at TEXT
);
CREATE TABLE boards (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, active_slot TEXT NOT NULL,
  watchdog_sec INTEGER NOT NULL DEFAULT 30
);
CREATE TABLE slots (
  id INTEGER PRIMARY KEY, board_id INTEGER NOT NULL, slot_key TEXT NOT NULL,
  role TEXT NOT NULL, firmware_id INTEGER, write_state TEXT NOT NULL,
  boot_color TEXT NOT NULL DEFAULT '灰'
);
CREATE TABLE flash_orders (
  id INTEGER PRIMARY KEY, board_id INTEGER NOT NULL, target_slot TEXT NOT NULL,
  firmware_id INTEGER NOT NULL, status TEXT NOT NULL, note TEXT, created_at TEXT NOT NULL
);
"""


def test_legacy_dual_writing_converges(tmp_path):
    conn = sqlite3.connect(tmp_path / "legacy.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(LEGACY_SCHEMA)
    ts = "2026-11-28T00:00:00Z"
    conn.execute("INSERT INTO firmwares VALUES (1,'m','1.0.0','d','已校验',1,?)", (ts,))
    conn.execute("INSERT INTO boards VALUES (1,'edge-x','A',30)")
    # 现场事故形态：A 槽写闪中，B 槽又被第二人开单也写闪中
    conn.execute("INSERT INTO slots VALUES (1,1,'A','现运行',1,'写闪中','绿')")
    conn.execute("INSERT INTO slots VALUES (2,1,'B','空闲',1,'写闪中','灰')")
    conn.execute("INSERT INTO flash_orders VALUES (1,1,'A',1,'写闪中','底座占位写闪',?)", (ts,))
    conn.execute("INSERT INTO flash_orders VALUES (2,1,'B',1,'写闪中','底座占位写闪',?)", (ts,))
    conn.commit()

    init_schema(conn)  # 迁移：硬锁收敛
    init_schema(conn)  # 幂等：再跑一遍结果不变

    occ = conn.execute("SELECT * FROM bus_occupancy WHERE board_id=1").fetchone()
    assert occ["holder_order_id"] == 1 and occ["generation"] == 1
    o1 = conn.execute("SELECT * FROM flash_orders WHERE id=1").fetchone()
    o2 = conn.execute("SELECT * FROM flash_orders WHERE id=2").fetchone()
    assert o1["status"] == "写闪中" and o1["bus_generation"] == 1
    assert o2["status"] == "已失败" and o2["bus_generation"] is None
    seats = {r["slot_key"]: r["write_state"] for r in conn.execute("SELECT * FROM slots")}
    assert seats == {"A": "写闪中", "B": "写废"}
    conn.close()
