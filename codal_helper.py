# -*- coding: utf-8 -*-
import io, re, time, logging, threading, difflib
from concurrent.futures import ThreadPoolExecutor
import requests, pandas as pd, matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

log = logging.getLogger("codal")
CODAL_API = "https://" + "search.codal.ir/api/search/v2/q"
CODAL_SITE = "https://" + "www.codal.ir"
HEMAT = 1e13
PLOT_LOCK = threading.Lock()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.8",
    "Referer": CODAL_SITE + "/",
}

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_DATE_RE = re.compile(r'(\d{4})\s*/\s*(\d{1,2})\s*/\s*(\d{1,2})')
PERIOD_NAMES = {3: "۳ ماهه", 6: "۶ ماهه", 9: "۹ ماهه", 12: "سالانه"}

def normalize_fa(text):
    if text is None: return ""
    if isinstance(text, float) and text != text: return ""
    s = str(text).translate(_DIGITS)
    s = s.replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").replace("\u200f", "").replace("\u200e", "")
    return re.sub(r'\s+', ' ', s).strip()

def norm_label(text):
    s = re.sub(r'[()\[\]{}\-–—:؛،,.*/]', ' ', normalize_fa(text))
    return re.sub(r'\s+', ' ', s).strip()

def has(label, *kws):
    c = label.replace(" ", "")
    return all(k.replace(" ", "") in c for k in kws)

def any_has(label, kws):
    return any(has(label, k) for k in kws)
def parse_num(val):
    if val is None or isinstance(val, bool): return None
    if isinstance(val, (int, float)): return None if val != val else float(val)
    s = normalize_fa(val)
    if not s or s in ("-", "—", "nan", "None"): return None
    if _DATE_RE.search(s): return None
    if re.search(r'[^\d,.\-()\s٬٫%]', s): return None
    neg = ("(" in s and ")" in s) or s.startswith("-") or s.endswith("-")
    s = s.replace("٬", ",").replace("٫", ".").replace(",", "")
    s = re.sub(r'[^\d.]', '', s)
    if not s or s == "." or s.count(".") > 1: return None
    try: v = float(s)
    except ValueError: return None
    return -v if neg else v

def cell_date(v):
    if v is None or isinstance(v, (int, float)): return None
    m = _DATE_RE.search(normalize_fa(v))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None

def get_item_at(lst, idx, default=None):
    return lst[idx] if -len(lst) <= idx < len(lst) else default

def pct_change(cur, prev):
    if cur is None or prev in (None, 0): return None
    return round((cur - prev) / abs(prev) * 100, 1)

def fmt_amount(h):
    if h is None: return "—"
    if abs(h) >= 1: return f"{h:,.2f} همت"
    return f"{h * 1000:,.1f} میلیارد تومان"

def detect_period_months(title):
    t = normalize_fa(title)
    m = re.search(r'(\d{1,2})\s*ماهه', t)
    if m and int(m.group(1)) in (3, 6, 9, 12): return int(m.group(1))
    if "سال مالی" in t or "سالانه" in t: return 12
    return None

def fetch(url, params=None, tries=3, timeout=35):
    last = "unknown"
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            if r.status_code == 200: return r, None
            last = f"HTTP {r.status_code}"
            if r.status_code in (403, 404): break
        except requests.RequestException as e:
            last = type(e).__name__
        time.sleep(1.5 * (i + 1))
    return None, last

def err_msg(err):
    return f"⚠️ دسترسی به کدال ممکن نشد ({err}). کمی بعد دوباره امتحان کنید."

def codal_search(ticker="", letter_type=None, pages=1, title_query=""):
    letters = []
    for p in range(1, pages + 1):
        params = {"Childs": "false", "Mains": "true", "PageNumber": p}
        if ticker: params["Symbol"] = ticker
        if letter_type: params["LetterType"] = letter_type
        if title_query: params["Title"] = title_query
        r, err = fetch(CODAL_API, params)
        if r is None:
            if letters: break
            return [], err
        try: page = r.json().get("Letters") or []
        except ValueError:
            if letters: break
            return [], "پاسخ نامعتبر از کدال"
        if not page: break
        letters.extend(page)
    return letters, None
_MW = {"t": 0.0, "df": None}
_MW_LOCK = threading.Lock()

def get_market_df(ttl=45):
    import finpy_tse as fpy
    with _MW_LOCK:
        if _MW["df"] is not None and time.time() - _MW["t"] < ttl:
            return _MW["df"]
        res = fpy.Get_MarketWatch(save_excel=False)
        df = next(iter(res)) if isinstance(res, tuple) else res
        key = df['Ticker'] if 'Ticker' in df.columns else df.index.to_series()
        df = df.copy()
        df['_t'] = key.map(normalize_fa).values
        _MW["df"], _MW["t"] = df, time.time()
        return _MW["df"]

