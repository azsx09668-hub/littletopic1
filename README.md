# 換匯最佳銀行 → LINE 推播（Gradio / PWA / RWD）

## 本機執行
    pip install -r requirements.txt
    python app.py        # http://localhost:7860

## Google Sheet 授權
1. Google Cloud 建立服務帳戶，啟用 Google Sheets API 與 Drive API，下載金鑰 JSON
2. 把目標試算表「共用」給服務帳戶的 client_email（編輯者）
3. 介面上傳 JSON，或在 Render 設環境變數 `GOOGLE_SERVICE_ACCOUNT_JSON`（貼 JSON 全文）

## LINE
LINE Developers → Messaging API → 發行 Channel access token (long-lived)，貼到介面。
廣播會發給所有好友，並消耗每月訊息額度。

## 部署到 Render
1. 推上 GitHub
2. Render → New → Blueprint（讀 render.yaml）或 Web Service
   - Build：`pip install -r requirements.txt`
   - Start：`uvicorn app:app --host 0.0.0.0 --port $PORT`
3. 用手機/電腦瀏覽器開網址，選「加到主畫面／安裝」即為 PWA（需 HTTPS，Render 預設提供）
