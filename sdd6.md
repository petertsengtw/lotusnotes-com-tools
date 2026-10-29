# SDD6 — 電子薪資條匯出 CSV 與統計長條圖

規格驅動開發文件。從 Lotus Notes「電子薪資條」資料庫（`elsPayment.nsf`）讀出本人歷年歷月的薪資條，整理成一份 CSV，再依 CSV 畫出統計長條圖。

**實作現況（2026-10-29）**：已完成並實際跑過——`payslip/inspect_payslip.py`（探勘）、`export_payslip.py`（匯出 CSV，明細加總與應發／應扣／實發合計逐筆核對全數一致）、`make_payslip_chart.py`（兩張長條圖）。已加進 `menu.py`「個人薪資條」（匯出時自動接著畫圖）。

---

## 1. 背景與問題

院內薪資條只能在 Notes 裡一張一張打開看。想知道「這幾年薪資怎麼變化」「哪幾個月有加班費、獎金」，要逐月翻、手動抄。資料其實都在 Notes 裡，只是沒有彙整的出口。

## 2. 目標 / 非目標

**目標**
- 讀取 `hladmin2/medicine/Tzuchi` 上的 `elsPayment.nsf`（資料庫標題「電子薪資條」），取出**本人能看到的所有**薪資條文件。
- 每一筆薪資條（一個月一筆；若同月有多筆，例如獎金另發，各自一列）輸出成 CSV 一列：年月、各項應發、各項應扣、實發金額。
- 依 CSV 畫長條圖：每月實發金額長條圖、每年合計長條圖（年度內各主要項目堆疊）。
- 純本機執行，沿用既有 Notes COM 架構（`venv32` + `Lotus.NotesSession` + `.env` 的 `NOTES_PASSWORD`）。

**非目標**
- **不讀他人薪資**：只處理本人 Notes ID 有權限讀到的文件，不嘗試存取其他人的資料。
- **不上傳到任何地方**：不進 Firestore、不寄 LINE、不上網頁伺服器。
- **不做稅務計算或報稅試算**：只做彙整與呈現。
- **不寫回 Notes**：唯讀。

## 3. 隱私與資料保護（最重要）

本 repo 是**公開的 GitHub repo**，薪資資料一旦 commit 就等於公開。

| 規則 | 做法 |
|---|---|
| 輸出檔不進 git | 所有輸出寫到 `payslip/output/`，此資料夾列入 `.gitignore` |
| 程式碼不含資料 | 程式碼、本文件、測試只出現**欄位名稱**，不出現任何實際金額、員工編號、姓名、帳號 |
| 測試用假資料 | 單元測試只用虛構數字 |
| 不在終端機大量印出 | 匯出程式只印筆數、年月範圍與輸出路徑，不印金額明細 |
| 探勘輸出不存檔 | `inspect_payslip.py` 只印到畫面，不寫檔 |

## 4. 設計

### 4.1 架構

```
Notes elsPayment.nsf ──(COM, venv32)──▶ export_payslip.py ──▶ payslip/output/payslip.csv
                                                                     │
                                                    make_payslip_chart.py (Pillow)
                                                                     ▼
                                                payslip/output/payslip_monthly.png
                                                payslip/output/payslip_yearly.png
```

拆成兩支：讀 Notes（需要 32 位元 COM、需關閉 Notes 用戶端）跟畫圖（只讀 CSV，隨時可重畫）分開，改圖表不必重讀 Notes。

畫圖用 **Pillow**：`venv32`（Python 3.14 32 位元）沒有 matplotlib 可用的預編譯套件；Pillow 已安裝（公告圖 `store/make_announcement.py` 在用），字型同樣用微軟正黑體（`msjh.ttc`／`msjhbd.ttc`）。

### 4.2 Notes 資料庫與欄位對應

