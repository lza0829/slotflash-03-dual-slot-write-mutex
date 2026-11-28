from __future__ import annotations
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from app.db import db
from app.services.common import now_iso

router = APIRouter(tags=["写闪单"])

# 同板写席互斥口径（全局唯一，钉死硬锁臂，无运行期开关、无开单前人工拍板）：
#   一板一条写闪总线，总线令牌 = bus_occupancy 单行；holder_order_id 非空即占用，
#   generation 为占用世代戳，每占线一次 +1、只增不减。
#   开单 = 同一事务内「落回执 + 原子占线」：占到则写闪中；占不到则整笔驳回（已驳回回执），
#   不占新写席、不改先开单、不动总线快照。收口/失败才放线，放线按 holder 守卫。
# 并写延占臂不实现：无并写字段、无延占秒数，同板第二笔永远整笔失败，两臂不混站。


class FlashBody(BaseModel):
    board_id: int
    target_slot: str = Field(pattern="^[AB]$")
    firmware_id: int


@router.get("/写闪单")
def list_orders():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT o.id, o.board_id, b.name AS board_name, o.target_slot, o.firmware_id,
                   f.version AS firmware_version, o.status, o.note, o.created_at, o.bus_generation
            FROM flash_orders o
            JOIN boards b ON b.id = o.board_id
            JOIN firmwares f ON f.id = o.firmware_id
            ORDER BY o.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/写闪单", status_code=201)
def create_order(body: FlashBody):
    with db() as conn:
        board = conn.execute("SELECT * FROM boards WHERE id=?", (body.board_id,)).fetchone()
        fw = conn.execute("SELECT * FROM firmwares WHERE id=?", (body.firmware_id,)).fetchone()
        slot = conn.execute(
            "SELECT * FROM slots WHERE board_id=? AND slot_key=?",
            (body.board_id, body.target_slot),
        ).fetchone()
        if not board or not fw or not slot:
            raise HTTPException(400, "板卡/固件/槽位不存在")
        ts = now_iso()
        # 1) 同事务先落回执行；占不到线就在本事务内改写为已驳回，不会留下写闪中残单
        cur = conn.execute(
            """
            INSERT INTO flash_orders(board_id, target_slot, firmware_id, status, note, created_at)
            VALUES (?,?,?,?,?,?)
            """,
            (body.board_id, body.target_slot, body.firmware_id, "写闪中", "开单待占线", ts),
        )
        oid = cur.lastrowid
        # 2) 原子占线：仅当总线空闲才生效；并发开单由 SQLite 写锁串行化，只有一笔能占到
        got = conn.execute(
            """
            INSERT INTO bus_occupancy(board_id, holder_order_id, generation, acquired_at)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(board_id) DO UPDATE SET
              holder_order_id = excluded.holder_order_id,
              generation      = bus_occupancy.generation + 1,
              acquired_at     = excluded.acquired_at
            WHERE bus_occupancy.holder_order_id IS NULL
            """,
            (body.board_id, oid, ts),
        ).rowcount
        if got:
            gen = conn.execute(
                "SELECT generation FROM bus_occupancy WHERE board_id=?", (body.board_id,)
            ).fetchone()["generation"]
            conn.execute(
                "UPDATE flash_orders SET note=?, bus_generation=? WHERE id=?",
                ("硬锁占线写闪", gen, oid),
            )
            conn.execute(
                "UPDATE slots SET write_state=?, firmware_id=? WHERE id=?",
                ("写闪中", body.firmware_id, slot["id"]),
            )
            conn.execute(
                "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
                ("写闪", f"order-{oid}", f"开写闪 {board['name']}/{body.target_slot} 世代{gen}", ts),
            )
            return dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone())
        # 3) 占不到线：同事务内把回执定死为已驳回；总线行/先开单/写席一概不动，
        #    总线快照保持开单之前原样（后开单与总线推进同成同败）
        occ = conn.execute(
            "SELECT holder_order_id, generation FROM bus_occupancy WHERE board_id=?",
            (body.board_id,),
        ).fetchone()
        note = f"总线被单#{occ['holder_order_id']} 占用（世代{occ['generation']}），整笔驳回"
        conn.execute("UPDATE flash_orders SET status='已驳回', note=? WHERE id=?", (note, oid))
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("写闪驳回", f"order-{oid}", note, ts),
        )
        receipt = dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone())
        return JSONResponse(status_code=409, content=receipt)


@router.post("/写闪单/{oid}/收口")
def close_order(oid: int):
    with db() as conn:
        o = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        if not o:
            raise HTTPException(404, "写闪单不存在")
        ts = now_iso()
        cur = conn.execute(
            "UPDATE flash_orders SET status=?, note=? WHERE id=? AND status='写闪中'",
            ("已完成", "收口放线", oid),
        )
        if cur.rowcount == 0:
            return dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone())
        conn.execute(
            "UPDATE slots SET write_state=? WHERE board_id=? AND slot_key=?",
            ("完好", o["board_id"], o["target_slot"]),
        )
        rel = conn.execute(
            """
            UPDATE bus_occupancy SET holder_order_id=NULL, released_at=?
            WHERE board_id=? AND holder_order_id=?
            """,
            (ts, o["board_id"], oid),
        ).rowcount
        if rel != 1:
            # 占用行与持线单对不上：整事务回滚，绝不留半截
            raise HTTPException(500, "总线占用行与写闪单对不上，已整体回滚")
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("写闪收口", f"order-{oid}", f"收口放线 世代{o['bus_generation']}", ts),
        )
        return dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone())


@router.post("/写闪单/{oid}/失败")
def fail_order(oid: int):
    """先开单失败回滚：单判已失败、写席置写废、同事务放线；放线后同板可立刻再开。"""
    with db() as conn:
        o = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        if not o:
            raise HTTPException(404, "写闪单不存在")
        ts = now_iso()
        cur = conn.execute(
            "UPDATE flash_orders SET status=?, note=? WHERE id=? AND status='写闪中'",
            ("已失败", "写闪失败回滚放线", oid),
        )
        if cur.rowcount == 0:
            return dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone())
        conn.execute(
            "UPDATE slots SET write_state=? WHERE board_id=? AND slot_key=?",
            ("写废", o["board_id"], o["target_slot"]),
        )
        rel = conn.execute(
            """
            UPDATE bus_occupancy SET holder_order_id=NULL, released_at=?
            WHERE board_id=? AND holder_order_id=?
            """,
            (ts, o["board_id"], oid),
        ).rowcount
        if rel != 1:
            raise HTTPException(500, "总线占用行与写闪单对不上，已整体回滚")
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("写闪失败", f"order-{oid}", f"失败回滚放线 世代{o['bus_generation']}", ts),
        )
        return dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone())
