# 台股盤後雙軌量化分析系統 — 重構設計規格書

- **日期**：2026-12-09
- **狀態**：已核准（Approved）
- **參考來源**：舊版 Google Apps Script（`script.gas`）與盤後報告範例 PDF（`2026-12-04`）

---

## 1. 背景與重構動機（Intent & Why）

使用者原本透過 Google Apps Script（`script.gas`，約 2,725 行）搭配 Google 試算表運作一套台股上市／上櫃盤後雙軌量化籌碼分析系統。該系統雖已具備完整分析與推播能力，但在實際運作上頻繁遭遇 **Google Apps Script 執行時間逾時**問題：

1. **GAS 硬性執行上限（6 分鐘）與單一 HTTP 請求上限（60 秒）**：階段一需重複抓全市場檔案、一次拉取近 12 天（約 18 份）全市場法人表、發起 32 個 Yahoo Finance 請求，並將全市場重訊整批寫入試算表；階段二呼叫 Gemini 生成 6,500 tokens 報告加上 503/429 重試，皆極易觸發逾時中斷。
2. **既有資料源缺口**：從舊版報告可見，所有上櫃觀察股（如 3105、8299、3081、6683）本益比均顯示 `[數據未提供]`，源於上櫃 `peQry` 端點回傳格式或參數未相容。
3. **維護與操作體驗受限**：原先仰賴 Google 試算表的五個分頁管理名單與保存紀錄，且為了規避逾時被迫把盤後流程拆成 17:00 與 18:00 兩段排程。

本次重構目標是**完全脫離 Google Apps Script 與 Google 試算表**，改建為一套**本機執行、無逾時限制、具設定檔／SQLite 資料庫／互動網頁介面**的穩定系統，確保每個交易日都能正常無誤地產出相同品質的量化報告，並透過 **Gmail 完整 HTML** 與 **LINE 單則精華摘要**準時送達。

---

## 2. 目標、非目標與反目標

### 目標（Goals）
- **零逾時、高穩定度管線**：消除 6 分鐘硬上限；透過本機 SQLite 快取歷史每日法人資料，日常執行僅需抓取「當日」檔案，整套抓數＋AI 分析＋推播在溫快取下於 **1～2 分鐘內**完成，並支援各階段斷點重試（抓數失敗不重寫舊資料、AI 或通知失敗可直接重跑該階段）。
- **核心量化邏輯與報告格式完整對齊舊版**：
  - 雙軌觀察名單：核心觀察股（預設 8 檔，可於網頁自由增減）＋全市場海選前 8 強（篩選條件：4 位數普通股、成交量 ≥ 500 張、當日投信買超佔成交量 > 8%，排除核心觀察股，依當日投信買超張數由高到低取前 8 名）。
  - 大盤盤後籌碼：加權指數、漲跌、成交金額、上市／上櫃三大法人買賣超與近 5 日連買賣天數／累計金額、上市融資餘額與增減、大盤融資維持率推算（含 21:00 融資補齊與前日緩衝沿用）。
  - 個股深度指標：實收資本額與發行張數（支援手動覆寫）、標準化中文產業別（代碼 01～38 對照）、本益比／股價淨值比／殖利率與全市場同產業平均本益比合理性評估（**修補上櫃 PE 缺漏**）、20MA 與正負乖離率、投信連買賣天數（受益於本機歷史快取，不再受限於舊版 8 天上限）、佔成交量比、5 日投本比、外資動向、當日重大訊息掃描與事件標籤分類。
  - Gemini 量化評比報告：保留原系統提示詞、四大評分維度（建倉週期純度 35%、控盤度與投本比 30%、均線位階與估值安全度 20%、土洋共振與重訊檢核 15%）、S/A/B/C 評級、四段固定繁體中文版面與多模型自動備援機制。
- **雙通道推播**：
  - **Gmail**：完整 HTML 盤後報告（沿用原郵件視覺樣式與主旨格式 `📊 [台股盤後] YYYY-MM-DD 🏆首選：... (共N檔評比)`）。
  - **LINE**：單則精華摘要（保留省額度設計：盤勢定調＋首選冠軍＋評比前 5 強折疊卡片＋當日觀察股重訊掃描，控制在 4,500 字內，每日僅耗 1 則 Push 額度）。
