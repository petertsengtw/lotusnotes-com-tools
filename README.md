# autowork-lotusNotesCOM - Lotus Notes 自動化工具

透過 Lotus Notes COM API 操作院內 Notes 資料庫的自動化工具集，目前有七項功能：

- **功能一・打卡**：執行簽到/簽退，過程中順便完成院內 Portal 上網認證，並用 LINE 推播打卡結果通知。
- **功能二・新聞稿擷取**：從 Notes 資料庫擷取新聞稿內容與圖片，存到本機
- **功能三・上傳至 Joomla**：把擷取到的新聞稿與**醫院日誌**透過 REST API 上傳到 Joomla 4 官網（新聞稿分類 8、日誌分類 23），存成草稿文章（圖片放回原位、圖說在下、自動設摘要圖片）；上傳前查重，標題相似的列為待確認。**每週一 07:00 排程自動跑**，每次都用 LINE 通知結果
- **功能四・特約商店查詢頁**：從 Notes 資料庫匯出特約商店優惠清單，部署成一個**限本院同仁使用**的查詢頁；同仁透過 LINE 官方帳號（LINE@）加好友、在 LIFF 頁完成身分綁定驗證後即可查詢，後端為 Firebase Cloud Functions + Firestore
- **功能五・福利公告查詢**：從院內公佈欄匯出職工福利行政小組發布的公告（含圖片），部署成另一個限本院同仁使用的查詢頁，跟功能四共用同一套 LINE 身分驗證，但公告資料存在 Ubuntu 網站伺服器，不進 Firebase
- **功能六・特約商店線上申請**：店家線上填表申請加入特約，職工福利小組審核通過後系統自動產生「特約商店同意書」PDF（2026-10 起由合約書改為同意書，只需店家核章），職工福利小組用 Email 把同意書寄給店家、店家蓋章後直接回信（2026-10-28 起；網頁上傳與 LINE 回傳已停用）；店家一送出申請就用 LINE 推播提醒管理者審查，詳見 `sdd5.md`
- **功能七・個人薪資條統計**：從 Notes「電子薪資條」資料庫讀出本人歷年歷月的薪資條，匯出成 CSV，並畫出每月實發、每年應發（依大類）兩張長條圖；純本機、只讀，輸出不進 git，詳見 `sdd6.md`

各功能的詳細說明與流程圖見下方對應章節。

---

## 系統需求

| 項目 | 需求 |
|---|---|
| 作業系統 | Windows（僅限，依賴 COM API） |
| Python | 3.x **32-bit**（配合 Lotus Notes 8.5.3 32-bit） |
| Notes 用戶端 | HCL Notes 12（32-bit，原為 Lotus Notes 8.5.3，2026-09 換機後改用），執行腳本時用戶端**需關閉**，見「注意事項」 |
| 虛擬環境 | `venv32`（32-bit Python） |

---

## 安裝

```powershell
# 建立 32-bit 虛擬環境（使用 32-bit Python 執行檔）
& "C:\path\to\python32\python.exe" -m venv venv32

# 安裝套件
venv32\Scripts\pip.exe install pywin32 python-dotenv requests beautifulsoup4
```

---

## 環境設定（`.env`）

在專案根目錄建立 `.env`：

```
NOTES_PASSWORD=你的Notes密碼

JOOMLA_URL=https://你的網站網址/home
JOOMLA_TOKEN=你的JoomlaAPIToken
JOOMLA_CATEGORY_ID=8
JOOMLA_MEDIA_FOLDER=images/01news

PORTAL_URL=https://hltchnet.tzuchi.com.tw:1003/
PORTAL_USERNAME=你的員工編號
PORTAL_PASSWORD=你的密碼

LINE_CHANNEL_TOKEN=你的channel_access_token
LINE_USER_ID=你的line_user_id

X_DRAFT_LLM=local                         # 英文 X 貼文改寫模型：local＝本機 Hermes 的 Qwen，claude＝Claude API
ANTHROPIC_API_KEY=你的Claude_API金鑰      # X_DRAFT_LLM=claude 時才需要
```

> `.env` 已列入 `.gitignore`，不會被 git 追蹤。

---

## 功能一：打卡（`auto_checkin.py`）

執行流程：
1. **Lotus Notes 簽到／退** — 寫入 `hmsign.nsf`
2. **Portal 登入** — POST 至院內上網認證頁面，取得對外網路
3. **LINE 通知** — 推播完成訊息給自己

```mermaid
flowchart TD
    A(["工作排程器<br/>task_checkin_in.bat / task_checkin_out.bat"]) --> B["auto_checkin.py in 或 out"]
    B --> C{"今天列在 holidays.txt？"}
    C -- 是 --> D(["只寫 checkin.log 就結束<br/>不打卡、不登入 Portal、不發 LINE"])
    C -- 否 --> E["Notes COM API 建立打卡文件<br/>hmsign.nsf"]
    E --> F{"打卡成功？"}
    F -- 成功 --> G["Portal 上網認證<br/>已登入就略過"]
    G --> H(["LINE 通知打卡完成"])
    F -- 失敗 --> I["Portal 上網認證<br/>取得對外網路才能發通知"]
    I --> J(["LINE 警告打卡失敗與處理方式<br/>以錯誤碼結束"])
```

```powershell
# 簽到
venv32\Scripts\python.exe auto_checkin.py in

# 簽退
venv32\Scripts\python.exe auto_checkin.py out
```

**設定區（`auto_checkin.py` 頂部）：**

| 變數 | 說明 | 預設值 |
|---|---|---|
| `SERVER` | Domino 伺服器 | `hladmin2/medicine/Tzuchi` |
| `DB_PATH` | 打卡資料庫路徑 | `moghuman\hmsign.nsf` |
| `USER` | Notes 使用者名稱（改成自己的） | 例：`王小明/medicine/Tzuchi` |
| `SIGN_TYPE` | 班別代碼 | `N`（正常班） |

班別代碼：`N`=正常班　`A`=加班　`C`=OnCall　`S`=交接班

**日誌：** `checkin.log`

### 放假日跳過打卡

在專案根目錄的 `holidays.txt` 中，一行寫一個日期（格式 `YYYY-MM-DD`，`#` 之後視為註解），若執行當天的日期出現在清單中，`auto_checkin.py` 會**整個流程都跳過**（不打卡、不登入 Portal、不發 LINE 通知），僅在 `checkin.log` 留下一筆紀錄。

```
# holidays.txt 範例
2026-08-21          # 特休
2026-10-10          # 國慶日
```

`holidays.txt` 不存在或內容為空時，視為沒有放假日，照常執行打卡（不會報錯）。此檔案已列入 `.gitignore`，不會被 git 追蹤。

### LINE Messaging API 設定

