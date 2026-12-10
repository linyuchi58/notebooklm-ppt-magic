# 專案維護交接說明文件（給 Claude）

> **專案名稱**：圖文拆剪師：簡報 × PDF 秒改工坊  
> **專案路徑**：`G:\我的雲端硬碟\__可離線編輯\AI\Antigravity\notebooklm_ppt_magic`  
> **交接日期**：2026-12-10  
> **自動化測試狀態**：`23 passed`（`tests/` 全部綠燈通過；v1.0.0 新增 `test_release_hardening.py` 4 項）  
> **正式版**：v1.0.0（Windows 安裝檔由 `packaging/build_release.ps1` 產生，發布於 GitHub Releases）  
> **配套必讀檔案**：[`CLAUDE.md`](./CLAUDE.md)（精簡鐵律，Claude Code 會自動載入）、[`NANO_BANANA_3_API_GUIDE.md`](./NANO_BANANA_3_API_GUIDE.md)、[`shared_schema.json`](./shared_schema.json)

---

## 1. 專案總覽與產品定位演進

本專案是專為**台灣老師**設計的單機 All-in-One 繁體中文備課工作台，採用 **單一 FastAPI 伺服器（port 8000）＋ 免 npm 編譯的現代化三欄式原生前端畫布（HTML / CSS / Vanilla JS）**。

### 核心功能定位（當前穩定版）
1. **簡報圖文拆剪與動畫圖層製作（16:9 / 動態比例）**
   - 支援上傳 **`.pdf`**（NotebookLM 簡報、A4 直式／橫式文件）、**`.pptx` / `.ppt`** 與 **單張圖片（`.png` / `.jpg` / `.webp` / `.bmp`）**。
   - 透過 **API 全自動模式（Gemini Nano Banana 3.0）** 或 **零 API 網頁協作模式（免金鑰）**，將單頁拆出「乾淨補齊底圖（Layer 0）」與多個「真透明緊密裁切前景物件（Layer 1..N）＋ 彩色 `.svg` 向量檔」。
   - 支援老師於網頁畫布上直接拖曳透明物件測試動畫手感，並一鍵匯出**原生分層 `.pptx`**（底圖＋中文命名可移動透明物件＋微軟正黑體／標楷體原生可編輯文字方塊）及 **`PNG+SVG` 素材包 ZIP**。
2. **掃描 PDF／圖片「少量精準改字」與「特殊圖片化字體修改」**
   - 手動框選改字時，會自動偵測原字內容、字級、色碼與字體（自動區分 **標楷體 `DFKai-SB`** 與 **微軟正黑體 `Microsoft JhengHei`**），若框選範圍包含多列不同格式，會自動分割成多個獨立文字框。
   - **同一頁內可自由混搭三種文字處理模式**：
     - `overlay`（📝 疊加可編輯字）：擦除原字並由軟體疊加原生可編輯文字。
     - `gemini_render`（🎨 Gemini 無縫改字）：交由 Gemini Nano Banana 3 依周圍紙張紋理與特殊藝術字體無縫重繪文字（軟體絕不再重複疊字）。
     - `erase_only`（🧹 刪字變空白）：僅擦除原區域變乾淨底色／紙紋。
   - 支援匯出 **無縫修改後 `.pdf`**（保留原始 A4 / 16:9 實體尺寸）與 **合併高解析 `.png`**。
3. **經典 Windows 調色盤選色體驗**
   - 右側屬性欄點擊色塊（`🎨 調色盤`）會彈出經典 Windows 風格選色視窗：Windows 標準 48 色格、最近使用 8 色、2D 連續 SV 光譜、色相滑桿、RGB/HEX 同步輸入、`💧 畫面吸管取色` 與 `🪟 系統選色器`。