- **獨立網頁後台＋資料庫＋設定檔**：完整取代原試算表五個分頁（`Control`、`大盤盤後籌碼`、`每日重大訊息`、`AI 專用多檔 JSON 輸出`、`Report`），提供設定管理、互動圖表、報告查閱與一鍵補跑。
- **本機自動排程**：透過 macOS `launchd` 於每個交易日 17:00（盤後完整管線）與 21:00（融資補齊）自動執行，週末與國定假日自動靜默略過。

### 非目標（Non-Goals）
- **移除 Google 試算表／GAS 整合**（不再讀寫 Google Sheet）。
- **移除 Telegram 推播整合**。
- **移除盤中（09:00～13:30 每 15 分鐘）重訊 LINE 預警**。
- **不做多使用者權限系統或自動下單串接**（定位為單人本機使用，預設僅監聽 `127.0.0.1`）。

### 反目標（Anti-Goals — 即使程式能跑也視為失敗的情況）
- **資料缺失卻靜默捏造**：任何外部 API 查無資料時，必須明確標記 `[數據未提供]` 並在執行紀錄顯示警告，嚴禁補 0 冒充真實數據餵給 Gemini。
- **單一非關鍵抓數異常導致整份報告崩潰**：例如單一檔個股 Yahoo 報價逾時，應在重試後以 `[數據未提供]` 降級處理，而非中斷其餘 15 檔報告產出。
- **每日重複下載 12 天全市場法人檔**：未落實本機 SQLite 快取會拖慢速度並提高被證交所／櫃買中心限流封鎖的風險。
- **LINE 推播爆額度或超長失敗**：每日盤後摘要必須維持單則訊息，且安全截斷在 4,500 字元內。

---

## 3. 系統限制（Constraints）

- **執行環境**：macOS 本機（Python 3.11+），單機運作，網路僅需對外存取公開行情 API、Gemini API、Gmail SMTP 與 LINE Messaging API。
- **外部 API 友善存取**：TWSE、TPEx、Yahoo Finance 皆有非公開頻率限制，必須設定合理的併發上限（Semaphore）、逾時秒數、User-Agent 與指數退避重試，並快取歷史不可變交易日資料。
- **時區一致性**：所有交易日判斷、民國年換算與排程紀錄一律採用 `Asia/Taipei`（UTC+8）。
- **休市自動判斷**：排程自動執行時，先排除週六／週日，再查詢 TWSE `BFI82U` 驗證當日是否開盤且盤後數據已公布；若為國定假日或尚未公布則記錄 `market_closed` 並靜默結束（手動指定歷史日期補跑時同樣驗證 `BFI82U`）。
- **機密資訊管理**：所有金鑰（`GEMINI_API_KEY`、Gmail SMTP App Password、`LINE_CHANNEL_ACCESS_TOKEN`、`LINE_USER_ID`）一律存放於本機 `.env`（加入 `.gitignore`），絕不寫死於程式碼或提交至版本庫。

---

## 4. 架構方案比較（Approaches）

在確認需求與脫離試算表後，我們評估了三種實作方向：

| 方案 | 做法摘要 | 優點 | 取捨 |
| :--- | :--- | :--- | :--- |
| **方案 A（已選用）**：本機 Python FastAPI + SQLite + 互動網頁後台 + macOS `launchd` | 單一 Python 專案於 Mac 本機運行；FastAPI 提供 API 與網頁後台，SQLite 儲存設定／歷史快取／報告，`launchd` 負責 17:00 與 21:00 排程。 | 零雲端費用、無逾時上限、本機快取速度最快、網頁操作最即時完整，且採標準分層結構，日後可無痛容器化上雲。 | 依賴 Mac 開機連網（休眠時 `launchd` 會於喚醒後自動補跑，但關機期間不會即時推播）。 |
| **方案 B（不選用）**：GitHub Actions 免費雲端排程 + 靜態報告網頁 | Python 管線放 GitHub 私有 Repo，Cron 定時跑完輸出靜態 HTML。 | 零費用、電腦關機也能跑。 | 網頁僅能瀏覽報告，無法直接互動改名單或點按鈕重跑；免費 Cron 高峰期有 5～15 分鐘延遲。 |
| **方案 C（現階段不選用）**：雲端動態主機（FastAPI + Docker 部署至 Cloud Run / Zeabur / NAS） | 與方案 A 相同程式架構，外加登入驗證與雲端託管。 | 電腦關機也能準時跑，手機隨時開網頁改名單。 | 增加雲端維運、帳密安全設定與每月託管費用；可列為方案 A 穩定後的後續演進路線。 |