def lookup_ticker(ticker):
    try: df = get_market_df()
    except Exception as e: return None, [], f"{type(e).__name__}"
    t = normalize_fa(ticker)
    sd = df[df['_t'] == t]
    if not sd.empty: return sd.iloc[0], [], None
    sugg = difflib.get_close_matches(t, list(df['_t'].unique()), n=4, cutoff=0.6)
    return None, sugg, None

def get_market_cap_hemat(ticker):
    row, _, _ = lookup_ticker(ticker)
    if row is None: return 0.0
    try: return float(row.get('Market Cap', 0)) / HEMAT
    except (TypeError, ValueError): return 0.0

def get_funds_summary(mode="info"):
    try: df = get_market_df()
    except Exception as e: return f"⚠️ خطا در دریافت اطلاعات بازار ({type(e).__name__})"
    name_col = 'Name' if 'Name' in df.columns else df.columns[0]
    funds = df[df[name_col].astype(str).apply(lambda x: any(k in normalize_fa(x) for k in ["صندوق", "اهرمی", "درآمد ثابت", "پشتوانه طلا"]))]
    if funds.empty: return "❌ اطلاعات صندوق‌ها در تابلو یافت نشد."
    records = []
    for _, row in funds.iterrows():
        tick = row['_t']
        vol = float(row.get('Volume', 0) or 0)
        px = float(row.get('Final', 0) or row.get('Close', 0) or 0)
        val_hemat = (vol * px) / HEMAT
        b_vol, s_vol = 0.0, 0.0
        for col in row.index:
            cl = str(col).lower()
            if 'buy' in cl and 'i' in cl and 'vol' in cl: b_vol = float(row[col] or 0)
            elif 'sell' in cl and 'i' in cl and 'vol' in cl: s_vol = float(row[col] or 0)
        net_b = ((b_vol - s_vol) * px) / 1e10
        records.append({"tick": tick, "name": str(row.get(name_col, ""))[:26], "val": val_hemat, "net": net_b, "px": px})
    if mode == "info":
        top_val = sorted(records, key=lambda x: -x["val"])[:10]
        lines = ["🏦 برترین صندوق‌های سرمایه‌گذاری (ارزش معاملات):\n──────────────"]
        for r in top_val:
            lines.append(f"🔹 {r['tick']} ({r['name']})\n   💰 ارزش معاملات: {fmt_amount(r['val'])} | قیمت: {int(r['px']):,}")
        return "\n".join(lines)
    tot_in = sum(r["net"] for r in records if r["net"] > 0)
    tot_out = sum(abs(r["net"]) for r in records if r["net"] < 0)
    lines = [
        "📊 برآیند معاملاتی صندوق‌های سرمایه‌گذاری:\n──────────────",
        f"🟢 ورود پول حقیقی: {tot_in:,.1f} میلیارد تومان",
        f"🔴 خروج پول حقیقی: {tot_out:,.1f} میلیارد تومان",
        f"⚖️ خالص جریان پول: {round(tot_in - tot_out, 1):+,.1f} میلیارد تومان\n",
        "🚀 بیشترین ورود پول:"
    ]
    for r in sorted(records, key=lambda x: -x["net"])[:5]:
        if r["net"] > 0: lines.append(f"  ➕ {r['tick']}: +{r['net']:,.1f} م.ت")
    lines.append("\n🔻 بیشترین خروج پول:")
    for r in sorted(records, key=lambda x: x["net"])[:5]:
        if r["net"] < 0: lines.append(f"  ➖ {r['tick']}: {r['net']:,.1f} م.ت")
    return "\n".join(lines)
def read_codal_excel_tables(content_bytes):
    try:
        t = pd.read_html(io.BytesIO(content_bytes), encoding="utf-8")
        if t: return t
    except Exception: pass
    try:
        xls = pd.ExcelFile(io.BytesIO(content_bytes))
        return [pd.read_excel(xls, sheet_name=s, header=None) for s in xls.sheet_names]
    except Exception: return []

def table_rows(df):
    rows = []
    cols = df.columns
    if isinstance(cols, pd.MultiIndex):
        for lvl in range(cols.nlevels): rows.append([c[lvl] for c in cols])
    else: rows.append(list(cols))
    rows.extend(df.values.tolist())
    return [[None if (isinstance(v, float) and v != v) or v is None else v for v in r] for r in rows]

def detect_unit(rows):
    tier2 = None
    for row in rows:
        for v in row:
            if v is None or isinstance(v, (int, float)): continue
            s = normalize_fa(v)
            if "ریال" not in s: continue
            f = 1e9 if "میلیارد" in s else (1e6 if "میلیون" in s else (1e3 if "هزار" in s else 1.0))
            if any(k in s for k in ("مبلغ", "مبالغ", "واحد")): return f
            if f != 1.0 and tier2 is None: tier2 = f
    return tier2

