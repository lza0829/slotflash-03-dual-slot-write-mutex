from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH


def connect() -> sqlite3.Connection:
    # timeout 即 busy_timeout：并发开单在 SQLite 写锁上排队串行，而不是直接报 locked
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS firmwares (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          version TEXT NOT NULL,
          digest TEXT NOT NULL,
          verify_state TEXT NOT NULL,
          size_kb INTEGER NOT NULL DEFAULT 0,
          ready_at TEXT
        );
        CREATE TABLE IF NOT EXISTS boards (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          active_slot TEXT NOT NULL,
          watchdog_sec INTEGER NOT NULL DEFAULT 30
        );
        CREATE TABLE IF NOT EXISTS slots (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          slot_key TEXT NOT NULL,
          role TEXT NOT NULL,
          firmware_id INTEGER,
          write_state TEXT NOT NULL,
          boot_color TEXT NOT NULL DEFAULT '灰',
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id),
          UNIQUE(board_id, slot_key)
        );
        CREATE TABLE IF NOT EXISTS flash_orders (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          target_slot TEXT NOT NULL,
          firmware_id INTEGER NOT NULL,
          status TEXT NOT NULL,
          note TEXT,
          created_at TEXT NOT NULL,
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id)
        );
        CREATE TABLE IF NOT EXISTS boot_chain (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL UNIQUE,
          pending_slot TEXT,
          color TEXT NOT NULL,
          fail_streak INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS rollback_policy (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          mode TEXT NOT NULL,
          hold_sec INTEGER NOT NULL DEFAULT 20
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          ref TEXT,
          detail TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bus_occupancy (
          board_id INTEGER PRIMARY KEY,
          holder_order_id INTEGER,
          generation INTEGER NOT NULL DEFAULT 0,
          acquired_at TEXT,
          released_at TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(holder_order_id) REFERENCES flash_orders(id)
        );
        """
    )
    _migrate_bus_lock(conn)


def _migrate_bus_lock(conn: sqlite3.Connection) -> None:
    """硬锁口径的幂等迁移：补世代戳列、补每板总线占用行、收敛历史脏数据。

    历史库里若同板已有多笔「写闪中」（各记各的留下的半截态），只留最早一笔持线，
    其余判「已失败」并把对应写席置「写废」，让库收敛到一板一笔的不变量。
    """
    cols = [r[1] for r in conn.execute("PRAGMA table_info(flash_orders)")]
    if "bus_generation" not in cols:
        conn.execute("ALTER TABLE flash_orders ADD COLUMN bus_generation INTEGER")
    conn.execute(
        """
        INSERT OR IGNORE INTO bus_occupancy(board_id, holder_order_id, generation)
        SELECT id, NULL, 0 FROM boards
        """
    )
    rows = conn.execute(
        """
        SELECT board_id, id, target_slot FROM flash_orders
        WHERE status='写闪中' ORDER BY board_id, id
        """
    ).fetchall()
    by_board: dict[int, list[tuple]] = {}
    for bid, oid, slot_key in rows:
        by_board.setdefault(bid, []).append((oid, slot_key))
    for bid, writing in by_board.items():
        occ = conn.execute(
            "SELECT holder_order_id, generation FROM bus_occupancy WHERE board_id=?", (bid,)
        ).fetchone()
        holder, gen = occ[0], occ[1]
        writing_ids = [oid for oid, _ in writing]
        if holder not in writing_ids:
            holder = writing_ids[0]
        if gen < 1:
            gen = 1
        conn.execute(
            "UPDATE bus_occupancy SET holder_order_id=?, generation=? WHERE board_id=?",
            (holder, gen, bid),
        )
        conn.execute("UPDATE flash_orders SET bus_generation=? WHERE id=?", (gen, holder))
        for oid, slot_key in writing:
            if oid == holder:
                continue
            conn.execute(
                "UPDATE flash_orders SET status='已失败', note=? WHERE id=?",
                ("迁移收敛：同板多笔写闪中，硬锁只留先开单", oid),
            )
            conn.execute(
                """
                UPDATE slots SET write_state='写废'
                WHERE board_id=? AND slot_key=? AND write_state='写闪中'
                """,
                (bid, slot_key),
            )