### ⚠️ 重要產品邊界（請勿走回頭路）
- **複雜表格掃描 PDF 轉高保真 Word（`.docx`）已由使用者明確放棄**：
  - 使用者實測複雜多層合併儲存格的公文／出差旅費表單後決定放棄此方向，改以「少量精準改字 ＋ 特殊圖片化字體處理」為主軸。
  - 前端匯出下拉選單**已刻意移除 Word (`.docx`) 匯出按鈕**；後端 `app/engines/docx_engine.py` 與 `/api/export/docx` 及既有回歸測試仍保留不動以免破壞測試，**維護時請勿將 Word 匯出重新暴露到 UI 或投入時間重寫 Word 排版**。

---

## 2. 環境與開發 6 大鐵律（動工前必讀）

| 編號 | 鐵律 | 原因與實作細節 |
|---|---|---|
| **1** | **嚴禁在 `G:\` 建立 `.venv` 或 `node_modules`** | 目錄位於 Google Drive Desktop 同步槽，放置上萬小檔會鎖死同步並引發 `WinError 32`。本機 venv 固定設於 `%LOCALAPPDATA%\nb_ppt_magic_venvs\all_in_one`。 |
| **2** | **100% 繁體中文路徑相容** | Windows 下 OpenCV C++ `cv2.imread()` / `cv2.imwrite()` 遇中文路徑會直接失敗。**所有讀寫必須透過 `app/engines/image_io.py`**（Pillow / `pathlib.Path` / `PyMuPDF` / `np.fromfile` + `cv2.imdecode` / `cv2.imencode` + `Path.write_bytes`），文字、JSON、SVG 一律 `encoding="utf-8"`。 |
| **3** | **遵守 Nano Banana 3.0 API 規範** | 詳見 `NANO_BANANA_3_API_GUIDE.md`：`gemini-nano-banana-3`（生圖）與 `gemini-3.8-flash`（視覺 OCR），`api_version="v1beta"`，`timeout=360_000`；**嚴禁傳入** `temperature`、`top_p`、`top_k`、`seed`、`logprobs`、`response_logprobs`（會 HTTP 400）。`gemini_engine.py` 內已有遞迴防護函式檢查。 |
| **4** | **`.bat` 啟動檔格式鐵律** | `啟動圖文拆剪師.bat` 內容**必須為純 ASCII + Windows CRLF (`\r\n`)**，且不可在 `title` 等指令出現未跳脫 `&`（`cmd.exe` 會當成指令分隔符）。 |
| **5** | **Windows 本機 Proxy 陷阱** | 此電腦設定了系統 Proxy，直接呼叫 `urllib.request.urlopen("http://127.0.0.1:8000/...")` 會收到 HTTP 400；本機連線檢查務必使用 `urllib.request.build_opener(urllib.request.ProxyHandler({}))`。 |
| **6** | **防雙層文字重疊鐵律** | 掃描頁無 `clean_bg_img` 時，未修改文字的框（`new_text == old_text`）不可輸出額外文字方塊；`edit_mode == "gemini_render"` 且已有 `clean_bg_img` 時不可疊加軟體文字；透過 `target_type="gemini_edited_page"` 回傳 Gemini 改字結果圖時會自動切換為 `gemini_render`。 |

---

## 3. 完整專案目錄與檔案職責

```text
notebooklm_ppt_magic/
├── CLAUDE.md                                # Claude Code 自動載入之精簡維護規則
├── HANDOVER_FOR_CLAUDE.md                   # 本交接文件
├── README.md                                # 給使用者看的操作說明
├── NANO_BANANA_3_API_GUIDE.md               # Gemini Nano Banana 3.0 官方 API 規範
├── shared_schema.json                       # 專案核心 JSON Schema 基準定義
├── requirements.txt                         # Python 依賴清單（安裝至本機 %LOCALAPPDATA% venv）
├── start_app.py                             # 跨電腦自動檢查/建置 venv 與啟動 Uvicorn 腳本
├── 啟動圖文拆剪師.bat                        # Windows 雙擊一鍵啟動檔（純 ASCII + CRLF）
│
├── app/
│   ├── __init__.py
│   ├── models.py                            # Pydantic 資料模型（TextEdit, ExtractedObject, SlideData, ProjectState）
│   ├── storage.py                           # 專案持久化、單/多張圖層批次智慧配對回傳、watch_in 自動監聽
│   ├── main.py                              # FastAPI 應用程式主檔（25 支 API 端點 + 靜態檔掛載）
│   ├── engines/
│   │   ├── image_io.py                      # 中文路徑安全 I/O 層（唯一允許接觸檔案系統影像讀寫的模組）
│   │   ├── pdf_engine.py                    # PDF / PPTX / 單圖拆頁（2560px 長邊）＋ 2 套內建 Demo 產生器
│   │   ├── ocr_engine.py                    # 四層混合 OCR ＋ 標楷/正黑筆觸分類 ＋ 多格式自動分列
│   │   ├── mask_engine.py                   # 0/255 無損硬遮罩、空心側邊標籤標註圖、本地去字補底
│   │   ├── alpha_engine.py                  # Alpha 偵測、白底/棋盤格去背救援、雜點濾除、緊密裁切與 bbox_1000 反算
│   │   ├── svg_engine.py                    # vtracer 1.0 (convert_bytes) 彩色向量化 ＋ OpenCV 輪廓備援
│   │   ├── gemini_engine.py                 # Mode A (Nano Banana 3 API) ＋ Mode B (零 API 純淨中文提示詞)
│   │   ├── pptx_engine.py                   # 原生分層 PPTX（含 <a:ea> 東亞字型）＋ PNG+SVG ZIP 打包
│   │   ├── compose_engine.py                # 修改後無縫融合 PDF 與合併高解析 PNG（含表格黑線保護）
│   │   └── docx_engine.py                   # 遺留後端 Word 引擎（UI 已停用，僅保留向後相容與既有測試）
│   └── static/
│       ├── index.html                       # 三欄式工作台＋經典 Windows 調色盤 Modal（約 29 KB）
│       ├── styles.css                       # 現代化設計系統與調色盤樣式（約 34 KB）
│       └── app.js                           # 前端狀態機、畫布拖曳/框選、批次上傳、調色盤與吸管（約 74 KB）
│
├── tests/
│   ├── test_pipeline.py                     # 9 項：中文路徑、PDF/硬遮罩、假透明救援、緊密裁切、SVG、PPTX、API 合規、防重疊
│   ├── test_nano_banana_3_multilayer_sim.py # 3 項：純白頁/雜點濾除、混合去背回傳配對、NB3 提示詞與 steps 格式
│   └── test_a4_multiformat_docx.py          # 7 項：標楷/正黑偵測、PPTX/單圖/A4 上傳、自動分列、亮綠大標 OCR、3 模式混搭、表格保護
│
└── workspace/                               # 執行期資料夾（不需進版控）
    ├── project.json                         # 當前專案完整狀態
    ├── pages/<project_id>/                  # 每頁拆出的 2560px 原圖 PNG
    ├── out/<project_id>/                    # 乾淨底圖、透明去背 PNG、緊密裁切圖、SVG、遮罩、匯出檔
    ├── uploads/                             # 上傳之原始 PDF / PPTX / 圖片
    └── watch_in/                            # 零 API 協作自動監聽資料夾（丟入即自動收件配對）