def classify(label):
    if has(label, "بهای تمام"): return "cost"
    if has(label, "هر سهم"):
        return None if (has(label, "عملیاتی") or has(label, "تعدیل")) else "eps"
    if has(label, "ناخالص") and has(label, "سود"): return "gross"
    if has(label, "سود", "عملیاتی") and not any_has(label, ("قبل", "غیر", "خالص", "مالیات", "تداوم")): return "op"
    if has(label, "سود", "خالص") and not any_has(label, ("قبل", "عملیات", "سهم", "مالیات", "ناخالص")): return "net"
    if has(label, "سود", "خالص", "تداوم") and not has(label, "قبل"): return "net_cont"
    if (has(label, "درآمدهای عملیاتی") or has(label, "درآمد عملیاتی") or has(label, "فروش خالص")) and not any_has(label, ("هزینه", "سود", "زیان")): return "rev"
    return None

def select_columns(header, title_date):
    scopes = {s for _, s in header.values()}
    pick = "group" if "group" in scopes else (None if None in scopes else "parent")
    cols = {ci: d for ci, (d, s) in header.items() if s == pick} or {ci: d for ci, (d, s) in header.items()}
    dates = set(cols.values())
    cur_date = title_date if (title_date and title_date in dates) else None
    if cur_date is None and title_date:
        ym = [d for d in dates if d[:2] == title_date[:2]]
        if ym: cur_date = max(ym)
    if cur_date is None: cur_date = max(dates)
    same = sorted(ci for ci, d in cols.items() if d == cur_date)
    prev_dates = [d for d in dates if d[0] == cur_date[0] - 1 and d[1] == cur_date[1]]
    prev_ci = min(ci for ci, d in cols.items() if d == prev_dates[0]) if prev_dates else None
    return same[0], prev_ci, len(same) > 1

def positional_values(row):
    nums = [(ci, parse_num(v)) for ci, v in enumerate(row) if v is not None and parse_num(v) is not None]
    tcols = [ci for ci, v in enumerate(row) if v is not None and parse_num(v) is None and not cell_date(v)]
    if not nums: return None, None
    ordered = nums if (tcols and tcols[0] < nums[0][0]) else (list(reversed(nums)) if (tcols and tcols[-1] > nums[-1][0]) else nums)
    vals = [v for _, v in ordered]
    if len(vals) >= 3 and float(vals[0]).is_integer() and abs(vals[0]) < 100: vals = vals[1:]
    return get_item_at(vals, 0), get_item_at(vals, 1)

def extract_pl(rows, title_date=None):
    found, flags = {}, {"heuristic": False, "prev_missing": False, "ambiguous": False}
    sel, scope_recent = None, (-99, {})
    for ri, row in enumerate(rows):
        scopes = {}
        for ci, v in enumerate(row):
            if v is None or isinstance(v, (int, float)): continue
            c = normalize_fa(v).replace(" ", "")
            if c in ("گروه", "تلفیقی"): scopes[ci] = "group"
            elif c in ("شرکتاصلی", "شرکت", "جداگانه"): scopes[ci] = "parent"
        if scopes: scope_recent = (ri, scopes)
        dated = {ci: cell_date(v) for ci, v in enumerate(row) if cell_date(v)}
        if len(set(dated.values())) >= 2 and not any(parse_num(v) is not None for v in row if v is not None):
            smap = scope_recent[1] if ri - scope_recent[0] <= 4 else {}
            header = {ci: (d, smap.get(ci) or (smap[max([k for k in smap if k <= ci])] if [k for k in smap if k <= ci] else None)) for ci, d in dated.items()}
            sel = select_columns(header, title_date)
            continue
        texts = [norm_label(v) for v in row if v is not None and parse_num(v) is None and not cell_date(v)]
        texts = [t for t in texts if t]
        if not texts: continue
        key = classify(" ".join(texts))
        if not key or key in found: continue
        cur = prev = None
        if sel is not None:
            ci_cur, ci_prev, amb = sel
            cur = parse_num(row[ci_cur]) if ci_cur < len(row) else None
            prev = parse_num(row[ci_prev]) if ci_prev is not None and ci_prev < len(row) else None
            if cur is not None:
                flags["ambiguous"] |= amb
                if ci_prev is None: flags["prev_missing"] = True
        if cur is None:
            cur, prev = positional_values(row)
            if cur is None: continue
            flags["heuristic"] = True
        found[key] = (cur, prev)
    if "net" not in found and "net_cont" in found: found["net"] = found["net_cont"]
    found.pop("net_cont", None)
    return found, flags