**選型結論**：採用 **方案 A**，並保留 **Gmail 完整 HTML 報告**與 **LINE 單則精華摘要**。架構上將設定層、資料層與排程入口解耦，未來若需升級為方案 C 上雲時僅需補上 `Dockerfile` 與基本認證層。

---

## 5. 系統架構與核心模組設計

### 5.1 技術棧與目錄結構（Builder 建議配置）

- **後端與管線**：Python 3.11+、`FastAPI`、`Uvicorn`、`httpx`（非同步 HTTP client + 連線池 + 重試）、`pydantic-settings`、`sqlite3`（WAL 模式，輕量無需重量級 ORM 或外部資料庫服務）、`Jinja2`。
- **前端網頁介面**：FastAPI 搭配 `Jinja2` 伺服器端範本 ＋ 現代化精簡 CSS / Vanilla JS（含輕量圖表庫如 Chart.js CDN 或內嵌靜態檔），**零 Node.js 建置流程**，一條指令即可啟動。
- **Gmail 寄信方式**：採用 Python 內建 `smtplib`（SSL/TLS 連線 `smtp.gmail.com:465`）搭配 Google 帳戶「應用程式密碼（App Password）」，免去繁瑣的 Google Cloud OAuth 專案審核與 Token 過期重簽問題。
- **LINE 推播方式**：沿用原 LINE Messaging API `POST https://api.line.me/v2/bot/message/push`。

```text
台股自選盤後/
├── .env.example                 # 金鑰與環境變數範本
├── config/
│   └── default_config.yaml      # 初始核心觀察股、海選門檻、模型與通知預設值
├── data/
│   └── postmarket.db            # SQLite 資料庫（gitignored）
├── logs/
│   └── postmarket.log           # 輪替執行日誌（gitignored）
├── app/
│   ├── main.py                  # FastAPI 應用程式入口（網頁 + REST API）
│   ├── cli.py                   # CLI 入口（run-postmarket / run-margin / serve / test-notify / schedule）
│   ├── config.py                # .env 與設定讀取
│   ├── db.py                    # SQLite 連線、Schema 初始化與資料存取層
│   ├── constants.py             # TAIWAN_INDUSTRY_CODE_MAP、重訊標籤正則、Prompt 範本
│   ├── fetchers/
│   │   ├── http_client.py       # 共用 httpx AsyncClient（Semaphore、Timeout、指數退避重試）
│   │   ├── market.py            # TWSE BFI82U / FMTQIK / MI_MARGN、TPEx 3itrdsum
│   │   ├── screener.py          # TWSE MI_INDEX / T86、TPEx otc / dailyTrade 與海選邏輯
│   │   ├── fundamentals.py      # 上市櫃股本產業別、TWSE BWIBBU_d、TPEx 本益比（含修補備援）
│   │   ├── mops.py              # 上市櫃每日重大訊息抓取與標籤分類
│   │   └── yahoo.py             # Yahoo Finance 45 天歷史收盤與 20MA / 乖離計算
│   ├── services/
│   │   ├── chip_metrics.py      # 歷史法人快取查詢、投信連買天數、投本比、大盤 5 日趨勢
│   │   ├── valuation.py         # 同產業平均 PE 與個股估值合理性評估
│   │   ├── gemini.py            # Gemini API 呼叫、動態模型偵測與備援重試
│   │   ├── report_renderer.py   # 冠軍擷取、Markdown -> Gmail HTML、Markdown -> LINE 精華摘要
│   │   ├── notifier.py          # Gmail SMTP 寄信 + LINE Push 推播 + 通道測試
│   │   └── pipeline.py          # 盤後完整管線（含斷點重跑）與 21:00 融資補齊管線
│   ├── web/
│   │   ├── routes.py            # 頁面與 API 路由
│   │   ├── templates/           # Jinja2 頁面範本
│   │   └── static/              # CSS / JS 靜態資源
│   └── scheduler/
│       └── launchd.py           # macOS LaunchAgent plist 產生、安裝、卸載與狀態檢查
└── tests/                       # 單元與管線整合測試（Mock 外部 API）
```

