<div align="center">

<img src="docs/icon.png" width="96" alt="圖文拆剪師圖示" />

# 圖文拆剪師：簡報 × PDF 秒改工坊

**專為台灣老師設計的免費備課工具：把簡報拆成可做動畫的獨立圖層，也能精準修改掃描 PDF 上的文字。**

[![下載最新版](https://img.shields.io/github/v/release/linyuchi58/notebooklm-ppt-magic?label=%E4%B8%8B%E8%BC%89%E6%9C%80%E6%96%B0%E7%89%88&style=for-the-badge&color=4f46e5)](https://github.com/linyuchi58/notebooklm-ppt-magic/releases/latest)
&nbsp;
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%2F%2011-0ea5e9?style=for-the-badge&logo=windows)
&nbsp;
![繁體中文](https://img.shields.io/badge/%E4%BB%8B%E9%9D%A2-%E7%B9%81%E9%AB%94%E4%B8%AD%E6%96%87-10b981?style=for-the-badge)

**[⬇ 下載安裝檔](https://github.com/linyuchi58/notebooklm-ppt-magic/releases/latest/download/SlideCutStudio-Setup.exe)**　·　[免安裝版 ZIP](https://github.com/linyuchi58/notebooklm-ppt-magic/releases/latest/download/SlideCutStudio-Portable.zip)　·　[所有版本](https://github.com/linyuchi58/notebooklm-ppt-magic/releases)

</div>

![圖文拆剪師操作畫面](docs/screenshot.png)

---

## 這是什麼？

老師常遇到兩種麻煩：

1. **NotebookLM 或別人做好的簡報是「一整張圖」**，想讓太陽、葉子這些插圖在 PowerPoint 裡一個一個飛進來，卻拆不開。
2. **拿到的是掃描 PDF 或考卷圖片**，只想改幾個字、刪一行說明，卻沒有原始 Word 檔可以改。

圖文拆剪師就是為這兩件事做的。它在您自己的電腦上執行，打開後是熟悉的網頁介面，全程繁體中文。

## 主要功能

### 🎬 簡報拆圖層，直接做動畫
- 上傳 **PDF、PPTX 或單張圖片**，一鍵掃描出頁面上的文字區與插圖。
- 拆出 **乾淨的底圖** 加上 **一個個真透明的插圖物件**，每個物件都能取中文名稱，還會自動轉出彩色 **SVG 向量檔**。
- 在畫布上直接拖曳物件，試試動畫手感。
- 匯出 **分層 PowerPoint（.pptx）**：底圖、透明物件、可編輯文字方塊各自獨立，打開就能在 PowerPoint 加動畫。

### ✏️ 掃描 PDF 精準改字
- 在想改的地方拉一個框，程式會 **自動辨識原本的文字、字級、顏色**，並分辨是 **標楷體還是微軟正黑體**。
- 一個框裡如果有不同格式的好幾行，會自動拆成多個文字框。
- 每個框可以選三種改法，同一頁可以混著用：
  - **📝 疊加可編輯字**：擦掉原字，換成可再修改的新字。
  - **🎨 Gemini 無縫改字**：交給 Gemini 照原本的字型、筆觸和紙張質感重畫，適合藝術字或特殊字體。
  - **🧹 刪字留白**：只把字擦掉，補回原本的紙色。
- 修改表格裡的字時，會自動避開表格框線，不會把格線擦掉。
- 匯出 **修改後的 PDF**（維持原本 A4 或 16:9 尺寸）或 **高解析合併圖片**。

### 🤝 兩種使用方式，有沒有金鑰都能用
| | 零 API 網頁協作（免金鑰） | API 全自動 |
| --- | --- | --- |
| 需要什麼 | 不需要任何帳號金鑰 | 自己的 Gemini API 金鑰 |
| 怎麼運作 | 程式產生好提示詞與標註圖，您貼到 Gemini 網頁版，再把產出的圖拖回來，程式自動對位 | 程式直接呼叫 Gemini 完成拆圖層或改字 |
| 適合 | 偶爾使用、想先免費試試看 | 大量處理、想一鍵完成 |

不論哪一種，文字辨識都優先使用 **Windows 內建的繁體中文 OCR**，離線就能用。

### 🔒 安全、離線、資料留在自己電腦
- 程式只在您的電腦上執行（`http://localhost:8000`），只接受本機網頁連線。
- 檔案與專案都存在您自己的電腦，不會上傳到我們的伺服器（我們也沒有伺服器）。
- 只有在您選擇「API 全自動」時，才會把該頁圖片送給 Google Gemini 處理。金鑰只存在您自己的瀏覽器裡。

---

## 安裝方式

> 系統需求：Windows 10 或 11（64 位元）。不需要安裝 Python，也不需要系統管理員權限。

1. 下載 **[SlideCutStudio-Setup.exe](https://github.com/linyuchi58/notebooklm-ppt-magic/releases/latest/download/SlideCutStudio-Setup.exe)**（約 150 MB）。
2. 雙擊安裝。若出現「Windows 已保護您的電腦」，請按 **「其他資訊」→「仍要執行」**（這是因為安裝檔尚未購買程式碼簽章，不是病毒警告）。
3. 從桌面或開始功能表點 **「圖文拆剪師」**。會出現一個黑色視窗，並自動打開瀏覽器。
4. 使用期間請保持黑色視窗開啟；用完直接關掉它即可。

不想安裝的話，也可以下載 **[免安裝版 ZIP](https://github.com/linyuchi58/notebooklm-ppt-magic/releases/latest/download/SlideCutStudio-Portable.zip)**，解壓縮後雙擊 `SlideCutStudio.exe`。

**資料存放位置**：`%LOCALAPPDATA%\SlideCutStudio\workspace`（開始功能表有「開啟工作資料夾」捷徑）。解除安裝時不會刪除您的資料。

## 五分鐘上手

1. 打開後先按左上角 **「範例 1：光合作用 16:9 簡報」** 或 **「範例 2：A4 掃描考卷」**，不用準備檔案就能試。
2. 按 **「AI 智慧掃描本頁區塊」**，畫面上會框出文字區與插圖。
3. **想改字**：點「手動框選改字」，拉框後在右側輸入新文字，選擇改字模式。
4. **想拆插圖**：切到右側「拆解執行與回傳」，照提示把圖片和提示詞交給 Gemini，再把產出的圖片一次全部拖回來。
5. 右上角 **「下載 .pptx」** 或 **「匯出 PDF／圖片／素材」** 取得成果。

小技巧：選取框後按 **Delete** 可刪除，按 **Esc** 取消選取。

## 常見問題

**Q：一定要有 Gemini API 金鑰嗎？**
不用。「零 API 網頁協作」模式完全免金鑰，只要有 Google 帳號能用 Gemini 網頁版即可。

**Q：支援哪些檔案？**
PDF（NotebookLM 簡報、A4 直式或橫式文件）、PowerPoint（.pptx / .ppt），以及 PNG、JPG、WebP、BMP 圖片。

**Q：瀏覽器沒有自動打開怎麼辦？**
請自己打開瀏覽器，輸入 `http://localhost:8000`。若 8000 埠被其他程式佔用，黑色視窗會顯示改用的網址。

**Q：可以轉成 Word 嗎？**
目前不提供。這個工具專注在「少量精準改字」，複雜表格轉 Word 的版面還原效果不穩定，所以沒有放進來。

---

## 給開發者

本專案使用 Python（FastAPI）後端加上免編譯的原生 HTML / CSS / JavaScript 前端。

```powershell
# 從原始碼啟動（會在 %LOCALAPPDATA% 自動建立 Python 虛擬環境）
.\啟動圖文拆剪師.bat

# 執行自動化測試
& "$env:LOCALAPPDATA\nb_ppt_magic_venvs\all_in_one\Scripts\python.exe" -m pytest -v

# 製作安裝檔（需要 Inno Setup 6，輸出到 %LOCALAPPDATA%\nb_ppt_magic_build\release）
powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1
```

- 版本號定義在 `app/__init__.py`。
- 環境變數 `NBPPT_DATA_DIR` 可指定工作資料夾位置；`NBPPT_ALLOWED_HOSTS` 可加入允許連線的主機名稱（預設只接受本機）。
- 架構與維護細節請見 [`HANDOVER_FOR_CLAUDE.md`](HANDOVER_FOR_CLAUDE.md) 與 [`CLAUDE.md`](CLAUDE.md)。

## 意見回饋

使用上有問題或建議，歡迎到 [Issues](https://github.com/linyuchi58/notebooklm-ppt-magic/issues) 留言。

<div align="center"><sub>Made for 台灣的老師們 ❤</sub></div>
