"""app/shots.py 的單元測試：uid 正規化（L-1）、暫存檔清理（L-3）等，
不透過 HTTP API（那些走 API 端的行為在 tests/test_api.py 已有覆蓋），
直接測這個模組本身的邊界行為。"""
from __future__ import annotations

import base64
import io

from app import shots as shots_module


def _fake_jpeg_b64(color=(200, 50, 50)) -> str:
    from PIL import Image

    img = Image.new("RGB", (12, 8), color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# L-1：uid 正規化
# ---------------------------------------------------------------------------

def test_normalize_uid_accepts_canonical_form():
    canonical = "12345678-1234-5678-1234-567812345678"
    assert shots_module.normalize_uid(canonical) == canonical


def test_normalize_uid_rejects_invalid_format():
    assert shots_module.normalize_uid("not-a-uuid") is None
    assert shots_module.normalize_uid("../../etc/passwd") is None
    assert shots_module.normalize_uid(None) is None
    assert shots_module.normalize_uid("") is None


def test_shot_path_normalizes_uid_variants_to_same_canonical_file(tmp_path):
    """L-1：uuid.UUID() 認得的各種等價寫法（大寫、不帶連字號、{}、urn:uuid:）
    正規化後都應該組出同一個 canonical 檔案路徑，避免同一筆截圖對應到
    好幾個不同的路徑（在大小寫不敏感的檔案系統上尤其容易被忽略）。"""
    canonical = "abcdefab-1234-5678-9abc-def012345678"
    variants = [
        canonical,
        canonical.upper(),
        canonical.replace("-", ""),
        "{" + canonical + "}",
        "urn:uuid:" + canonical,
    ]
    for variant in variants:
        assert shots_module.is_valid_uid(variant), variant
        path = shots_module.shot_path(variant, tmp_path)
        assert path.name == f"{canonical}.jpg", variant


def test_save_and_delete_shot_use_normalized_path_regardless_of_uid_casing(tmp_path):
    """存檔用小寫 uid，之後用大寫格式查找/刪除，應該操作到同一個檔案
    （因為 shot_path 內部一律正規化）。"""
    canonical = "abcdefab-1234-5678-9abc-def012345678"
    assert shots_module.save_shot_b64(canonical, _fake_jpeg_b64(), tmp_path) is True

    upper = canonical.upper()
    assert shots_module.has_shot_file(upper, tmp_path) is True
    assert shots_module.delete_shot(upper, tmp_path) is True
    assert not shots_module.shot_path(canonical, tmp_path).exists()


# ---------------------------------------------------------------------------
# L-3：寫入中途失敗時清掉殘留的 .tmp 檔
# ---------------------------------------------------------------------------

def test_save_shot_b64_cleans_up_tmp_file_on_write_failure(tmp_path, monkeypatch):
    """模擬「tmp 檔已經寫入、但 replace 到最終檔名時失敗」（例如目標檔案被
    其他程序鎖住）——原本會留下 <uid>.jpg.tmp，stats()/cleanup() 只 glob
    *.jpg 永遠清不掉。修法後失敗時應該把 tmp 檔一併刪除。"""
    from pathlib import Path

    uid = "12345678-1234-5678-1234-567812345678"

    original_replace = Path.replace

    def _boom_replace(self, target):
        if str(self).endswith(".jpg.tmp"):
            raise OSError("模擬 replace 失敗（例如目標被鎖住）")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", _boom_replace)

    ok = shots_module.save_shot_b64(uid, _fake_jpeg_b64(), tmp_path)
    assert ok is False

    shots_dir = tmp_path / "data" / "shots"
    assert not (shots_dir / f"{uid}.jpg").exists()
    assert not (shots_dir / f"{uid}.jpg.tmp").exists()  # 沒有殘留暫存檔
    assert not list(shots_dir.glob("*.tmp"))


# ---------------------------------------------------------------------------
# 實戰回報修正：佐證截圖的裁切範圍必須大於 OCR 讀到的文字框
# ---------------------------------------------------------------------------

def test_crop_shot_covers_more_than_the_ocr_bbox():
    """實戰回報：有一筆記成「0 元」，而佐證截圖只有小小一條——因為 bbox 是照
    「OCR 實際讀到的 word」算的，價格那行沒被讀到就不在框內，最需要複核的那筆
    反而拍不到證據。裁切必須橫向取整條寬度、縱向留出足以涵蓋整行漏讀文字的
    餘裕。"""
    import base64
    import io as _io

    from PIL import Image

    from app.ocr import watcher

    image = Image.new("RGB", (614, 748), (60, 60, 60))
    # 模擬「只讀到錨點行＋名稱行」的 bbox（價格行漏讀，落在 bbox 下方約一行）。
    bbox = {"left": 124.0, "top": 300.0, "right": 400.0, "bottom": 353.0}

    b64 = watcher._crop_shot_b64(image, bbox)
    assert b64 is not None
    cropped = Image.open(_io.BytesIO(base64.b64decode(b64)))

    # 橫向：整條擷取寬度（右側可能有 OCR 漏掉的數字）。
    assert cropped.width == image.width
    # 縱向：上下各留餘裕，且足以容納一行（約 26px）以上的漏讀文字。
    vpad = max(watcher.SHOT_CROP_MIN_VPAD, int(image.height * watcher.SHOT_CROP_VPAD_RATIO))
    assert vpad >= 26
    assert cropped.height == int(bbox["bottom"] - bbox["top"]) + vpad * 2


def test_crop_shot_falls_back_to_whole_capture_without_bbox():
    """沒有 bbox（理論上不會發生）時，寧可存整張擷取圖，也不要完全沒有佐證。"""
    import base64
    import io as _io

    from PIL import Image

    from app.ocr import watcher

    image = Image.new("RGB", (300, 400), (60, 60, 60))
    b64 = watcher._crop_shot_b64(image, None)
    assert b64 is not None
    cropped = Image.open(_io.BytesIO(base64.b64decode(b64)))
    assert (cropped.width, cropped.height) == (300, 400)


def test_crop_shot_clamps_to_image_bounds():
    """通知貼在擷取圖最上緣/最下緣時，加了餘裕也不能超出邊界。"""
    import base64
    import io as _io

    from PIL import Image

    from app.ocr import watcher

    image = Image.new("RGB", (614, 200), (60, 60, 60))
    b64 = watcher._crop_shot_b64(image, {"left": 0.0, "top": 0.0, "right": 300.0, "bottom": 40.0})
    cropped = Image.open(_io.BytesIO(base64.b64decode(b64)))
    assert cropped.height <= image.height

    b64 = watcher._crop_shot_b64(image, {"left": 0.0, "top": 170.0, "right": 300.0, "bottom": 200.0})
    cropped = Image.open(_io.BytesIO(base64.b64decode(b64)))
    assert cropped.height <= image.height


# ---------------------------------------------------------------------------
# 低解析度警告（實戰回報：720p 價格幾乎全讀錯——這是 Windows OCR 備援引擎的
# 既有行為，換成 RapidOCR 當預設引擎後語意不同，見下面
# test_dispatcher_resolution_warning_differs_by_engine）。
# ---------------------------------------------------------------------------

def test_resolution_warning_only_fires_for_small_captures():
    """這裡測的是 ``engine_windows``（Windows OCR 備援）本身的門檻，
    在換成 RapidOCR 當預設引擎之後，這個模組完全沒改，行為維持不變。"""
    from PIL import Image

    from app.ocr import engine_windows

    # 1440p + 預設區域的實際裁切尺寸：不該有警告。
    assert engine_windows.resolution_warning(Image.new("RGB", (614, 748))) is None
    # 1080p：仍在可用範圍，不該有警告。
    assert engine_windows.resolution_warning(Image.new("RGB", (460, 561))) is None
    # 720p：必須警告，且訊息要能直接顯示給使用者看。
    warning = engine_windows.resolution_warning(Image.new("RGB", (307, 374)))
    assert warning is not None
    assert "1080p" in warning


def test_normalize_factor_scales_small_captures_up_and_large_ones_down():
    """``_normalize_factor`` 是 Windows OCR 備援引擎的內部細節（RapidOCR
    有自己的偵測模型內建自動縮放，不需要這一層），維持在 ``engine_windows``
    測試，邏輯本身完全沒變。"""
    from PIL import Image

    from app.ocr import engine_windows

    # 1440p 預設區域 = 參考尺寸，倍率 1.0（與調校當時行為完全一致）。
    assert abs(engine_windows._normalize_factor(Image.new("RGB", (614, 748))) - 1.0) < 0.01
    # 720p 的裁切高度只有一半 -> 放大兩倍，讓 OCR 看到的字級跟 1440p 相同。
    assert abs(engine_windows._normalize_factor(Image.new("RGB", (307, 374))) - 2.0) < 0.01
    # 4K 的字本來就夠大 -> 允許縮小到參考尺寸，省下無謂的運算。
    assert engine_windows._normalize_factor(Image.new("RGB", (1228, 1496))) < 1.0
    # 上下限要夾住，避免使用者框出極小區域時倍率暴衝。
    assert engine_windows._normalize_factor(Image.new("RGB", (10, 10))) == engine_windows.NORMALIZE_FACTOR_MAX


# ---------------------------------------------------------------------------
# 增補（更換 OCR 引擎）：dispatcher 依 engine_name 轉發到正確的門檻語意。
# ---------------------------------------------------------------------------

def test_dispatcher_resolution_warning_differs_by_engine():
    """實測 RapidOCR 對放大輸出的低解析度畫面（720p 算圖放大到 1440p 輸出）
    辨識效果良好（見 scripts/test_ocr_images.py 的 720p 回歸案例），不該
    沿用 Windows OCR 那種「裁切圖矮於 1080p 等效高度就警告」的門檻——
    同一個尺寸，預設引擎（rapidocr）不警告，切到 windows 備援引擎則沿用
    既有的警告行為，兩者互不影響。"""
    from PIL import Image

    from app.ocr import engine

    small = Image.new("RGB", (307, 374))  # 720p + 預設區域的等效裁切尺寸
    # 一律明確指定引擎：預設引擎依分支而異（main=rapidocr、
    # win-ocr-only=windows），這裡驗的是兩個 backend 各自的門檻語意。
    assert engine.resolution_warning(small, engine_name="rapidocr") is None
    warning = engine.resolution_warning(small, engine_name="windows")
    assert warning is not None
    assert "1080p" in warning

    # RapidOCR 也不是完全沒有下限：明顯框錯（幾乎不可能有文字）的極端小
    # 區域仍然要提醒使用者重新框選。
    tiny = Image.new("RGB", (10, 10))
    tiny_warning = engine.resolution_warning(tiny, engine_name="rapidocr")
    assert tiny_warning is not None
    assert "重新框選" in tiny_warning