---

### 5.2 設定檔與金鑰設計

#### 1. `.env`（本機機密設定）
- `GEMINI_API_KEY`：Gemini API 金鑰
- `GEMINI_PRIMARY_MODELS`：預設 `gemini-4-hydrogen,gemini-3.8-flash`（支援自動探索帳號可用模型作為備援）
- `GMAIL_SENDER`：寄件人 Gmail（例：`yourname@gmail.com`）
- `GMAIL_APP_PASSWORD`：Google 應用程式密碼（16 碼）
- `GMAIL_RECIPIENT`：收件人信箱（預設同 `GMAIL_SENDER`，支援逗號分隔多位收件人）
- `LINE_CHANNEL_ACCESS_TOKEN`：LINE Messaging API Channel Access Token
- `LINE_USER_ID`：接收推播的 LINE User ID
- `APP_HOST`：預設 `127.0.0.1`
- `APP_PORT`：預設 `8000`
- `APP_BASE_URL`：預設 `http://127.0.0.1:8000`（用於 Gmail / LINE 頁尾開啟完整網頁報告連結）
- `DB_PATH`：預設 `data/postmarket.db`

#### 2. `config/default_config.yaml`（首次啟動自動匯入 SQLite，之後可由網頁動態修改）
- **初始核心觀察股**：預填範例報告中的 8 檔核心股（`6271, 2308, 2383, 3583, 8299, 2317, 3081, 6683`），使用者啟動後可隨時於網頁增刪改或匯入。
- **海選規則預設值**：`min_volume_lots: 500`、`min_itc_volume_ratio_pct: 8.0`、`screener_limit: 8`。
- **通知開關預設值**：`enable_gmail: true`、`enable_line: true`。
- **歷史法人快取回溯天數**：`chip_lookback_trading_days: 25`（首次啟動自動補抓最近約 20～25 個交易日，之後每日只需抓當天 1 天）。

---

### 5.3 SQLite 資料庫 Schema 設計

啟用 `PRAGMA journal_mode=WAL;` 與 `PRAGMA foreign_keys=ON;`，確保網頁查詢與背景排程寫入不互相鎖死。

1. **`watchlist_core`**（取代 `Control!B3:C10`）
   - `code TEXT PRIMARY KEY`（4 碼股票代號）
   - `name TEXT`（選填，抓數後自動補齊最新簡稱）
   - `manual_issued_lots INTEGER DEFAULT 0`（>0 時覆寫官方股本張數）
   - `sort_order INTEGER NOT NULL`
   - `enabled INTEGER DEFAULT 1`
   - `updated_at TEXT NOT NULL`

2. **`market_daily_chips`**（取代 `大盤盤後籌碼` 17 欄）
   - `trade_date TEXT PRIMARY KEY`（`YYYY-MM-DD`）
   - `taiex_close REAL`, `taiex_change REAL`, `twse_turnover_yi REAL`
   - `twse_foreign_yi REAL`, `twse_itc_yi REAL`, `twse_dealer_prop_yi REAL`, `twse_dealer_hedge_yi REAL`, `twse_total_yi REAL`
   - `tpex_foreign_yi REAL`, `tpex_itc_yi REAL`, `tpex_dealer_yi REAL`, `tpex_total_yi REAL`
   - `margin_balance_yi REAL`（NULL 表當日尚未公布）
   - `margin_change_yi REAL`
   - `est_margin_ratio_pct REAL`（預估大盤融資維持率 %）
   - `margin_ratio_is_manual INTEGER DEFAULT 0`（標記是否為使用者手動校正之官方基準值）
   - `updated_at TEXT NOT NULL`

