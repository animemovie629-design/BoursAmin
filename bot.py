# -*- coding: utf-8 -*-
import io, os, re, time, logging, threading
from concurrent.futures import ThreadPoolExecutor
from http.server import HTTPServer, BaseHTTPRequestHandler
import requests, finpy_tse as fpy, matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from codal_helper import (
    normalize_fa, get_profit_loss_report, get_monthly_report, get_codal_reports,
    get_quarterly_metric_report, get_funds_summary, search_product_in_codal,
    draw_fundamental_chart, lookup_ticker, PLOT_LOCK, PERIOD_NAMES
)

try:
    import jdatetime
except ImportError:
    jdatetime = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")

TOKEN = os.environ.get("BOT_TOKEN", "965145901:1CZH6pGPMczZQneWQcTiVW_JgR3K5G6ISuM").strip()
BASE_URL = "https://" + "tapi." + "bale.ai/bot" + TOKEN
POOL = ThreadPoolExecutor(max_workers=8)

USER_STATE = {}
STATE_LOCK = threading.Lock()

MAIN_MENU_KB = {
    "keyboard": [
        [{"text": "اطلاعات سهام 📊"}, {"text": "اطلاعات صندوق‌ها 🏦"}],
        [{"text": "جستجوی محصول 🔍"}]
    ],
    "resize_keyboard": True
}

STOCK_MENU_KB = {
    "keyboard": [
        [{"text": "درآمد عملیاتی"}, {"text": "سود ناخالص"}, {"text": "سود عملیاتی"}, {"text": "سود خالص"}],
        [{"text": "حاشیه سود عملیاتی"}, {"text": "حاشیه سود ناخالص"}, {"text": "حاشیه سود خالص"}],
        [{"text": "P/S"}, {"text": "گزارش ماهانه"}, {"text": "اطلاعات تکمیلی"}, {"text": "P/E"}],
        [{"text": "رفتار صندوق‌ها"}, {"text": "تغییر نماد 🔄"}, {"text": "صفحه اصلی 🏠"}]
    ],
    "resize_keyboard": True
}

FUNDS_MENU_KB = {
    "keyboard": [
        [{"text": "برآیند معاملاتی صندوق‌ها 💰"}, {"text": "صندوق‌های برتر 🏦"}],
        [{"text": "صفحه اصلی 🏠"}]
    ],
    "resize_keyboard": True
}
def set_user_state(chat_id, ticker=None, mode=None):
    with STATE_LOCK:
        st = USER_STATE.setdefault(chat_id, {"ticker": None, "mode": "normal"})
        if ticker is not None: st["ticker"] = ticker
        if mode is not None: st["mode"] = mode

def get_user_state(chat_id):
    with STATE_LOCK:
        return dict(USER_STATE.get(chat_id, {"ticker": None, "mode": "normal"}))

class KeepAlive(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"Bot is running!")
    def log_message(self, *a): pass

def start_keepalive():
    port = int(os.environ.get("PORT", 10000))
    threading.Thread(target=lambda: HTTPServer(("0.0.0.0", port), KeepAlive).serve_forever(), daemon=True).start()

def send_message(chat_id, text, reply_markup=None):
    url = BASE_URL + "/sendMessage"
    for i in range(0, len(text), 3800):
        payload = {"chat_id": chat_id, "text": text[i:i + 3800]}
        if reply_markup and i + 3800 >= len(text):
            payload["reply_markup"] = reply_markup
        try:
            requests.post(url, json=payload, timeout=15)
        except requests.RequestException as e:
            log.warning("sendMessage failed: %s", e)

def send_photo(chat_id, photo_bytes, caption=""):
    data = {"chat_id": chat_id, "caption": caption}
    try:
        requests.post(BASE_URL + "/sendPhoto", files={"photo": ("chart.png", photo_bytes, "image/png")}, data=data, timeout=25)
    except requests.RequestException as e:
        log.warning("sendPhoto failed: %s", e)
def safe_float(x, default=0.0):
    try:
        v = float(x)
        return default if v != v else v
    except (TypeError, ValueError):
        return default

