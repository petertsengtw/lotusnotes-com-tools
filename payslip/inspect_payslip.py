"""
探勘「電子薪資條」資料庫（elsPayment.nsf）的結構：View、表單、欄位名稱（sdd6.md §4.2）。

只印到畫面、不寫檔。執行前請關閉 Notes 用戶端。
    venv32\\Scripts\\python.exe payslip\\inspect_payslip.py
"""
import os
import sys

import win32com.client
from dotenv import load_dotenv

sys.stdout.reconfigure(encoding="utf-8")
load_dotenv()

SERVER = "hladmin2/medicine/Tzuchi"
DB_PATH = "elsPayment.nsf"
SAMPLE_DOCS = 2

notes = win32com.client.Dispatch("Lotus.NotesSession")
notes.Initialize(os.getenv("NOTES_PASSWORD", ""))
db = notes.GetDatabase(SERVER, DB_PATH)
if not db.IsOpen:
    db.Open(SERVER, DB_PATH)
print(f"資料庫：{db.Title}（{db.FilePath}）", flush=True)

# 不呼叫 AllDocuments／AllEntries.Count：資料庫很大時要逐筆跑過整個伺服器，會卡很久。
print("\n=== View 名稱 ===", flush=True)
views = list(db.Views)
for v in views:
    print(f"  {v.Name}", flush=True)

for v in views:
    if v.Name.startswith("("):
        continue
    doc = v.GetFirstDocument()
    if doc is None:
        continue
    print(f"\n=== View「{v.Name}」前 {SAMPLE_DOCS} 筆文件的欄位 ===", flush=True)
    i = 0
    while doc and i < SAMPLE_DOCS:
        i += 1
        print(f"\n--- 第 {i} 筆：Form={doc.GetItemValue('Form')}, 加密={doc.IsEncrypted}, 建立={doc.Created} ---", flush=True)
        for it in doc.Items:
            if it.Name.startswith("$"):
                continue
            print(f"  [{it.Name}] type={it.Type} = {str(it.Values)[:120]}", flush=True)
        doc = v.GetNextDocument(doc)
    break