3. **`daily_institutional_cache`**（**新增：消除逾時的核心快取表**）
   - `trade_date TEXT NOT NULL`, `market TEXT NOT NULL`（`TWSE` / `TPEx`）, `code TEXT NOT NULL`
   - `foreign_lots INTEGER NOT NULL`, `itc_lots INTEGER NOT NULL`, `dealer_lots INTEGER NOT NULL`
   - `PRIMARY KEY (trade_date, market, code)`
   - 搭配 `market_fetch_calendar (trade_date TEXT, market TEXT, status TEXT ['open'|'closed'], fetched_at TEXT, PRIMARY KEY (trade_date, market))` 記錄哪些日期已抓過或確認休市，避免重複向交易所請求。

4. **`daily_mops_announcements`**（取代 `每日重大訊息`）
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `trade_date TEXT NOT NULL`, `market TEXT NOT NULL`
   - `speak_date TEXT`, `speak_time TEXT`, `code TEXT NOT NULL`, `name TEXT`
   - `is_watched INTEGER DEFAULT 0`, `event_tags TEXT`, `subject TEXT NOT NULL`, `clause TEXT`, `happen_date TEXT`, `description TEXT`
   - 索引：`(trade_date, is_watched)`、`(trade_date, code)`

5. **`daily_screener_results`**（取代 `Control!A11:B18` 並保留歷史）
   - `trade_date TEXT NOT NULL`, `rank INTEGER NOT NULL`
   - `code TEXT NOT NULL`, `name TEXT`, `market TEXT`, `itc_lots INTEGER`, `volume_lots INTEGER`, `ratio_pct REAL`
   - `PRIMARY KEY (trade_date, rank)`

6. **`daily_analysis_runs`**（取代 `AI 專用多檔 JSON 輸出` + `Report` + 執行稽核紀錄）
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `trade_date TEXT NOT NULL`
   - `run_type TEXT NOT NULL`（`postmarket` / `margin_backfill` / `ai_retry` / `notify_retry`）
   - `status TEXT NOT NULL`（`running` / `market_closed` / `fetched` / `ai_done` / `completed` / `failed`）
   - `watchlist_count INTEGER DEFAULT 0`, `champion_stock TEXT`
   - `payload_json TEXT`（傳給 Gemini 的完整結構化 JSON）
   - `report_markdown TEXT`（Gemini 原始 Markdown 報告）
   - `report_html TEXT`（渲染後的 Email/網頁 HTML）
   - `model_used TEXT`（實際成功產出的 Gemini 模型名稱）
   - `gmail_status TEXT`, `line_status TEXT`（`sent` / `skipped` / `failed:...`）
   - `warnings_json TEXT`（非致命警告清單，例如單一 API 降級提示）
   - `error_message TEXT`, `duration_ms INTEGER`, `started_at TEXT NOT NULL`, `finished_at TEXT`

7. **`app_settings`**
   - `key TEXT PRIMARY KEY`, `value_json TEXT NOT NULL`, `updated_at TEXT NOT NULL`

---

### 5.4 資料來源對齊與舊版缺陷修補

