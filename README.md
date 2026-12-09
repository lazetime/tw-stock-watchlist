# 台股盤後雙軌觀察股量化籌碼系統（Python 重構版）

完全取代舊版 Google Apps Script (`script.gas`) 與 Google 試算表的本機盤後量化系統。無 6 分鐘執行逾時限制，內建 SQLite 逐日法人快取、上櫃本益比雙源修補、Gemini 多模型備援、Gmail 完整 HTML 報告、LINE 單則精華摘要與互動式網頁後台。

---

## 1. 環境設定

複製環境變數範本並填入你的金鑰：

```bash
cp .env.example .env
```

編輯 `.env`：
- `GEMINI_API_KEY`：你的 Gemini API 金鑰（主力模型預設 `gemini-4-hydrogen,gemini-3.8-flash`，失敗時自動偵測帳號可用模型備援）
- `GMAIL_SENDER` / `GMAIL_RECIPIENT`：你的 Gmail 信箱（收件人支援逗號分隔多位）
- `GMAIL_APP_PASSWORD`：Google 帳戶「安全性 → 兩步驟驗證 → 應用程式密碼」產生的 16 碼密碼
- `LINE_CHANNEL_ACCESS_TOKEN` / `LINE_USER_ID`：LINE Messaging API 憑證

---

## 2. 啟動網頁後台

```bash
.venv/bin/python -m app.cli serve
```

開啟瀏覽器前往 [http://127.0.0.1:8000](http://127.0.0.1:8000)，即可使用 5 大分頁：
- **總覽與報告**：檢視今日盤勢 KPI、完整 HTML 報告、可排序篩選的 16 檔總表，以及一鍵執行／指定日期補跑／僅重跑 AI／重送通知／補齊融資
- **歷史報告**：瀏覽所有歷史執行紀錄、模型、耗時與推播狀態
- **大盤籌碼**：加權指數 vs. 融資維持率走勢圖、三大法人柱狀圖、**校正融資維持率基準值**、以及**從舊 Google 試算表匯入「大盤盤後籌碼」CSV**
- **重大訊息**：依日期、僅看觀察股、事件標籤與關鍵字篩選重訊
- **名單與設定**：管理核心觀察股名單、調整海選門檻與 Gmail/LINE 開關、測試通知通道與查看排程狀態

---

## 3. 常用 CLI 指令

```bash
# 測試 Gmail 與 LINE 通道連線
.venv/bin/python -m app.cli test-notify

# 手動執行今日盤後完整管線（含 Gmail + LINE 推播）
.venv/bin/python -m app.cli run-postmarket

# 補跑指定歷史日期（預設不推播 Gmail/LINE，加上 --notify 才會寄送）
.venv/bin/python -m app.cli run-postmarket --date 20261204
.venv/bin/python -m app.cli run-postmarket --date 20261204 --notify

# 僅重跑 AI 分析（沿用已存 JSON，不重新抓交易所資料）
.venv/bin/python -m app.cli retry-ai 1

# 僅重送既有報告的 Gmail / LINE
.venv/bin/python -m app.cli retry-notify 1

# 執行晚間融資補齊
.venv/bin/python -m app.cli run-margin
```

---

## 4. 安裝 macOS 自動排程 (`launchd`)

安裝週一至週五 **17:00**（含 **17:30** 冪等自動補救）盤後主管線與 **21:00** 融資補齊排程：

```bash
# 僅安裝每日盤後與融資排程
.venv/bin/python -m app.cli schedule install

# 若希望開機登入自動常駐啟動網頁後台，加上 --with-web
.venv/bin/python -m app.cli schedule install --with-web

# 查看排程狀態 / 移除排程
.venv/bin/python -m app.cli schedule status
.venv/bin/python -m app.cli schedule uninstall
```

---

## 5. 執行自動化測試

```bash
.venv/bin/pytest -v
```
