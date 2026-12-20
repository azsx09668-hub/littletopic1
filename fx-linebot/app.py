# -*- coding: utf-8 -*-
"""
換匯最佳銀行 → Google Sheet → LINE 推播（Gradio + PWA + RWD）

流程：
1. 抓取 Yahoo 股市「換匯最佳銀行」匯率
2. （可選）寫入你的 Google Sheet
3. 依「投放幣別數 / 投放則數」排版後預覽
4. 確認後以 LINE Messaging API 廣播給所有好友

部署：Render（見 README.md）
啟動：uvicorn app:app --host 0.0.0.0 --port $PORT
"""
import json
import os
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import gradio as gr
import gspread
import pandas as pd
import requests
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from linebot.v3.messaging import (
    ApiClient,
    BroadcastRequest,
    Configuration,
    MessagingApi,
    TextMessage,
)

# ===================== 設定 =====================
BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
URL = "https://tw.stock.yahoo.com/currency-converter"
TZ = ZoneInfo("Asia/Taipei")
LINE_MAX_MESSAGES = 5      # LINE 單次廣播最多 5 則
LINE_MAX_CHARS = 5000      # 單則文字上限
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9",
}
COLUMNS = ["外幣", "最佳銀行", "資料時間", "即期買入", "即期賣出", "現金買入", "現金賣出"]
NUM_COLS = ["即期買入", "即期賣出", "現金買入", "現金賣出"]


# ===================== 爬蟲 =====================
def fetch_html(url: str = URL) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    return resp.text


def find_rows(soup: BeautifulSoup):
    header = soup.find("div", string=lambda s: s and s.strip() == "外幣")
    if header is None:
        raise RuntimeError("找不到『外幣』表頭，網頁結構可能已改版")
    node = header
    while node.parent is not None:
        node = node.parent
        for tag in ("li", "tr"):
            rows = [
                r for r in node.find_all(tag)
                if len(list(r.stripped_strings)) == len(COLUMNS)
            ]
            if len(rows) >= 5:
                return rows
    raise RuntimeError("找不到資料列，網頁結構可能已改版")


def parse(html: str) -> pd.DataFrame:
    soup = BeautifulSoup(html, "html.parser")
    records = [list(r.stripped_strings) for r in find_rows(soup)]
    df = pd.DataFrame(records, columns=COLUMNS)
    for col in NUM_COLS:
        df[col] = pd.to_numeric(df[col].replace("-", float("nan")), errors="coerce")
    return df


# ===================== Google Sheet =====================
def get_gspread_client(sa_file: str | None) -> gspread.Client:
    """優先順序：上傳的 JSON → 環境變數 GOOGLE_SERVICE_ACCOUNT_JSON → service_account.json"""
    if sa_file:
        info = json.loads(Path(sa_file).read_text(encoding="utf-8"))
        return gspread.service_account_from_dict(info)
    env_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if env_json:
        return gspread.service_account_from_dict(json.loads(env_json))
    local = BASE_DIR / "service_account.json"
    if local.exists():
        return gspread.service_account(filename=str(local))
    raise RuntimeError(
        "找不到 Google 服務帳戶金鑰：請上傳 JSON，或在 Render 設定環境變數 GOOGLE_SERVICE_ACCOUNT_JSON"
    )


def update_google_sheet(sheet_id: str, sa_file: str | None, df: pd.DataFrame) -> str:
    gc = get_gspread_client(sa_file)
    ws = gc.open_by_key(sheet_id).sheet1
    values = [df.columns.tolist()] + df.astype(object).where(df.notna(), "").values.tolist()
    ws.clear()
    ws.update(range_name="A1", values=values, value_input_option="USER_ENTERED")
    return ws.spreadsheet.title


# ===================== LINE 訊息排版 =====================
def _num(v) -> str:
    if pd.isna(v):
        return "－"
    s = f"{v:.4f}".rstrip("0")
    if len(s.split(".")[1]) < 2:
        s = f"{v:.2f}"
    return s


def _short_time(t: str) -> str:
    """'2026/12/20 10:05' → '10:05'；格式不明時原樣返回"""
    t = str(t).strip()
    return t.split()[-1] if " " in t else t