| 資料項目 | 資料源端點 | 相較舊版 GAS 的優化與修補 |
| :--- | :--- | :--- |
| 開盤驗證＋上市三大法人 | `TWSE BFI82U` | 合併為**單次呼叫**（舊版在海選與抓數各叫一次）。 |
| 大盤指數與成交量 | `TWSE FMTQIK` | 與上櫃三大法人、融資並行非同步抓取。 |
| 上櫃三大法人合計 | `TPEx 3itrdsum_result.php` | 同步支援 `tables[0].data` 與 `aaData` 結構。 |
| 上市融資餘額與增減 | `TWSE MI_MARGN?selectType=MS` | 保留動態標題比對（`前日餘額`/`今日餘額`）；17:00 未公布時自動沿用最近有效日並於 21:00 補齊；提供網頁校正融資維持率基準值。 |
| 全市場成交量（海選用） | `TWSE MI_INDEX (ALLBUT0999)`、`TPEx afterTrading/otc` | 與當日 T86/dailyTrade 合併在同一次流程中完成。 |
| 個股每日法人買賣超 | `TWSE T86`、`TPEx insti/dailyTrade` | **改為 SQLite 逐日快取**：平日只抓「今天」2 個檔，歷史直接查 DB；首次建庫或有缺日時自動低併發補抓近 25 個交易日，讓「投信連買天數」能準確計算超過 8 天（對應 Prompt 裡的 `>20 日扣分` 規則）。 |
| 上市櫃股本與產業別 | `TWSE t187ap03_L`、`TPEx mopsfin_t187ap03_O` | 保留模糊鍵名匹配與 01～38 產業代碼中文轉換。 |
| 上市櫃每日重大訊息 | `TWSE t187ap04_L`、`TPEx mopsfin_t187ap04_O` | 移除舊版寫死的 `['2451','8299','8091','2308','2383']`，改為嚴格以當日雙軌觀察名單標記 `is_watched`。 |
| **上市櫃本益比 / PB / 殖利率** | 上市：`TWSE BWIBBU_d`<br>上櫃：**修補為雙源備援**：優先 `TPEx OpenAPI tpex_mainboard_peratio_analysis`，備援 `TPEx afterTrading/peQry`（修正日期與欄位解析） | **解決舊版所有上櫃股 PE 均顯示 `[數據未提供]` 的缺陷**；並確保上櫃股同樣計入所屬產業平均 PE 樣本（仍排除虧損與 `PE > 150`）。 |
| 個股收盤價與 20MA 乖離 | Yahoo Finance Chart API（45 天日線） | 透過已取得的公司基本資料／成交量表**先判定 `.TW` 或 `.TWO`**，請求數由 32 次降為 **16 次**（僅查無資料時才嘗試另一後綴），並以 Semaphore 控制併發與自動退避重試。 |

---

### 5.5 管線執行流程與防逾時／斷點恢復機制

#### A. 盤後主流程（預設每日 17:00 自動執行，亦可於網頁指定日期手動觸發）
1. **開盤檢核**：判斷週末（手動指定日期則跳過週末檢查）並呼叫 `BFI82U`；若確認休市或盤後未公布，寫入 `market_closed` 紀錄後靜默結束。
2. **階段 1 — 資料抓取與量化運算（約 10～25 秒）**：
   - 抓取並寫入當日大盤籌碼（`market_daily_chips`）與計算近 5 日大盤趨勢。
   - 執行全市場海選，寫入 `daily_screener_results`（Top 8），合併 `watchlist_core` 組成最終觀察名單（自動去重）。
   - 補齊 `daily_institutional_cache` 缺漏日，計算每檔個股 20MA 乖離、投信連買、佔成交量比、5 日投本比、外資動向、同產業 PE 合理性與當日重訊。
   - 寫入 `daily_analysis_runs`（`status = 'fetched'`, `payload_json`）。
3. **階段 2 — Gemini AI 評比（約 15～45 秒）**：
   - 單次請求逾時設為 **120 秒**（不再受 GAS 60 秒限制）。
   - 模型備援順序：`GEMINI_PRIMARY_MODELS`（`gemini-4-hydrogen` → `gemini-3.8-flash`）→ 呼叫 `/v1beta/models` 動態排序清單；遇到 429 / 503 採指數退避重試。
   - 使用與 `script.gas` 一致的系統提示詞與 4 段版面格式，`temperature = 0.1`、`maxOutputTokens = 6500`。
   - 成功後擷取首選冠軍（三層擷取邏輯與舊版一致）、渲染 Gmail HTML，更新 `daily_analysis_runs`（`status = 'ai_done'`）。
4. **階段 3 — 雙通道推播（約 2～5 秒）**：
   - **Gmail**：寄送完整 HTML 報告（主旨、表格樣式、色彩完全延續舊版風格，頁尾連結改為指向本機網頁報告 URL）。
   - **LINE**：轉換為單則精華摘要（`convertMarkdownToLineDigest` 邏輯：標題＋盤勢定調＋首選冠軍＋評比前 5 強折疊＋觀察股當日重訊掃描，上限 4,500 字元）並以 1 則 Push API 發送。
   - 任一通道失敗僅記錄於 `gmail_status` / `line_status` 而不阻斷另一通道，最後標記 `completed`（若皆成功）或保留可重試狀態。