def parse_financial_tables(tables, title_date=None):
    all_rows = [table_rows(df) for df in tables]
    global_unit = detect_unit([r for rows in all_rows for r in rows])
    best = None
    for rows in all_rows:
        found, flags = extract_pl(rows, title_date)
        if not found: continue
        score = len(found) + (1 if "net" in found else 0) + (1 if "rev" in found else 0)
        if best is None or score > best[0]:
            best = (score, found, flags, detect_unit(rows))
    if best is None: return None, None
    _, found, flags, unit = best
    flags["unit_assumed"] = unit is None and global_unit is None
    factor = unit or global_unit or 1e6
    m = {}
    for k, (c, p) in found.items():
        if k == "eps": m["eps_c"], m["eps_p"] = c, p
        else:
            m[k + "_c"] = c * factor / HEMAT
            m[k + "_p"] = None if p is None else p * factor / HEMAT
    return m, flags
def _fetch_pl_item(it):
    t = normalize_fa(it.get("Title", ""))
    if it.get("IsEstimate") or has(t, "پیش بینی") or not it.get("ExcelUrl"): return None
    pm = detect_period_months(t)
    md = _DATE_RE.search(t)
    if not pm or not md: return None
    t_date = (int(md.group(1)), int(md.group(2)), int(md.group(3)))
    ex = it.get("ExcelUrl", "")
    resp, _ = fetch(ex if ex.startswith("http") else CODAL_SITE + ex)
    if resp is None: return None
    m, _ = parse_financial_tables(read_codal_excel_tables(resp.content), t_date)
    if not m: return None
    return {"year": t_date[0], "month": t_date[1], "pm": pm, "m": m, "url": CODAL_SITE + it.get("Url", "")}

def get_quarterly_metric_report(ticker, metric_key):
    letters, err = codal_search(ticker, letter_type=6, pages=3)
    if err and not letters: return err_msg(err), None
    if not letters: return f"❌ صورت مالی برای «{ticker}» پیدا نشد.", None
    with ThreadPoolExecutor(max_workers=4) as pool:
        items = [x for x in pool.map(_fetch_pl_item, letters[:14]) if x is not None]
    if not items: return f"⚠️ فایل‌های اکسل فصلی «{ticker}» قابل استخراج نبودند.", None
    ytd_map = {}
    for it in reversed(items): ytd_map[(it["year"], it["pm"])] = it["m"]
    years = sorted({k[0] for k in ytd_map})[-3:]
    q_pure, q_cum = {}, {}
    is_margin = metric_key in ("gm", "om", "nm")
    num_map = {"gm": "gross_c", "om": "op_c", "nm": "net_c"}

    def extract_val(m_dict):
        if not m_dict: return None
        if not is_margin: return m_dict.get(metric_key + "_c")
        rev = m_dict.get("rev_c")
        val = m_dict.get(num_map[metric_key])
        return round((val / rev) * 100, 1) if (rev and val is not None) else None

    for y in years:
        for q_idx, pm in enumerate([3, 6, 9, 12], start=1):
            cur_m = ytd_map.get((y, pm))
            if not cur_m: continue
            v_cum = extract_val(cur_m)
            if v_cum is not None: q_cum[(y, q_idx)] = v_cum
            if q_idx == 1:
                if v_cum is not None: q_pure[(y, q_idx)] = v_cum
            else:
                prev_m = ytd_map.get((y, pm - 3))
                if prev_m:
                    if is_margin:
                        d_num = (cur_m.get(num_map[metric_key]) or 0) - (prev_m.get(num_map[metric_key]) or 0)
                        d_rev = (cur_m.get("rev_c") or 0) - (prev_m.get("rev_c") or 0)
                        if d_rev != 0: q_pure[(y, q_idx)] = round((d_num / d_rev) * 100, 1)
                    elif extract_val(prev_m) is not None and v_cum is not None:
                        q_pure[(y, q_idx)] = v_cum - extract_val(prev_m)

    if not q_pure and not q_cum: return f"⚠️ داده‌ی کافی برای «{ticker}» پیدا نشد.", None
    titles_fa = {"rev": "درآمد عملیاتی", "gross": "سود ناخالص", "op": "سود عملیاتی", "net": "سود خالص", "gm": "حاشیه سود ناخالص", "om": "حاشیه سود عملیاتی", "nm": "حاشیه سود خالص"}
    seasons = {1: "بهار", 2: "تابستان", 3: "پاییز", 4: "زمستان"}
    latest_key = max(q_pure.keys()) if q_pure else max(q_cum.keys())
    ly, lq = latest_key
    cur_val = q_pure.get(latest_key, q_cum.get(latest_key))
    prev_q_key = (ly, lq - 1) if lq > 1 else (ly - 1, 4)
    val_pq, val_py = q_pure.get(prev_q_key), q_pure.get((ly - 1, lq))
    fmt_v = (lambda x: f"{x:.1f}%") if is_margin else fmt_amount
    lines = [f"📊 گزارش {titles_fa[metric_key]} فصلی", f"🏷 نماد: #{ticker}", f"🔶 {titles_fa[metric_key]} {seasons[lq]} {ly}: {fmt_v(cur_val)}\n──────────────"]
    if val_pq is not None:
        lines.append(f"🔹 دوره قبل ({seasons[prev_q_key[1]]} {prev_q_key[0]}): {fmt_v(val_pq)}")
        if not is_margin and pct_change(cur_val, val_pq) is not None: lines.append(f"📈 تغییر نسبت به فصل قبل: {pct_change(cur_val, val_pq):+}%")
    if val_py is not None:
        lines.append(f"🔹 مدت مشابه سال قبل ({seasons[lq]} {ly-1}): {fmt_v(val_py)}")
        if not is_margin and pct_change(cur_val, val_py) is not None: lines.append(f"🚀 رشد نسبت به سال قبل: {pct_change(cur_val, val_py):+}%")
    return "\n".join(lines), draw_codal724_chart(ticker, metric_key, years, q_pure, q_cum)

