"""FastAPI app：REST API + WebSocket /ws + 靜態檔（前端頁面）。

``create_app(base_dir=None)`` 是主要的建構函式：
- 正式執行時（``__main__`` / uvicorn）用預設 base_dir（exe 或專案根目錄）。
- 測試時傳入 tmp 目錄，讓每個測試都有獨立的 ``data/heist.db`` 與 ``settings.json``，
  完全不會碰到真正的 ``data/`` 資料夾。

模組層級的 ``app`` 是給 ``uvicorn app.api:app`` 直接啟動用的正式版本。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import sqlite3
import uuid
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from app import config, db, models, optimizer, plans, services
from app import shots as shots_module
from app.ocr import capture as ocr_capture
from app.ocr import engine as ocr_engine
from app.ocr import watcher as ocr_watcher
from app.ocr.parser import parse_notifications

STATIC_DIR = Path(__file__).resolve().parent / "static"

logger = logging.getLogger(__name__)


class _SafeStaticFiles(StaticFiles):
    """L-7：Windows 下若請求路徑帶了跟 static 目錄不同的磁碟機代號（例如
    路徑穿越嘗試、或單純格式怪異的路徑），Starlette 內部
    ``os.path.commonpath([full_path, directory])`` 會丟 ``ValueError``
    （兩個路徑分屬不同磁碟機，無法算出共同路徑），沒被接住的話會讓整個
    請求變成未預期的 500（雖然不會洩漏任何檔案內容，只是噪音，但這種
    情況語意上就是「這個路徑不在 static 目錄底下」，應該回 404）。"""

    def lookup_path(self, path: str) -> tuple[str, Optional[os.stat_result]]:
        try:
            return super().lookup_path(path)
        except ValueError:
            return "", None

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        """一律加上 ``Cache-Control: no-cache``（每次都回來問，內容沒變就 304）。

        沒有這個標頭時瀏覽器會依啟發式規則把 js/css 快取住：使用者換上新版
        exe 之後，同一個 http://127.0.0.1:8765 仍可能載入舊版前端，新功能
        看起來「沒生效」，而且很難自己診斷（要教人家 Ctrl+F5）。localhost
        重新驗證的成本趨近於零，正確性遠比省那幾毫秒重要。
        """
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


class ConnectionManager:
    """WebSocket 連線池 + broadcast()，供 OCR watcher 與 API 內部呼叫。"""

    def __init__(self) -> None:
        self.active: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active.append(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active:
            self.active.remove(websocket)

    async def broadcast(self, message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in self.active:
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


def create_app(
    base_dir: Optional[Path] = None,
    *,
    optimizer_timeout_seconds: float = optimizer.DEFAULT_SOLVE_TIMEOUT_SECONDS,
) -> FastAPI:
    db_path = config.get_db_path(base_dir)
    manager = ConnectionManager()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config.ensure_data_dir(base_dir)
        # M5：schema 建立 + migration 只在這裡（process 對這個 db 檔案的第一次
        # 連線）做一次；每個 request 的連線改用 db.open_connection（見
        # get_conn），不會每個 request 都重跑一次 DDL。
        conn = db.get_connection(db_path)
        try:
            config.load_preset(conn, base_dir)
            # 產品規則：程式重開後不延續舊場次。無論上次是正常關閉、當機或
            # 強制關窗，只要啟動時仍是 ended_at=NULL，就以本次啟動時間結束。
            ended_count = db.end_all_active_runs(conn, services.now_iso())
            if ended_count:
                logger.info("程式啟動時自動結束 %s 筆未完成舊場次", ended_count)
            ocr_watcher.pause_watcher()
        finally:
            conn.close()
        # M3：/api/sightings/ocr 是同步 endpoint（避免同步 sqlite 呼叫阻塞
        # uvicorn 的事件迴圈），但它需要在事件迴圈上跑 WebSocket broadcast；
        # 記下 lifespan 當下（也就是 uvicorn 主事件迴圈）的 loop 供之後
        # threadpool 執行緒用 run_coroutine_threadsafe 排程。
        app.state.loop = asyncio.get_running_loop()
        yield

    app = FastAPI(title="GTA 柯茲中心搶劫 調查輔助記錄工具", lifespan=lifespan)

    app.state.base_dir = base_dir
    app.state.db_path = db_path
    app.state.manager = manager

    def get_conn():
        conn = db.open_connection(db_path)
        try:
            yield conn
        finally:
            conn.close()

    def _broadcast_from_thread(message: dict[str, Any]) -> None:
        """在 threadpool 執行緒裡，把一個 broadcast coroutine 排程到主事件迴圈
        執行並等待完成（M3）。"""
        loop = getattr(app.state, "loop", None)
        if loop is None:
            return
        future = asyncio.run_coroutine_threadsafe(manager.broadcast(message), loop)
        try:
            future.result(timeout=5.0)
        except Exception:  # noqa: BLE001 - 廣播失敗不該讓這次記錄的 HTTP 回應失敗
            logger.exception("WebSocket 廣播失敗")

    def _check_rename_conflict(existing_getter, name: Optional[str], self_id: int) -> None:
        """M11：改名撞到既有名稱時回傳 409 而不是讓 UNIQUE 約束丟 IntegrityError -> 500。"""
        if name is None:
            return
        other = existing_getter(name)
        if other is not None and other["id"] != self_id:
            raise HTTPException(409, f"名稱「{name}」已經被使用")

    # -----------------------------------------------------------------
    # locations
    # -----------------------------------------------------------------

    @app.get("/api/locations")
    def list_locations(conn: sqlite3.Connection = Depends(get_conn)):
        return db.list_locations(conn)

    @app.post("/api/locations", status_code=201)
    def create_location(body: models.LocationCreate, conn: sqlite3.Connection = Depends(get_conn)):
        existing = db.get_location_by_name(conn, body.name)
        if existing is not None:
            raise HTTPException(409, "location name already exists")
        created = db.create_location(
            conn,
            name=body.name,
            floor=body.floor,
            x=body.x,
            y=body.y,
            show_on_map=body.show_on_map,
            requires_two_players=body.requires_two_players,
            requires_cutter=body.requires_cutter,
        )
        # REVIEW-4 L6：點位/展品異動沒有任何 WS 廣播，另一個分頁的
        # state.locations/state.items 停在舊快照——候選下拉 fallback 成看不懂
        # 的 `#id`、地圖留著已刪點位。廣播一個輕量的 catalog 事件，前端收到
        # 就整包重抓 locations/items（見 app/static/js/ws.js）。
        _broadcast_from_thread({"type": "catalog", "data": {"reason": "location_created"}})
        return created

    @app.put("/api/locations/{location_id}")
    def update_location(location_id: int, body: models.LocationUpdate, conn: sqlite3.Connection = Depends(get_conn)):
        if db.get_location(conn, location_id) is None:
            raise HTTPException(404, "location not found")
        fields = body.model_dump(exclude_unset=True)
        _check_rename_conflict(lambda n: db.get_location_by_name(conn, n), fields.get("name"), location_id)
        updated = db.update_location(conn, location_id, **fields)
        # 點位資格是 plans 的即時事實。sighting 的位置本身沒有改，所以不需要
        # 重跑輪換池匹配；catalog 廣播會讓所有分頁重抓最新點位並重算方案。
        _broadcast_from_thread({"type": "catalog", "data": {"reason": "location_updated"}})
        return updated

    @app.delete("/api/locations/{location_id}", status_code=204)
    def delete_location(location_id: int, conn: sqlite3.Connection = Depends(get_conn)):
        if not db.delete_location(conn, location_id):
            raise HTTPException(404, "location not found")
        # 增補（共用輪換池）：這個點位從所有輪換池裡消失了（db.delete_location
        # 已經把相關 sighting.location_id 清成 NULL），可能讓進行中場次的
        # 其他歧義變得可以/不可以判斷——重新解析一次並廣播。
        active_run = db.get_active_run(conn)
        if active_run is not None:
            changed = services.resolve_run_locations(conn, active_run["id"])
            for view in changed:
                _broadcast_from_thread({"type": "sighting", "data": view})
        _broadcast_from_thread({"type": "catalog", "data": {"reason": "location_deleted"}})
        return None

    # -----------------------------------------------------------------
    # items
    # -----------------------------------------------------------------

    @app.get("/api/items")
    def list_items(conn: sqlite3.Connection = Depends(get_conn)):
        return db.list_items(conn)

    @app.post("/api/items", status_code=201)
    def create_item(body: models.ItemCreate, conn: sqlite3.Connection = Depends(get_conn)):
        existing = db.get_item_by_name(conn, body.name)
        if existing is not None:
            raise HTTPException(409, "item name already exists")
        for loc_id in body.location_ids:
            if db.get_location(conn, loc_id) is None:
                raise HTTPException(404, f"location {loc_id} not found")
        created = db.create_item(
            conn,
            name=body.name,
            location_ids=body.location_ids,
            bag_pct=body.bag_pct,
            type_=body.type,
            requires_two_players=body.requires_two_players,
            requires_cutter=body.requires_cutter,
        )
        _broadcast_from_thread({"type": "catalog", "data": {"reason": "item_created"}})
        return created

    @app.put("/api/items/{item_id}")
    def update_item(item_id: int, body: models.ItemUpdate, conn: sqlite3.Connection = Depends(get_conn)):
        if db.get_item(conn, item_id) is None:
            raise HTTPException(404, "item not found")
        fields = body.model_dump(exclude_unset=True)
        _check_rename_conflict(lambda n: db.get_item_by_name(conn, n), fields.get("name"), item_id)
        if fields.get("location_ids") is not None:
            for loc_id in fields["location_ids"]:
                if db.get_location(conn, loc_id) is None:
                    raise HTTPException(404, f"location {loc_id} not found")
        updated = db.update_item(conn, item_id, **fields)
        # 增補（共用輪換池）：輪換池成員關係變動（新增/移除候選點位）可能讓
        # 進行中場次裡本來卡住的歧義變得可以解析（或反之），在所有進行中/
        # 有紀錄的場次重新解析一次是不必要的成本——只重算目前進行中的場次
        # 就夠了（歷史已結束的場次維持既有記錄，使用者可以手動調整）。
        active_run = db.get_active_run(conn)
        if active_run is not None:
            changed = services.resolve_run_locations(conn, active_run["id"])
            for view in changed:
                _broadcast_from_thread({"type": "sighting", "data": view})
        _broadcast_from_thread({"type": "catalog", "data": {"reason": "item_updated"}})
        return updated

    @app.delete("/api/items/{item_id}", status_code=204)
    def delete_item(item_id: int, conn: sqlite3.Connection = Depends(get_conn)):
        # H3：db.delete_item 內部會先把參照這個 item 的 sightings 改成
        # item_id=NULL + raw_text=展品名稱（保留歷史樣本），不會再讓 FK
        # 約束把 DELETE 炸成 IntegrityError -> 500。
        active_run = db.get_active_run(conn)
        if not db.delete_item(conn, item_id):
            raise HTTPException(404, "item not found")
        # 增補（共用輪換池）：這個展品從所有輪換池裡消失了，可能讓同一個
        # 輪換池裡其他展品的候選/佔用狀況改變（例如原本超量的池少了一個
        # 競爭者）——重新解析一次進行中場次並廣播。
        if active_run is not None:
            changed = services.resolve_run_locations(conn, active_run["id"])
            for view in changed:
                _broadcast_from_thread({"type": "sighting", "data": view})
        _broadcast_from_thread({"type": "catalog", "data": {"reason": "item_deleted"}})
        return None

    # -----------------------------------------------------------------
    # runs
    # -----------------------------------------------------------------

    @app.get("/api/runs")
    def list_runs(conn: sqlite3.Connection = Depends(get_conn)):
        return [services.run_summary(conn, r) for r in db.list_runs(conn)]

    @app.get("/api/runs/active")
    def get_active_run(conn: sqlite3.Connection = Depends(get_conn)):
        run = db.get_active_run(conn)
        return run

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: int, conn: sqlite3.Connection = Depends(get_conn)):
        run = db.get_run(conn, run_id)
        if run is None:
            raise HTTPException(404, "run not found")
        return services.run_detail(conn, run)

    @app.post("/api/runs", status_code=201)
    def create_run(body: models.RunCreate, conn: sqlite3.Connection = Depends(get_conn)):
        if db.get_active_run(conn) is not None:
            raise HTTPException(409, "a run is already active")
        settings = config.load_settings(base_dir)
        created = db.create_run(
            conn,
            started_at=services.now_iso(),
            players=body.players,
            note=body.note,
            cutter_mode="purchased",
            cutter_cost=int(settings.get("cutter_purchase_cost", 70000)),
            postal_van_price=int(settings.get("postal_van_default_price", 120000)),
        )
        ocr_watcher.resume_watcher()
        return services.run_detail(conn, created)

    @app.post("/api/runs/{run_id}/end")
    def end_run(run_id: int, conn: sqlite3.Connection = Depends(get_conn)):
        run = db.get_run(conn, run_id)
        if run is None:
            raise HTTPException(404, "run not found")
        # L13：已經結束的場次再呼叫一次不應該悄悄把 ended_at 覆寫成新時間。
        if run.get("ended_at"):
            raise HTTPException(409, "run already ended")
        # 先設暫停，避免結束請求與 watcher 正在進行的 OCR POST 競速。
        ocr_watcher.pause_watcher()
        return db.end_run(conn, run_id, services.now_iso())

    @app.put("/api/runs/{run_id}")
    def update_run(run_id: int, body: models.RunUpdate, conn: sqlite3.Connection = Depends(get_conn)):
        existing = db.get_run(conn, run_id)
        if existing is None:
            raise HTTPException(404, "run not found")
        fields = body.model_dump(exclude_unset=True)
        # 郵局車實際改價才重新回到「暫估」。前端的 debounce 可能在使用者
        # 按下「確認實際金額」後補送同一個值；同值請求不能反過來取消確認。
        if (
            "postal_van_price" in fields
            and "postal_van_price_confirmed" not in fields
            and int(fields["postal_van_price"]) != int(existing.get("postal_van_price") or 0)
        ):
            fields["postal_van_price_confirmed"] = False
        if fields.get("postal_van_enabled") is False:
            fields["postal_van_price_confirmed"] = False
        updated = db.update_run(conn, run_id, **fields)
        return services.run_detail(conn, updated)  # type: ignore[arg-type]

    @app.delete("/api/runs/{run_id}", status_code=204)
    def delete_run(run_id: int, conn: sqlite3.Connection = Depends(get_conn)):
        # 增補（截圖佐證）：db.delete_run 會把這個場次底下所有 sighting 一起
        # 刪掉，截圖檔案也要一併清掉——先把 uid 清單抓出來，等 DB 刪除成功後
        # 再刪檔（避免 DB 還沒確定刪除成功前就先破壞了檔案）。
        deleting = db.get_run(conn, run_id)
        uids = [s["uid"] for s in db.list_sightings_by_run(conn, run_id)]
        if not db.delete_run(conn, run_id):
            raise HTTPException(404, "run not found")
        if deleting is not None and deleting.get("ended_at") is None:
            ocr_watcher.pause_watcher()
        shots_module.delete_shots(uids, base_dir)
        return None

    # -----------------------------------------------------------------
    # sightings
    # -----------------------------------------------------------------

    @app.post("/api/sightings", status_code=201)
    def create_sighting(body: models.SightingCreate, conn: sqlite3.Connection = Depends(get_conn)):
        if db.get_run(conn, body.run_id) is None:
            raise HTTPException(404, "run not found")
        if body.item_id is not None and db.get_item(conn, body.item_id) is None:
            raise HTTPException(404, "item not found")

        created = db.create_sighting(
            conn,
            uid=str(uuid.uuid4()),
            run_id=body.run_id,
            recorded_at=services.now_iso(),
            item_id=body.item_id,
            raw_text=body.raw_text,
            price=body.price,
            is_requested=body.is_requested,
            source="manual",
        )
        # 增補（共用輪換池）：手動新增的紀錄一樣參與位置解析（唯一候選 /
        # 排除法 / 推定分配），不是只有 OCR 才有這個待遇——例如使用者補記
        # 一件漏記的展品，也該套用一樣的策略。這一筆自己也可能被連帶改動
        # （例如剛好讓某個輪換池收斂），因此重新抓一次自己最新的 view；其他
        # 被連帶影響的 sighting 用 WS 廣播讓已開著的頁面同步。
        changed = services.resolve_run_locations(conn, body.run_id)
        view = services.sighting_to_view(conn, db.get_sighting(conn, created["uid"]))  # type: ignore[arg-type]
        for other in changed:
            if other["uid"] != created["uid"]:
                _broadcast_from_thread({"type": "sighting", "data": other})
        return view

    @app.put("/api/sightings/{uid}")
    def update_sighting(uid: str, body: models.SightingUpdate, conn: sqlite3.Connection = Depends(get_conn)):
        existing = db.get_sighting(conn, uid)
        if existing is None:
            raise HTTPException(404, "sighting not found")
        if body.item_id is not None and db.get_item(conn, body.item_id) is None:
            raise HTTPException(404, "item not found")
        fields = body.model_dump(exclude_unset=True)

        if "item_id" in fields:
            # 使用者手動指派/更正展品：視為已人工確認，清掉 needs_review 標記。
            # MEDIUM-2：review_reason 也要跟著清掉（否則會留著一個「理由」
            # 卻對應一個 needs_review=False 的紀錄，前端雖然不會顯示，但
            # DB 裡的資料語意會不一致）。
            fields["needs_review"] = False
            fields["review_reason"] = None
            # 增補（共用輪換池）：展品變了，舊的位置候選集合可能整個不一樣
            # ——除非這次請求同時也帶了新的 location_id（用新展品的候選池
            # 驗證，見下方），否則重置成「待指派」，交回 resolve_run_locations
            # 重新解析（可能因為唯一候選/排除法而立刻又確定下來）。
            if "location_id" not in fields:
                fields["location_id"] = None
                fields["location_presumed"] = False
                fields["location_source"] = None

        if "location_id" in fields:
            # 增補（共用輪換池與位置推定）：手動指派/對調位置必須驗證是這個
            # 展品（可能是這次請求同時指定的新展品）的候選點位之一，否則
            # 回可讀的 409 訊息，不讓資料庫出現「位置」與「展品輪換池」互相
            # 矛盾的紀錄。明確傳 null 則是「清成待指派」，一律放行。
            loc_val = fields["location_id"]
            effective_item_id = fields.get("item_id", existing["item_id"])
            if loc_val is None:
                fields["location_presumed"] = False
                fields["location_source"] = None
            else:
                if effective_item_id is None:
                    raise HTTPException(400, "這筆紀錄尚未比對到展品，無法指派位置")
                candidates = db.get_item_location_ids(conn, effective_item_id)
                if loc_val not in candidates:
                    raise HTTPException(409, "所選位置不是這個展品的候選點位之一")
                # REVIEW-4 H3 (a)：這個位置本場次是否已經被別筆佔用——舊版
                # 完全沒有這個檢查，兩筆都符合各自的「鎖定」定義，資料庫因此
                # 可以出現同一個位置被兩筆同時宣告確定的壞狀態。
                occupant = db.find_sighting_by_run_location(conn, existing["run_id"], loc_val)
                if occupant is not None and occupant["uid"] != uid:
                    occupant_label = occupant.get("raw_text") or occupant["uid"]
                    if occupant.get("item_id") is not None:
                        occupant_item = db.get_item(conn, occupant["item_id"])
                        if occupant_item is not None:
                            occupant_label = occupant_item["name"]
                    raise HTTPException(409, f"這個位置本場次已被「{occupant_label}」佔用，請先清空/對調該筆")
                # 手動指派後視為確定、且是使用者的明確意志（location_source=
                # 'manual'）——不會被 resolve_run_locations 的自動解析覆寫。
                fields["location_presumed"] = False
                fields["location_source"] = "manual"
                fields["needs_review"] = False
                fields["review_reason"] = None  # MEDIUM-2：同上，一併清掉理由

        db.update_sighting(conn, uid, **fields)

        related = []
        if "item_id" in fields or "location_id" in fields:
            related = services.resolve_run_locations(conn, existing["run_id"])
        updated = db.get_sighting(conn, uid)
        view = services.sighting_to_view(conn, updated)  # type: ignore[arg-type]
        for other in related:
            if other["uid"] != uid:
                _broadcast_from_thread({"type": "sighting", "data": other})
        return view

    @app.post("/api/sightings/{uid}/swap-location")
    def swap_sighting_location(uid: str, body: models.SightingSwapIn, conn: sqlite3.Connection = Depends(get_conn)):
        """REVIEW-4 H3 (b)：對調兩筆 sighting 的位置——單一原子端點取代前端
        原本連續兩次 PUT 的做法。兩次 PUT 中途失敗（第一次成功、第二次因
        網路中斷/關頁面/500 失敗）會留下兩筆指向同一個位置、卻都符合各自
        「鎖定」定義的壞狀態；這裡在同一個交易內完成兩筆更新，失敗就整個
        回滾，不會出現「換了一半」的狀態。"""
        a = db.get_sighting(conn, uid)
        if a is None:
            raise HTTPException(404, "sighting not found")
        b = db.get_sighting(conn, body.partner_uid)
        if b is None:
            raise HTTPException(404, "partner sighting not found")
        if a["run_id"] != b["run_id"]:
            raise HTTPException(400, "兩筆紀錄不屬於同一場次，無法對調")
        if a["uid"] == b["uid"]:
            raise HTTPException(400, "不能跟自己對調")
        if a["item_id"] is None or b["item_id"] is None:
            raise HTTPException(400, "尚未比對到展品的紀錄無法對調位置")
        if a["location_id"] is None or b["location_id"] is None:
            raise HTTPException(400, "兩筆紀錄都必須已有位置才能對調")

        a_candidates = db.get_item_location_ids(conn, a["item_id"])
        b_candidates = db.get_item_location_ids(conn, b["item_id"])
        if b["location_id"] not in a_candidates or a["location_id"] not in b_candidates:
            raise HTTPException(409, "對調後的位置不是對方展品的候選點位之一")

        run_id = a["run_id"]
        try:
            # MEDIUM-2：對調也是使用者明確意志，一併清掉 review_reason
            # （理由同上面 PUT /api/sightings/{uid} 的說明）。
            db.update_sighting(
                conn, a["uid"], location_id=b["location_id"], location_presumed=False,
                location_source="manual", needs_review=False, review_reason=None, commit=False,
            )
            db.update_sighting(
                conn, b["uid"], location_id=a["location_id"], location_presumed=False,
                location_source="manual", needs_review=False, review_reason=None, commit=False,
            )
        except Exception:
            conn.rollback()
            raise
        conn.commit()

        changed = services.resolve_run_locations(conn, run_id)
        view_a = services.sighting_to_view(conn, db.get_sighting(conn, a["uid"]))  # type: ignore[arg-type]
        view_b = services.sighting_to_view(conn, db.get_sighting(conn, b["uid"]))  # type: ignore[arg-type]
        for other in changed:
            if other["uid"] not in (a["uid"], b["uid"]):
                _broadcast_from_thread({"type": "sighting", "data": other})
        _broadcast_from_thread({"type": "sighting", "data": view_a})
        _broadcast_from_thread({"type": "sighting", "data": view_b})
        return {"a": view_a, "b": view_b}

    @app.delete("/api/sightings/{uid}", status_code=204)
    def delete_sighting(uid: str, conn: sqlite3.Connection = Depends(get_conn)):
        existing = db.get_sighting(conn, uid)
        if existing is None:
            raise HTTPException(404, "sighting not found")
        run_id = existing["run_id"]
        if not db.delete_sighting(conn, uid):
            raise HTTPException(404, "sighting not found")
        # 增補（共用輪換池）：刪掉這筆之後，它先前鎖定/占用的位置（若有）
        # 可能讓同一場次其他還沒解析出來的展品變得可以判斷了——重新解析一次
        # 並廣播連帶變動，維持「地圖/表格顯示的位置永遠反映目前最合理的
        # 判斷」這個原則。
        changed = services.resolve_run_locations(conn, run_id)
        for other in changed:
            _broadcast_from_thread({"type": "sighting", "data": other})
        # 增補（截圖佐證）：紀錄刪除成功後，對應的截圖檔案（若存在）一併刪除。
        shots_module.delete_shot(uid, base_dir)
        return None

    @app.post("/api/sightings/ocr")
    def ocr_sighting(body: models.SightingOcrIn, conn: sqlite3.Connection = Depends(get_conn)):
        # M3：改成同步 def——FastAPI/Starlette 會自動把同步 endpoint 丟進
        # threadpool 執行，同步的 sqlite3 呼叫不會再阻塞 uvicorn 的事件迴圈
        # （原本 async def 但內部全是同步阻塞呼叫，等於把整個伺服器卡住直到
        # 這次 DB 操作做完）。WebSocket 廣播（本來就是 async）改用
        # run_coroutine_threadsafe 排程回主事件迴圈執行。
        if ocr_watcher.is_watcher_paused():
            return {"recorded": False, "reason": "ocr paused"}

        result = services.record_sighting(
            conn,
            raw_name=body.raw_name,
            price=body.price,
            is_requested=body.is_requested,
            source="ocr",
            is_primary=body.is_primary,
        )
        if result is None:
            return {"recorded": False, "reason": "no active run"}

        # 增補（共用輪換池）：這次位置解析連帶影響到的其他 sighting（見
        # services.record_sighting 的 related_updates）——先取出來，避免
        # 下面截圖處理區塊用 sighting_to_view() 重新組出的 dict 把這個 key
        # 弄丟；廣播交給函式最後統一處理。
        related_updates = result.pop("related_updates", [])

        # 增補（截圖佐證）：is_primary 事件沒有建立 sighting（沒有 uid 可以
        # 掛截圖），跳過；否則把 watcher 傳來的 base64 小截圖寫成
        # data/shots/<uid>.jpg，成功才把 has_shot 標記為 True——場內去重
        # 更新既有紀錄時（同點位再次命中，uid 不變），這裡會用同一個 uid
        # 覆蓋掉舊檔，天然滿足「截圖也要一併覆蓋成最新的」。
        #
        # HIGH-1（佐證與紀錄不符）：``result.get("deduped")`` 為 True 代表這次
        # 是「去重更新既有紀錄」（uid 不變，但 price/是否指定等欄位可能已經
        # 換了）。如果這次呼叫「沒有」成功寫入一張新的截圖——沒帶 shot_b64
        # （watcher 裁圖失敗/主要目標無 bbox）、設定關閉截圖、或存檔本身失敗
        # ——舊截圖檔案其實對應的是上一次「不同的」資料，繼續留著、繼續讓
        # has_shot=True 會讓使用者複核時看到「這次的價格」配「上次的截圖」，
        # 得到與事實相反的結論。原則：寧可顯示「—」，絕不顯示過期佐證。
        #
        # MEDIUM-2：整個截圖處理區塊包一層 try/except Exception——這裡涉及
        # 檔案 I/O（磁碟滿/權限問題）與另一次 DB 寫入（可能 database is
        # locked），shots_module 內部只吃 OSError/binascii.Error，任何其他
        # 非預期例外（例如注入測試用的 MemoryError）都不該讓「已經 commit
        # 成功」的偵察紀錄本身跟著回 500——已經確定要回傳的 ``result``、
        # 以及後面的 WebSocket 廣播，都必須照常執行（watcher 才會判定這次
        # 記錄成功並播放提示音）。
        if result.get("type") != "primary":
            try:
                uid = result["uid"]
                shot_written = False
                if body.shot_b64:
                    settings = config.load_settings(base_dir)
                    if bool(settings.get("save_screenshots", True)):
                        if shots_module.save_shot_b64(uid, body.shot_b64, base_dir):
                            shot_written = True
                            updated = db.update_sighting(conn, uid, has_shot=True)
                            result = services.sighting_to_view(conn, updated)  # type: ignore[arg-type]
                if not shot_written and result.get("deduped") and result.get("has_shot"):
                    shots_module.delete_shot(uid, base_dir)
                    updated = db.update_sighting(conn, uid, has_shot=False)
                    result = services.sighting_to_view(conn, updated)  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001 - 見上方 MEDIUM-2 說明
                logger.exception("處理截圖佐證時發生非預期例外，略過（不影響偵察紀錄本身）")

        event_type = "primary" if result.get("type") == "primary" else "sighting"
        _broadcast_from_thread({"type": event_type, "data": result})
        for other in related_updates:
            if other["uid"] != result.get("uid"):
                _broadcast_from_thread({"type": "sighting", "data": other})
        return {"recorded": True, "data": result}

    @app.get("/api/sightings/{uid}/shot")
    def get_sighting_shot(uid: str):
        # 增補（截圖佐證）：uid 必須先驗證為合法 UUID 格式才能組檔案路徑，
        # 防止路徑穿越（例如 uid="../../heist.db"）。格式不合法一律視同
        # 「沒有這張截圖」回 404，不額外洩漏「格式不合法」這件事本身。
        if not shots_module.is_valid_uid(uid):
            raise HTTPException(404, "screenshot not found")
        path = shots_module.shot_path(uid, base_dir)
        if not path.is_file():
            raise HTTPException(404, "screenshot not found")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise HTTPException(500, f"讀取截圖失敗：{exc}") from exc
        # L-2：即使存檔前已經用 PIL 驗證過內容（見 app/shots.py），仍多加一層
        # X-Content-Type-Options: nosniff——避免瀏覽器對回應內容做 MIME
        # sniffing，一律照 Content-Type 宣告的 image/jpeg 處理。
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"X-Content-Type-Options": "nosniff"},
        )

    # -----------------------------------------------------------------
    # shots（截圖佐證：空間統計 + 手動清理）
    # -----------------------------------------------------------------

    @app.get("/api/shots/stats")
    def get_shots_stats():
        return shots_module.stats(base_dir)

    @app.post("/api/shots/cleanup")
    def cleanup_shots(
        # MEDIUM-3：days=0 依字面意義「0 天前」會把所有截圖（含剛存的）全部
        # 清光，但前端確認文案只寫「清理 0 天前的截圖」，使用者很容易低估
        # 影響範圍——改成 ge=1，「清理全部」這個意圖必須明確表達（目前 UI
        # 沒有提供「清理全部」的捷徑，使用者要清全部可以填一個夠大的天數）。
        # MEDIUM-4：極大天數（例如 400 位數字串）乘上 86400 秒會讓
        # ``cutoff = time.time() - days * 86400`` 丟 OverflowError -> 500；
        # le=36500（約 100 年）已經遠超過任何合理使用情境，直接在這裡擋掉，
        # 讓不合法輸入回 422 而不是讓計算本身炸開。
        days: int = Query(..., ge=1, le=36500),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        # 手動觸發、不自動跑：使用者自行決定「N 天前的舊截圖不需要了」。
        # 依檔案 mtime 判斷，不管對應的 sighting 紀錄是否還在——刪除後把
        # 仍存在的那些 sighting 的 has_shot 同步改回 False，避免「DB 說有圖、
        # 實際檔案已經不在」的不一致（前端會自然改顯示「—」）。
        result = shots_module.cleanup(days, base_dir)
        for uid in result["deleted_uids"]:
            sighting = db.get_sighting(conn, uid)
            if sighting is not None:
                updated = db.update_sighting(conn, uid, has_shot=False)
                # L-4：cleanup 之前只同步 DB，沒有 WS 廣播——已經開著的頁面
                # （例如正在進行中的場次頁）在使用者手動整理截圖之後，畫面
                # 仍然顯示📷直到整頁重整。廣播跟 OCR 記錄同一種
                # ``{"type": "sighting", ...}`` 事件，前端既有的
                # ws:sighting -> reconcile 路徑就會自動把這一列的佐證欄
                # 換成「—」，不需要額外的前端程式碼。
                view = services.sighting_to_view(conn, updated)  # type: ignore[arg-type]
                _broadcast_from_thread({"type": "sighting", "data": view})
        return {"deleted_count": len(result["deleted_uids"]), "freed_bytes": result["freed_bytes"]}

    # -----------------------------------------------------------------
    # stats
    # -----------------------------------------------------------------

    @app.get("/api/stats/items")
    def stats_items(conn: sqlite3.Connection = Depends(get_conn)):
        return services.stats_items(conn)

    @app.get("/api/stats/locations")
    def stats_locations(conn: sqlite3.Connection = Depends(get_conn)):
        return services.stats_locations(conn)

    # -----------------------------------------------------------------
    # optimizer
    # -----------------------------------------------------------------

    def _plan_problem_for_run(conn: sqlite3.Connection, run: dict[str, Any]) -> plans.PlanProblem:
        """Build one immutable plan snapshot from current catalogue facts.

        Sighting rows intentionally hold only the observed price/request state.
        v10 eligibility is resolved from each sighting's actual (or candidate)
        location here on every request; retained item flags are only a
        no-candidate legacy fallback.
        """

        run_id = run["id"]
        sightings = db.list_sightings_by_run(conn, run_id)
        loot: list[plans.Loot] = []
        for sighting in sightings:
            if sighting["item_id"] is None:
                continue
            item = db.get_item(conn, sighting["item_id"])
            if item is None or item["type"] != "secondary":
                continue
            eligibility = services.sighting_location_eligibility(conn, sighting, item)
            loot.append(
                plans.Loot(
                    uid=str(sighting["uid"]),
                    name=str(item["name"]),
                    price=int(sighting["price"]),
                    bag_pct=float(item["bag_pct"]),
                    is_requested=bool(sighting["is_requested"]),
                    requires_two_players=eligibility["requires_two_players"],
                    requires_cutter=eligibility["requires_cutter"],
                    eligibility_source=eligibility["source"],
                    candidate_location_ids=tuple(eligibility["candidate_location_ids"]),
                    location_eligibility_unresolved=bool(eligibility["unresolved"]),
                )
            )

        if run.get("postal_van_enabled"):
            # Reserve against every sighting uid, not merely solver candidates:
            # an unmatched or primary sighting must not make the synthetic uid
            # collide when catalogue data is corrected later in the request.
            used_uids = {str(sighting["uid"]) for sighting in sightings}
            postal_uid_base = f"postal-van:{run_id}"
            postal_uid = postal_uid_base
            suffix = 2
            while postal_uid in used_uids:
                postal_uid = f"{postal_uid_base}:{suffix}"
                suffix += 1
            loot.append(
                plans.Loot(
                    uid=postal_uid,
                    name="郵局車",
                    price=int(run.get("postal_van_price") or 0),
                    bag_pct=30.0,
                    kind="postal_van",
                    estimated=not bool(run.get("postal_van_price_confirmed")),
                    # Kept explicit even though plans treats postal loot as
                    # exempt: callers inspecting selected rows see its policy.
                    requires_two_players=False,
                    requires_cutter=False,
                )
            )

        effective_primary = int(run.get("primary_price") or 0) * (
            4 if run.get("primary_bonus_4x") else 1
        )
        return plans.PlanProblem(
            run_id=run_id,
            actual_players=run.get("players"),
            effective_primary=effective_primary,
            cutter_mode=run.get("cutter_mode"),
            cutter_cost=int(run.get("cutter_cost") or 0),
            loot=tuple(loot),
        )

    @app.get("/api/plans/{run_id}")
    def get_plans(run_id: int, conn: sqlite3.Connection = Depends(get_conn)):
        run = db.get_run(conn, run_id)
        if run is None:
            raise HTTPException(404, "run not found")
        return plans.calculate_plan_set(
            _plan_problem_for_run(conn, run),
            timeout_seconds=optimizer_timeout_seconds,
        )

    @app.get("/api/optimizer/{run_id}")
    def get_optimizer(
        run_id: int,
        # Query parameters arrive as text at the HTTP boundary. Model the exact
        # accepted wire format so values such as "2.0" cannot be coerced to 2.
        players: Annotated[Optional[str], Query(pattern=r"^[1-4]$")] = None,
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        # 增補（第二輪需求 #3）：?players=N 讓使用者對「歷史場次」用不同人數
        # what-if 重新計算背包建議——刻意「不寫回 DB」（純算給前端看），
        # 所以這裡只用 players 覆蓋這一次計算用的人數，完全不呼叫
        # db.update_run，run["players"] 本身維持不變。
        run = db.get_run(conn, run_id)
        if run is None:
            raise HTTPException(404, "run not found")
        if players is not None:
            # Query 已由 pattern 限成 wire-format 1–4；這條路可拿來對舊場次
            # 做 what-if，且不會寫回原本可能已超出新規則的 run.players。
            effective_players = int(players)
        else:
            effective_players = run["players"]
            # 舊匯入資料可合法保留 5/8 人的歷史值（不在這裡改寫），但新的
            # 精確 optimizer 只定義 1–4 個背包。明確要求使用者選一個 what-if
            # 人數，而不是偷偷 clamp 成不同的結果或讓 ValueError 變 500。
            if (
                isinstance(effective_players, bool)
                or not isinstance(effective_players, int)
                or not 1 <= effective_players <= 4
            ):
                raise HTTPException(
                    422,
                    "此歷史場次的人數不支援最佳化；請用 ?players=1..4 重算。",
                )
        result = plans.calculate_plan(
            _plan_problem_for_run(conn, run),
            effective_players,
            timeout_seconds=optimizer_timeout_seconds,
        )
        excluded_cutter_items = [
            entry["item"]
            for entry in result["excluded_items"]
            if any(reason in entry["reasons"] for reason in ("requires_cutter", "requires_cutter_unresolved"))
        ]
        result.update(
            {
                # Legacy names remain aliases for integrations that still call
                # this single-plan route.  ``per_player_value`` deliberately
                # means the overall split, before the host-only cutter cost.
                "secondary_value": result["secondary_total"],
                "primary_value": result["effective_primary"],
                "gross_value": result["team_total"],
                "cutter_cost": result["cutter_host_cost"],
                "per_player_value": result["overall_per_player"],
                "approximate": result["solve_status"] == "approximate",
                "note": result["solve_note"],
                "excluded_cutter_items": excluded_cutter_items,
                # Retain the oldest secondary-total spelling while clients move
                # to ``secondary_total``.
                "total_value": result["secondary_total"],
            }
        )
        return result

    # -----------------------------------------------------------------
    # export / import
    # -----------------------------------------------------------------

    @app.get("/api/export")
    def export_data(conn: sqlite3.Connection = Depends(get_conn)):
        return services.export_data(conn)

    @app.post("/api/import")
    def import_data(payload: models.ExportPayload, conn: sqlite3.Connection = Depends(get_conn)):
        # H2：body 型別改用 models.ExportPayload（原本是裸 dict，壞資料——例如
        # price 給字串——可以直接寫進 INTEGER 欄位，後面 run_summary 做
        # sum() 時 TypeError，永久癱瘓 GET /api/runs）。Pydantic 在這裡就會
        # 擋掉型別不合法的 payload，回 422 而不是讓壞資料進到 DB。
        # H1：import_data 內部整包在單一交易，任何一步失敗都會回滾，不會
        # 留下「run 建立了、sighting 建立到一半」的半套資料。
        try:
            return services.import_data(conn, payload.model_dump())
        except Exception as exc:  # noqa: BLE001 - 轉成 400，不要讓使用者看到 500 + traceback
            logger.exception("匯入失敗")
            raise HTTPException(400, f"匯入失敗：{exc}") from exc

    # -----------------------------------------------------------------
    # settings
    # -----------------------------------------------------------------

    @app.get("/api/settings")
    def get_settings():
        return config.load_settings(base_dir)

    @app.put("/api/settings")
    def put_settings(body: models.Settings):
        settings_dict = body.model_dump()
        config.save_settings(settings_dict, base_dir)
        return settings_dict

    # -----------------------------------------------------------------
    # preset（H5：重新套用 preset.json）
    # -----------------------------------------------------------------

    @app.post("/api/preset/reapply")
    def reapply_preset(conn: sqlite3.Connection = Depends(get_conn)):
        result = config.reapply_preset(conn, base_dir)
        if result is None:
            raise HTTPException(404, "找不到 preset.json")
        # REVIEW-4 M4：reapply 可能改變了展品的輪換池成員關係（例如主揪
        # 這次才把某個點位補成共用池），進行中場次裡本來卡住的歧義可能因此
        # 變得可以/不可以判斷——跟 PUT /api/items 改池後的處理一致，重新
        # 解析一次進行中場次並廣播連帶變動。
        active_run = db.get_active_run(conn)
        if active_run is not None:
            changed = services.resolve_run_locations(conn, active_run["id"])
            for view in changed:
                _broadcast_from_thread({"type": "sighting", "data": view})
        _broadcast_from_thread({"type": "catalog", "data": {"reason": "preset_reapplied"}})
        return result

    # -----------------------------------------------------------------
    # calibration / monitors
    # -----------------------------------------------------------------

    @app.get("/api/ocr/status")
    def ocr_status():
        """HIGH-3（Opus 5 review 第五輪）：設定頁需要一個「目前選用的引擎
        實際可不可用」的即時訊號。背景：main.py 啟動時只算一次
        ``ocr_available``，且原本只有可用時才會呼叫 ``start_watcher``——
        RapidOCR 起不來時 watcher 執行緒從頭到尾沒被建立，使用者照設定頁的
        文案「切回 Windows 引擎、下一次輪詢即生效」操作也沒有用（根本沒有
        輪詢在跑）。修法見 main.py：改成無條件呼叫 start_watcher（watcher
        本身就有 per-frame 的 ocr_failing 節流，失敗不會讓迴圈掛掉或洗版
        log），這樣「下一次輪詢即生效」對兩個方向都是真的（watcher.py 每圈
        重讀 settings 的 ocr_engine）。這個端點讓設定頁能即時顯示「目前選用
        的引擎現在到底能不能動」，不必再靠使用者自己盯主控台視窗的啟動
        訊息。"""
        settings = config.load_settings(base_dir)
        engine_name = settings.get("ocr_engine", config.DEFAULT_SETTINGS["ocr_engine"])
        available, message = ocr_engine.is_ocr_available(engine_name=engine_name)
        return {
            "engine": engine_name,
            "available": available,
            "message": message,
            "paused": ocr_watcher.is_watcher_paused(),
        }

    @app.get("/api/ocr/control")
    def ocr_control_status(conn: sqlite3.Connection = Depends(get_conn)):
        active = db.get_active_run(conn)
        return {
            "paused": ocr_watcher.is_watcher_paused(),
            "active_run_id": active["id"] if active is not None else None,
        }

    @app.post("/api/ocr/pause")
    def pause_ocr(conn: sqlite3.Connection = Depends(get_conn)):
        active = db.get_active_run(conn)
        if active is None:
            raise HTTPException(409, "沒有進行中的場次")
        ocr_watcher.pause_watcher()
        return {"paused": True, "active_run_id": active["id"]}

    @app.post("/api/ocr/resume")
    def resume_ocr(conn: sqlite3.Connection = Depends(get_conn)):
        active = db.get_active_run(conn)
        if active is None:
            raise HTTPException(409, "沒有進行中的場次")
        ocr_watcher.resume_watcher()
        return {"paused": False, "active_run_id": active["id"]}

    @app.get("/api/monitors")
    def list_monitors():
        """M7：列出可用螢幕，供設定頁下拉選擇要監看哪一個。"""
        try:
            return ocr_capture.list_monitors()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(500, f"列出螢幕失敗：{exc}") from exc

    @app.get("/api/calibration/screenshot")
    def calibration_screenshot(monitor_index: Optional[int] = None):
        """截螢幕全圖，回傳 PNG bytes（L11：原本回傳 base64 包在 JSON 裡，
        2560x1440 全圖 base64 後接近 7MB；直接回傳二進位 PNG 省掉 base64
        ~33% 的膨脹，前端改用 blob URL 顯示），供前端校準頁框選 OCR 擷取
        區域用。寬高由前端從圖片本身讀取，不需要額外欄位。"""
        settings = config.load_settings(base_dir)
        idx = monitor_index if monitor_index is not None else int(settings.get("monitor_index", 1))
        try:
            image = ocr_capture.capture_full_monitor(monitor_index=idx)
        except Exception as exc:  # noqa: BLE001 - 螢幕擷取失敗（例如無顯示器）時給友善訊息
            raise HTTPException(500, f"截圖失敗：{exc}") from exc
        buf = BytesIO()
        image.save(buf, format="PNG")
        return Response(content=buf.getvalue(), media_type="image/png")

    @app.post("/api/calibration/test")
    async def calibration_test(
        monitor_index: Optional[int] = None,
        x: Optional[float] = None,
        y: Optional[float] = None,
        w: Optional[float] = None,
        h: Optional[float] = None,
    ):
        """H4：OCR 測試預覽（SPEC §5.4）。用目前的 ocr_region 截圖 →
        recognize → parse_notifications，回傳裁切圖 + 全文 + 解析結果，
        讓使用者在設定頁上就能立刻看到「這個框選/門檻下 OCR 實際看到什麼」，
        不用真的進遊戲來回試。

        ``x/y/w/h``/``monitor_index`` 皆為可選：不帶就用目前已儲存的
        settings；前端「測試 OCR」按鈕會帶上表單上*尚未儲存*的框選數值，
        這樣使用者不需要先按「儲存設定」才能預覽剛框好的區域，測試本身
        也不會有「side effect 悄悄存檔」的意外行為。
        """
        settings = config.load_settings(base_dir)
        region = dict(settings.get("ocr_region", config.DEFAULT_SETTINGS["ocr_region"]))
        if x is not None:
            region["x"] = x
        if y is not None:
            region["y"] = y
        if w is not None:
            region["w"] = w
        if h is not None:
            region["h"] = h
        idx = monitor_index if monitor_index is not None else int(settings.get("monitor_index", 1))
        engine_name = settings.get("ocr_engine", config.DEFAULT_SETTINGS["ocr_engine"])
        try:
            image = ocr_capture.capture_region(region, monitor_index=idx)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(500, f"截圖失敗：{exc}") from exc
        try:
            ocr_result = await ocr_engine.recognize_async(image, engine_name=engine_name)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(500, f"OCR 辨識失敗：{exc}") from exc

        notifications = parse_notifications(ocr_result, image)
        buf = BytesIO()
        image.save(buf, format="PNG")
        image_base64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return {
            "image_base64": image_base64,
            "full_text": ocr_result.full_text,
            "notifications": notifications,
            # 低解析度警告：與其讓使用者以為「工具壞了」或更糟——安靜地收下
            # 一堆讀錯的價格，不如在測試預覽這裡就講清楚（見
            # ocr_engine.resolution_warning 的實測數據）。兩個引擎的門檻
            # 語意不同（見 engine_rapid/engine_windows 各自的說明），依目前
            # 選用的引擎轉發判斷。
            "resolution_warning": ocr_engine.resolution_warning(image, engine_name=engine_name),
        }

    # -----------------------------------------------------------------
    # websocket
    # -----------------------------------------------------------------

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        # L10：本機工具唯一預期的用戶端就是自己內嵌的前端頁面（同源）；
        # 檢查 Origin（若有帶）與目前 host 是否一致，避免其他網頁背景偷偷
        # 開一條 WS 連進來監聽本機資料。瀏覽器對非瀏覽器的用戶端
        # （watcher 走的是 HTTP POST，不是 WS）不受影響。
        origin = websocket.headers.get("origin")
        if origin is not None:
            expected_hosts = {websocket.url.hostname, "localhost", "127.0.0.1"}
            from urllib.parse import urlparse

            origin_host = urlparse(origin).hostname
            if origin_host not in expected_hosts:
                await websocket.close(code=1008)
                return

        await manager.connect(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            manager.disconnect(websocket)
        except Exception:  # noqa: BLE001 - 任何非預期例外都要確保連線從 pool 移除，
            # 否則殭屍連線會一直留在 manager.active，之後 broadcast 對它
            # send_json 才會發現失敗，白白拖慢每次廣播。
            logger.exception("WebSocket 連線發生非預期例外")
            manager.disconnect(websocket)

    # -----------------------------------------------------------------
    # static (前端頁面，前端工程師會替換 app/static/index.html)
    # -----------------------------------------------------------------

    if STATIC_DIR.exists():
        app.mount("/", _SafeStaticFiles(directory=str(STATIC_DIR), html=True), name="static")

    return app


app = create_app()