def get_col_value(row, keyword_groups):
    seen = False
    for keywords in keyword_groups:
        for col in row.index:
            if all(k.lower() in str(col).lower() for k in keywords):
                seen = True
                v = safe_float(row[col], 0.0)
                if v > 0: return v
    return 0.0 if seen else None

def jalali_range(days_back=120):
    if jdatetime:
        end = jdatetime.date.today()
        start = end - jdatetime.timedelta(days=days_back)
        return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    return "1403-01-01", "1406-01-01"

def draw_price_chart(ticker):
    try:
        start, end = jalali_range(120)
        hist = fpy.Get_Price_History(stock=ticker, start_date=start, end_date=end, adjust_price=True)
        if hist is None or hist.empty: return None
        recent = hist.tail(45)
        prices = recent['Adj Close'] if 'Adj Close' in recent.columns else recent['Close']
        dates = [str(d)[-5:] for d in recent.index]
        with PLOT_LOCK:
            fig = plt.figure(figsize=(8, 4), dpi=100)
            plt.plot(dates, prices.values, color='#1f77b4', linewidth=2.2, marker='o', markersize=3)
            plt.fill_between(dates, prices.values, min(prices.values), color='#1f77b4', alpha=0.12)
            plt.title(f"Price Trend (Last 45 Days) - {ticker}", fontsize=12, fontweight='bold')
            plt.grid(True, linestyle='--', alpha=0.5); plt.xticks(rotation=45, fontsize=8); plt.tight_layout()
            buf = io.BytesIO(); fig.savefig(buf, format='png'); plt.close(fig); buf.seek(0)
        return buf
    except Exception:
        return None

def show_stock_board(chat_id, text):
    send_message(chat_id, f"⏳ در حال دریافت اطلاعات تابلو «{text}»...")
    row, sugg, err = lookup_ticker(text)
    if err:
        send_message(chat_id, f"⚠️ دریافت تابلو از بورس ممکن نشد ({err})."); return
    if row is None:
        hint = ("\nمنظورتان یکی از این‌ها بود؟ " + "، ".join(sugg)) if sugg else ""
        send_message(chat_id, f"❌ نماد «{text}» پیدا نشد!{hint}"); return

    set_user_state(chat_id, ticker=text, mode="stock")
    t_date = str(row.get('Date', row.get('J-Date', '')))
    t_time = str(row.get('Time', row.get('Last Trade Time', '')))
    if not t_date or t_date == 'nan': t_date = "به‌روز"
    if t_time == 'nan': t_time = ""

    final_p, close_p = safe_float(row.get('Final')), safe_float(row.get('Close'))
    eps, mcap = safe_float(row.get('EPS')), safe_float(row.get('Market Cap'))
    px = final_p or close_p
    b_vol = get_col_value(row, [['buy', 'i', 'vol'], ['buy_i_v']])
    s_vol = get_col_value(row, [['sell', 'i', 'vol'], ['sell_i_v']])
    b_cnt = get_col_value(row, [['buy', 'count', 'i'], ['buy', 'i', 'no'], ['no', 'buy', 'i']])
    s_cnt = get_col_value(row, [['sell', 'count', 'i'], ['sell', 'i', 'no'], ['no', 'sell', 'i']])

    pe = round(final_p / eps, 2) if (eps > 0 and final_p > 0) else ("زیان‌ده" if eps < 0 else "نامشخص")
    s_buy = round((b_vol * px) / (b_cnt * 10_000_000), 1) if (b_vol is not None and b_cnt) else None
    s_sell = round((s_vol * px) / (s_cnt * 10_000_000), 1) if (s_vol is not None and s_cnt) else None
    power = round(s_buy / s_sell, 2) if (s_buy is not None and s_sell) else None
    if b_vol is None or s_vol is None or not px: m_stat = "نامشخص"
    else:
        net_m = round(((b_vol - s_vol) * px) / 10_000_000_000, 2)
        m_stat = f"🟢 ورود {net_m} میلیارد" if net_m > 0 else (f"🔴 خروج {abs(net_m)} میلیارد" if net_m < 0 else "⚪️ تعادل")
    nz = lambda v: "نامشخص" if v is None else v

    reply = (
        f"📊 {text} ({row.get('Name', text)})\n📅 تاریخ تابلو: {t_date} {t_time}\n──────────────\n"
        f"💰 پایانی: {int(final_p):,} | آخرین: {int(close_p):,}\n"
        f"📦 حجم: {int(safe_float(row.get('Volume'))):,} | ارزش بازار: {round(mcap / 1e13, 2)} همت\n"
        f"⚖️ P/E: {pe} (EPS: {eps:g})\n──────────────\n"
        f"🛒 سرانه خرید: {nz(s_buy)} | 🛍 فروش: {nz(s_sell)} م.ت\n"
        f"💪 قدرت خریدار: {nz(power)}\n"
        f"💸 پول حقیقی: {m_stat} تومان\n──────────────\n"
        f"✅ نماد «{text}» انتخاب شد. از دکمه‌های زیر گزارش مورد نظر را انتخاب کنید:"
    )
    send_message(chat_id, reply, reply_markup=STOCK_MENU_KB)
