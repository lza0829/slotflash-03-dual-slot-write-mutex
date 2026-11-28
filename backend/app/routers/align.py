from __future__ import annotations
from fastapi import APIRouter
from app.db import db

router = APIRouter(tags=["校验屏"])


@router.get("/校验")
def align_snapshot():
    with db() as conn:
        slots = conn.execute(
            """
            SELECT s.board_id, b.name AS board_name, s.slot_key, s.role, s.write_state,
                   s.boot_color, b.active_slot
            FROM slots s JOIN boards b ON b.id=s.board_id
            ORDER BY s.board_id, s.slot_key
            """
        ).fetchall()
        boots = conn.execute(
            "SELECT board_id, color, fail_streak, pending_slot FROM boot_chain"
        ).fetchall()
        orders = conn.execute(
            """
            SELECT id, board_id, target_slot, status, bus_generation
            FROM flash_orders ORDER BY id DESC LIMIT 20
            """
        ).fetchall()
        bus = conn.execute(
            """
            SELECT o.board_id, b.name AS board_name, o.holder_order_id, o.generation,
                   o.acquired_at,
                   (SELECT COUNT(*) FROM slots s
                     WHERE s.board_id=o.board_id AND s.write_state='写闪中') AS writing_seats
            FROM bus_occupancy o
            JOIN boards b ON b.id = o.board_id
            ORDER BY o.board_id
            """
        ).fetchall()
        policy = conn.execute("SELECT mode, hold_sec FROM rollback_policy WHERE id=1").fetchone()
        bus_projection = []
        for r in bus:
            d = dict(r)
            # 读侧按硬锁口径现场重放；双席同写为对账告警位，硬锁下恒为「否」
            d["可否开单"] = "可开单" if d["holder_order_id"] is None else "占用中"
            d["双席同写"] = "是" if d["writing_seats"] > 1 else "否"
            bus_projection.append(d)
        return {
            "口径": "硬锁：一板一笔未收口",
            "闪槽投影": [dict(r) for r in slots],
            "启动链投影": [dict(r) for r in boots],
            "写闪近单": [dict(r) for r in orders],
            "总线投影": bus_projection,
            "回退拨": dict(policy) if policy else {},
        }
