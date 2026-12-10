# CLAUDE.md — 圖文拆剪師：簡報 × PDF 秒改工坊（Claude 維護指南）

> 完整深度架構、API 清單、演算法細節與踩坑紀錄請詳閱同目錄下的 **`HANDOVER_FOR_CLAUDE.md`**。
> Gemini API 呼叫規範請務必遵守同目錄下的 **`NANO_BANANA_3_API_GUIDE.md`**。

## 1. 專案簡介與最新產品定位
- **軟體名稱**：圖文拆剪師：簡報 × PDF 秒改工坊
- **技術架構**：單一 FastAPI 後端（`http://localhost:8000`）＋ 零 npm 編譯原生 HTML/CSS/JS 三欄式互動畫布（`app/static/`）。
- **目標對象**：台灣教師（繁體中文介面、微軟正黑體 `Microsoft JhengHei` 預設、標楷體 `DFKai-SB` 支援）。
- **核心使用場景（重要！）**：
  1. **NotebookLM / 簡報（PDF / PPTX / 圖片）物件拆剪與動畫製作**：一鍵或零 API 協作拆出乾淨底圖與獨立透明物件（含 SVG 向量與中文命名），匯出原生分層 `.pptx`。
  2. **PDF / 掃描文件的「少量精準改字」與「特殊圖片化字體修改」**：支援單頁內三種模式混搭（軟體疊加可編輯字 `overlay`、Gemini 無縫融合改字 `gemini_render`、純刪字變空白 `erase_only`），匯出修改後 `.pdf`、合併 `.png` 或 `.pptx`。
  3. **刻意停用的功能範圍**：使用者已明確放棄「複雜合併儲存格掃描 PDF 轉高保真 Word (`.docx`)」功能。前端匯出選單已刻意移除 `.docx` 按鈕（後端 `docx_engine.py` 與既有測試保留不動即可），**請勿再花時間優化或重新把 Word 匯出加回前端 UI**。

---

## 2. 絕對不可違反的 6 大鐵律

1. **嚴禁在 `G:\` 內建立 `.venv` 或 `node_modules`**：
   - 本專案位於 Google 雲端硬碟同步目錄（`G:\我的雲端硬碟\__可離線編輯\AI\Antigravity\notebooklm_ppt_magic`），放上萬個小檔會觸發 Google Drive 鎖死與 `WinError 32`。
   - Python 虛擬環境一律位於本機硬碟：`%LOCALAPPDATA%\nb_ppt_magic_venvs\all_in_one`。
2. **100% 支援 Windows 繁體中文路徑**：
   - **嚴禁**對中文路徑直接呼叫 `cv2.imread()` 或 `cv2.imwrite()`（OpenCV Windows ANSI fopen 會失敗）。
   - 一律透過 `app/engines/image_io.py`（`pathlib.Path`、Pillow、`PyMuPDF`、`np.fromfile` + `cv2.imdecode` / `cv2.imencode` + `Path.write_bytes`），所有文字/JSON/SVG 讀寫強制指定 `encoding="utf-8"`。
3. **嚴格遵守 Nano Banana 3.0 API 規範（`NANO_BANANA_3_API_GUIDE.md`）**：
   - 模型 ID：生圖/去背/多圖層用 `gemini-nano-banana-3`，版面 OCR 分析用 `gemini-3.8-flash`（絕不退回舊版模型）。
   - `genai.Client` 必須帶 `http_options={"api_version": "v1beta", "timeout": 360_000}`。
   - **嚴禁傳入** `temperature`、`top_p`、`top_k`、`seed`、`logprobs`、`response_logprobs` 給 `gemini-nano-banana-3`（會觸發 HTTP 400）。
4. **Windows `.bat` 啟動檔規範**：
   - `啟動圖文拆剪師.bat` 檔名可為中文，但**檔案內容必須為純 ASCII + Windows CRLF (`\r\n`)**，且 `title` 等指令中禁止出現未跳脫的 `&`（否則 `cmd.exe` 會視為指令分隔符閃退）。
5. **Windows 本機 Proxy 陷阱**：
   - 本機對 `127.0.0.1:8000` 做健康檢查時不可用預設 `urllib.request.urlopen()`（系統 Proxy 會回傳 HTTP 400），必須使用 `urllib.request.build_opener(urllib.request.ProxyHandler({}))`。
6. **嚴防輸出雙層重疊文字 / 未處理誤輸出**：
   - 在 `pptx_engine.py` 與 `compose_engine.py` 中：
     - `edit_mode == "gemini_render"` 且已有 `clean_bg_img` 時，**絕不可**再疊加可編輯文字框。
     - 掃描頁面在沒有 `clean_bg_img` 的情況下，未改動文字的項目（`new_text == old_text` 且非 `erase_only`）**絕不可**輸出額外文字框，避免原圖與新字重疊。
     - 上傳 Gemini 改字回傳圖時（`target_type="gemini_edited_page"`），後端會自動將該頁文字修改標記為 `gemini_render` 以避免重疊。

---

## 3. 常用指令（PowerShell）

```powershell
# 1. 啟動伺服器（自動檢查/建立本機 venv 並開啟 http://localhost:8000）
.\啟動圖文拆剪師.bat