def _format_row(r: pd.Series) -> str:
    return (
        f"▍{r['外幣']}\n"
        f"🏦 {r['最佳銀行']}　🕒 {_short_time(r['資料時間'])}\n"
        f"即期　買 {_num(r['即期買入'])}　賣 {_num(r['即期賣出'])}\n"
        f"現金　買 {_num(r['現金買入'])}　賣 {_num(r['現金賣出'])}"
    )


def build_messages(df: pd.DataFrame | None, top_n: int, msg_count: int) -> list[str]:
    if df is None or df.empty:
        return []
    top_n = max(1, min(int(top_n), len(df)))
    rows = [_format_row(r) for _, r in df.head(top_n).iterrows()]
    msg_count = max(1, min(int(msg_count), LINE_MAX_MESSAGES, len(rows)))

    # 平均分配到各則訊息
    base, extra = divmod(len(rows), msg_count)
    chunks, i = [], 0
    for k in range(msg_count):
        size = base + (1 if k < extra else 0)
        chunks.append(rows[i:i + size])
        i += size

    now = datetime.now(TZ).strftime("%Y/%m/%d %H:%M")
    sep = "\n┈┈┈┈┈┈┈┈┈┈┈┈\n"
    messages = []
    for idx, chunk in enumerate(chunks, 1):
        head = f"💱 換匯最佳銀行匯率\n🗓 {now}"
        if msg_count > 1:
            head += f"　({idx}/{msg_count})"
        body = sep.join(chunk)
        foot = "\n\n※ 資料來源：Yahoo 股市，僅供參考，實際以銀行牌告為準。" if idx == msg_count else ""
        text = f"{head}\n━━━━━━━━━━━━\n{body}{foot}"
        messages.append(text[:LINE_MAX_CHARS])
    return messages


def render_preview(messages: list[str]) -> str:
    if not messages:
        return "（尚無資料，請先按「抓取匯率」）"
    return "\n\n".join(
        f"【第 {i} 則・{len(m)} 字】\n{m}" for i, m in enumerate(messages, 1)
    )


def broadcast_line(token: str, messages: list[str]) -> None:
    cfg = Configuration(access_token=token.strip())
    with ApiClient(cfg) as client:
        MessagingApi(client).broadcast(
            BroadcastRequest(messages=[TextMessage(text=m) for m in messages])
        )


# ===================== Gradio 事件 =====================
def on_fetch(sheet_id, sa_file, write_sheet, top_n, msg_count):
    try:
        df = parse(fetch_html())
    except Exception as e:
        traceback.print_exc()
        return None, None, "", f"❌ 抓取失敗：{e}"

    status = f"✅ 抓取成功，共 {len(df)} 筆（{datetime.now(TZ):%H:%M:%S}）"
    if write_sheet:
        if not (sheet_id or "").strip():
            status += "\n⚠️ 已勾選寫入 Google Sheet，但尚未輸入 SHEET_ID，已略過"
        else:
            try:
                title = update_google_sheet(sheet_id.strip(), sa_file, df)
                status += f"\n✅ 已更新 Google Sheet：{title}"
            except Exception as e:
                traceback.print_exc()
                status += f"\n❌ 更新 Google Sheet 失敗：{e}"

    n = min(int(top_n), len(df))
    return df, df, render_preview(build_messages(df, n, msg_count)), status


def on_preview(df, top_n, msg_count):
    return render_preview(build_messages(df, top_n, msg_count))


def on_send(df, token, top_n, msg_count, confirm):
    if df is None:
        return "⚠️ 請先抓取匯率"
    if not (token or "").strip():
        return "⚠️ 請輸入 CHANNEL_ACCESS_TOKEN"
    if not confirm:
        return "⚠️ 請先勾選「確認投放」（廣播會發送給所有好友並計入訊息額度）"
    messages = build_messages(df, top_n, msg_count)
    try:
        broadcast_line(token, messages)
        return f"✅ 已投放 {len(messages)} 則訊息（{datetime.now(TZ):%Y-%m-%d %H:%M:%S}）"
    except Exception as e:
        traceback.print_exc()
        return f"❌ 投放失敗：{e}"