```

---

## 4. 資料模型與座標系統

### 座標基準（`bbox_1000`）
- 全系統所有文字框與物件框一律採用正規化整數座標：`[ymin, xmin, ymax, xmax]`，範圍 `0..1000`（`app/models.py` 的 `_clamp_bbox` 會自動裁切並保證 `ymax > ymin`, `xmax > xmin`）。
- 座標與實體尺寸轉換：
  - 像素座標：`x_px = xmin / 1000 * width_px`，`y_px = ymin / 1000 * height_px`
  - PPTX / PDF 英吋座標：`left_in = xmin / 1000 * width_in`，`top_in = ymin / 1000 * height_in`
- 頁面預設尺寸動態支援：
  - `slides_16_9`：`13.333 × 7.5` 英吋（2560×1440 px）
  - `a4_portrait`：`8.27 × 11.69` 英吋（~1811×2560 px）
  - `a4_landscape`：`11.69 × 8.27` 英吋（~2560×1811 px）
  - `custom`：依實際檔案長寬比將長邊標準化為 2560 px。

### `TextEdit` 關鍵欄位（`app/models.py`）
- `edit_mode`: `"overlay"` | `"gemini_render"` | `"erase_only"`（與舊欄位 `erase_only: bool` 由 `model_validator` 自動同步）
- `font_family`: `"Microsoft JhengHei"`（微軟正黑體，預設） | `"DFKai-SB"`（標楷體）
- `old_text` / `new_text`、`font_pt`、`bold`、`color_hex`、`align`

### `ExtractedObject` 關鍵欄位
- `selected`: `bool`（勾選狀態；取消會直接移除）
- `is_full_canvas_layer`: `bool`
- `raw_cutout_img`、`alpha_png`（緊密裁切後真透明 PNG）、`vector_svg`、`alpha_status`（如 `native_rgba`, `rescued_white`, `rescued_checkerboard`, `rescued_solid_bg`）

---

## 5. FastAPI API 端點速查表（`app/main.py`）

| Method | Path | 功能說明 |
|---|---|---|
| `GET` | `/` | 回傳前端主頁 `app/static/index.html` |
| `GET` | `/api/health` | 健康檢查（供 `start_app.py` 輪詢） |
| `GET` | `/api/project` | 取得目前 `ProjectState` JSON |
| `POST` | `/api/project/demo` | 一鍵建立「光合作用 16:9 教學簡報（3 頁）」範例 |
| `POST` | `/api/project/demo-a4` | 一鍵建立「A4 直式掃描考卷（標楷體＋正黑體＋4×3 表格）」範例 |
| `POST` | `/api/project/upload` | 通用上傳（`.pdf` / `.pptx` / `.ppt` / `.png` / `.jpg` / `.webp` / `.bmp`） |
| `POST` | `/api/project/upload-pdf` | 向下相容之 PDF 上傳別名 |
| `PUT` | `/api/slides/{page}` | 儲存單頁的 `text_edits`、`extracted_objects`、`notes` |
| `POST` | `/api/slides/{page}/scan` | AI 智慧掃描本頁文字與插圖區塊（`mode`: `zero_api` / `api`） |
| `POST` | `/api/slides/{page}/extract-region-text` | 手動拉框後自動 OCR 原字、字級、色碼、字體，並支援 `auto_split` 多格式分列 |
| `GET` | `/api/slides/{page}/prompts` | 產生 Mode B 零 API 協作提示詞（NB3 一次多圖層、Gemini 無縫改字、單項備援提示詞） |
| `GET` | `/api/slides/{page}/original-image` | 下載本頁原始高解析 PNG |
| `GET` | `/api/slides/{page}/hard-mask` | 下載同像素無損黑白硬遮罩 PNG（白 255 擦除、黑 0 保留） |
| `GET` | `/api/slides/{page}/annotated-guide` | 下載空心框＋側邊精簡標籤的標註輔助圖 PNG |
| `POST` | `/api/slides/{page}/upload-layer` | 單檔回傳（`target_type`: `clean_bg` / `gemini_edited_page` / `object` / `svg_master`） |
| `POST` | `/api/slides/{page}/upload-layers-batch` | Nano Banana 3.0 多張未改名圖層一次全選回傳並自動對號入座 |
| `POST` | `/api/slides/{page}/simulate-return` | 內建免連網模擬回傳（供 Demo 與測試驗證假棋盤格救援／分層手感） |
| `POST` | `/api/slides/{page}/auto-process` | Mode A 呼叫 Gemini API 自動執行（`multi_layer` / `mask_and_cutout` / `seamless_text_edit` / `inpaint_only` / `cutout_only`） |
| `POST` | `/api/watch-in/scan` | 手動觸發掃描 `workspace/watch_in` 並自動收件配對 |
| `GET` | `/api/export/pptx` | 匯出原生分層 `.pptx` |
| `GET` | `/api/export/assets-zip` | 匯出完整底圖＋透明 PNG＋彩色 SVG 素材 ZIP 包 |
| `GET` | `/api/export/merged-image` | 匯出單頁（`?page=N`）或全部頁面 ZIP 之無縫合併 PNG |
| `GET` | `/api/export/pdf` | 匯出修改後保留原實體尺寸之無縫融合 `.pdf` |
| `GET` | `/api/export/docx` | （遺留後端端點，UI 已隱藏）Word `.docx` 匯出 |
| `GET` | `/api/files/{rel_path:path}` | 提供 `workspace/` 下圖片與 SVG 檔案存取（防路徑穿越檢查） |

---

## 6. 核心演算法與關鍵設計決策（Why it works this way）

### 6.1 四層混合 OCR 與字體分類（`app/engines/ocr_engine.py`）
1. **優先順序**：
   - Tier 1：**PyMuPDF 原生文字層**（`get_text("dict")`），支援寬間距雙欄拆分，並自動過濾像 `Powered by TCPDF` 這類隱藏浮水印文字。
   - Tier 2：**Gemini 3.8 Flash**（僅在 API 模式且提供金鑰時呼叫）。
   - Tier 3：**Windows WinRT `zh-Hant-TW` OCR**（台灣繁體中文準確率極高，離線免模型下載）。
   - Tier 4：**RapidOCR (`rapidocr-onnxruntime`, PP-OCRv4)** 混合補救：當 WinRT 漏掉超過 35% 的可見墨跡寬度時（典型案例：磨課師證書上超大號亮綠色標題 `自學完課證書`），自動切換 RapidOCR 補救，避免只抓到單一字「學」。
2. **標楷體 vs 微軟正黑體自動分類**（`detect_font_family_from_image`）：
   - 分析筆畫方向梯度分佈（水平/垂直軸向筆畫 vs 斜向筆畫比例）：`axis_aligned - slanted < 0.19` 判為標楷體 `"DFKai-SB"`，否則判為微軟正黑體 `"Microsoft JhengHei"`。
3. **多列不同格式自動分割**（`extract_region_text`）：
   - 若老師一次拉的大框涵蓋多列，且相鄰列之間字體不同、字級差 `≥ 22%` 或顏色距離 `≥ 55`，後端回傳多個 `segments[]` 自動拆框並套用各自格式；若僅有單一 segment，前端**刻意保留使用者手拉的原始 `bbox_1000`**（不自動縮小，防止截掉字尾）。

### 6.2 Nano Banana 3.0 一次多圖層與智慧自動配對（`gemini_engine.py` + `storage.py`）
- **Mode A**：呼叫 `gemini-nano-banana-3` 時不傳 `background="transparent"`（避免 Layer 0 底圖透明），走訪 `result.steps` 所有 `model_output`（同時相容 `parts[].inline_data` 與 `outputs`）取出全部 PNG。
- **Mode B**：前端「拆解執行與回傳」將 **「一段提示詞，一次產出全部圖層」** 置於最上方，且提示詞本身是**純粹寫給 Gemini 看的指令**（人看的上傳與檔名提示分離在提示詞框外）。
- **多圖一次回傳自動對號入座（`storage.ingest_layers_batch`）**：
  - 老師從 Gemini 網頁版下載多張未改名 PNG 後一次拖曳進來：
  - **辨識 Layer 0 底圖**：計算每張候選圖在「原圖保留區域（非遮罩區）」的像素平均絕對誤差（MAE），最低者且非透明圖即判為乾淨底圖。
  - **配對物件圖層**：先進行真透明救援與緊密裁切，再對比已勾選物件清單；若為全畫布圖層看空間 **IoU**，若 Gemini 輸出成非 16:9 緊密裁切單圖則結合 **HSV 色彩直方圖相似度**配對；若有額外拆出的物件會自動建立新圖層，不遺漏任何素材。

### 6.3 真透明救援、雜點濾除與 SVG 向量化（`alpha_engine.py` + `svg_engine.py`）
- **棋盤格假透明救援**：不可用中位數 `np.median(luma)` 切分（當邊緣超過 50% 是純白 255 時會失效），目前採 `(p10 + p90) / 2` 雙峰門檻精準分離灰/白棋盤格。
- **AI 角落雜點過濾**：Gemini 偶爾在透明圖四角殘留 1~15 px 的半透明灰點，會讓緊密裁切框爆開到 `(0, 0)`；`compute_tight_bbox` 透過連通元件面積過濾孤立微小雜點，確保匯入 PPTX 後物件框緊貼本體。
- **`vtracer` 1.0 API 相容**：`vtracer 1.0.0` 移除了舊版 `convert_raw_image_to_svg`，`svg_engine.py` 優先呼叫 `vtracer.convert_bytes(png_bytes, config=vtracer.Config(...), format="png")`，向下相容 0.6.x，若失敗則無縫退回 OpenCV K-Means 多邊形 SVG 向量化。

### 6.4 表格黑線保護與防雙層文字重疊（`compose_engine.py` + `mask_engine.py` + `pptx_engine.py`）
- **表格框線保護（`_shrink_inside_table_lines`）**：當老師框選表格儲存格內的文字修改時，本地去字補底會先偵測內縮邊界上的深色水平/垂直表格線並將擦除區自動內縮（`padding_px=0`），絕不吃掉儲存格黑線。
- **空心框側邊標籤（`generate_annotated_guide`）**：標註輔助圖原本把標籤放在框正上方，曾遮住公文表格上方鄰格的「日期」二字；現已改為空心細框＋側邊精簡標籤，完全不蓋字。
- **零重疊保證**：
  - `pptx_engine.py`：若某頁沒有 `clean_bg_img`，只對**真正有改動文字（`new_text != old_text`）或 `erase_only`** 的區塊先做本地擦除再疊字；剛掃描完未編輯的區塊**一律跳過**，徹底杜絕早期發生的「17 個掃描框原字與新字重疊」災難。
  - `target_type="gemini_edited_page"`：複製「Gemini 無縫改字」提示詞時，前端會自動切換回傳目標為「Gemini 改字完成整頁圖」，上傳後後端直接設為該頁 `clean_bg_img` 並將文字項標為 `gemini_render`。

---

## 7. 啟動、維護與測試指令

### 啟動應用程式
```powershell
# 一般啟動（自動檢查 venv、啟動 http://localhost:8000 並開瀏覽器）
.\啟動圖文拆剪師.bat