# 僅背景啟動不自動開瀏覽器
.\啟動圖文拆剪師.bat --no-browser

# 2. 執行全部自動化測試（23 項 pytest）
& "$env:LOCALAPPDATA\nb_ppt_magic_venvs\all_in_one\Scripts\python.exe" -m pytest -v

# 2b. 製作 Windows 安裝檔（PyInstaller + Inno Setup；輸出到 %LOCALAPPDATA%\nb_ppt_magic_build\release）
powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1

# 3. 安裝新 Python 套件至本機 venv（若伺服器運行中鎖定 cv2.pyd，可加 --no-deps 避免衝突）
& "$env:LOCALAPPDATA\nb_ppt_magic_venvs\all_in_one\Scripts\pip.exe" install <package>
```

---

## 4. 專案檔案地圖

- `start_app.py` / `啟動圖文拆剪師.bat`：跨電腦自動建 venv 與一鍵啟動器。
- `app/main.py`：FastAPI 進入點（25 個路由 + 靜態檔掛載）。
- `app/models.py`：Pydantic Schema（相容 `shared_schema.json`）。
- `app/storage.py`：專案狀態持久化（`workspace/project.json`）、多圖一次回傳自動配對（`ingest_layers_batch`）、`workspace/watch_in` 資料夾監聽收件。
- `app/engines/`：
  - `image_io.py`：中文路徑安全讀寫工具（所有引擎共用的 I/O 層）。
  - `pdf_engine.py`：PDF / PPTX / 單圖拆頁（2560px 長邊）＋ 兩套內建 Demo 產生器。
  - `ocr_engine.py`：四層混合 OCR（PDF 原生文字 → Gemini 3.8 Flash → WinRT `zh-Hant-TW` + RapidOCR 補救）＋ 標楷/正黑筆觸分類 ＋ 多格式自動分列。
  - `mask_engine.py`：無損 0/255 黑白硬遮罩、空心側邊標籤標註圖、本地去字補底備援。
  - `alpha_engine.py`：真透明檢查、白底/棋盤格假透明救援（`(p10+p90)/2`）、角落雜點過濾、緊密裁切與 `bbox_1000` 反算。
  - `svg_engine.py`：`vtracer` 1.0 (`convert_bytes`) 彩色向量化 ＋ OpenCV 輪廓備援。
  - `gemini_engine.py`：Nano Banana 3.0 API 執行器（Mode A）與零 API 純淨中文提示詞產生器（Mode B）。
  - `pptx_engine.py`：原生分層 PPTX 組裝（含 `<a:ea>` 東亞字型）＋ `PNG+SVG` ZIP 打包。
  - `compose_engine.py`：修改後無縫融合 PDF 與合併高解析 PNG 匯出（含表格黑線保護 `_shrink_inside_table_lines`）。
  - `docx_engine.py`：遺留後端 Word 匯出引擎（UI 已停用，僅保留相容性）。
- `app/static/`：`index.html`、`styles.css`、`app.js`（零編譯前端、經典 Windows 48 色調色盤與吸管取色）。
- `tests/`：`test_pipeline.py`、`test_nano_banana_3_multilayer_sim.py`、`test_a4_multiformat_docx.py`、`test_release_hardening.py`（本機限定 CORS/Host、workspace 路徑限制、底圖尺寸正規化、頁面比例）。
- `packaging/`：`desktop_launcher.py`（安裝版進入點，資料放 `%LOCALAPPDATA%\SlideCutStudio`）、`slidecut.spec`、`installer.iss`（UTF-8 BOM）、`build_release.ps1`。版本號唯一來源：`app/__init__.py` 的 `__version__`。
- Git：`.git` 是指向 `%LOCALAPPDATA%\nb_ppt_magic_git` 的指標檔（separate-git-dir，避免 Google Drive 同步大量小檔）。GitHub repo：`linyuchi58/notebooklm-ppt-magic`（私有）。

## 5. 安全性規則（v1.0.0 起）
- CORS 只允許 `localhost` / `127.0.0.1` 來源，並以 `TrustedHostMiddleware` 擋 DNS rebinding；請勿改回 `allow_origins=["*"]`。
- `PUT /api/slides/{page}` 會強制保留伺服器端的 `original_img` 與頁面尺寸，其他圖檔路徑必須位於 `workspace/` 內；物件 id 會被清理後才拿來組檔名。
- 回傳的乾淨底圖（`ingest_clean_bg`）一律縮放成該頁原始像素尺寸；Nano Banana 3 的 `aspect_ratio` 依頁面比例自動挑選（`closest_aspect_ratio`）。
