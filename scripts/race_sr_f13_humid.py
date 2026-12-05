"""并发双请求：湿度入仓锁争用。

用法：python scripts/race_sr_f13_humid.py [--db /tmp/race_sr13.db]
起一个独立 uvicorn，两个线程同抬一匣升正，断言恰一胜一败。
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from backend import (  # noqa: E402
    bath_stub,
    bobbin_flow,
    cohesion_flow,
    cook_flow,
    denier_seal_flow,
    denier_stub,
    dry_flow,
    skein_flow,
    store,
)

LOCK_NAME = "湿度入仓锁"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def seed(db_path: Path) -> int:
    """搭出合格正式抱合检 + 达标回执 + 影子匣，返回匣 id。"""
    conn = store.bootstrap(db_path)
    bath_stub.patch(conn, linked=True, last_temp_c=96.8)
    denier_stub.patch(conn, linked=True, last_denier=21.2)
    session = cook_flow.open_session(
        conn,
        session_code="煮-争用",
        batch_id=2,
        bath_lane="甲列",
        target_cycles=3,
        note="争用脚本",
        actor="reeler",
    )
    cook_flow.close_session(conn, session["id"], "reeler")
    curve = denier_seal_flow.open_curve(
        conn,
        curve_code="纤-争用",
        session_id=session["id"],
        spindle_lane="甲列",
        as_shadow=False,
        actor="reeler",
    )
    for den, ten in ((21.0, 3.2), (21.5, 3.1), (21.3, 3.0)):
        denier_seal_flow.add_point(
            conn, curve["id"], denier=den, tension_cn=ten, use_stub=False, actor="reeler"
        )
    denier_seal_flow.seal_curve(conn, curve["id"], "reeler")
    spool = bobbin_flow.wind_spool(
        conn,
        spool_code="筒-争用",
        session_id=session["id"],
        curve_id=curve["id"],
        gross_g=520.0,
        tare_g=45.0,
        length_m=3200.0,
        actor="reeler",
    )
    check = cohesion_flow.record_check(
        conn,
        check_code="抱-争用",
        spool_id=spool["id"],
        curve_id=curve["id"],
        cohesion_n=29.0,
        cut_mm=0.55,
        as_shadow=False,
        actor="reeler",
    )
    receipt = dry_flow.record_receipt(
        conn,
        receipt_code="回-争用",
        dry_room="寅班烘丝房",
        shift="寅班",
        humidity_pct=55.0,
        lot_code="绞-争用",
        note="争用脚本",
        actor="reeler",
    )
    b = skein_flow.stage_bin(
        conn,
        bin_code="匣-争用",
        lot_code="绞-争用",
        check_id=check["id"],
        humidity_receipt_id=receipt["id"],
        gross_kg=12.5,
        net_kg=12.0,
        remaining_m=3000.0,
        warehouse_slot="南缫-03-上",
        actor="reeler",
    )
    conn.close()
    return b["id"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="")
    args = parser.parse_args()
    tmp = tempfile.mkdtemp(prefix="race_sr13_")
    db_path = Path(args.db) if args.db else Path(tmp) / "race_sr13.db"
    if db_path.exists():
        db_path.unlink()

    bin_id = seed(db_path)
    port = _free_port()
    env = dict(os.environ, SILKREEL_DB=str(db_path))
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                if httpx.get(base + "/api/health", timeout=0.5).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)
        else:
            print("服务未就绪", file=sys.stderr)
            return 2

        token = httpx.post(
            base + "/api/login",
            json={"login_name": "reeler", "password": "silk-demo"},
            timeout=5,
        ).json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        results: list[tuple[int, str]] = []
        start = threading.Barrier(2)

        def fire(who: str):
            start.wait()
            r = httpx.post(
                f"{base}/api/skein-bins/{bin_id}/promote",
                headers=headers,
                timeout=15,
            )
            results.append((r.status_code, r.text))

        threads = [threading.Thread(target=fire, args=(n,)) for n in ("甲", "乙")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        wins = [r for r in results if 200 <= r[0] < 300]
        print(f"{LOCK_NAME} 双请求结果：{results}")
        if len(wins) == 1:
            print("恰一胜一败，锁生效")
            return 0
        print(f"双成或双败即为红：胜 {len(wins)}", file=sys.stderr)
        return 1
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    raise SystemExit(main())