def draw_codal724_chart(ticker, metric_key, years, q_pure, q_cum):
    try:
        is_margin = metric_key in ("gm", "om", "nm")
        titles_en = {"rev": "Operating Revenue", "gross": "Gross Profit", "op": "Operating Profit", "net": "Net Profit", "gm": "Gross Margin (%)", "om": "Operating Margin (%)", "nm": "Net Margin (%)"}
        season_labels = ["Spring (Q1)", "Summer (Q2)", "Autumn (Q3)", "Winter (Q4)"]
        colors = ["#2ecc71", "#e74c3c", "#1a237e", "#f1c40f"]
        scale, unit_lbl = 1.0, ("%" if is_margin else "Hemat")
        if not is_margin:
            all_v = [abs(v) for v in list(q_pure.values()) + list(q_cum.values()) if v is not None]
            if all_v and max(all_v) < 1: scale, unit_lbl = 1000.0, "Billion Toman"
        with PLOT_LOCK:
            fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8.5, 7), dpi=100)
            fig.patch.set_facecolor('white')
            width = 0.75 / max(len(years), 1)
            x = range(4)
            for idx, y in enumerate(years):
                vals = [(q_pure.get((y, q), 0) or 0) * scale for q in range(1, 5)]
                pos = [i - 0.375 + width/2 + idx * width for i in x]
                bars = ax1.bar(pos, vals, width=width*0.9, label=str(y), color=colors[idx % len(colors)])
                for b in bars:
                    h = b.get_height()
                    if h != 0: ax1.annotate(f"{h:.1f}%" if is_margin else f"{h:.1f}", xy=(b.get_x() + b.get_width()/2, h), xytext=(0, 2), textcoords="offset points", ha='center', fontsize=7, fontweight='bold')
            ax1.set_title(f"Quarterly {titles_en[metric_key]} ({unit_lbl}) - {ticker}", fontsize=11, fontweight='bold')
            ax1.set_xticks(list(x)); ax1.set_xticklabels(season_labels, fontsize=9); ax1.legend(loc='upper left', fontsize=8); ax1.grid(axis='y', linestyle='--', alpha=0.4)
            if is_margin:
                seq_l, seq_v = [], []
                for y in years:
                    for q in range(1, 5):
                        if (y, q) in q_pure: seq_l.append(f"Q{q}-{str(y)[-2:]}"); seq_v.append(q_pure[(y, q)])
                ax2.plot(seq_l, seq_v, marker='o', color='#e67e22', linewidth=2.2)
                for i, v in enumerate(seq_v): ax2.annotate(f"{v:.1f}%", (seq_l[i], seq_v[i]), xytext=(0, 5), textcoords="offset points", ha='center', fontsize=8)
                ax2.set_title(f"Quarterly Trend ({unit_lbl})", fontsize=10, fontweight='bold'); ax2.grid(True, linestyle='--', alpha=0.4)
            else:
                for idx, y in enumerate(years):
                    vals = [(q_cum.get((y, q), 0) or 0) * scale for q in range(1, 5)]
                    pos = [i - 0.375 + width/2 + idx * width for i in x]
                    ax2.bar(pos, vals, width=width*0.9, label=str(y), color=colors[idx % len(colors)])
                ax2.set_title(f"Cumulative YTD {titles_en[metric_key]} ({unit_lbl})", fontsize=10, fontweight='bold')
                ax2.set_xticks(list(x)); ax2.set_xticklabels(["3M", "6M", "9M", "12M"], fontsize=9); ax2.grid(axis='y', linestyle='--', alpha=0.4)
            plt.tight_layout()
            buf = io.BytesIO(); fig.savefig(buf, format='png'); plt.close(fig); buf.seek(0)
        return buf
    except Exception: return None

