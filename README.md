# 圖文拆剪師：簡報 × PDF 秒改工坊

專為台灣老師設計的 All-in-One 繁體中文備課工作台：**簡報圖文物件一鍵拆剪做動畫 ＋ 掃描 PDF／圖片少量精準改字 ＋ 匯出 PPTX／PDF／合併圖片**。

---

## 下載與安裝（一般使用者）

1. 到本 repo 的 **Releases** 頁面下載最新版 `SlideCutStudio-Setup-x.y.z.exe`。
2. 雙擊安裝（**不需要系統管理員權限、不需要另外安裝 Python**）。
   - Windows SmartScreen 若顯示「Windows 已保護您的電腦」，請按「其他資訊」→「仍要執行」（安裝檔尚未做程式碼簽章）。
3. 從桌面或開始功能表點「圖文拆剪師」，會開啟一個黑色視窗並自動開啟瀏覽器 `http://localhost:8000`。
   - 使用期間請保持黑色視窗開啟；要結束程式時直接關閉它。
4. 專案資料存放在 `%LOCALAPPDATA%\SlideCutStudio\workspace`（開始功能表有「開啟工作資料夾」捷徑）。解除安裝時不會刪除這些資料。

另提供免安裝版 `SlideCutStudio-Portable-x.y.z.zip`：解壓縮後雙擊 `SlideCutStudio.exe` 即可。

系統需求：Windows 10 / 11（64 位元）。微軟正黑體、標楷體使用 Windows 內建字型；離線 OCR 使用 Windows 內建繁體中文 OCR（需已安裝「中文（台灣）」語言的 OCR 功能，Windows 繁中版預設即有）。

---

## 核心特色

1. **多格式上傳與動態版面支援（16:9 簡報 ＋ A4 直／橫式文件 ＋ 單張圖片）**
   - 支援上傳 **`.pdf`**（NotebookLM 簡報、A4 直式考卷、A4 橫式學習單）、**`.pptx` / `.ppt`**，以及 **單張圖片（`.png` / `.jpg` / `.webp` / `.bmp`）**。
   - 內建兩套現場展示範例：**「光合作用 16:9 簡報（3 頁）」** 與 **「A4 掃描考卷（標楷體＋微軟正黑體＋格線表格）」**。
2. **智慧文字辨識、字體自動偵測（標楷體／微軟正黑體）與多格式自動分列**
   - 手動框選改字時，優先讀取 PDF 原生文字層；掃描圖片則用 Windows 內建 `zh-Hant-TW` OCR（RapidOCR 補救），API 模式使用 `gemini-3.8-flash`。
   - 單一框內若同時包含不同字體、字級或顏色的「列」，系統會**自動分割為多個獨立文字框**。
3. **單頁三種改字模式混搭**：📝 疊加可編輯字（`overlay`）、🎨 Gemini 無縫改字（`gemini_render`）、🧹 刪字變空白（`erase_only`）。
4. **Nano Banana 3.0 一次多圖層拆剪、真透明救援與彩色 SVG**
   - 「一段提示詞，一次產出全部圖層」，並支援**一次全選多張未改名圖片拖曳回傳**或放入 `workspace/watch_in` 自動收件；後端自動分辨底圖、空間／色彩配對、濾除雜點、救援白底／假棋盤格為真透明 PNG、緊密裁切並轉出彩色 `.svg`。
5. **匯出**：📊 原生分層 `.pptx`、📄 無縫修改後 `.pdf`（保留 A4／16:9 實體尺寸）、🖼️ 合併高解析 `.png`、🗂️ PNG+SVG 素材包 ZIP。

### 操作小技巧
- 選取文字框或物件後按 **Delete** 可移除，**Esc** 取消選取／離開框選工具。
- 「零 API 網頁協作」模式完全免金鑰；「API 全自動」模式的 Gemini 金鑰只存在您自己瀏覽器的 localStorage。

---

## 開發者：從原始碼執行

1. 安裝 Python 3.10 以上（建議 3.11）。
2. 雙擊 **`啟動圖文拆剪師.bat`**（或執行 `python start_app.py`）。程式會在本機 `%LOCALAPPDATA%\nb_ppt_magic_venvs\all_in_one` 建立虛擬環境（**不在專案資料夾內建 `.venv`**，避免 Google Drive 同步鎖定），啟動 `http://localhost:8000` 並開啟瀏覽器。

### 執行自動化測試

```powershell
& "$env:LOCALAPPDATA\nb_ppt_magic_venvs\all_in_one\Scripts\python.exe" -m pytest -v
```

### 製作安裝檔

需要 [Inno Setup 6](https://jrsoftware.org/isinfo.php)。建置輸出一律放在 `%LOCALAPPDATA%\nb_ppt_magic_build`（不寫入專案資料夾）：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1
```

產出 `release\SlideCutStudio-Setup-x.y.z.exe` 與 `release\SlideCutStudio-Portable-x.y.z.zip`。版本號定義於 `app/__init__.py` 的 `__version__`。

### 環境變數
- `NBPPT_DATA_DIR`：工作資料夾根目錄（安裝版預設 `%LOCALAPPDATA%\SlideCutStudio`；原始碼版預設專案資料夾）。
- `NBPPT_ALLOWED_HOSTS`：若要讓區網其他電腦連線，可加入允許的主機名稱（逗號分隔）。預設只接受本機連線。
