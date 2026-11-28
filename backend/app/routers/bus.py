from __future__ import annotations
from fastapi import APIRouter
from app.db import db

router = APIRouter(tags=["写闪总线"])


@router.get("/总线")
def list_bus():
    """总线占用行读侧：可否开单一律由 bus_occupancy 现场重放（硬锁口径），无旁路标志位。"""
    with db() as conn:
        rows = conn.execute(
            """
            SELECT o.board_id, b.name AS board_name, o.holder_order_id, o.generation,
                   o.acquired_at, o.released_at,
                   (SELECT COUNT(*) FROM slots s
                     WHERE s.board_id=o.board_id AND s.write_state='写闪中') AS writing_seats
            FROM bus_occupancy o
            JOIN boards b ON b.id = o.board_id
            ORDER BY o.board_id
            """
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["可否开单"] = "可开单" if d["holder_order_id"] is None else "占用中"
            d["口径"] = "硬锁"
            out.append(d)
        return out