QUARTERLY_BUTTONS = {
    "درآمد عملیاتی": "rev",
    "سود ناخالص": "gross",
    "سود عملیاتی": "op",
    "سود خالص": "net",
    "حاشیه سود عملیاتی": "om",
    "حاشیه سود ناخالص": "gm",
    "حاشیه سود خالص": "nm",
}

def handle_command(chat_id, raw_text):
    text = normalize_fa(raw_text)
    st = get_user_state(chat_id)
    cur_ticker = st.get("ticker")
    mode = st.get("mode")

    if text in ("/start", "صفحه اصلی 🏠", "صفحه اصلی"):
        set_user_state(chat_id, mode="normal")
        send_message(chat_id, "سلام! به دستیار تحلیل بنیادی و تابلوخوانی بورس خوش آمدید.\nلطفاً یکی از گزینه‌های زیر را انتخاب کنید یا نام نماد را بنویسید:", reply_markup=MAIN_MENU_KB)
        return

    if text in ("اطلاعات سهام 📊", "اطلاعات سهام", "تغییر نماد 🔄", "تغییر نماد"):
        set_user_state(chat_id, mode="await_ticker")
        send_message(chat_id, "✍️ لطفاً نام نماد سهم مورد نظر را وارد کنید (مثلاً: فولاد، بیوتیک، شرانل):", reply_markup=MAIN_MENU_KB)
        return

    if text in ("اطلاعات صندوق‌ها 🏦", "اطلاعات صندوق‌ها"):
        set_user_state(chat_id, mode="funds")
        send_message(chat_id, "🏦 بخش صندوق‌های سرمایه‌گذاری؛ گزینه مورد نظر را انتخاب کنید:", reply_markup=FUNDS_MENU_KB)
        return

    if text in ("جستجوی محصول 🔍", "جستجوی محصول"):
        set_user_state(chat_id, mode="await_product")
        send_message(chat_id, "🔍 نام محصول مورد نظر را بنویسید (مثلاً: روغن پایه، شمش، گریس، اوره):", reply_markup=MAIN_MENU_KB)
        return

    if mode == "await_product" and text not in QUARTERLY_BUTTONS:
        set_user_state(chat_id, mode="normal")
        send_message(chat_id, f"⏳ در حال جستجوی محصول «{text}» در گزارش‌های ماهانه کدال...")
        send_message(chat_id, search_product_in_codal(text), reply_markup=MAIN_MENU_KB)
        return

    if text in ("صندوق‌های برتر 🏦", "صندوق‌های برتر"):
        send_message(chat_id, get_funds_summary("info"), reply_markup=FUNDS_MENU_KB); return

    if text in ("برآیند معاملاتی صندوق‌ها 💰", "برآیند معاملاتی صندوق‌ها", "رفتار صندوق‌ها"):
        kb = STOCK_MENU_KB if cur_ticker else FUNDS_MENU_KB
        send_message(chat_id, get_funds_summary("flow"), reply_markup=kb); return

    if text in QUARTERLY_BUTTONS:
        if not cur_ticker:
            send_message(chat_id, "⚠️ ابتدا نام یک نماد را وارد کنید.", reply_markup=MAIN_MENU_KB); return
        m_key = QUARTERLY_BUTTONS[text]
        send_message(chat_id, f"⏳ در حال استخراج سری زمانی فصلی «{text}» برای #{cur_ticker}...")
        rep_txt, chart = get_quarterly_metric_report(cur_ticker, m_key)
        send_message(chat_id, rep_txt, reply_markup=STOCK_MENU_KB)
        if chart: send_photo(chat_id, chart, f"📊 نمودار فصلی {text} - #{cur_ticker}")
        return

    if text in ("گزارش ماهانه", "روند ماهانه"):
        if not cur_ticker:
            send_message(chat_id, "⚠️ ابتدا نام یک نماد را وارد کنید.", reply_markup=MAIN_MENU_KB); return
        send_message(chat_id, f"⏳ در حال تحلیل روند ماهانه #{cur_ticker}...")
        res = get_monthly_report(cur_ticker)
        if isinstance(res, tuple):
            send_message(chat_id, res, reply_markup=STOCK_MENU_KB)
            if res: send_photo(chat_id, res, f"📈 روند فروش ماهانه #{cur_ticker}")
        else: send_message(chat_id, res, reply_markup=STOCK_MENU_KB)
        return

    if text in ("P/S", "پیس", "P/E", "پی ای"):
        if not cur_ticker:
            send_message(chat_id, "⚠️ ابتدا نام یک نماد را وارد کنید.", reply_markup=MAIN_MENU_KB); return
        send_message(chat_id, f"⏳ در حال محاسبه نسبت‌های ارزش‌گذاری و آخرین صورت سود و زیان #{cur_ticker}...")
        res = get_profit_loss_report(cur_ticker)
        if isinstance(res, tuple):
            send_message(chat_id, res, reply_markup=STOCK_MENU_KB)
            c = draw_fundamental_chart(cur_ticker, res)
            if c: send_photo(chat_id, c, f"📊 صورت سود و زیان #{cur_ticker}")
        else: send_message(chat_id, res, reply_markup=STOCK_MENU_KB)
        return

    if text == "اطلاعات تکمیلی":
        if not cur_ticker:
            send_message(chat_id, "⚠️ ابتدا نام یک نماد را وارد کنید.", reply_markup=MAIN_MENU_KB); return
        c_buf = draw_price_chart(cur_ticker)
        if c_buf: send_photo(chat_id, c_buf, f"📈 نمودار روند قیمت تعدیل‌شده #{cur_ticker}")
        send_message(chat_id, get_codal_reports(cur_ticker), reply_markup=STOCK_MENU_KB)
        return

    show_stock_board(chat_id, text)

def safe_handle(chat_id, text):
    try: handle_command(chat_id, text)
    except Exception:
        log.exception("handler crashed for %r", text)
        send_message(chat_id, "⚠️ خطای داخلی رخ داد؛ لطفاً دوباره امتحان کنید.", reply_markup=MAIN_MENU_KB)

def main():
    if not TOKEN or TOKEN == "YOUR_BALE_TOKEN":
        print("❌ توکن ربات تنظیم نشده است!"); return
    start_keepalive()
    me = requests.get(BASE_URL + "/getMe", timeout=10).json()
    if not me.get("ok"):
        print("❌ توکن اشتباه است!"); return
    print(f"✅ ربات {me['result'].get('username')} با منوی کدال ۷۲۴ فعال شد!")
    offset = 0
    while True:
        try:
            response = requests.get(BASE_URL + "/getUpdates", params={"offset": offset, "timeout": 20}, timeout=25).json()
            if not response.get("ok"): time.sleep(3); continue
            for item in response.get("result", []):
                offset = item["update_id"] + 1
                if "message" in item and item["message"].get("text"):
                    POOL.submit(safe_handle, item["message"]["chat"]["id"], item["message"]["text"].strip())
        except Exception: time.sleep(3)

if __name__ == "__main__":
    main()
