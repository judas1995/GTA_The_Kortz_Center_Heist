# 隨 repo 分發的唯讀模型資產

## PP-OCRv6_rec_small.onnx

- **用途**：OCR 文字辨識（rec）模型。偵測（det）與方向分類（cls）沿用 RapidOCR
  套件內建的 PP-OCRv4 版本，**只換 rec** —— 實測這個組合最好（見 SPEC.md 檔尾的
  模型選型對照表：v6 rec + v4 det = 29/30，換上 v6 det 反而掉到 28/30）。
- **來源**：RapidOCR 官方模型庫（ModelScope）
  `RapidAI/RapidOCR` → `onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx`
  <https://www.modelscope.cn/models/RapidAI/RapidOCR/files>
- **下載日期**：2026-07-26
- **大小**：21,234,383 bytes
- **SHA256**：`6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884`
- **內嵌字典**：18,708 字，存在 ONNX 的 custom metadata `character` 欄位裡，
  RapidOCR 透過 `session.get_character_list()` 讀取，**不需要額外的 keys 檔**。

### 為什麼換掉 RapidOCR 內建的 rec 模型

內建的 `ch_PP-OCRv4_rec` 字典只有 6,623 字，缺「滾鐲圓項蕩鞦韆嗎蟬」等繁體字。
模型吐不出那個字時會把整段名稱截斷（「看到我~~嗎~~」「螳螂捕~~蟬~~」），這是
長期漏配的根因——不是辨識能力不足，是字典裡根本沒有那個字可以輸出。

### 為什麼進版控而不是建置時下載

這個工具的重點是「拿了就能用」。建置多一個網路相依只會增加日後重建失敗的機會。

### 驗證指紋

```bash
python -c "import hashlib; print(hashlib.sha256(open('models/PP-OCRv6_rec_small.onnx','rb').read()).hexdigest())"
```

`build.spec` 在打包時會實際載入這顆模型並檢查字典字數（> 18000），
所以模型被換成別的版本、或建置環境的 onnxruntime 太舊（< 1.19，載不動 IR v10）
都會讓 build 直接失敗，而不是產出一顆執行期才炸的 exe。