5. **斷點重跑能力**：網頁與 CLI 皆提供針對既有 `run_id` 的「僅重跑 AI 報告（沿用已存 `payload_json`）」與「僅重送 Gmail／LINE 通知」。

#### A-1. 異常分級與無人值守失敗處置（設計預設決策）
- **致命異常（Abort Stage 1，標記 `status='failed'`，不標記 `market_fetch_calendar`、不呼叫 Gemini、不推播）**：在 `BFI82U` 確認為開盤日後，若全市場核心檔案（`TWSE T86`、`TWSE MI_INDEX`、`TPEx dailyTrade`、`TPEx otc`）任一於重試後仍無法取得有效資料，或全部觀察股的 Yahoo 報價皆失敗，則中止流程以避免在半套資料上產出失真排名。
- **可降級異常（寫入 `warnings_json`、欄位標示 `[數據未提供]` 並繼續產出報告）**：單一或少數觀察股 Yahoo 報價逾時、17:00 時 `MI_MARGN` 尚未公布（沿用前日並待 21:00 補齊）、部分個股 PE 缺失、或 MOPS OpenAPI 暫時異常。
- **排程自動補救與異常告警**：除了 `17:00` 主排程，加設一個冪等的 `17:30` 備援檢查排程（若當日已正式完成推播則立即靜默結束；若 `17:00` 因交易所晚公布或瞬斷而失敗，則於 `17:30` 自動補跑一次）。若無人值守排程最終仍失敗，僅透過 **Gmail** 寄送一封簡短異常通知（含失敗階段與錯誤摘要），不消耗 LINE 額度。

#### A-2. 歷史指定日期補跑規則（設計預設決策）
- **歷史重訊處理**：由於 `t187ap04_L` 與 `mopsfin_t187ap04_O` 僅提供最新交易日重訊、不支援查詢過去日期，補跑歷史日期時會先查詢本機 `daily_mops_announcements` 快取；若查無快取，則於 `payload_json` 中將該股 `today_material_info` 明確標註為 `[數據未提供（歷史補跑無當日重訊快取）]` 並附註警告，與「當日有抓數且確實 0 則重訊（`無當日重大訊息`）」嚴格區分，不額外開發易失效的舊版 MOPS 網頁爬蟲。
- **歷史補跑推播預設關閉**：手動補跑過去日期時，網頁表單與 CLI **預設僅寫入資料庫供網頁瀏覽、不發送 Gmail／LINE**（保護 LINE 免費額度並避免洗版），同時提供明確勾選選項／`--notify` 旗標供使用者按需開啟。
- **冪等性判定**：自動排程僅在當日已存在 `run_type='postmarket'` 且 `status='completed'`（報告已產出且已完成當日正式推播）時略過；手動補跑未推播之紀錄會明確標示 `gmail_status='skipped'` / `line_status='skipped'`，不影響當日正式排程。

#### B. 晚間融資補齊流程（預設每日 21:00 自動執行）
- 檢查當日（或指定日）是否存在於 `market_daily_chips`；抓取 `MI_MARGN` 更新 `margin_balance_yi`、`margin_change_yi`，若當日 `est_margin_ratio_pct` 尚未填入則依前一日維持率與指數漲跌幅自動推算回填，並記錄一筆 `margin_backfill` 執行紀錄。

---

### 5.6 網頁介面規劃（Web UI）

瀏覽器開啟 `http://127.0.0.1:8000` 即可操作，包含 5 個主要分頁：