def get_profit_loss_report(ticker, months=None):
    try:
        if months in ("6m", "12m"): months = 6 if months == "6m" else 12
        letters, err = codal_search(ticker, letter_type=6, pages=3 if months else 1)
        if err and not letters: return err_msg(err)
        if not letters: return f"❌ صورت مالی برای «{ticker}» پیدا نشد."
        cands = [(it, normalize_fa(it.get("Title", "")), detect_period_months(normalize_fa(it.get("Title", "")))) for it in letters if not it.get("IsEstimate") and not has(normalize_fa(it.get("Title", "")), "پیش بینی") and it.get("ExcelUrl")]
        if months: cands = [c for c in cands if c[2] == months]
        if not cands: return f"❌ گزارش {PERIOD_NAMES.get(months, '')} «{ticker}» یافت نشد."
        for it, title, pm in cands[:3]:
            ex = it.get("ExcelUrl", "")
            resp, _ = fetch(ex if ex.startswith("http") else CODAL_SITE + ex)
            if resp is None: continue
            md = _DATE_RE.search(title)
            t_date = (int(md.group(1)), int(md.group(2)), int(md.group(3))) if md else None
            m, _ = parse_financial_tables(read_codal_excel_tables(resp.content), t_date)
            if m and (m.get("net_c") is not None or m.get("rev_c") is not None):
                web_url = CODAL_SITE + it.get("Url", "")
                lines = [f"📑 صورت سود و زیان: {ticker}", f"📌 {it.get('Title', '')}\n──────────────"]
                g = lambda c, p: (f" (تغییر: {pct_change(c, p):+}%)" if pct_change(c, p) is not None else "")
                rev, net = m.get("rev_c"), m.get("net_c")
                if rev is not None: lines.append(f"💰 فروش کل دوره: {fmt_amount(rev)}{g(rev, m.get('rev_p'))}")
                if m.get("cost_c") is not None: lines.append(f"🏭 بهای تمام‌شده: {fmt_amount(abs(m['cost_c']))}")
                if m.get("gross_c") is not None: lines.append(f"📈 سود ناخالص: {fmt_amount(m['gross_c'])} (حاشیه: {round(m['gross_c']/rev*100, 1) if rev else 0}%)")
                if net is not None: lines.append(f"💎 سود خالص: {fmt_amount(net)}{g(net, m.get('net_p'))}")
                if m.get("eps_c") is not None: lines.append(f"📌 EPS دوره: {int(m['eps_c']):,} ریال")
                m_len, mcap = (pm or 12), get_market_cap_hemat(ticker)
                if rev and mcap > 0:
                    lines.append(f"──────────────\n⚖️ نسبت P/S (سالانه‌شده): {round(mcap / (rev * 12.0 / m_len), 2)}")
                    if net and net > 0: lines.append(f"🎯 P/E تحلیلی: {round(mcap / (net * 12.0 / m_len), 2)}")
                lines.append(f"\n🔗 مشاهده در کدال:\n{web_url}")                                
                return "\n".join(lines), m
        return f"⚠️ ردیف‌های سود و زیان «{ticker}» شناسایی نشد."
    except Exception as e:
        return f"⚠️ خطا در صورت مالی: {type(e).__name__}"

def draw_fundamental_chart(ticker, metrics):
    try:
        keys = [('rev', 'Sales'), ('cost', 'Cost'), ('net', 'Net Profit')]
        curr = [abs(metrics.get(k + '_c') or 0) if k == 'cost' else (metrics.get(k + '_c') or 0) for k, _ in keys]
        prev = [abs(metrics.get(k + '_p') or 0) if k == 'cost' else (metrics.get(k + '_p') or 0) for k, _ in keys]
        if not any(curr): return None
        scale, unit = (1000, 'Billion Toman') if max(map(abs, curr + prev)) < 1 else (1, 'Hemat')
        curr, prev = [v * scale for v in curr], [v * scale for v in prev]
        with PLOT_LOCK:
            x, w = range(3), 0.35
            fig = plt.figure(figsize=(8, 4.5), dpi=100)
            b1 = plt.bar([i - w/2 for i in x], prev, w, label='Previous', color='#95a5a6')
            b2 = plt.bar([i + w/2 for i in x], curr, w, label='Current', color='#2ecc71')
            plt.ylabel(unit); plt.title(f'Profit & Loss ({unit}) - {ticker}', fontweight='bold')
            plt.xticks(list(x), [l for _, l in keys]); plt.legend(); plt.grid(axis='y', linestyle='--', alpha=0.5)
            for rect in list(b1) + list(b2):
                h = rect.get_height()
                plt.annotate(f'{h:.2f}', xy=(rect.get_x() + rect.get_width()/2, h), xytext=(0, 3), textcoords="offset points", ha='center', fontsize=8)
            plt.tight_layout()
            buf = io.BytesIO(); fig.savefig(buf, format='png'); plt.close(fig); buf.seek(0)
        return buf
    except Exception: return None
_SEC_NAMES = {"domestic": "داخلی", "export": "صادراتی", "service": "خدمات"}

def _section_of(label):
    if has(label, "صادرات"): return "export"
    if has(label, "داخلی"): return "domestic"
    if has(label, "خدمات"): return "service"
    if has(label, "برگشت"): return "returns"
    return None

