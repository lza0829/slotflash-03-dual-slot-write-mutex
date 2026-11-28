import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Orders() {
  const [rows, setRows] = useState([]);
  const [bus, setBus] = useState([]);
  const [boards, setBoards] = useState([]);
  const [fws, setFws] = useState([]);
  const [boardId, setBoardId] = useState(1);
  const [slot, setSlot] = useState("B");
  const [fwId, setFwId] = useState(1);
  const [msg, setMsg] = useState(null);

  const load = () => {
    api.orders().then(setRows);
    api.bus().then(setBus);
    api.boards().then((b) => {
      setBoards(b);
      if (b[0]) setBoardId(b[0].id);
    });
    api.firmwares().then((f) => {
      setFws(f);
      if (f[0]) setFwId(f[0].id);
    });
  };
  useEffect(() => {
    load();
  }, []);

  const open = () =>
    api.createOrder({ board_id: boardId, target_slot: slot, firmware_id: fwId }).then((r) => {
      // 硬锁口径：后开单要么 201 占线写闪，要么 409 整笔驳回并落已驳回回执
      setMsg(
        r.status === "已驳回"
          ? { kind: "bad", text: `开单被驳回（回执 #${r.id}）：${r.note}` }
          : { kind: "ok", text: `已开单 #${r.id}，占线世代 ${r.bus_generation}` }
      );
      load();
    });

  const act = (p) => p.then(() => {
    setMsg(null);
    load();
  });

  return (
    <div className="stack">
      <section className="panel">
        <h1>写闪单</h1>
        <p className="muted">
          同板写席互斥口径：硬锁，一板一笔未收口。先开单未收口时后开单整笔驳回，不占写席、不改先开单。
        </p>
        <div className="row">
          <select value={boardId} onChange={(e) => setBoardId(Number(e.target.value))}>
            {boards.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name}
              </option>
            ))}
          </select>
          <select value={slot} onChange={(e) => setSlot(e.target.value)}>
            <option value="A">槽 A</option>
            <option value="B">槽 B</option>
          </select>
          <select value={fwId} onChange={(e) => setFwId(Number(e.target.value))}>
            {fws.map((f) => (
              <option key={f.id} value={f.id}>
                {f.version}
              </option>
            ))}
          </select>
          <button className="btn" onClick={open}>
            开写闪
          </button>
        </div>
        {msg && <p className={msg.kind === "bad" ? "coral" : "cyan"}>{msg.text}</p>}
      </section>

      <section className="panel">
        <h2>总线占用（读侧重放：{bus[0]?.口径 || "硬锁"}）</h2>
        <table className="table">
          <thead>
            <tr>
              <th>板卡</th>
              <th>持线单</th>
              <th>世代戳</th>
              <th>可否开单</th>
              <th>占线时刻</th>
              <th>放线时刻</th>
            </tr>
          </thead>
          <tbody>
            {bus.map((r) => (
              <tr key={r.board_id}>
                <td>{r.board_name}</td>
                <td>{r.holder_order_id ? `#${r.holder_order_id}` : "—"}</td>
                <td className="cyan">{r.generation}</td>
                <td>{r.可否开单}</td>
                <td>{r.acquired_at || "—"}</td>
                <td>{r.released_at || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>单据</h2>
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>板卡</th>
              <th>目标槽</th>
              <th>固件</th>
              <th>状态</th>
              <th>世代</th>
              <th>备注</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{r.id}</td>
                <td>{r.board_name}</td>
                <td>{r.target_slot}</td>
                <td>{r.firmware_version}</td>
                <td>{r.status}</td>
                <td className="cyan">{r.bus_generation ?? "—"}</td>
                <td className="muted">{r.note}</td>
                <td>
                  {r.status === "写闪中" && (
                    <>
                      <button className="btn" onClick={() => act(api.closeOrder(r.id))}>
                        收口
                      </button>{" "}
                      <button className="btn danger" onClick={() => act(api.failOrder(r.id))}>
                        失败
                      </button>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