# ===================== 介面（RWD + PWA） =====================
HEAD = """
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#06c755">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="匯率推播">
<link rel="apple-touch-icon" href="/static/icons/icon-192.png">
<script>
if ("serviceWorker" in navigator) {
  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(console.warn);
  });
}
</script>
"""

CSS = """
.gradio-container { max-width: 1100px !important; margin: 0 auto !important;
  padding-left: max(12px, env(safe-area-inset-left)) !important;
  padding-right: max(12px, env(safe-area-inset-right)) !important; }
#title h1 { font-size: clamp(1.3rem, 4vw, 2rem); margin-bottom: .2rem; }
#preview textarea { font-family: ui-monospace, "Noto Sans TC", monospace; line-height: 1.5; }
.primary-btn button, button.primary { min-height: 46px; font-size: 1rem; }
@media (max-width: 768px) {
  .gradio-container { padding-top: 8px !important; }
  .stack-mobile { flex-direction: column !important; }
  .stack-mobile > * { min-width: 100% !important; }
  button { width: 100%; }
}
"""

with gr.Blocks(title="換匯最佳銀行 LINE 推播", theme=gr.themes.Soft(primary_hue="green"),
               css=CSS, head=HEAD, analytics_enabled=False) as demo:
    df_state = gr.State(None)

    gr.Markdown("# 💱 換匯最佳銀行 → LINE 推播\n"
                "抓取 Yahoo 股市匯率 → 更新 Google Sheet → 排版後廣播到 LINE 官方帳號",
                elem_id="title")

    with gr.Row(elem_classes="stack-mobile"):
        with gr.Column():
            gr.Markdown("### ① 資料來源")
            sheet_id = gr.Textbox(label="Google SHEET_ID", placeholder="網址 /d/ 與 /edit 之間那串字元")
            sa_file = gr.File(label="Google 服務帳戶金鑰 JSON（選填；Render 可改用環境變數）",
                              file_types=[".json"], type="filepath")
            write_sheet = gr.Checkbox(label="抓取後寫入 Google Sheet", value=True)
        with gr.Column():
            gr.Markdown("### ② LINE 投放設定")
            token = gr.Textbox(label="LINE CHANNEL_ACCESS_TOKEN", type="password",
                               placeholder="Messaging API 的 Channel access token (long-lived)")
            top_n = gr.Slider(1, 30, value=10, step=1, label="投放幣別數（取前 N 筆）")
            msg_count = gr.Slider(1, LINE_MAX_MESSAGES, value=2, step=1,
                                  label="投放則數（每次廣播最多 5 則）")

    fetch_btn = gr.Button("🔄 抓取匯率", variant="primary", elem_classes="primary-btn")
    status = gr.Textbox(label="狀態", lines=3, interactive=False)

    with gr.Row(elem_classes="stack-mobile"):
        with gr.Column():
            gr.Markdown("### ③ 匯率資料")
            table = gr.Dataframe(interactive=False, wrap=True)
        with gr.Column():
            gr.Markdown("### ④ LINE 訊息預覽")
            preview = gr.Textbox(lines=18, interactive=False, show_copy_button=True,
                                 elem_id="preview", label="將投放的內容")

    gr.Markdown("### ⑤ 投放")
    confirm = gr.Checkbox(label="確認投放（廣播會發給所有好友，並計入 LINE 每月訊息額度）")
    send_btn = gr.Button("📤 投放到 LINE", variant="primary", elem_classes="primary-btn")
    send_status = gr.Textbox(label="投放結果", interactive=False)

    fetch_btn.click(on_fetch, [sheet_id, sa_file, write_sheet, top_n, msg_count],
                    [df_state, table, preview, status])
    for comp in (top_n, msg_count):
        comp.change(on_preview, [df_state, top_n, msg_count], preview)
    send_btn.click(on_send, [df_state, token, top_n, msg_count, confirm], send_status)


# ===================== FastAPI（PWA 檔案 + 掛載 Gradio） =====================
app = FastAPI()
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


app = gr.mount_gradio_app(app, demo, path="/")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", 7860)))