def parse_monthly_sales(content_bytes):
    for df in read_codal_excel_tables(content_bytes):
        rows = table_rows(df)
        hi = next((i for i, r in enumerate(rows[:8])
                   if any(v is not None and not isinstance(v, (int, float)) and has(norm_label(v), "مبلغ فروش") for v in r)), None)
        if not hi: continue
        grp_row, sub_row = rows[hi - 1], rows[hi]
        groups, cur_g = {}, ""
        for ci in range(len(sub_row)):
            g = grp_row[ci] if ci < len(grp_row) else None
            if g is not None and normalize_fa(g): cur_g = normalize_fa(g)
            s = norm_label(sub_row[ci]) if sub_row[ci] is not None else ""
            f = ("prod" if has(s, "تعداد تولید") else "qty" if has(s, "تعداد فروش")
                 else "rate" if has(s, "نرخ فروش") else "amt" if has(s, "مبلغ فروش") else None)
            if f and cur_g: groups.setdefault(cur_g, {}).setdefault(f, ci)
        month_g = next((g for g in groups if has(g, "ماهه منتهی به") and not has(g, "از ابتدای")), None)
        if not month_g or "amt" not in groups[month_g]: continue
        md = cell_date(month_g)
        ytd_g = ytd_prev_g = None
        for g in groups:
            d = cell_date(g)
            if not d or not has(g, "از ابتدای سال") or has(g, "اصلاح"): continue
            if md and d == md: ytd_g = g
            elif md and d[0] == md[0] - 1 and d[1] == md[1]: ytd_prev_g = g
        cols = {"m": groups[month_g], "y": groups.get(ytd_g, {}), "p": groups.get(ytd_prev_g, {})}
        k = (detect_unit([[sub_row[cols["m"]["amt"]]]]) or detect_unit(rows[:hi + 1]) or 1e6) / HEMAT
        def val(row, scope, field):
            ci = cols[scope].get(field)
            return parse_num(row[ci]) if ci is not None and ci < len(row) else None
        sec, products, subtotals, grand = None, [], {}, None
        for row in rows[hi + 1:]:
            lab_raw = normalize_fa(row[0]) if row and row[0] is not None else ""
            if not lab_raw: continue
            lab = norm_label(lab_raw)
            has_nums = any(parse_num(v) is not None for v in row[1:] if v is not None)
            if lab_raw.endswith(":") and not has_nums: sec = _section_of(lab); continue
            if lab.replace(" ", "") == "جمع": grand = {s: (val(row, s, "amt") or 0.0) * k for s in "mpy"}; continue
            if lab.startswith("جمع"): subtotals[_section_of(lab)] = {s: (val(row, s, "amt") or 0.0) * k for s in "mpy"}; continue
            if sec in _SEC_NAMES:
                am, ay, ap = val(row, "m", "amt"), val(row, "y", "amt"), val(row, "p", "amt")
                if (am or 0) > 0 or (ay or 0) > 0:
                    unit_txt = normalize_fa(row[1]) if len(row) > 1 and row[1] is not None else ""
                    products.append({"name": lab_raw, "sec": sec, "unit": unit_txt, "rate": val(row, "m", "rate"),
                                     "sales": (am or 0) * k, "ytd": (ay or 0) * k, "ytd_prev": (ap or 0) * k})
        if grand is None and subtotals:
            grand = {s: sum(v[s] for sec_, v in subtotals.items() if sec_ in _SEC_NAMES or sec_ == "returns") for s in "mpy"}
        if grand is not None:
            return {"month": md, "total_m": grand["m"], "total_ytd": grand["y"], "total_ytd_prev": grand["p"],
                    "products": products, "has_ytd": bool(cols["y"]), "has_prev": bool(cols["p"])}
    return None

def _fetch_monthly(item):
    ex = item.get("ExcelUrl", "")
    resp, _ = fetch(ex if ex.startswith("http") else CODAL_SITE + ex)
    return parse_monthly_sales(resp.content) if resp else None

def draw_monthly_trend_chart(ticker, monthly_list):
    try:
        if len(monthly_list) < 2: return None
        labels = [l for l, _ in monthly_list]; values = [v for _, v in monthly_list]
        scale, unit = (1000, 'Billion Toman') if max(values) < 1 else (1, 'Hemat')
        values = [v * scale for v in values]
        with PLOT_LOCK:
            fig = plt.figure(figsize=(8, 4.2), dpi=100)
            bars = plt.bar(labels, values, color='#3498db', width=0.5)
            plt.ylabel(f'Sales ({unit})'); plt.title(f'Monthly Sales Trend ({unit}) - {ticker}', fontweight='bold')
            plt.grid(axis='y', linestyle='--', alpha=0.5)
            for b in bars:
                h = b.get_height()
                plt.annotate(f'{h:.2f}', xy=(b.get_x() + b.get_width()/2, h), xytext=(0, 3), textcoords="offset points", ha='center', fontsize=8, fontweight='bold')
            plt.tight_layout()
            buf = io.BytesIO(); fig.savefig(buf, format='png'); plt.close(fig); buf.seek(0)
        return buf
    except Exception: return None