```text
+------------------------------------------------------------------------------+
| 📊 台股盤後量化系統   [總覽與報告] [歷史報告] [大盤籌碼] [重大訊息] [名單與設定] |
+------------------------------------------------------------------------------+
| 交易日：2026-12-04  狀態：✅ 完成 (42s · gemini-4-hydrogen)  [▶ 立即執行] [補跑] |
| +---------------+ +---------------+ +-------------------+ +----------------+ |
| | 加權指數       | | 上市三大法人   | | 融資餘額 / 維持率  | | 🏆 今日首選    | |
| | 40,963 (-1079)| | 外-412 投+74億 | | 4369億 / 141.03%  | | 6271 同欣電 S級| |
| +---------------+ +---------------+ +-------------------+ +----------------+ |
|                                                                              |
| [ 完整量化報告 (HTML 排版) ]   [ 16 檔可排序評比表 ]   [ 原始 JSON / 執行紀錄 ] |
| ---------------------------------------------------------------------------- |
| 1. 一分鐘盤勢定調與核心籌碼 ...                                                |
| 2. 🏆 今日「投信認養純度最高」首選標的 ...                                      |
| 3. 📋 觀察股橫向量化評比總表（支援點欄位排序、篩選 核心/海選、評級徽章著色）       |
| 4. ⚠️ 風險提醒、重大訊息動態與資金避雷區 ...                                     |
|                                               [重跑 AI 分析] [重送 Gmail/LINE] |
+------------------------------------------------------------------------------+
```

1. **總覽與報告（Dashboard）**：顯示最新交易日盤勢 KPI 卡片、首選標的、完整四段報告、可互動排序與篩選的 16 檔評比總表，以及一鍵執行今日盤後／指定日期補跑／重跑 AI／重送通知／補齊融資（含非同步執行狀態輪詢）。
2. **歷史報告（Reports）**：依日期倒序列表，顯示首選冠軍、使用模型、耗時、Gmail/LINE 寄送狀態，點選即可檢視該日完整報告與原始 JSON。
3. **大盤籌碼（Market Chips）**：歷史 17 欄籌碼明細表 ＋ 互動折線／柱狀圖（加權指數 vs. 融資維持率、外資與投信累計買賣超）；內建**「校正融資維持率基準值」**與**「從舊 Google 試算表匯入大盤籌碼 CSV」**功能，讓舊紀錄可無縫銜接。
4. **重大訊息（MOPS）**：可依日期、僅看觀察股、事件標籤（法說會、現增稀釋警戒、庫藏股等）與關鍵字即時篩選。
5. **名單與設定（Watchlist & Settings）**：
   - 核心觀察股清單（新增、編輯手動股本張數、調整排序、啟用／停用、刪除）。
   - 海選門檻（最低成交量、投信佔比門檻、海選家數）與通知開關（Gmail / LINE）。
   - 雙通道連線測試按鈕（寄出測試信與 LINE 測試訊息）。
   - 本機排程狀態檢視與最近執行日誌。

---

### 5.7 本機排程與維運（macOS `launchd`）

- 提供 CLI 指令 `python -m app.cli schedule install`（以及 `status` / `uninstall`），自動於 `~/Library/LaunchAgents/` 建立並載入排程：
  1. `com.twstock.postmarket.daily.plist`：週一至週五 `17:00` 與 `17:30`（備援檢查，冪等）執行 `python -m app.cli run-postmarket`
  2. `com.twstock.postmarket.margin.plist`：週一至週五 `21:00` 執行 `python -m app.cli run-margin`
  3. （選用）`com.twstock.postmarket.web.plist`：登入時自動常駐啟動網頁後台 `http://127.0.0.1:8000`
- **休眠補跑與冪等性**：macOS `launchd` 的 `StartCalendarInterval` 在電腦休眠錯過觸發時間時，會於喚醒後補觸發一次；管線內部檢查當日是否已有 `completed` 紀錄，避免重複寄信與重複消耗 LINE 額度（手動補跑加 `--force` 則允許覆寫重跑）。

---

## 6. 交由實作階段決定的細節（Left to the Builder）

以下細節在不影響整體架構與使用者體驗前提下，留待實作計畫與開發階段決定：
- 網頁後台精細版面配色、RWD 斷點與圖表視覺細節（原則延續原報告的深藍 `#1e3a8a` 金融專業風格，支援清楚的漲紅跌綠台股慣例）。
- 外部 API 的具體 httpx 逾時秒數、重試次數、Semaphore 併發數微調與欄位防禦性轉換細節。
- 單元測試與整合測試的 Mock 資料結構與測試覆蓋設計。
- 排程執行鎖（避免網頁手動點擊與 17:00 排程同時跑同一天造成重複呼叫 Gemini）。