| 項目 | 值 |
|---|---|
| 伺服器 | `hladmin2/medicine/Tzuchi`（與打卡同一台） |
| 檔名 | `elsPayment.nsf`（標題「電子薪資條」） |
| View | `所有薪資條`——文件有讀者欄位 `fd_Reader`，本人 ID 只看得到自己的薪資條，不必另外過濾 |
| 表單（Form） | `每月薪資條`、`獎勵金`（年終等獎金另發一張） |
| 年月 | `fd_PayYear`、`fd_PayMonth`（文字） |
| 發薪日 | `fd_BankADate`（民國 `YYYMMDD`，轉西元輸出） |
| 合計 | `fd_AddC` 應發、`fd_DelC` 應扣（負數）、`fd_PaymentC` 實發（數字） |
| 明細 | `fd_ItmeNamePay`（固定項目，**欄位名原文就拼成 Itme**）＋ `fd_OtherPayment`（績效獎金、加班費、停車位費用等其他給付／扣款）。**兩個合起來才等於合計**，只讀前者會對不上 |
| 明細字串格式 | `代碼:名稱:會計科目:…(7 個旗標):正負:金額:備註`，以冒號分隔，金額在第 12 段，備註可能含冒號 |
| 是否加密 | 否（靠讀者欄位控管權限） |
| **不輸出的欄位** | `fd_ID`（身分證字號）、`fd_BankAcctNo`（銀行帳號）、`fd_ChnName`、`fd_EleSign` |

其餘 `fd_ItemName1`～`3`、`fd_ItemNameB1`～`3` 等是表單顯示用的拆欄，內容與上面重複，不使用。

**探勘踩到的坑**：第一版探勘用 `AllDocuments` 逐筆統計表單，5 分鐘沒有結果（推測要走過整個伺服器資料庫），改為只從 View 讀前幾筆即可秒出。

### 4.3 CSV 格式

- 編碼 **UTF-8 with BOM**（`utf-8-sig`），Excel 直接開啟不會亂碼。
- 第一列為中文欄位標題；依年月由舊到新排序。
- 固定欄位：`年月`（`YYYY-MM`）、`發薪日`、`表單`（每月薪資條／獎勵金）、`獎金註記`、`部門`、`應發合計`、`應扣合計`、`實發金額`；其後為各明細項目，依項目代碼排序（以實際出現過的項目為準，該筆沒有的項目留空；0 元項目略過；同一張薪資條同名項目相加）。扣項為負數。
- 金額一律存整數（元），不加千分位，方便 Excel 計算。

### 4.4 長條圖

1. **每月實發金額**（`payslip_monthly.png`）：X 軸年月、Y 軸金額；同月有獎勵金時疊在月薪上方（兩色）；年度間畫分隔線；月份多時自動加寬圖片。
2. **每年合計**（`payslip_yearly.png`）：X 軸年度，應發金額依名稱關鍵字分五大類堆疊——本薪（薪津）、加給津貼（加給／津貼）、加班／積休、績效獎金、年終與其他獎金（年終／紅包／其他獎金）；對不上的歸「其他」。長條頂端標年度實發合計，不足 12 個月的年度在年份下方註明月數。

### 4.5 執行方式

```
venv32\Scripts\python.exe payslip\inspect_payslip.py     # 第一次：摸清 View／欄位（只印畫面）
venv32\Scripts\python.exe payslip\export_payslip.py      # 匯出 CSV
venv32\Scripts\python.exe payslip\make_payslip_chart.py  # 畫長條圖
```

執行前須**關閉 Notes 用戶端**（HCL Notes 12 開著時會鎖住 ID 檔，COM 無法登入）。也可從 `menu.py`「個人薪資條」執行。

## 5. 待決事項

1. ~~是否加進 `menu.py`~~：已加（2026-10-29）。
2. 新增明細項目時，若名稱不含既有關鍵字會歸到「其他」，需要時調整 `make_payslip_chart.py` 的 `CATEGORIES`。

## 6. 驗收標準

- [x] `inspect_payslip.py` 能列出 View、表單、欄位名稱
- [ ] `export_payslip.py` 匯出筆數與 Notes 裡看到的薪資條筆數一致
- [ ] 抽查 3 個月份，CSV 金額與 Notes 薪資條畫面一致
- [x] 每筆明細加總等於合計，且 `應發合計 + 應扣合計（負數）= 實發金額`（不符的列印出警告）
- [x] 兩張長條圖中文正常顯示（數字待本人抽查）
- [x] `git status` 看不到 `payslip/output/` 下任何檔案