def get_monthly_report(ticker):
    try:
        letters, err = codal_search(ticker, letter_type=58, pages=1)
        if err and not letters: return err_msg(err)
        if not letters: return f"❌ گزارش ماهانه‌ای برای «{ticker}» پیدا نشد."
        with_xl = [it for it in letters if it.get("ExcelUrl")][:8]
        with ThreadPoolExecutor(max_workers=4) as pool: parsed = list(pool.map(_fetch_monthly, with_xl))
        by_month = {}
        for it, p in zip(with_xl, parsed):
            if p and p["month"] and p["month"][:2] not in by_month: by_month[p["month"][:2]] = (it, p)
        if not by_month: return f"⚠️ جدول فروش محصولات «{ticker}» شناسایی نشد."
        latest_key = max(by_month); it, cur = by_month[latest_key]; y, m = latest_key
        prev = by_month.get((y, m - 1) if m > 1 else (y - 1, 12), (None, None))[1]
        prev_rate = {(p["name"], p["sec"]): p["rate"] for p in prev["products"]} if prev else {}
        chg = lambda c, o: (f" ({pct_change(c, o):+}%)" if pct_change(c, o) is not None and o else "")
        lines = [f"📦 گزارش جامع ماهانه: {ticker}", f"📌 {it.get('Title', '')}\n──────────────"]
        for p in sorted([p for p in cur["products"] if p["sales"] > 0], key=lambda p: -p["sales"])[:6]:
            rate = f"نرخ {int(p['rate']):,} ریال/{p['unit']}" if p["rate"] else "نرخ: —"
            old = prev_rate.get((p["name"], p["sec"]))
            lines.append(f"🔹 {p['name']} ({_SEC_NAMES[p['sec']]}): {rate}{chg(p['rate'], old) if p['rate'] else ''} | فروش ماه: {fmt_amount(p['sales'])}")
        lines.append(f"\n💵 فروش کل ماه: {fmt_amount(cur['total_m'])}{chg(cur['total_m'], prev['total_m']) if prev else ''}")
        if cur["has_ytd"]:
            ytd = f"📅 از ابتدای سال مالی: {fmt_amount(cur['total_ytd'])}"
            if cur["has_prev"] and cur["total_ytd_prev"]: ytd += f" (نسبت به پارسال: {pct_change(cur['total_ytd'], cur['total_ytd_prev']):+}%)"
            lines.append(ytd)
        trend = [((k[0] % 100, k[1]), v[1]["total_m"]) for k, v in sorted(by_month.items()) if v[1]["total_m"] > 0]
        lines.append(f"\n🔗 مشاهده در کدال:\n{CODAL_SITE + it.get('Url', '')}")
        return "\n".join(lines), draw_monthly_trend_chart(ticker, [(f"{a:02d}/{b:02d}", tot) for (a, b), tot in trend])
    except Exception as e: return f"⚠️ خطا در گزارش ماهانه: {type(e).__name__}"

def search_product_in_codal(product_query):
    q = normalize_fa(product_query)
    letters, err = codal_search(letter_type=58, pages=1)
    if err and not letters: return err_msg(err)
    with_xl = [it for it in letters if it.get("ExcelUrl")][:15]
    with ThreadPoolExecutor(max_workers=5) as pool: parsed = list(pool.map(_fetch_monthly, with_xl))
    matches, seen = [], set()
    for it, p in zip(with_xl, parsed):
        sym = normalize_fa(it.get("Symbol", ""))
        if not p or sym in seen: continue
        for prod in p["products"]:
            if q.replace(" ", "") in prod["name"].replace(" ", "") and prod["sales"] > 0:
                seen.add(sym); r_str = f"{int(prod['rate']):,} ریال/{prod['unit']}" if prod["rate"] else "—"
                matches.append(f"🏢 #{sym} | {prod['name']}\n   💵 نرخ: {r_str} | فروش ماه: {fmt_amount(prod['sales'])}"); break
    return (f"🔍 نتایج جستجوی «{product_query}»:\n──────────────\n" + "\n".join(matches[:8])) if matches else f"❌ محصول «{product_query}» یافت نشد."

def get_codal_reports(ticker):
    letters, err = codal_search(ticker, pages=1)
    if err and not letters: return err_msg(err)
    if not letters: return f"❌ اطلاعیه‌ای در کدال برای «{ticker}» پیدا نشد."
    return "📑 آخرین گزارش‌های کدال " + ticker + ":\n\n" + "\n".join(f"🔹 {i.get('Title', '')}\n📅 {i.get('PublishDateTime', '')}\n🔗 {CODAL_SITE}{i.get('Url', '')}\n" for i in letters[:5])