1. 至 [LINE Developers](https://developers.line.biz/) 建立 Messaging API Channel
2. Basic settings → **Your user ID** → 填入 `.env` 的 `LINE_USER_ID`
3. Messaging API → **Channel access token** → 產生並填入 `.env` 的 `LINE_CHANNEL_TOKEN`

### Portal 登入說明

- 使用 `http.client` 直接發送 HTTPS 請求（繞過 urllib3 的 ALPN/HTTP2 協商，與院內 pfSense portal 相容）
- 流程：GET 取得 CSRF magic token → POST 送出帳密
- 若 Portal 已登入，自動跳過 POST

### Windows 工作排程器

| 批次檔 | 用途 |
|---|---|
| `task_checkin_in.bat` | 排程簽到（建議設定 08:00） |
| `task_checkin_out.bat` | 排程簽退（建議設定 17:00） |
| `task_news_daily.bat` | 新聞稿＋日誌自動上稿（`news_daily.py --days 14`，見「功能三」）；排程名稱「新聞稿每週自動上稿」（工作排程器 autowork 資料夾），**每週一 07:00**。要排在 Notes 用戶端沒開的時段，且不要跟打卡同一時間 |

設定方式：工作排程器 → 建立基本工作 → 觸發程序選「每天」→ 動作選「啟動程式」→ 選擇對應 `.bat` 檔。

---

## 功能二：新聞稿擷取（`query_news.py`）

連線至 `mddpdoc.nsf`，依日期區間下載新聞稿文字與內嵌圖片。

```mermaid
flowchart TD
    A(["手動執行：輸入起訖日期"]) --> C["query_news.py"]
    B(["news_daily.py 排程：--kind、--days"]) --> C
    C --> D[("Notes mddpdoc.nsf<br/>新聞稿／醫院日誌 View")]
    D --> E{"這篇已下載過？<br/>checklist.json 或資料夾已存在"}
    E -- 是 --> F(["跳過"])
    E -- 否 --> G["news_dxl.py 解析 DXL<br/>段落與圖片的先後順序"]
    G --> H["存到本機資料夾<br/>content.txt、layout.json、img_000.jpg"]
    H --> I(["寫入 checklist.json"])
```

```powershell
venv32\Scripts\python.exe query_news.py
```

執行後輸入起訖日期：

```
起始日期 (YYYY/MM/DD): 2026/05/01
結束日期 (YYYY/MM/DD): 2026/05/31
```

**輸出結構：**

```
output/
├── checklist.json              ← 下載紀錄（防重複下載）
├── 20260506_新聞標題/
│   ├── content.txt             ← 文字內容（純文字，body.Text 會在句中硬斷行，僅供人看）
│   ├── layout.json             ← 段落與圖片在 Notes 中的先後順序（news_dxl.py 產生，上傳排版用）
│   ├── img_000.jpg             ← 依文件中出現的順序編號
│   └── img_001.jpg
└── 20260513_另一篇新聞/
    └── ...
```

**重複下載防護：**
- 已下載的文章會記錄在 `output/checklist.json`
- 再次執行同樣日期區間時，已下載的文章會自動跳過
- 若要強制重新下載，刪除 `checklist.json` 中對應的 UNID 記錄即可

---

## 功能三：上傳至 Joomla（`upload_joomla.py`）

將 `query_news.py` 下載的新聞稿上傳至 Joomla 4 網站，建立草稿文章。

```mermaid
flowchart TD
    A(["upload_joomla.py"]) --> B{"Joomla API 連線成功？"}
    B -- 否 --> C(["記錄錯誤後結束"])
    B -- 是 --> D["從 checklist.json 找待上傳文章<br/>排除 joomla_skip、待確認、已有文章 ID"]
    D --> E{"官網已有同標題？"}
    E -- 有 --> F(["只記文章 ID，不重複上傳"])
    E -- 沒有 --> G{"官網有相似標題？"}
    G -- 有 --> H["列為待確認，先不上傳"]
    H --> I{"人工執行 --resolve"}
    I -- "new：不同篇" --> J(["下次執行照常上傳"])
    I -- "文章 ID：同一篇" --> F
    G -- 沒有 --> K["上傳全部圖片"]
    K --> L{"圖片都成功？"}
    L -- 否 --> M(["本篇不建立，下次整篇重試"])
    L -- 是 --> N["依 layout.json 組內文<br/>第一張圖設為摘要圖片"]
    N --> O["建立 Joomla 草稿文章"]
    O --> P(["後台人工審核後發佈"])
```

```powershell
venv32\Scripts\python.exe upload_joomla.py            # 正式上傳
venv32\Scripts\python.exe upload_joomla.py --dry-run  # 只查重、列出會做什麼，不上傳
```

- **查重**：上傳前先用標題查官網，已經有的（例如已人工上稿）只把官網文章 ID 記進 `checklist.json`（`joomla_existing: true`），不重複上傳；標題會先去掉 Notes 的日期編號 `17/` 與作者括號 `(曾定嘉)`
- **不上傳的文章**：在 `output/checklist.json` 該篇加上 `"joomla_skip": "原因"`（例如人醫心傳雜誌內容）
- 任一張圖片上傳失敗就不建立該篇文章，下次重跑整篇重來
- **排版**（比照人工上稿）：依 `layout.json` 把圖片放回 Notes 原本的位置、同一排的圖片放同一段，圖說接在圖片下方（多行用 `<br />` 合併）；段落完整不會句中斷行、去掉段首全形空白；不放標題、「紀錄:」、「撰文者」「報導」行。沒有 `layout.json` 的舊下載才退回「純文字 + 圖片放文末」
- **摘要圖片**：第一張圖自動設為文章的摘要圖片（「圖片與連結」分頁），全文圖片留空
- **別名（alias）**：`news` + 新聞稿日期 + 3 碼流水號，例如 11/03 的第一篇是 `news20261103001`；流水號會查官網同日期已用過的號碼往下編（人工上稿的 `news20261005`、`news20260924-03` 這類格式不算）
- **要重新上傳已建立的草稿**：API 不能修改或刪除文章（伺服器只放行建立），請到後台把草稿移到垃圾桶並清空，再把 `checklist.json` 該篇的 `joomla_id`、`joomla_uploaded_at` 刪掉後重跑

**前置條件（Joomla 後台）：**（中文語言包會把外掛名稱翻成「網路服務 - …」，用類型篩選比較好找；Joomla 4/5 核心**沒有** `System - Web Services` 這個外掛）
1. 外掛類型 `api-authentication`：啟用「API 認證 - Joomla Token」（`token`）
2. 外掛類型 `user`：啟用「會員 - Joomla API Token」（`token`），Token 所屬帳號須在允許群組內（預設 Super Users）
3. 外掛類型 `webservices`：啟用「網路服務 - 內容」（`content`）與「網路服務 - 媒體」（`media`）
4. Users → 你的帳號 → Joomla API Token → 產生 Token 並填入 `.env`

**前置條件（網站伺服器 Apache）：**
- `/etc/apache2/conf-available/security.conf` 的「1. 封鎖 Joomla API（CVE-2023-23752）」預設擋掉所有 `/api/.../v1/` 請求；目前只開放執行上傳的電腦 `10.16.92.34`，而且只能用 `content/articles`、`media/files` 兩支 API（2026/10/12 加入）。換電腦或 IP 變動時要改這裡的 `Require ip`
- Token 必須用 `X-Joomla-Token` 標頭送：Apache 會把 `Authorization: Bearer` 標頭吃掉，Joomla 收不到就回 401
- ModSecurity（OWASP CRS）會把文章 HTML／圖片 base64 誤判成 XSS/RCE 而回 403，已在 `/etc/modsecurity/joomla-waf-rules.conf` 對同一台電腦＋同兩支 API 設例外（rule id 1000100，只放行建立文章 `content/articles` 與上傳圖片 `media/files`，不含修改單篇文章）。注意 `crs-exclusions.conf`、`crs-whitelist.conf` 沒被 `security2.conf` 載入，加在那裡無效。換電腦或 IP 時這裡也要一起改
- 伺服器擋 `DELETE` 方法（API 刪不了檔案），測試檔要上伺服器手動刪

**圖片上傳路徑規則：**（Media API 實際送出的是 `local-images:/01news/...`，`local-images` 的根目錄就是 `images/`，直接送 `images/...` 會被存成 `images/images/...`）

```
images/01news/{年}/{月}/{月日}/{UNID前8碼}/img_000.jpg
```

範例：2026/05/13 的新聞稿（UNID 開頭 `BCE1730B`）：
```
images/01news/2026/05/0513/BCE1730B/img_000.jpg
```

**文章狀態：** 上傳後為**草稿（Unpublished）**，需至後台審核後手動發佈。

### 醫院日誌（`--kind diary`）

日誌跟新聞稿在同一個 `mddpdoc.nsf`、同一種表單，擷取與上傳共用同一套程式，加 `--kind diary` 即可；兩者的差異集中在 `joomla_kinds.py`：

| | 新聞稿（預設 `--kind news`） | 日誌（`--kind diary`） |
|---|---|---|
| Notes View | 新聞稿 | 醫院日誌 |
| 本機資料夾 | `output/` | `output_diary/` |
| Joomla 分類 | 8（`.env` 的 `JOOMLA_CATEGORY_ID`） | 23（`JOOMLA_DIARY_CATEGORY_ID`，可不設） |
| 圖片資料夾 | `images/01news/…` | `images/02diary/…`（`JOOMLA_DIARY_MEDIA_FOLDER`，可不設） |
| 別名 | `news20261103001` | `log20261031001` |
| 標題整理 | 去掉開頭 `17/`、結尾 `(作者)` | 去掉開頭 `2026/10/19花蓮慈濟醫院日誌——` |

日誌內文另外略過呈閱用的「恭請／恭呈／敬呈 上人慈閱」「(花蓮慈院)公共傳播室謹誌」「2026/10/19花蓮慈濟醫院日誌」行，**保留**其後的摘要段落（比照人工上稿的 4697）。日期（別名、圖片資料夾、發佈時間）用 Notes 文件建立日期 `fd_Date`，不是標題裡的活動日期。

```powershell
venv32\Scripts\python.exe query_news.py --kind diary --days 14
venv32\Scripts\python.exe upload_joomla.py --kind diary --dry-run
venv32\Scripts\python.exe upload_joomla.py --kind diary
```

### 每日自動上稿（`news_daily.py`，排程用）

```mermaid
flowchart TD
    A(["工作排程器：每週一 07:00<br/>task_news_daily.bat"]) --> B["news_daily.py --days 14"]
    subgraph KINDS["新聞稿、日誌各跑一次"]
        C["query_news.py 擷取"] --> D{"擷取成功？"}
        D -- 是 --> E["upload_joomla.py 上傳"]
        D -- 否 --> F["記下錯誤，這一類不上傳"]
    end
    B --> C
    E --> G{"X_DRAFT_ENABLED=1？"}
    F --> G
    G -- 是 --> H["Portal 上網認證<br/>x_draft.py 推播選文清單"]
    G -- 否 --> I["Portal 上網認證"]
    H --> I
    I --> J(["合併成一則 LINE 通知<br/>沒有新文章也發"])
    J --> K(["完整過程寫入 news_daily.log"])
```

```powershell
venv32\Scripts\python.exe news_daily.py                      # 新聞稿、日誌各擷取最近 7 天 → 上傳 → 發 LINE 通知結果
venv32\Scripts\python.exe news_daily.py --days 14            # 排程用的範圍
venv32\Scripts\python.exe news_daily.py --kind diary         # 只跑日誌
```

對新聞稿、日誌依序：
1. `query_news.py --kind K --days N`：擷取最近 N 天（已下載的自動跳過）
2. `upload_joomla.py --kind K`：官網沒有的建成草稿；官網已有同標題的只記 ID；**標題相似**（人工上稿時改過標題，相似度 ≥ 0.6 且建立日期在前後 30 天內）的列為**待確認**，不上傳

最後把兩邊結果合成**一則** LINE 通知（分【新聞稿】【日誌】兩段），**每次都發**，沒有新文章也會通知，才知道有跑；完整過程寫在 `news_daily.log`。發送前會先登入院內 Portal（一早還沒通過上網認證會連不到 LINE）。

**處理待確認**（LINE 通知裡會附指令，也可以用 `menu.py` →「處理待確認的新聞稿／日誌」）：
```powershell
venv32\Scripts\python.exe upload_joomla.py --resolve C9B8D5D8 new                  # 新聞稿，不同篇：下次排程照常上傳
venv32\Scripts\python.exe upload_joomla.py --resolve C9B8D5D8 4701                 # 新聞稿，同一篇：記下官網文章 ID，不上傳
venv32\Scripts\python.exe upload_joomla.py --kind diary --resolve 4259AE0F 4697    # 日誌要加 --kind diary
```

**排程注意事項：**
- 排程用 `task_news_daily.bat`，目前設定**每週一 07:00**、擷取最近 **14 天**（每週跑一次只抓 7 天會漏掉上週一 07:00 之後才建立的稿；重疊的部分已下載會自動跳過）
- 排程是「使用者登入時才執行」，週一 07:00 電腦沒開或沒登入就會跳過這週，下週的 14 天範圍會補抓
- **HCL Notes 用戶端開著時會被鎖住而擷取失敗**（LINE 會通知「請關閉 HCL Notes 用戶端」），排程時間要避開有人用這台電腦的時段
- 失敗的文章不會標記為已上傳，下次排程自動重試

### 英文 X 貼文（`x_draft.py`＋雲端 LINE 審核，見 `sdd7.md`）

把官網**已發佈**（state=1）、最近 14 天內的新聞稿標題推播到 LINE 讓你選文，選中的文章才改寫成英文 X 貼文草稿（目前用這台電腦的本機模型 Qwen，見下方「改寫模型」），送到雲端（`admin_put_x_draft`），由**通知 bot** 推播到 LINE 審核：按【發佈】→ 再按【確定發佈】才發文。**本機程式沒有發文功能，也不持有 X 憑證。** 雲端發文預設是**測試模式**（不連 X，回傳假貼文 ID）；`X_POST_MODE=live` 才真的發文（見下方部署第 4 步）。

**選文與改寫**

```mermaid
flowchart TD
    A(["每週排程或手動執行<br/>x_draft.py"]) --> B["找最近 14 天已發佈、還沒列過的新聞"]
    B --> C["LINE 推播編號與中文標題<br/>這一步不呼叫模型"]
    C --> D{"審核者回覆"}
    D -- 略過 --> E(["不改寫"])
    D -- "選 1 3、選 1-3、全選" --> F["雲端標記為已選"]
    F --> G["這台電腦每 10 分鐘執行<br/>x_draft.py --selected 領取"]
    H(["手動指定舊文章<br/>x_draft.py --ids"]) --> I
    G --> I["本機 Qwen 或 Claude 改寫英文草稿<br/>字數、網址、中文字或院名開頭不符時重寫一次"]
    I --> J{"改寫成功？"}
    J -- 否 --> K(["標記失敗，可回 選 N 再試"])
    J -- 是 --> L["摘要圖片預存到 Firestore xImages<br/>圖片失敗不擋草稿"]
    L --> M["admin_put_x_draft 送到雲端"]
    M --> N(["LINE 推播審核卡片"])
```

**審核與發文（全部在雲端，本機沒有發文功能）**

```mermaid
flowchart TD
    A(["LINE 審核卡片"]) --> B{"審核者操作"}
    B -- 修改 --> C["存成新版本<br/>舊版本按鈕失效"]
    C --> A
    B -- 重寫 --> D["這台電腦下次排程重寫"]
    D --> A
    B -- 退件 --> E(["結案，不再出現"])
    B -- "7 天沒處理" --> F(["草稿過期"])
    B -- 發佈 --> G["回覆確認訊息<br/>確認碼 10 分鐘有效"]
    G --> H{"按【確定發佈】<br/>今天已達每日上限？"}
    H -- 是 --> I(["草稿保留，明天再發"])
    H -- 否 --> J["從 xImages 取圖並上傳到 X<br/>設定 alt text"]
    J --> K{"圖片上傳成功？"}
    K -- 否 --> L["還沒發文<br/>由審核者決定是否不附圖發佈"]
    L --> G
    K -- 是 --> M["POST /2/tweets 發文"]
    M --> N{"發文成功？"}
    N -- 是 --> O(["回覆貼文網址"])
    N -- 否 --> P(["標記發佈失敗<br/>先到 X 確認，不自動重試"])
```

```powershell
venv32\Scripts\python.exe x_draft.py --dry-run          # 只列出會處理哪些文章，不呼叫模型、不送雲端
venv32\Scripts\python.exe x_draft.py                    # 列出最近 14 天的新文章，用 LINE 推播中文標題讓你選文（不呼叫模型）
venv32\Scripts\python.exe x_draft.py --selected         # 改寫 LINE 上選中的文章與「重寫」要求（排程每 10 分鐘執行）
venv32\Scripts\python.exe x_draft.py --ids 4740 4741    # 不經選文，直接改寫指定官網文章（仍須已發佈）；--force 本機已有草稿也重新改寫
venv32\Scripts\python.exe x_draft.py --local-only       # 只在本機產生草稿（第一階段的用法）
venv32\Scripts\python.exe x_draft.py --status           # 雲端所有草稿與狀態
venv32\Scripts\python.exe x_draft.py --repush 4740      # 重新推播某篇的審核訊息
venv32\Scripts\python.exe x_draft.py --delete-test 4740 # 刪除雲端測試資料（真的發到 X 的不能刪）
venv32\Scripts\python.exe x_draft.py --whoami           # 雲端的 X 金鑰屬於哪個帳號、目前是測試或正式模式（不發文）
venv32\Scripts\python.exe x_draft.py --sync-images      # 把待審草稿的摘要圖片補存到雲端（不呼叫模型）
venv32\Scripts\python.exe -m unittest test_x_text test_x_draft -v  # 字數、網址與開頭語氣檢查的單元測試
```

**目前狀態（2026-11-19）**：
- ✅ 第一、二階段完成：Claude 產生草稿、LINE 審核（【發佈】→【確定發佈】、修改、退件、重寫、清單）已部署並實測；每週排程已啟用（`.env` 的 `X_DRAFT_ENABLED=1`）。
- ✅ 第三階段程式完成並部署（`x_line_webhook`、`admin_x_whoami`），圖片上傳已改用 X API v2。
- ✅ 四組 X 金鑰已換成**醫院帳號 @hltchos**（用醫院帳號申請的開發者帳號產生），`--whoami` 已確認。
- ✅ **已是正式模式**（`X_POST_MODE=live`），按【確定發佈】會真的發到 @hltchos；截至 2026-11-19 已發出 9 篇（第一篇官網 4791 沒有附圖，其餘 8 篇走附圖流程）。
- ✅ 選文、LINE【修改】按鈕、`our team` 語氣都已上線，每 10 分鐘的選文排程已建立。
- ✅ 雲端主機連不上官網（原因未確認），圖片改由這台電腦預先存到雲端（Firestore `xImages`），發文時從這裡上傳到 X。
- ⚠️ 2026-11-16 排程沒有產生草稿；已改成執行 `x_draft.py` 前先通過 Portal 認證，待 2026-11-23 排程確認。
- 下一步：到 @hltchos 確認圖片與 alt text 顯示正常 → 確認個人帳號 @petertsengtw 的舊金鑰已撤銷。

**LINE 上的操作**（只接受 `ADMIN_NOTIFY_LINE_USER_ID` 本人）：按鈕【發佈】【修改】【退件】（【修改】在手機上會把目前全文預填到輸入框，改好送出即可；電腦版複製 bot 回覆的文字）；文字 `OK N`（等同【發佈】）、`修改 N：英文全文`、`重寫 N：指示`、`退件 N：原因`、`清單`。【確定發佈】的確認碼 10 分鐘有效、只能用一次；修改後舊版本的按鈕全部失效；草稿 7 天沒處理會過期；每天最多發 5 篇（`firebase/functions/.env` 的 `X_MAX_POSTS_PER_DAY`，改完要重新部署 `x_line_webhook`）。

**選文**：每梯次先在 LINE 收到編號＋中文標題，只有選中的文章才會改寫。回覆 `選 1 3`、`選 1-3`、`全選`、`略過`，`選文` 可重看清單。列過的文章不會在下一梯次重複出現；改寫失敗的可回 `選 N` 再試；超過 14 天的舊文章不會進清單，要用 `x_draft.py --ids` 指定。選完後由這台電腦改寫，所以**電腦要開機並登入**，需要建立一次排程（每 10 分鐘檢查，沒有選文時不呼叫模型）：

```powershell
schtasks /Create /TN "英文X貼文選文改寫" /SC MINUTE /MO 10 /TR "D:\tzuchi_repo\autowork-lotusNotesCOM\venv32\Scripts\pythonw.exe D:\tzuchi_repo\autowork-lotusNotesCOM\x_draft.py --selected" /F
```

**每週排程**：`.env` 設 `X_DRAFT_ENABLED=1` 後，`news_daily.py` 在新聞稿、日誌上傳完會執行 `x_draft.py` 推播選文清單，週報多一段【英文 X 貼文】（選文篇數、待審數量）；`x_draft.py` 失敗不影響上稿與通知。

**雲端部署**（`firebase/functions/`：`x_review.py`、`x_posts.py`、`x_select.py`、`x_line.py`、`x_publisher.py`、`x_text.py`，測試 `tests/test_x_posts.py`、`tests/test_x_select.py`、`tests/test_x_publisher.py`）：
1. LINE Developers → 通知 bot（**Agent_Peter**，`@572nyqav`，Provider tzuchi_CheckIn）→ Basic settings 複製 **Channel secret**，設成 secret：`npx firebase-tools@15.30.2 functions:secrets:set NOTIFY_LINE_CHANNEL_SECRET`（`ADMIN_NOTIFY_LINE_TOKEN`／`ADMIN_NOTIFY_LINE_USER_ID` 沿用新申請提醒已設定的）
2. `npx firebase-tools@15.30.2 deploy --only functions:admin_put_x_draft,functions:admin_list_x_posts,functions:admin_x_candidates,functions:x_line_webhook,functions:admin_x_whoami`
3. LINE Developers → Messaging API：Webhook URL 設成 `https://us-central1-hlwelfare.cloudfunctions.net/x_line_webhook`、按 Verify、**另外打開 Use webhook**（Verify 成功不代表已啟用）；LINE Official Account Manager → 回應設定：改成 Bot 模式、**關閉「自動回應訊息」**（沒關會一直回罐頭訊息）
4. **接上 X**：在要發文的 X 帳號登入狀態下申請開發者帳號、建立 App。User authentication settings：權限 **Read and write**、Type of App 選 Web App／Automated App or Bot、Callback URI 與 Website 填官網 `https://hlm.tzuchi.com.tw/home`（用不到但必填）。到 Keys and tokens 取 **OAuth 1.0 Keys** 的四組（Bearer Token、OAuth 2.0 Client ID／Secret 都用不到），設成 secret：`X_API_KEY`（API Key）、`X_API_SECRET`（API Key Secret）、`X_ACCESS_TOKEN`、`X_ACCESS_TOKEN_SECRET`。權限要**先**設成 Read and write **再**產生 Access Token；按過 Regenerate 的要重設 secret 並重新部署。部署後用 `x_draft.py --whoami` 確認帳號，無誤再在 `firebase/functions/.env` 加 `X_POST_MODE=live`、重新部署 `x_line_webhook`；正式發文前要先在 Developer Console 儲值
5. 設定 secret 與部署都要在 `firebase/` 資料夾執行（在專案根目錄會出現 `No currently active project`）。部署請固定用 `npx firebase-tools@15.30.2`：15.35.0 在分析程式碼階段會失敗（`fetch failed`）；偶爾會卡在「Running on http://127.0.0.1:8081」，超過 1 分鐘就 Ctrl+C 重跑。app 內的終端機看不到 `%APPDATA%\npm`，不能直接用 `firebase` 指令

- 結果存在 `output_x/`（不進 git）：`drafts.json`（每篇草稿與 token 用量）、`review_時間.md`（給人看的審閱檔：英文全文、加權字數、需注意事項、不確定譯名、alt text、費用）、`x_daily.log`
- 貼文**不附網址**；`x_text.py` 依 X 規則算加權字數（英數 1、中文 2、emoji 2、網址 23），正文預算 270（上限 280 − 餘裕 10），超過、含網址或含中文字會帶著原因重寫一次
- 語氣用醫院自己的口吻（`our team`、`our physicians`），不以院名開頭；仍以院名開頭時會自動重寫一次，還是一樣就標示給審核者
- 人名、單位譯名照 `x_glossary.json`；表上沒有的，模型會列在「不確定譯名」。譯名表初版是程式先填的，`confirmed: false` 的待公共傳播室確認。表上沒有的台灣人名統一寫「姓 名-名」、不用撇號（Li Chi-cheng），第一次出現要有職稱與全名
- 時態以「X 發文日」（產生草稿當天）為準，已過的事用過去式；日期由程式統一成 AP 格式（Dec. 3）。日期已過卻用現在式／未來式、人名含撇號、只寫「Dr. 姓」會重寫一次，仍有就在 LINE 卡片顯示「請修改：…」
- **引言核對**：貼文裡每句引言或「某人表示」，LINE 卡片會列出原文的說話者與中文句子；原文找不到這句、或那段沒有出現這個人，會特別註明（審核時請對照，避免把 A 說的話寫成 B 說的）
- **改寫模型**（`.env` 的 `X_DRAFT_LLM`）：
  - `local`（目前設定）：這台電腦 Hermes 內建的 llama-server 跑 Qwen3.6-35B-A3B（`127.0.0.1:18434`，OpenAI 相容 API，金鑰讀 Hermes 的金鑰檔），不需費用，也會看照片寫 alt text。**Hermes 要開著**，否則改寫失敗，可在 LINE 回 `選 N` 重試。預設開啟思考模式，每篇約 1～2.5 分鐘；`X_LOCAL_LLM_THINKING=0` 可縮短到 10 秒內，但實測 alt text 會寫錯人，不建議。
  - `claude`：Claude API（`claude-opus-5-5`），需要 `ANTHROPIC_API_KEY`，每篇約 US$0.04～0.07（2026-11-06 實測 4 篇共 US$0.215）。
  - 其他設定：`X_LOCAL_LLM_URL`、`X_LOCAL_LLM_MODEL`、`X_LOCAL_LLM_KEY_FILE`。

---

## 功能四：特約商店查詢頁（`store/`）

從 `ContributingStore.nsf` 匯出未作廢、未過期的特約商店清單，部署成一個給院內同仁用手機查詢的網頁。**查詢頁已上線存取控制**（見下方「特約商店查詢頁存取控制」）：`store/web/index.html` 現在是一個說明頁面，附上加入 LINE@ 好友的 QR Code 跟連結；同仁加好友後透過圖文選單進入 LIFF 查詢頁，實際查詢資料只能透過 LINE 登入 + 驗證碼綁定後取得。

```mermaid
flowchart TD
    A(["日常更新：手動執行<br/>sync_stores_to_firestore.py"]) --> B[("Notes ContributingStore.nsf")]
    B --> C["讀取未作廢、未過期的特約商店"]
    C --> D["Cloud Functions admin_push_stores"]
    D --> E[("Firestore storeData")]
    F(["只在更新靜態頁時執行<br/>deploy_store.py"]) --> G["從 Notes 匯出 stores.json<br/>連同 store/web/ 用 scp 上傳"]
    G --> H(["Ubuntu 網站伺服器<br/>跑完務必手動刪除 stores.json"])
```

> **`store/deploy_store.py` 平常不要再執行**：這支腳本會把 `stores.json`（完整店家資料）跟其他靜態頁面一起 scp 到正式站，一旦跑了就會讓 `stores.json` 重新變成任何人都能直接用網址抓取的公開檔案，等於繞過剛做好的存取控制。目前只保留這支腳本的原始碼與說明供參考／未來需要時查閱，日常更新特約商店清單一律改用下面的 `sync_stores_to_firestore.py`。若真的需要重跑 `deploy_store.py`（例如要更新 `join.html`/`qa.html`/`style.css` 這些靜態頁），跑完務必手動把正式站上的 `stores.json` 刪掉。

```powershell
venv32\Scripts\python.exe store\deploy_store.py
```

流程：匯出最新 `store/output/stores.json` → 透過 SSH 金鑰用 `scp` 把 `store/web/`（`index.html`、`join.html` 加入特約、`qa.html` 常見問題、`style.css` 共用樣式）與 `stores.json` 上傳到 Ubuntu 網站伺服器的 `STORE_REMOTE_PATH`。

**這支腳本目前必須手動執行**（不走排程）：因為這台機器的 Notes ID 沒有開放「允許其他 Notes 程式使用此密碼」，`Initialize()` 會跳出互動式密碼輸入視窗，需要在畫面上手動輸入密碼才能繼續，無法無人值守跑排程。之後如果想改成排程，要先在 Notes 用戶端的 **File → Security → User Security** 把該選項打開。

**`.env` 需要的欄位：**

```
SFTP_HOST=10.2.116.138
SFTP_PORT=22
SFTP_USER=你的SSH帳號
SFTP_KEY_PATH=C:\Users\peter\.ssh\tzuchi_store_deploy
STORE_REMOTE_PATH=/var/www/html/store
```

金鑰登入需要先把 `store/deploy_store.py` 用的公鑰（`%USERPROFILE%\.ssh\tzuchi_store_deploy.pub`）加到 Ubuntu 伺服器該帳號的 `~/.ssh/authorized_keys`。

**為什麼用 SSH 金鑰而不是 `paramiko`？** 這台機器是 Python 3.14（32-bit），`paramiko` 依賴的 `cryptography` 目前在 PyPI 上還沒有 cp314-win32 的預編譯 wheel，會退回原始碼建置並卡在院內網路的 SSL 憑證攔截。改用 Windows 內建的 OpenSSH 用戶端（`ssh.exe` / `scp.exe`）不用額外裝套件，也剛好符合排程需要非互動式登入（金鑰）的需求。

### 特約商店查詢頁存取控制（已上線）

完整設計見 `sdd3.md` §5。同仁掃 LINE@ QR code 加好友、點選圖文選單「特約商店查詢」，第一次使用會在 LIFF 頁輸入姓名/Notes ID + 院內公佈欄公告裡的本期驗證碼完成綁定，之後查詢優惠都透過這個 LINE@ 進行，不用重複驗證。後端是 Cloud Functions（Python）+ Firestore（專案 `hlwelfare`），本機這台機器完全不持有 Firebase 憑證，只用共用密鑰打 Cloud Functions 的 admin 端點——見 `firebase/` 目錄與下方新增的工具腳本。

**同仁查詢**

```mermaid
flowchart TD
    A(["同仁掃 QR Code 加入 LINE@"]) --> B["圖文選單「特約商店查詢」<br/>開啟 LIFF 頁"]
    B --> C["帶 LINE ID Token 呼叫 stores"]
    C --> D{"lineAuth 已驗證？"}
    D -- 是 --> E[("Firestore storeData")]
    E --> F(["顯示特約商店清單"])
    D -- 否 --> G["輸入姓名／Notes ID 與本期驗證碼"]
    G --> H["Cloud Functions verify"]
    H --> I{"帳號鎖定中？"}
    I -- 是 --> J(["請稍後再試"])
    I -- 否 --> K{"驗證碼有效？"}
    K -- 是 --> L["lineAuth 寫入已驗證"]
    L --> C
    K -- 否 --> M["累計失敗次數<br/>連錯 5 次鎖定 15 分鐘"]
    M --> G
```

**管理者例行作業**

```mermaid
flowchart TD
    A(["季度換碼<br/>broadcast_code.py 部門名稱"]) --> B["Cloud Functions admin_rotate_code"]
    B --> C[("Firestore verificationCodes<br/>同部門舊碼停用，新碼 90 天有效")]
    B --> D(["印出新驗證碼<br/>人工張貼到院內公佈欄"])
    E(["季度覆核<br/>import_roster.py 名單.csv"]) --> F["Cloud Functions admin_import_roster<br/>比對已驗證同仁與在職名單"]
    F --> G["印出差異報告"]
    G --> H{"加上 --commit？"}
    H -- 否 --> I(["只看報告，不撤銷"])
    H -- 是 --> J[("Firestore lineAuth<br/>撤銷已離職同仁")]
```

已完成並實測：Cloud Functions 五支端點（`verify`／`stores`／`admin_push_stores`／`admin_rotate_code`／`admin_import_roster`）部署上線、`store/web/liff/index.html` 部署上線、真實 LINE 帳號走完「加好友 → 輸入姓名+驗證碼 → 查詢」全流程、`store/web/index.html` 正式切換成附加入 LINE@ 好友 QR Code 的說明頁（圖文選單「特約商店查詢」已在 LINE Official Account Manager 設定好連到 LIFF 頁，非本專案程式碼處理）、正式站殘留的公開 `stores.json` 已刪除。

**重新部署 Cloud Functions（改程式碼後才需要）：**

```powershell
cd firebase
firebase deploy --only functions
```

如果改到 `firestore.rules`/`firestore.indexes.json`，記得加上 `firestore:rules,firestore:indexes`。secrets（`ADMIN_SHARED_SECRET`、`LINE_LOGIN_CHANNEL_ID`、`BULLETIN_SECRET_SLUG`、`LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN`）已經設定在 Cloud Functions 那端，改密鑰才需要重跑 `firebase functions:secrets:set 密鑰名稱`。

**`firebase/functions/.env`（部署 Cloud Functions 用，跟著程式碼一起部署，不是 secret）：**

```
ALLOWED_ORIGIN=https://hlm.tzuchi.com.tw
BULLETIN_BASE_URL=（Ubuntu 網站伺服器上，公告 JSON 所在目錄的網址前綴，見「功能五」）
STORAGE_BUCKET_NAME=hlwelfare.firebasestorage.app
```

> 這個變數不能叫 `FIREBASE_STORAGE_BUCKET`——`firebase deploy` 會拒絕 `.env` 裡以 `FIREBASE_`／`X_GOOGLE_`／`EXT_`／`KIT_` 開頭的變數名稱（保留字首），實測部署失敗才改名為 `STORAGE_BUCKET_NAME`。

**`.env`（根目錄，本機腳本用，不含任何 Firebase 憑證）：**

```
STORE_AUTH_FUNCTIONS_BASE_URL=https://us-central1-hlwelfare.cloudfunctions.net
ADMIN_SHARED_SECRET=（要跟 Cloud Functions 那端 ADMIN_SHARED_SECRET secret 的值一致）
LIFF_ID=2011285225-tzE9fFFl
STORE_LIFF_URL=https://liff.line.me/2011285225-tzE9fFFl
```

**例行操作：**

```powershell
# 把最新特約商店清單同步到 Firestore（給 LIFF 查詢頁用，取代 deploy_store.py 平常的角色）
venv32\Scripts\python.exe store\sync_stores_to_firestore.py

# 換一組新的期效性驗證碼並印出來（季度執行）。公告本身透過院內另一個 Notes 公佈欄
# 資料庫人工張貼，不是本專案程式碼處理的範圍。第一個參數是部門/情境名稱，純粹自己
# 追蹤用，不同名稱各自獨立換碼、互不影響。
venv32\Scripts\python.exe store\broadcast_code.py 職工福利小組

# 季度在職名單覆核：先 dry-run 看報告，確認沒問題再加 --commit 真的撤銷
venv32\Scripts\python.exe store\import_roster.py 名單.csv
venv32\Scripts\python.exe store\import_roster.py 名單.csv --commit

# 把 LIFF 驗證頁部署到 Ubuntu 主機（改了 store/web/liff/index.html 才需要重跑）
venv32\Scripts\python.exe store\deploy_liff.py
```

**尚未完成**（見 `sdd3.md` §9、§10）：連續打錯驗證碼會不會真的鎖定，還沒有拿真實 Firestore 環境測過（需要一個尚未驗證過的 LINE 身分才能測）；季度在職名單真實欄位格式尚未確認。

---

## 功能五：福利公告查詢（`bulletin/`）

從院內公佈欄（`mdabulletin.nsf`）匯出「職工福利行政小組」發布、尚未過期的公告（含內嵌圖片），部署一個限本院同仁使用的查詢頁。跟特約商店查詢頁共用同一套 LINE@ + LIFF 身分驗證（sdd3.md §5），但公告資料**不進 Firebase**，存在 Ubuntu 網站伺服器一個沒有任何頁面連結、路徑是亂碼的目錄下——Cloud Functions 的 `bulletin` 端點驗證身分通過後才代替使用者去抓那個網址，詳見 `sdd4.md`。

```mermaid
flowchart TD
    A(["bulletin/deploy_bulletin.py<br/>或 sync_all.py"]) --> B[("Notes mdabulletin.nsf")]
    B --> C["匯出未過期公告<br/>bulletin.json 與內嵌圖片"]
    C --> D["清空遠端 images 後用 scp 上傳"]
    D --> E[("Ubuntu 網站伺服器<br/>亂碼路徑目錄")]
    F(["同仁開啟圖文選單<br/>福利公告 LIFF 頁"]) --> G["Cloud Functions bulletin"]
    G --> H{"lineAuth 已驗證？"}
    H -- 否 --> I(["先完成身分驗證<br/>流程同功能四"])
    H -- 是 --> J["由雲端代為讀取 bulletin.json"]
    E --> J
    J --> K(["顯示公告與圖片"])
```

```powershell
venv32\Scripts\python.exe bulletin\deploy_bulletin.py
venv32\Scripts\python.exe store\deploy_liff.py
```

**`.env` 新增欄位：**

```
BULLETIN_SECRET_SLUG=（存取控制用的隨機路徑，本機跟 Cloud Functions 的 secret 要一致）
BULLETIN_LIFF_ID=（bulletin.html 專用的第二個 LIFF app ID，見下方說明）
```

**圖文選單設定注意事項 / 為什麼 bulletin.html 需要自己的 LIFF app**：一開始曾經想讓「福利公告查詢」共用特約商店查詢頁那組 `LIFF_ID`，直接連完整網址 `https://hlm.tzuchi.com.tw/store/liff/bulletin.html` 繞過短網址（因為一個 LIFF ID 只能登記一個 Endpoint URL，短網址 `https://liff.line.me/{LIFF_ID}` 固定指向特約商店查詢頁）。**這個做法實際上行不通**：LIFF SDK 會把用完整網址直接開啟的頁面判斷成「外部瀏覽器」（`liff.isInClient()` 是 `false`），沒辦法沿用 LINE App 本身的登入狀態，會一直卡在「LINE 登入狀態已失效」，重灌 LINE、清快取、刪 Firestore 綁定紀錄都沒用。

正確做法是在 LINE Developers Console **同一個 LINE Login Channel** 底下另外建立第二個 LIFF app，Endpoint URL 設成 `https://hlm.tzuchi.com.tw/store/liff/bulletin.html`，把拿到的 LIFF ID 填進 `.env` 的 `BULLETIN_LIFF_ID`，圖文選單的「福利公告查詢」按鈕改連這組新 LIFF app 的短網址 `https://liff.line.me/{BULLETIN_LIFF_ID}`。因為兩個 LIFF app 是同一個 Channel，`verify_line_id_token()` 驗證出來的 `sub`（LINE 使用者 ID）相同，Firestore 的驗證綁定狀態（`lineAuth/{sub}`）兩邊共用，同仁不需要分別驗證兩次。

**同時同步特約商店 + 福利公告**：Lotus 資料兩邊都更新完，不想分兩次下指令的話可以用根目錄的 `sync_all.py`，一次跑完 `store/sync_stores_to_firestore.py` + `bulletin/deploy_bulletin.py`：

```powershell
venv32\Scripts\python.exe sync_all.py
```

---

## 功能六：特約商店線上申請（`store/`，見 `sdd5.md`）

取代原本 `store/web/join.html` 純聯絡資訊頁的做法：店家在 `store/web/apply.html` 線上填表申請加入特約（含優惠內容、優惠適用期間「長期有效／至指定日期止」）；職工福利小組用 `apply_review.py` 互動式審核（含 §4.10 統一編號真實性查證），核准後 `generate_contracts.py` 把申請資料套進**特約商店同意書**產生 PDF；職工福利行政小組把同意書 PDF（另存在 `store/output/同意書/`）用 Email 附件寄給店家，店家蓋上商店印鑑及代表人簽章後**直接回信**即可，收到後用 `apply_review.py --complete <申請編號>`（`menu.py`「收到店家回信，標記完成」）標記完成；店家仍可在 `apply_status.html` 查詢審核進度（2026-10-28 起網頁上傳與 LINE 回傳停用，見 `sdd5.md` §4.7.2）；職工福利小組核對已蓋章就結案，**本院不用再用印、回傳最終檔案**。**Phase 1、Phase 2、Phase 3 都已部署到正式環境，核心流程用真實資料/真實 LINE 帳號驗收通過**（2026-09-14）；2026-10 起合約書改為同意書（`sdd5.md` §4.5.1），詳見 `sdd5.md` §7 各項勾選狀態。

```mermaid
flowchart TD
    A(["店家填寫 apply.html"]) --> B["Cloud Functions apply<br/>欄位驗證、IP 頻率限制"]
    B --> C[("Firestore storeApplications<br/>狀態 pending")]
    C --> D["LINE 提醒管理者審查"]
    D --> E{"apply_review.py 審核<br/>含統一編號查證"}
    E -- 婉拒 --> F(["rejected"])
    E -- 核准 --> G["generate_contracts.py<br/>Word 套版產生同意書 PDF"]
    G --> H["上傳 PDF、回寫下載網址<br/>狀態 contract_ready"]
    H --> I["職工福利小組用 Email 寄給店家"]
    I --> J{"店家蓋章後回信？"}
    J -- 放棄或不受理 --> K(["apply_review.py --abandon<br/>abandoned"])
    J -- 已回信 --> L["人工核對商店印鑑、代表人簽章"]
    L --> M["apply_review.py --complete<br/>狀態 completed"]
    M --> N(["到 Notes 新增店家<br/>再執行 sync_all.py 同步"])
    O(["店家開 apply_status.html<br/>輸入申請編號與查詢碼"]) -.-> C
```

```powershell
# 部署 apply.html / apply_status.html 到 Ubuntu 網站伺服器
venv32\Scripts\python.exe store\deploy_apply.py

# 互動式審核目前 pending 的申請
venv32\Scripts\python.exe store\apply_review.py

# 純瀏覽其他狀態的申請（不會進入審核提示）
venv32\Scripts\python.exe store\apply_review.py --status approved

# 一次性：把 template-consent.docx（同意書原稿）轉成含 {{...}} 佔位符的套版範本（同意書改版才需要重跑）
venv32\Scripts\python.exe store\prepare_consent_template.py

# 把已核准的申請套版產生同意書 PDF、上傳、回寫下載網址
venv32\Scripts\python.exe store\generate_contracts.py
```

**`.env` 新增欄位**（`generate_contracts.py` 用，組出同意書 PDF 對外的下載網址）：

```
STORE_PUBLIC_BASE_URL=https://hlm.tzuchi.com.tw/store
```

**Cloud Functions 新增端點**（`firebase/functions/main.py`）：`apply`（公開，店家送出申請）、`application_status`（公開，查詢進度）、`upload_signed_file`（2026-10-28 起停用，一律回 410 `upload_disabled`；原為店家在查詢頁上傳蓋好章的同意書，見 `sdd5.md` §4.7.1、§4.7.2）、`download_file`（公開＋admin，下載店家自有合約書／用印回傳掃描檔）、`admin_list_applications`／`admin_review_application`／`admin_mark_contract_ready`／`admin_update_status`（admin-only，分別給 `apply_review.py`／`generate_contracts.py` 呼叫）、`line_webhook`（公開但驗證 LINE 簽章，處理店家 LINE 身分綁定與用印檔案接收，見下方）。這是本專案第一次用到 **Firebase Storage**（店家上傳的自有合約書、LINE 回傳的用印掃描檔都存在這裡，bucket 規則整個鎖死，只有 Admin SDK 能讀寫），`firebase/functions/.env` 需新增 `STORAGE_BUCKET_NAME`（原本想叫 `FIREBASE_STORAGE_BUCKET`，但 `firebase deploy` 會拒絕 `.env` 裡以 `FIREBASE_` 開頭的變數名稱，實測部署失敗才改名）。

**新申請 LINE 即時提醒**（2026-10-29 上線）：`apply` 把申請存進 Firestore 後，推一則 LINE 給管理者（店名、類別、申請編號，不含負責人／電話／Email），提醒執行 `menu.py`「審核待審申請」。用的是跟打卡、到期提醒**同一個通知 bot**，不是店家用的「花蓮職工福利行政小組」官方帳號；憑證設成 Cloud Functions 的 secret（值跟根目錄 `.env` 的 `LINE_CHANNEL_TOKEN`／`LINE_USER_ID` 相同）：

```bash
cd firebase
npx firebase-tools functions:secrets:set ADMIN_NOTIFY_LINE_TOKEN
npx firebase-tools functions:secrets:set ADMIN_NOTIFY_LINE_USER_ID
npx firebase-tools deploy --only functions:apply
```

推播失敗只記 log（`line_messaging.push_admin_text`），不影響店家送出申請。之後換通知 bot 的 token 時，`.env` 跟這兩個 secret 都要更新。

**統一編號查證的已知限制**（`store/tax_id_lookup.py`，見 `sdd5.md` §4.10、§6）：「統編查公司名稱」（公司登記）實測免申請即可用；「商業統一編號查商號名稱」（商業/商號登記，特約商店裡更常見的類型）實測需要向經濟部申請 IP 白名單才能用，這台機器目前還沒申請，`apply_review.py` 審核時會清楚顯示「查證功能未開通」，不會誤判成「查無登記資料」。

### LINE 官方帳號身分綁定與用印回傳（`line_webhook`，已部署並實測通過）

> **2026-10-28 起停用**：同意書改用 Email 寄送、店家直接回信，網頁上傳與下面的 LINE 綁定回傳都已停用（`line_webhook` 只驗證簽章、不處理事件），見 `sdd5.md` §4.7.2。以下保留原設計與部署紀錄備查。

店家核准後加入「花蓮職工福利行政小組」LINE 官方帳號，在聊天視窗輸入「申請編號 查詢碼」完成身分核對，之後直接在同一個對話傳回用印完成的掃描檔即可，不用寄 Email——詳見 `sdd5.md` §4.7、§4.8。

```powershell
# 職工福利小組人工核對店家回傳的同意書（商店印鑑、代表人簽章），確認後標記完成
venv32\Scripts\python.exe store\apply_review.py --status merchant_signed

# 把指定申請標記為放棄/不予受理
venv32\Scripts\python.exe store\apply_review.py --abandon 20260909-03

# 店家忘了申請編號/查詢碼：用店名、統編、電話等搜尋，顯示申請編號與查詢碼（告知前請先核對對方身分）
venv32\Scripts\python.exe store\apply_review.py --find 23456789
```

**部署設定過程**（這是本專案第一次用到 Messaging API 的 webhook 接收模式，`sdd3.md`/`sdd4.md` 只用 LIFF + push；已完成，記錄供未來參考）：
1. 「花蓮職工福利行政小組」這個 LINE 官方帳號**原本沒有啟用 Messaging API**（只有 `sdd3.md` LIFF 用的 LINE Login 頻道）——要到 **LINE Official Account Manager**（`manager.line.biz`，不是 LINE Developers Console）→ 設定 → Messaging API → 按「啟用 Messaging API」，才會多出一個獨立的 Messaging API 頻道。
2. 該頻道取得 **Channel Secret**、產生 **Channel Access Token**——這兩組是全新憑證，跟 `sdd3.md` 既有的 `LINE_LOGIN_CHANNEL_ID`（LIFF 登入用）、根目錄 `.env` 的 `LINE_CHANNEL_TOKEN`（功能一打卡通知用，不同的 LINE 帳號）都不是同一組，不能混用，設成 Cloud Functions 的 secret：
   ```powershell
   firebase functions:secrets:set LINE_CHANNEL_SECRET
   firebase functions:secrets:set LINE_CHANNEL_ACCESS_TOKEN
   ```
3. 部署後把 Webhook 網址（`https://us-central1-hlwelfare.cloudfunctions.net/line_webhook`）貼回 **LINE Official Account Manager**「設定 → Messaging API」頁面的 Webhook 網址欄位並儲存，再到「設定 → 回應設定」把 **Webhook** 開關打開（這個開關就在 OA Manager 本身，不需要另外去 LINE Developers Console）。
4. 「自動回應訊息」記得關閉，避免跟 `line_webhook` 自己的回覆邏輯衝突；「加入好友的歡迎訊息」不影響（`line_webhook` 只處理 message 事件，不處理 follow 事件），可以留著。

**新增 Firestore collection**：`merchantLineAuth`（身分綁定）、`merchantBindAttempts`（防暴力猜測節流，跟 `codeAttempts` 同一套精神）。

---

## 功能七：個人薪資條統計（`payslip/`，見 `sdd6.md`）

從 `hladmin2/medicine/Tzuchi` 上的「電子薪資條」資料庫（`elsPayment.nsf`，View「所有薪資條」）讀出本人所有薪資條（每月薪資條＋獎勵金），整理成 CSV 並畫兩張長條圖。資料庫有讀者欄位，用自己的 Notes ID 只讀得到自己的薪資條。

```mermaid
flowchart TD
    A(["payslip/export_payslip.py<br/>需先關閉 Notes 用戶端"]) --> B[("Notes elsPayment.nsf<br/>只讀得到本人薪資條")]
    B --> C["解析每張薪資條的明細項目"]
    C --> D["輸出 payslip.csv"]
    D --> E{"明細加總等於合計？"}
    E -- 否 --> F["畫面列出不符的年月"]
    E -- 是 --> G["make_payslip_chart.py"]
    F --> G
    H(["只重畫圖<br/>make_payslip_chart.py"]) --> G
    G --> I(["payslip_monthly.png<br/>payslip_yearly.png"])
```

```bash
# 匯出 CSV，完成後自動畫長條圖（需先關閉 Notes 用戶端）
venv32\Scripts\python.exe payslip\export_payslip.py

# 只用現有 CSV 重畫長條圖（不讀 Notes）
venv32\Scripts\python.exe payslip\make_payslip_chart.py
```

也可從 `menu.py`「個人薪資條」執行。輸出都在 `payslip/output/`：

| 檔案 | 內容 |
|---|---|
| `payslip.csv` | 每張薪資條一列：年月、發薪日、表單、部門、應發／應扣／實發合計，加上各明細項目（扣項為負數）；UTF-8 with BOM，Excel 直接開 |
| `payslip_monthly.png` | 每月實發金額，同月有獎勵金時疊在月薪上方 |
| `payslip_yearly.png` | 每年應發依五大類堆疊（本薪、加給津貼、加班／積休、績效獎金、年終與其他獎金），頂端標實發合計 |

- **隱私**：本 repo 是公開的，`payslip/output/` 已列入 `.gitignore`；身分證字號、銀行帳號欄位不輸出；匯出時畫面只印筆數、年月範圍與核對結果，不印金額。
- **核對**：每筆明細加總都會跟薪資條上的應發／應扣／實發合計比對，不符會列出年月。明細分在兩個欄位（`fd_ItmeNamePay` 固定項目、`fd_OtherPayment` 績效獎金／加班費／停車費等），只讀其中一個會對不上。
- 新的明細項目名稱若不含既有關鍵字，長條圖會歸到「其他」，需要時調整 `make_payslip_chart.py` 的 `CATEGORIES`。

---

## 工具腳本

| 檔案 | 說明 |
|---|---|
| `menu.py` | 工具腳本選單：`python menu.py` 顯示所有常用工具與簡述，輸入編號即執行（自動用 `venv32` 直譯器；新增工具只要在檔案內的 `MENU` 加一筆） |
| `webui/` | 工具網頁（`sdd8.md`）：雙擊桌面「自動化工具」捷徑開啟。首頁列出今天要處理的事（特約申請、新聞稿待確認、到期店家、驗證碼效期），另有特約商店申請後台、操作說明；「所有工具」可點選執行 `menu.py` 的所有工具（只聽 127.0.0.1，可在網頁上回答工具的提問）；換電腦時執行 `venv32\Scripts\python.exe webui\create_shortcut.py` 重建捷徑，啟動失敗看 `webui/server.log` |
| `check_notes.py` | 列出 hmsign.nsf 所有 View（維護用） |
| `inspect_news.py` | 列出 mddpdoc.nsf 的 View、Form 及第一筆欄位（維護用） |
| `news_dxl.py` | 共用模組：依 DXL 順序解析新聞稿 Body，存圖片並產生 `layout.json`（`query_news.py` 用） |
| `news_daily.py` | 新聞稿＋日誌自動上稿：擷取 → 上傳 → LINE 通知，排程用（見「功能三」） |
| `joomla_kinds.py` | 共用設定：新聞稿／日誌各自的 Notes View、本機資料夾、Joomla 分類、圖片資料夾、別名、標題整理規則（`--kind` 用），以及內文略過規則 `SKIP_LINE` |
| `x_draft.py` | 新聞稿 → LINE 選文 → 英文 X 貼文草稿（本機 Qwen 或 Claude），送雲端由 LINE 審核；也處理重寫、圖片預存、官網下架、狀態查詢（見 `sdd7.md`），本機不會發文（單元測試 `test_x_draft.py`） |
| `x_text.py` | 共用模組：X 加權字數、網址偵測、組貼文全文（單元測試 `test_x_text.py`） |
| `x_glossary.json` | 英文 X 貼文的譯名表 |
| `query_checkin.py` | 查詢指定日期區間的打卡紀錄 |
| `store/inspect_store.py` | 列出 ContributingStore.nsf（特約商店）的 View、Form 及各 View 第一筆欄位（維護用） |
| `store/notes_store.py` | 共用模組：讀取未作廢、未過期的特約商店清單 |
| `store/query_store.py` | 互動式查詢特約商店，可依類別篩選、選擇性輸出 CSV |
| `store/export_store_json.py` | 匯出特約商店清單成 `store/output/stores.json`（給查詢頁用） |
| `store/deploy_store.py` | 匯出 JSON 並透過 SSH 金鑰部署查詢頁到 Ubuntu 網站伺服器 |
| `store/sync_stores_to_firestore.py` | 把特約商店清單同步到 Firestore，供存取控制上線後的 `/stores` API 使用 |
| `store/broadcast_code.py` | 換一組新的期效性驗證碼並印出來，供人工張貼到院內公佈欄；不同部門/情境各自獨立換碼 |
| `store/import_roster.py` | 匯入季度在職名單，覆核已驗證的 LINE 使用者是否還在職（預設 dry-run，`--commit` 才真的撤銷） |
| `store/deploy_liff.py` | 部署 `store/web/liff/` 底下所有 LIFF 頁面（`index.html`、`bulletin.html`）到 Ubuntu 網站伺服器 |
| `bulletin/inspect_bulletin.py` | 列出 mdabulletin.nsf 公佈欄的 View，並找「職工福利行政小組」發的公告欄位（維護用） |
| `bulletin/notes_bulletin.py` | 共用模組：讀取「職工福利行政小組」未過期的公告，含內嵌圖片擷取 |
| `bulletin/deploy_bulletin.py` | 匯出公告 JSON + 圖片，透過 SSH 金鑰部署到 Ubuntu 網站伺服器（見「功能五」） |
| `sync_all.py` | 一次跑完 `store/sync_stores_to_firestore.py` + `bulletin/deploy_bulletin.py`，Lotus 資料更新後的日常同步用這支就好 |
| `store/deploy_apply.py` | 部署 `store/web/apply.html`、`apply_status.html` 到 Ubuntu 網站伺服器（見「功能六」） |
| `store/apply_review.py` | 互動式審核特約商店線上申請，含統一編號查證提示；`--complete` 店家 Email 回信後標記完成、`--status merchant_signed` 核對 10/28 前店家已在網頁或 LINE 回傳的舊件、`--abandon` 標記放棄、`--find` 用店名/統編/電話搜尋顯示申請編號與查詢碼（店家忘記時用） |
| `store/tax_id_lookup.py` | 共用模組：呼叫經濟部開放資料 API 查證統一編號是否真實存在 |
| `store/prepare_consent_template.py` | 一次性把 `template-consent.docx`（特約商店同意書原稿）轉成含 `{{...}}` 佔位符的套版範本 `templates/consent_template.docx`，同意書改版才需要重跑（純 Python 改 docx，不需要開 Word） |
| `store/preview_contract.py` | 用假資料快速套一次同意書並自動開啟 PDF（`--until` 預覽「至指定日期止」），改範本後排版調整/確認用，不需要 Firebase/SSH 相關 `.env` 設定 |
| `store/generate_contracts.py` | 把已核准的申請套版產生同意書 PDF，上傳到網站伺服器並回寫下載網址；另存一份到 `store/output/同意書/` 供 Email 附件用 |
| `store/expiry_report.py` | 列出已過期、60 天內到期的特約商店，並檢查查詢頁驗證碼效期；排程「特約商店到期提醒」每個工作日 17:45 執行，有新項目時發 LINE |
| `store/make_announcement.py` | 產生新增特約商店的全院公告圖（`--from-notes 店名關鍵字`） |
| `payslip/inspect_payslip.py` | 列出 elsPayment.nsf（電子薪資條）的 View 與前兩筆文件欄位（維護用，只印畫面） |
| `payslip/export_payslip.py` | 匯出本人薪資條成 `payslip/output/payslip.csv`，並自動畫長條圖（見「功能七」） |
| `payslip/make_payslip_chart.py` | 依 `payslip.csv` 畫每月、每年長條圖（Pillow，不讀 Notes） |

---

## 待辦事項

### Joomla 上傳功能（進行中）

- [x] ~~安裝 `System - Web Services` 外掛~~：查證後 Joomla 4/5 核心沒有這個外掛，API 外掛本來就都已啟用。真正原因（2026/10/12 排除）：
  - Apache `security.conf` 封鎖所有 `/api/.../v1/`（403）→ 加白名單 `10.16.92.34`，只開放文章、媒體兩支 API
  - Apache 吃掉 `Authorization` 標頭（401）→ 改用 `X-Joomla-Token` 標頭
  - 圖片路徑少了 `local-images:` 前綴，會存到 `images/images/...` → 已修正
- [x] 上傳前查重（2026/10/12：09/17、09/18、09/21、09/23 四篇已人工上稿，查重後只記 ID；人醫心傳兩篇標 `joomla_skip`）
- [x] 網站伺服器設 ModSecurity 例外（`/etc/modsecurity/joomla-waf-rules.conf`，rule id 1000100）
- [x] 完整測試上傳流程（2026/10/12：建立草稿 4714～4717，分類 8，圖片位置、圖說、摘要圖片正常）
- [ ] 至 Joomla 後台確認草稿文章內容與圖片顯示正確
- [ ] 審核草稿後手動發佈，確認前台顯示正常

### 清理

- [x] 刪除 `test_image_extract.py`（開發期間的診斷腳本，已無用途）
- [x] 刪除 `debug_portal.py`、`test_portal_line.py`（開發期間的診斷腳本，已無用途）

---

## 注意事項

- **Notes 必須安裝在系統上**，但不需要保持開啟或登入；`Initialize(password)` 會直接透過後端 COM API 建立 session
- **HCL Notes 12 用戶端開著時，腳本會失敗**（`Notes 錯誤: ID 檔被其它的處理鎖住`）：用戶端會佔住 ID 檔，跟舊的 Lotus Notes 8.5.3 行為不同，執行腳本（含打卡排程）前要先關閉用戶端；`Initialize("")` 不帶密碼也不會沿用用戶端登入狀態，而是卡在主控台等輸入密碼
- win32com 存入 datetime 時會自動轉 UTC，程式內已用 `+timedelta(hours=8)` 補回台灣時區
- 打卡文件建立後**無法刪除或修改**（ACL 限制），請確認時間正確再執行
- `upload_joomla.py` 使用 `verify=False` 略過 SSL 驗證（因應醫院內網自簽憑證）
- Portal 登入改用 `http.client` 直接發送，避免 urllib3 的 ALPN 協商與院內 pfSense 不相容
