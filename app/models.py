"""Pydantic 資料模型（API 請求 / 回應 body）。"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, StrictInt, field_validator


# ---------------------------------------------------------------------------
# locations
# ---------------------------------------------------------------------------

class LocationCreate(BaseModel):
    name: str
    floor: str = Field(pattern="^(B1F|2F|VAULT)$")
    x: Optional[float] = None
    y: Optional[float] = None
    show_on_map: bool = True
    # v10：資格屬於展品所在的點位（門鎖／展櫃），不是展品主檔。
    requires_two_players: bool = False
    requires_cutter: bool = False


class LocationUpdate(BaseModel):
    name: Optional[str] = None
    floor: Optional[str] = Field(default=None, pattern="^(B1F|2F|VAULT)$")
    x: Optional[float] = None
    y: Optional[float] = None
    show_on_map: Optional[bool] = None
    requires_two_players: Optional[bool] = None
    requires_cutter: Optional[bool] = None

    @field_validator("requires_two_players", "requires_cutter", mode="before")
    @classmethod
    def eligibility_flags_must_not_be_null(cls, value):
        if value is None:
            raise ValueError("location eligibility flags cannot be null")
        return value


# ---------------------------------------------------------------------------
# items
# ---------------------------------------------------------------------------

class ItemCreate(BaseModel):
    name: str
    # 增補（共用輪換池）：一個展品可以同時屬於多個點位的輪換池，取代原本
    # 「隸屬單一點位」的 location_id。預設空清單＝未分配任何點位。
    location_ids: list[int] = Field(default_factory=list)
    # L-5：bag_pct 是背包容量占比，語意上不可能是負值，也不該超過 100%——
    # 編輯模式的輸入框原本沒有下界，打進 -5 會讓 CP 值變負、optimizer 容量
    # 計算跟著錯亂。上下界收斂在這裡（建立/更新兩個入口都要）。
    bag_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    type: str = Field(default="secondary", pattern="^(secondary|primary)$")
    # v10 legacy input only.  New UI writes the equivalent flags on locations;
    # these columns stay so old preset/API data with no candidate locations can
    # still be planned conservatively.
    requires_two_players: bool = False
    requires_cutter: bool = False


class ItemUpdate(BaseModel):
    name: Optional[str] = None
    # 增補（共用輪換池）：有帶這個欄位（即使是空清單）就整批覆寫輪換池
    # 成員關係；不帶（None）則維持原有的所屬點位不變。
    location_ids: Optional[list[int]] = None
    bag_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    type: Optional[str] = Field(default=None, pattern="^(secondary|primary)$")
    requires_two_players: Optional[bool] = None
    requires_cutter: Optional[bool] = None

    @field_validator("requires_two_players", "requires_cutter", mode="before")
    @classmethod
    def eligibility_flags_must_not_be_null(cls, value):
        if value is None:
            raise ValueError("item eligibility flags cannot be null")
        return value


# ---------------------------------------------------------------------------
# runs
# ---------------------------------------------------------------------------

class RunCreate(BaseModel):
    players: StrictInt = Field(default=1, ge=1, le=4)
    note: str = ""


class RunUpdate(BaseModel):
    primary_name: Optional[str] = None
    primary_price: Optional[int] = Field(default=None, ge=0)
    primary_bonus_4x: Optional[bool] = None
    players: Optional[StrictInt] = Field(default=None, ge=1, le=4)
    note: Optional[str] = None
    # NULL 只保留給升級前的歷史場次（「未設定」）；使用者一旦選擇，就只能是
    # 免費任務、直接購買或不取得三種明確狀態。
    cutter_mode: Optional[str] = Field(
        default=None, pattern="^(free_mission|purchased|not_acquired)$"
    )
    cutter_cost: Optional[int] = Field(default=None, ge=0)
    postal_van_enabled: Optional[bool] = None
    postal_van_price: Optional[int] = Field(default=None, ge=0)
    postal_van_price_confirmed: Optional[bool] = None

    @field_validator("players", mode="before")
    @classmethod
    def players_must_not_be_null(cls, value):
        if value is None:
            raise ValueError("players cannot be null")
        return value


# ---------------------------------------------------------------------------
# sightings
# ---------------------------------------------------------------------------

class SightingCreate(BaseModel):
    run_id: int
    item_id: Optional[int] = None
    raw_text: str = ""
    price: int = Field(default=0, ge=0)
    is_requested: bool = False


class SightingUpdate(BaseModel):
    item_id: Optional[int] = None
    raw_text: Optional[str] = None
    price: Optional[int] = Field(default=None, ge=0)
    is_requested: Optional[bool] = None
    recorded_at: Optional[str] = None
    # 增補（共用輪換池與位置推定）：手動指派/對調位置。必須是這個 sighting
    # （或這次請求同時指定的新 item_id）的候選點位之一，見 app/api.py 的
    # 驗證；明確傳 null 則清成「待指派」，交回自動解析（見
    # services.resolve_run_locations）。
    location_id: Optional[int] = None


class SightingSwapIn(BaseModel):
    """REVIEW-4 H3 (b)：對調兩筆 sighting 的位置改成單一原子端點——舊做法
    是前端連續呼叫兩次 PUT，第一次成功、第二次失敗（網路中斷/關頁面/500）
    會留下兩筆指向同一個位置、卻各自看起來都合法（都符合『鎖定』定義）的
    壞狀態，沒有任何機制事後修正。"""

    partner_uid: str


class SightingOcrIn(BaseModel):
    """OCR watcher 呼叫 /api/sightings/ocr 時的 body。"""

    raw_name: str
    price: int = Field(default=0, ge=0)
    is_requested: bool = False
    is_primary: bool = False
    # 增補（截圖佐證）：watcher 依 parser 回傳的 bbox 從原始裁切圖裁出這則
    # 通知的小截圖，轉成 JPEG bytes 後 base64 編碼隨 body 一起送。設定關閉
    # 截圖或沒有 bbox（理論上不會發生）時為 None，後端一律容忍略過存檔。
    # MEDIUM-1：正常裁圖 base64 後只有 5~8KB，2_000_000 字元（約 1.5MB 解碼後）
    # 已經是非常寬鬆的上限——超過就直接 422，不讓異常巨大的 payload（無論是
    # 誤用還是惡意輸入）進到後面的解碼/存檔流程。
    shot_b64: Optional[str] = Field(default=None, max_length=2_000_000)


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

class OcrRegion(BaseModel):
    x: float = Field(default=0.0, ge=0.0, le=1.0)
    y: float = Field(default=0.45, ge=0.0, le=1.0)
    w: float = Field(default=0.24, ge=0.0, le=1.0)
    h: float = Field(default=0.52, ge=0.0, le=1.0)


class Settings(BaseModel):
    ocr_region: OcrRegion = Field(default_factory=OcrRegion)
    sound_enabled: bool = True
    poll_interval: float = Field(default=0.75, ge=0.1, le=10.0)
    monitor_index: int = Field(default=1, ge=1, le=16)
    # 增補（截圖佐證）：每筆 OCR 偵察紀錄是否額外存一張小截圖佐證，預設開啟。
    save_screenshots: bool = True
    # 增補（更換 OCR 引擎）："rapidocr"（預設，不需要語言包）或 "windows"
    # （Windows.Media.Ocr 備援，需要繁體中文語言包）。沿用既有 settings.json
    # 與 pydantic 驗證機制：不合法值 PUT /api/settings 時直接回 422，不會
    # 悄悄存進一個 app.ocr.engine 不認得的字串。
    ocr_engine: str = Field(default="rapidocr", pattern="^(rapidocr|windows)$")
    # 新場次建立時保存快照；之後修改設定不會回頭改動既有場次。
    cutter_purchase_cost: int = Field(default=70000, ge=0)
    postal_van_default_price: int = Field(default=120000, ge=0)


# ---------------------------------------------------------------------------
# import/export
# ---------------------------------------------------------------------------

class ExportSighting(BaseModel):
    uid: str
    run_id: int
    item_id: Optional[int] = None
    item_name: Optional[str] = None
    # 增補（共用輪換池）：這裡的 location_name 現在來自 sighting 自己的
    # location_id（不再是透過 item 反推——展品可能屬於多個點位，item 不再
    # 能唯一決定位置），一樣沿用 C1「跨機以名稱解析」的做法。
    location_name: Optional[str] = None
    # 增補：位置是否為推定（可能對調），round-trip 保留這個資訊，避免匯入
    # 後把「推定」悄悄升級成「確定」而使用者沒發現。
    location_presumed: bool = False
    raw_text: str = ""
    price: int = 0
    is_requested: bool = False
    recorded_at: str
    source: str = "manual"
    # REVIEW-4 L5：round-trip 這兩個旗標，跨機合併統計時才不會遺失「這筆
    # 待複核」「來源機器有截圖佐證」的訊號。has_shot 匯入端不會信任這個值
    # （見 services.import_data 的說明，一律以本機實際檔案系統為準）。
    needs_review: bool = False
    has_shot: bool = False
    # v4（MEDIUM-2）：round-trip「這筆 needs_review 是哪一種理由」
    # （見 app/services.py 的 REVIEW_REASON_* 常數），跨機合併時不遺失這個
    # 訊號。舊格式（v3 以前）匯出檔沒有這個欄位，預設 None——匯入端一律照單
    # 全收（不像 has_shot 需要以本機檔案系統為準做驗證），review_reason 本身
    # 沒有跨機安全性疑慮。
    review_reason: Optional[str] = None


class ExportRun(BaseModel):
    id: int
    uid: Optional[str] = None
    started_at: str
    ended_at: Optional[str] = None
    primary_name: Optional[str] = None
    primary_price: int = 0
    primary_bonus_4x: bool = False
    players: int = 1
    note: str = ""
    cutter_mode: Optional[str] = Field(
        default=None, pattern="^(free_mission|purchased|not_acquired)$"
    )
    cutter_cost: int = 0
    postal_van_enabled: bool = False
    postal_van_price: int = 120000
    postal_van_price_confirmed: bool = False
    sightings: list[ExportSighting] = Field(default_factory=list)


class ExportPayload(BaseModel):
    schema_version: int = 1
    runs: list[ExportRun] = Field(default_factory=list)