# 背景啟動（不開瀏覽器，適合自動化測試）
.\啟動圖文拆剪師.bat --no-browser
```

### 執行完整自動化測試（19 項）
```powershell
& "$env:LOCALAPPDATA\nb_ppt_magic_venvs\all_in_one\Scripts\python.exe" -m pytest -v
```
最近一次實測（2026-12-10）：**`19 passed in 61.93s`**，涵蓋：
- `tests/test_pipeline.py`（9 項）
- `tests/test_nano_banana_3_multilayer_sim.py`（3 項）
- `tests/test_a4_multiformat_docx.py`（7 項）

### 修改程式碼後的重啟說明
- 只改動前端（`app/static/index.html`, `styles.css`, `app.js`）：**不需重啟伺服器**，瀏覽器按 `Ctrl + F5` 即生效。
- 改動後端 Python 檔（`app/*.py`, `app/engines/*.py`）：需先結束舊的 `uvicorn` 程序，再重新啟動 `啟動圖文拆剪師.bat`。
- 安裝套件遇到 Windows 鎖檔（如 `cv2.pyd` 被執行中的 uvicorn 佔用）：先停掉 uvicorn 再 `pip install`，或加 `--no-deps` 安裝獨立套件。

---

## 8. 過去已踩過的坑與解法紀錄（避免重蹈覆轍）

1. **`啟動簡報神器.bat` 雙擊沒反應／閃退**：原檔誤存 LF 換行＋UTF-8 中文註解＋`title` 含 `&`＋系統 Proxy 擋住 `127.0.0.1` 健康檢查。已全數修正並更名為 `啟動圖文拆剪師.bat`。
2. **`Image.Resampling.AREA` AttributeError**：Pillow 沒有 `AREA`，已修正為 `Image.Resampling.BOX`（`storage.py`）。
3. **24 頁簡報左側縮圖欄被壓扁**：`.thumb-card` 缺少 `flex-shrink: 0`，已於 `styles.css` 補上。
4. **右側屬性欄色碼 `#0F172A` 顯示被截斷、對齊下拉換行**：3 欄過擠，已改為 `.prop-grid-2`（字級＋對齊）與獨立一列「`🎨 調色盤` 按鈕＋完整色碼輸入框」。
5. **AI 智慧掃描一次出現十幾個不想要的框只能逐一取消**：已在「本頁文字修改清單」與「插圖物件清單」卡片標題補上紅色 **`全部取消`** 一鍵清空按鈕。
6. **單次手動框選亮綠色大標 `自學完課證書` 只偵測到「學」**：WinRT 對高彩度淺綠大字靈敏度不足，已加入 RapidOCR 墨跡覆蓋率比對補救，且前端不再用單段 OCR bbox 覆蓋使用者手拉範圍。

---

## 9. 已知限制與後續可優先優化的方向（Backlog）

- **前端單檔規模**：`app/static/app.js` 目前約 74 KB（純 Vanilla JS 單檔），未來若再大幅擴充功能，可考慮拆成 ES Modules（`<script type="module">`，仍維持免 npm 編譯特性）。
- **文字框可微調大小／拖曳位置**：目前可拉框新增與點選編輯屬性，但尚未支援直接在畫布上用 8 個控制點拖拉微調現有文字框的 `bbox_1000`（若老師需要微調對齊會很實用）。
- **Undo / Redo（復原／重做）**：目前編輯文字或「全部取消」後直接同步至後端 `PUT /api/slides/{page}`，可考慮在前端加一層輕量操作歷史堆疊（`Ctrl+Z`）。
- **舊 `workspace/` 歷史專案清理**：`workspace/pages/` 與 `workspace/out/` 會隨每次上傳累積檔案，未來可於左上角加「歷史專案切換 / 清理舊專案」功能。
- **`.pptx` 上傳渲染品質**：在沒安裝 Microsoft PowerPoint 或 LibreOffice 的電腦上，`.pptx` 會退回純 Python `python-pptx`＋Pillow 簡化渲染；有安裝 PowerPoint（COM）或 LibreOffice 時會優先轉高保真 PDF。

---

## 10. 給使用者的交接小技巧（第一次交給 Claude 時怎麼說）

把這個資料夾在 **Claude Code** 開啟時，Claude Code 會自動讀取 `CLAUDE.md`。若使用其他 Claude 介面或想讓 Claude 快速進入狀況，可直接貼上這段開場提示詞：

> 「請先完整閱讀專案根目錄的 `CLAUDE.md`、`HANDOVER_FOR_CLAUDE.md` 與 `NANO_BANANA_3_API_GUIDE.md`，遵守裡面的所有環境與 API 鐵律（特別是禁止在 G:\ 建 venv、禁止直接呼叫 `cv2.imread/imwrite`、以及 Nano Banana 3.0 禁用參數規則）。讀完後先用本機 venv 跑一次 `pytest -v` 確認 19 項測試通過，再聽我說明下一個要調整的需求。」
