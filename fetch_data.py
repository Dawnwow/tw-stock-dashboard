# 台股選股儀表板：抓資料＋凱瑞 1% 選股篩選邏輯，輸出 data.js
import html as html_lib
import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

TPE = ZoneInfo('Asia/Taipei')
NOW = datetime.now(TPE)

def fetch(url, timeout=20):
    r = subprocess.run(
        ['/usr/bin/curl', '-s', '--max-time', str(timeout), '-A', 'Mozilla/5.0', url],
        capture_output=True,
        check=True,
    )
    return r.stdout

def roc_to_iso(s):
    if not s:
        return None
    s = str(s).strip()
    m = re.search(r'(\d{2,3})[./](\d{1,2})[./](\d{1,2})', s) or re.match(r'^(\d{3})(\d{2})(\d{2})$', s)
    if not m:
        return None
    return f"{int(m.group(1))+1911}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"

def parse_float(v):
    if v is None:
        return None
    s = str(v).strip().replace(',', '').replace('+', '')
    if not s or s in ('--', '---', 'X', 'N/A'):
        return None
    if s.startswith('X'):
        s = s[1:].strip()
    try:
        return float(s)
    except ValueError:
        return None

def parse_int(v):
    if v is None:
        return 0
    s = str(v).strip().replace(',', '')
    try:
        return int(float(s))
    except ValueError:
        return 0

def clean_title(title, source=''):
    t = html_lib.unescape(title or '').strip()
    if source and t.endswith(' - ' + source):
        t = t[:-len(' - ' + source)].strip()
    t = re.sub(r'\s*-\s*(?:上市櫃|財經|證券|科技|焦點|即時|旺得富理財網|富聯網|中時新聞網|Yahoo奇摩股市|Yahoo奇摩新聞|經濟日報|工商時報|鉅亨網|自由財經|MoneyDJ理財網)$', '', t).strip()
    return t

def norm_key(title):
    return re.sub(r'[\s\u3000]+', '', title)

# ---------- 1. 新聞源 A＋B：時報《熱門族群》＋鉅亨網〈熱門股〉〈焦點股〉 ----------
NEWS_DAYS = 5       # 近 5 天（跨週末也穩穩涵蓋 3 個交易日）
HOT_MIN_DAYS = 2    # 特別火熱條件：近 5 天內至少出現在 2 個不同日期
HOT_MIN_COUNT = 3   # 特別火熱條件：且總計 >= 3 則新聞
LIMIT_UP_PCT = 9.4  # 漲停判斷門檻（涵蓋各價位檔次跳動誤差）
LIMIT_UP_MIN_VOL = 10000  # 帶量漲停門檻：1 萬張（凱瑞人氣門檻）

SECTORS = [
    '軍工','無人機','矽光子','CPO','光通訊','光通','記憶體','DRAM','HBM','AI伺服器','伺服器','散熱','液冷','重電','機器人',
    'PCB','載板','玻璃基板','銅箔基板','CCL','玻纖布','鑽針','被動元件','半導體','封測','IC設計','晶圓代工','面板','網通','電源','BBU',
    '航運','貨櫃','散裝','航空','塑化','紡織','鋼鐵','水泥','生技','製藥','觀光','餐飲','營建','資產','金融','證券','電信',
    '電動車','汽車零組件','太陽能','儲能','風電','電池','低軌衛星','蘋概','綠能','遊戲','銅纜','高速傳輸','車用',
    '矽智財','IP','ASIC','先進封裝','CoWoS','PQC','資安','工業電腦','千金股','ETF','東協','內需','醫材','隱形眼鏡','油價','原物料','航太','造船'
]

# 「從無到有」關鍵字（凱瑞 10/31、11/1＋鳳梨 12/12）：公司新動作、新轉型、買地擴廠、新單
NEW_STORY_KW = [
    '轉型', '買地', '購地', '取得不動產', '擴廠', '建廠', '新廠', '簽約',
    '跨足', '切入', '打入', '供應鏈', '新訂單', '大單', '量產', '新產品',
    '合作', '結盟', '認證', '首度', '搶進', '布局', '佈局', '轉單', '漲價', '缺貨'
]

def fetch_chinatimes_direct(pages=2):
    items = []
    for page in range(1, pages + 1):
        try:
            url = f'https://www.chinatimes.com/search/{quote("熱門族群")}?page={page}'
            raw = fetch(url).decode('utf-8', errors='ignore')
            blocks = re.findall(r'<li[^>]*>(.*?)</li>', raw, re.S)
            for blk in blocks:
                m_link = re.search(r'<h3[^>]*class="title"[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
                if not m_link:
                    continue
                href, raw_title = m_link.group(1), m_link.group(2)
                title = clean_title(re.sub(r'<[^>]+>', '', raw_title))
                if '熱門族群》' not in title:
                    continue
                if href.startswith('/'):
                    href = 'https://www.chinatimes.com' + href
                m_time = re.search(r'datetime="(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})"', blk)
                if m_time:
                    dt = datetime.strptime(m_time.group(1).replace('T', ' '), '%Y-%m-%d %H:%M').replace(tzinfo=TPE)
                else:
                    m_d = re.search(r'/(\d{4})(\d{2})(\d{2})\d+-', href)
                    dt = datetime(int(m_d.group(1)), int(m_d.group(2)), int(m_d.group(3)), 12, 0, tzinfo=TPE) if m_d else NOW
                m_intro = re.search(r'<p[^>]*class="intro"[^>]*>(.*?)</p>', blk, re.S)
                desc = html_lib.unescape(re.sub(r'<[^>]+>', '', m_intro.group(1))).strip()[:200] if m_intro else ''
                items.append({
                    'title': title,
                    'link': href,
                    'pubDate': dt.isoformat(),
                    'desc': desc,
                    'src': '中時直連',
                    '_dt': dt,
                })
        except Exception as e:
            print('中時直連抓取失敗:', page, e)
            break
    return items

def fetch_gnews_hot_sectors(site, days=NEWS_DAYS):
    try:
        q = f'site:{site} "熱門族群" when:{days}d'
        url = f'https://news.google.com/rss/search?q={quote(q)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant'
        raw = fetch(url)
        items = []
        for item in ET.fromstring(raw).iter('item'):
            source = (item.findtext('source') or '').strip()
            title = clean_title(item.findtext('title') or '', source)
            if '熱門族群》' not in title:
                continue
            desc = html_lib.unescape(re.sub(r'<[^>]+>', '', item.findtext('description') or '')).strip()[:200]
            try:
                dt = parsedate_to_datetime((item.findtext('pubDate') or '').strip())
                dt = dt.replace(tzinfo=TPE) if dt.tzinfo is None else dt.astimezone(TPE)
            except Exception:
                dt = NOW
            items.append({
                'title': title,
                'link': (item.findtext('link') or '').strip(),
                'pubDate': dt.isoformat(),
                'desc': desc,
                'src': source or site,
                '_dt': dt,
            })
        return items
    except Exception as e:
        print('Google News RSS 失敗:', site, e)
        return []

def fetch_cnyes_hot_stocks(pages=2, days=NEWS_DAYS):
    cutoff_ts = (NOW - timedelta(days=days)).timestamp()
    items = []
    for page in range(1, pages + 1):
        try:
            url = f'https://api.cnyes.com/media/api/v1/newslist/category/tw_stock?limit=50&page={page}'
            data = json.loads(fetch(url))
            rows = (data.get('items') or {}).get('data') or []
            if not rows:
                break
            for r in rows:
                ts = r.get('publishAt') or 0
                if ts < cutoff_ts:
                    continue
                title = html_lib.unescape((r.get('title') or '').strip())
                if not any(tag in title for tag in ('〈熱門股〉', '〈焦點股〉')):
                    continue
                dt = datetime.fromtimestamp(ts, tz=TPE)
                summary = html_lib.unescape(re.sub(r'<[^>]+>', '', r.get('summary') or '')).strip()[:200]
                items.append({
                    'title': title,
                    'link': f"https://news.cnyes.com/news/id/{r.get('newsId')}",
                    'pubDate': dt.isoformat(),
                    'desc': summary,
                    'src': '鉅亨網',
                    '_dt': dt,
                })
        except Exception as e:
            print('鉅亨網 API 失敗:', page, e)
            break
    return items

news_by_key = {}
src_a_items = (
    fetch_chinatimes_direct(pages=2)
    + fetch_gnews_hot_sectors('chinatimes.com')
    + fetch_gnews_hot_sectors('money-link.com.tw')
)
src_b_items = fetch_cnyes_hot_stocks(pages=2)
for it in src_a_items + src_b_items:
    news_by_key.setdefault(norm_key(it['title']), it)

cutoff = NOW - timedelta(days=NEWS_DAYS)
news = [e for e in news_by_key.values() if e['_dt'] >= cutoff]
news.sort(key=lambda x: ('熱門族群》' not in x['title'], -x['_dt'].timestamp()))
cnt_a = sum(1 for n in news if '熱門族群》' in n['title'])
cnt_b = len(news) - cnt_a
print(f'新聞總計（去重、近 {NEWS_DAYS} 天）: {len(news)} 則（時報《熱門族群》{cnt_a} 則＋鉅亨網熱門/焦點股 {cnt_b} 則）')

# ---------- 2. EBC 參照資料 ----------
ebc_today = []
ebc_text_all = ''
ebc_codes = set()
ebc_code_names = {}
try:
    ebc = json.loads(fetch('https://pub-e13dde58e2134b369fa04c9c56ead9f5.r2.dev/data.json'))
    ebc_today = ebc['records'].get(ebc['dates'][0], [])
    ebc_text_all = ' '.join(r.get('text', '') for r in ebc_today)
    for r in ebc_today:
        for c in r.get('codes', []):
            ebc_codes.add(c)
            q = (r.get('quotes') or {}).get(c) or {}
            if q.get('name'):
                ebc_code_names[c] = q['name']
except Exception as e:
    print('EBC 抓取失敗:', e)
print('EBC 今日訊息:', len(ebc_today), '｜提到個股:', len(ebc_codes))

# ---------- 3. 每日行情（收盤價、漲跌、漲跌幅、成交量、成交金額） ----------
quotes = {}
twse_date = None
tpex_date = None

for row in json.loads(fetch('https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL')):
    code = (row.get('Code') or '').strip()
    close = parse_float(row.get('ClosingPrice'))
    if not code or close is None or close <= 0:
        continue
    chg = parse_float(row.get('Change'))
    prev = (close - chg) if chg is not None else None
    pct = round(chg / prev * 100, 2) if (chg is not None and prev and prev > 0) else None
    dt_iso = roc_to_iso(row.get('Date'))
    if dt_iso and not twse_date:
        twse_date = dt_iso
    quotes[code] = {
        'name': (row.get('Name') or '').strip(),
        'close': close,
        'change': chg,
        'pct': pct,
        'vol': round(parse_int(row.get('TradeVolume')) / 1000),
        'val': parse_int(row.get('TradeValue')),
        'market': '上市',
        'date': dt_iso,
    }

for row in json.loads(fetch('https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes')):
    code = (row.get('SecuritiesCompanyCode') or '').strip()
    close = parse_float(row.get('Close'))
    if not code or close is None or close <= 0:
        continue
    chg = parse_float(row.get('Change'))
    prev = (close - chg) if chg is not None else None
    pct = round(chg / prev * 100, 2) if (chg is not None and prev and prev > 0) else None
    dt_iso = roc_to_iso(row.get('Date'))
    if dt_iso and not tpex_date:
        tpex_date = dt_iso
    quotes[code] = {
        'name': (row.get('CompanyName') or '').strip(),
        'close': close,
        'change': chg,
        'pct': pct,
        'vol': round(parse_int(row.get('TradingShares')) / 1000),
        'val': parse_int(row.get('TransactionAmount')),
        'market': '上櫃',
        'date': dt_iso,
    }

if twse_date and tpex_date and twse_date == tpex_date:
    quote_date_label = twse_date
elif twse_date or tpex_date:
    parts = []
    if twse_date:
        parts.append(f"上市 {twse_date[5:]}")
    if tpex_date:
        parts.append(f"上櫃 {tpex_date[5:]}")
    quote_date_label = '・'.join(parts)
else:
    quote_date_label = '最近交易日'

print(f'行情檔數: {len(quotes)}（{quote_date_label}）')

name_to_code = {}
for c, q in quotes.items():
    if len(c) == 4 and c.isdigit() and not c.startswith('00') and len(q['name']) >= 2:
        name_to_code.setdefault(q['name'], c)

# ---------- 4. 盤面氣象台（成值排行前 100 檔＋帶量漲停統計） ----------
def is_value_rank_eligible(code):
    if len(code) == 4 and code.isdigit():
        return True
    if code.startswith('00') and len(code) <= 6:
        return True
    return False

val_candidates = [
    (c, q) for c, q in quotes.items()
    if is_value_rank_eligible(c) and q.get('val', 0) > 0 and q.get('change') is not None
]
val_candidates.sort(key=lambda x: -x[1]['val'])
top100 = val_candidates[:100]

w_up = sum(1 for _, q in top100 if q['change'] > 0)
w_down = sum(1 for _, q in top100 if q['change'] < 0)
w_flat = len(top100) - w_up - w_down
inverse_etf_up = [
    q['name'] for _, q in top100
    if q['change'] > 0 and ('反1' in q['name'] or '反一' in q['name'])
]

if w_up >= 80:
    w_level, w_label = 'strong', '強轉進攻'
    w_desc = '成值前 100 檔達 80 檔以上上漲，盤面明顯轉強，可依候選清單積極進攻。'
elif w_up >= 60:
    w_level, w_label = 'go', '順風可做'
    w_desc = '成值前 100 檔達 60 檔以上上漲，符合順風門檻，依候選清單與風控出手。'
else:
    w_level, w_label = 'stop', '盤差防守'
    w_desc = '成值前 100 檔未達 60 檔上漲，建議防守降水位、減少開新倉。'

all_limit_up = [
    (c, q) for c, q in quotes.items()
    if len(c) == 4 and c.isdigit() and not c.startswith('00')
    and q.get('pct') is not None and q['pct'] >= LIMIT_UP_PCT
]
vol_limit_up = [x for x in all_limit_up if x[1]['vol'] >= LIMIT_UP_MIN_VOL]
vol_limit_up.sort(key=lambda x: (-x[1]['vol'], -(x[1]['val'] or 0)))

weather = {
    'top_n': len(top100),
    'up': w_up,
    'down': w_down,
    'flat': w_flat,
    'level': w_level,
    'label': w_label,
    'desc': w_desc,
    'inverse_etf_up': inverse_etf_up,
    'limit_up_all': len(all_limit_up),
    'limit_up_vol': len(vol_limit_up),
    'quote_date': quote_date_label,
    'mixed_dates': bool(twse_date and tpex_date and twse_date != tpex_date),
}
print(f"盤面氣象台: {w_label}（成值前100：{w_up}漲/{w_down}跌/{w_flat}平）｜漲停全市場 {len(all_limit_up)} 家、帶量(>=1萬張) {len(vol_limit_up)} 家")

# ---------- 5. 注意／處置名單 ----------
today_iso = NOW.strftime('%Y-%m-%d')
d7 = (NOW - timedelta(days=7)).strftime('%Y%m%d')
d0 = NOW.strftime('%Y%m%d')
twse_notice = json.loads(fetch(f'https://www.twse.com.tw/rwd/zh/announcement/notice?response=json&startDate={d7}&endDate={d0}'))
twse_punish = json.loads(fetch('https://www.twse.com.tw/rwd/zh/announcement/punish?response=json'))
tpex_notice = json.loads(fetch('https://www.tpex.org.tw/www/zh-tw/bulletin/attention?response=json'))
tpex_punish = json.loads(fetch('https://www.tpex.org.tw/www/zh-tw/bulletin/disposal?response=json'))

watch = {}
def add_watch(code, name, market, kind, detail):
    e = watch.setdefault(code, {
        'code': code,
        'name': re.sub(r'\s*\(.*\)\s*$', '', str(name)),
        'market': market,
        'kinds': [],
        'details': [],
    })
    if kind not in e['kinds']:
        e['kinds'].append(kind)
    e['details'].append(detail)

rows = twse_notice.get('data') or []
dates = sorted({roc_to_iso(r[5]) for r in rows if roc_to_iso(r[5])})
latest = dates[-1] if dates else None
for r in rows:
    if roc_to_iso(r[5]) == latest:
        add_watch(r[1], r[2], '上市', '注意', f"注意 累計{r[3]}次（{latest[5:]}）")

rows = ((tpex_notice.get('tables') or [{}])[0]).get('data') or []
dates = sorted({roc_to_iso(r[5]) for r in rows if roc_to_iso(r[5])})
latest = dates[-1] if dates else None
for r in rows:
    if roc_to_iso(r[5]) == latest:
        add_watch(r[1], r[2], '上櫃', '注意', f"注意 累計{r[3]}次（{latest[5:]}）")

def period(s):
    p = re.split(r'[～~]', str(s or ''))
    return roc_to_iso(p[0]), roc_to_iso(p[1] if len(p) > 1 else p[0])

for r in (twse_punish.get('data') or []):
    s, e = period(r[6])
    if s and e and s <= today_iso <= e:
        add_watch(r[2], r[3], '上市', '處置', f"{r[7]} {s[5:]}~{e[5:]}")

for r in (((tpex_punish.get('tables') or [{}])[0]).get('data') or []):
    s, e = period(r[5])
    if s and e and s <= today_iso <= e:
        add_watch(r[2], r[3], '上櫃', '處置', f"第{r[4]}次處置 {s[5:]}~{e[5:]}")

print('注意＋處置(原始):', len(watch))

# ---------- 6. 族群關鍵字與比對（含連燒天數與個股強弱排序） ----------
def find_sectors(text):
    return [s for s in SECTORS if s in text]

def find_story_tags(text):
    return [kw for kw in NEW_STORY_KW if kw in text]

name_to_code_sorted = sorted(name_to_code.items(), key=lambda x: -len(x[0]))
def find_stocks(text):
    hits = []
    masked = text
    for name, code in name_to_code_sorted:
        if name in masked:
            hits.append(code)
            masked = masked.replace(name, ' ')
    return hits

sector_news = {}
for n in news:
    text = n['title'] + ' ' + n['desc']
    n['sectors'] = sorted(set(find_sectors(text)))
    n['stocks'] = find_stocks(text)
    for s in n['sectors']:
        sector_news.setdefault(s, []).append(n)

ebc_sectors = set(find_sectors(ebc_text_all))
news_stock_codes = set(c for n in news for c in n['stocks'])

sectors_out = []
hot_groups = []
for s, items in sector_news.items():
    day_set = sorted({it['pubDate'][:10] for it in items})
    cnt = len(items)
    days_cnt = len(day_set)
    is_hot = (days_cnt >= HOT_MIN_DAYS) and (cnt >= HOT_MIN_COUNT)
    is_cross = s in ebc_sectors
    sectors_out.append({
        'name': s,
        'count': cnt,
        'days': days_cnt,
        'dates': [d[5:].replace('-', '/') for d in day_set],
        'hot': is_hot,
        'cross': is_cross,
    })
    if is_hot:
        grp_items = sorted(items, key=lambda x: x['pubDate'], reverse=True)
        seen_stks = {}
        for it in grp_items:
            for c in it['stocks']:
                if c not in seen_stks:
                    q = quotes.get(c, {})
                    seen_stks[c] = {
                        'code': c,
                        'name': q.get('name', ''),
                        'close': q.get('close'),
                        'pct': q.get('pct'),
                        'vol': q.get('vol'),
                        'watch': watch[c]['kinds'] if c in watch else [],
                    }
        # 同題材漲最多排最前，其次成交量高排前
        stk_list = sorted(
            seen_stks.values(),
            key=lambda x: (
                x['pct'] is None,
                -(x['pct'] if x['pct'] is not None else -999),
                -(x['vol'] or 0),
            ),
        )
        hot_groups.append({
            'name': s,
            'count': cnt,
            'days': days_cnt,
            'dates': [d[5:].replace('-', '/') for d in day_set],
            'cross': is_cross,
            'stocks': stk_list,
            'news': [
                {
                    'title': it['title'],
                    'link': it['link'],
                    'pubDate': it['pubDate'],
                    'src': it.get('src', ''),
                }
                for it in grp_items
            ],
        })

sectors_out.sort(key=lambda x: (-x['days'], -x['count'], not x['cross']))
hot_groups.sort(key=lambda x: (-x['days'], -x['count'], not x['cross']))
hot_sectors = {g['name'] for g in hot_groups}

# ---------- 7. 注意／處置精選名單篩選 ----------
picked, dropped = [], []
for code, e in watch.items():
    q = quotes.get(code, {})
    e['close'] = q.get('close')
    e['pct'] = q.get('pct')
    e['vol'] = q.get('vol')
    in_news = code in news_stock_codes
    in_ebc = code in ebc_codes
    e['hit'] = ('新聞' if in_news else '') + ('＋' if in_news and in_ebc else '') + ('EBC' if in_ebc else '')
    e['news'] = [{'title': n['title'], 'link': n['link']} for n in news if code in n['stocks']][:3]
    e['sectors'] = sorted({s for n in news for s in n['sectors'] if code in n['stocks']})
    stock_hot = any(s in hot_sectors for s in e['sectors'])
    if not (in_news or in_ebc):
        e['drop_reason'] = '未上族群新聞'
        dropped.append(e)
        continue
    low_vol = e['vol'] is not None and e['vol'] < 10000
    low_price = e['close'] is not None and e['close'] < 20
    if (low_vol or low_price) and not stock_hot:
        e['drop_reason'] = ('量<1萬張 ' if low_vol else '') + ('價<20' if low_price else '')
        dropped.append(e)
        continue
    e['exempt'] = (low_vol or low_price) and stock_hot
    picked.append(e)

picked.sort(key=lambda x: (x.get('pct') is None, -(x.get('pct') if x.get('pct') is not None else -999), -(x.get('vol') or 0)))
print('注意/處置精選:', len(picked), '｜剔除:', len(dropped))

# ---------- 8. 均線（5MA / 60MA 季線方向）＋ 漲停股「標題主詞新聞」反查 ----------
def fetch_ma_info(code, market, ref_close=None):
    suffix = 'TW' if market == '上市' else 'TWO'
    url = f'https://query1.finance.yahoo.com/v8/finance/chart/{code}.{suffix}?range=6mo&interval=1d'
    try:
        data = json.loads(fetch(url, timeout=12))
        res = (data.get('chart') or {}).get('result') or []
        if not res:
            return None
        raw_closes = (res[0].get('indicators') or {}).get('quote', [{}])[0].get('close') or []
        closes = [c for c in raw_closes if c is not None and c > 0]
        if len(closes) < 5:
            return None
        cur = ref_close if (ref_close and ref_close > 0) else closes[-1]
        ma5 = round(sum(closes[-5:]) / 5, 2)
        dist_ma5_pct = round((cur - ma5) / cur * 100, 1) if cur > 0 else None
        ma60 = None
        ma60_up = None
        above_ma60 = None
        trend_ok = None
        if len(closes) >= 61:
            ma60 = round(sum(closes[-60:]) / 60, 2)
            ma60_prev = round(sum(closes[-61:-1]) / 60, 2)
            ma60_up = ma60 >= ma60_prev
            above_ma60 = cur >= ma60
            trend_ok = bool(ma60_up and above_ma60)
        elif len(closes) >= 20:
            # 上市未滿 60 日的新股改看月線
            ma20 = round(sum(closes[-20:]) / 20, 2)
            ma20_prev = round(sum(closes[-21:-1]) / 20, 2) if len(closes) >= 21 else ma20
            ma60 = None
            ma60_up = ma20 >= ma20_prev
            above_ma60 = cur >= ma20
            trend_ok = bool(ma60_up and above_ma60)
        return {
            'ma5': ma5,
            'dist_ma5_pct': dist_ma5_pct,
            'ma60': ma60,
            'ma60_up': ma60_up,
            'above_ma60': above_ma60,
            'trend_ok': trend_ok,
        }
    except Exception:
        return None

def fetch_stock_subject_news(code, name):
    """找標題直接點名該公司（主詞）的近 3 天新聞。"""
    found = {}
    # 1. 先撈已抓到的 A＋B 新聞中標題直接出現股名者
    for n in news:
        if name in n['title']:
            found.setdefault(norm_key(n['title']), {
                'title': n['title'],
                'link': n['link'],
                'pubDate': n['pubDate'],
                'src': n.get('src', ''),
                'desc': n.get('desc', ''),
            })
    # 2. 用 Google News RSS intitle 反查（鎖近 3 天）
    try:
        q = f'intitle:"{name}" when:3d'
        url = f'https://news.google.com/rss/search?q={quote(q)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant'
        raw = fetch(url, timeout=12)
        for item in ET.fromstring(raw).iter('item'):
            source = (item.findtext('source') or '').strip()
            raw_title = html_lib.unescape(item.findtext('title') or '')
            # 過濾散戶論壇貼文、個股概覽與廣告文，只留正規財經新聞
            if source in ('CMoney',) or any(
                bad in raw_title for bad in ('股市爆料同學會', '個股概覽', '歡迎訂閱', '討論區', '日本佳能')
            ):
                continue
            title = clean_title(raw_title, source)
            if name not in title:
                continue
            desc = html_lib.unescape(re.sub(r'<[^>]+>', '', item.findtext('description') or '')).strip()[:200]
            try:
                dt = parsedate_to_datetime((item.findtext('pubDate') or '').strip())
                dt = dt.replace(tzinfo=TPE) if dt.tzinfo is None else dt.astimezone(TPE)
            except Exception:
                dt = NOW
            found.setdefault(norm_key(title), {
                'title': title,
                'link': (item.findtext('link') or '').strip(),
                'pubDate': dt.isoformat(),
                'src': source or 'Google News',
                'desc': desc,
            })
    except Exception:
        pass

    items = sorted(found.values(), key=lambda x: x['pubDate'], reverse=True)
    return items[:3]

# 收集需要查均線的標的：帶量漲停（上限 25 檔）＋ 注意/處置精選
limit_up_raw = vol_limit_up[:25]
ma_targets = {}
for c, q in limit_up_raw:
    ma_targets[c] = (q['market'], q['close'])
for e in picked:
    ma_targets.setdefault(e['code'], (e['market'], e.get('close')))

ma_map = {}
subject_news_map = {}
with ThreadPoolExecutor(max_workers=8) as ex:
    fut_ma = {ex.submit(fetch_ma_info, c, mkt, cls): c for c, (mkt, cls) in ma_targets.items()}
    fut_news = {ex.submit(fetch_stock_subject_news, c, q['name']): c for c, q in limit_up_raw}
    for f in as_completed(fut_ma):
        c = fut_ma[f]
        try:
            ma_map[c] = f.result()
        except Exception:
            ma_map[c] = None
    for f in as_completed(fut_news):
        c = fut_news[f]
        try:
            subject_news_map[c] = f.result()
        except Exception:
            subject_news_map[c] = []

limit_up_qualified = []
limit_up_filtered = []
for c, q in limit_up_raw:
    ma = ma_map.get(c) or {}
    snews = subject_news_map.get(c) or []
    blob = ' '.join((it['title'] + ' ' + it.get('desc', '')) for it in snews)
    story_tags = find_story_tags(blob)
    sec_tags = sorted(set(find_sectors(blob)))
    # 補上從火熱族群池配對到的族群
    for n in news:
        if c in n['stocks']:
            for s in n['sectors']:
                if s not in sec_tags:
                    sec_tags.append(s)
    item = {
        'code': c,
        'name': q['name'],
        'market': q['market'],
        'close': q['close'],
        'pct': q['pct'],
        'vol': q['vol'],
        'val_yi': round(q['val'] / 1e8, 2),
        'ma5': ma.get('ma5'),
        'dist_ma5_pct': ma.get('dist_ma5_pct'),
        'ma60': ma.get('ma60'),
        'ma60_up': ma.get('ma60_up'),
        'above_ma60': ma.get('above_ma60'),
        'trend_ok': ma.get('trend_ok'),
        'watch_kinds': watch[c]['kinds'] if c in watch else [],
        'story_tags': story_tags,
        'sectors': sec_tags,
        'in_ebc': c in ebc_codes,
        'news': [{'title': it['title'], 'link': it['link'], 'pubDate': it['pubDate'], 'src': it.get('src', '')} for it in snews],
    }
    # 季線條件沒查到時（None）先留在主名單並標示未取得；明確下彎或在季線下才移到摺疊區
    if item['trend_ok'] is False:
        limit_up_filtered.append(item)
    else:
        limit_up_qualified.append(item)

# 有「從無到有」標籤的排前面，其餘照成交量高到低
limit_up_qualified.sort(key=lambda x: (len(x['story_tags']) == 0, -x['vol']))
print(f"今日帶量漲停（>=1萬張）: 季線合格 {len(limit_up_qualified)} 檔｜季線下彎/以下 {len(limit_up_filtered)} 檔")

for e in picked:
    ma = ma_map.get(e['code']) or {}
    e['ma5'] = ma.get('ma5')
    e['dist_ma5_pct'] = ma.get('dist_ma5_pct')
    e['ma60'] = ma.get('ma60')
    e['ma60_up'] = ma.get('ma60_up')
    e['above_ma60'] = ma.get('above_ma60')
    e['trend_ok'] = ma.get('trend_ok')

# ---------- 9. 第二波模組 A：早盤全球大事（美股風向球＋國際焦點新聞） ----------
US_BELLWETHERS = [
    ('NVDA', '輝達', 'AI晶片'),
    ('TSM', '台積ADR', '晶圓代工'),
    ('AVGO', '博通', 'ASIC/網通'),
    ('MU', '美光', '記憶體/HBM'),
    ('AMD', '超微', 'AI/CPU'),
    ('TSLA', '特斯拉', '機器人/自駕'),
    ('LITE', 'Lumentum', '矽光子/CPO'),
    ('COHR', 'Coherent', '光通訊'),
    ('AAPL', '蘋果', '消費電子'),
    ('MSFT', '微軟', '雲端AI'),
    ('GOOGL', 'Google', 'AI模型'),
    ('META', 'Meta', 'AI算力'),
]

GLOBAL_KW = [
    'AI', '輝達', 'NVIDIA', '台積電', '蘋果', 'Apple', '微軟', 'Google', '谷歌', 'Meta',
    '亞馬遜', 'Amazon', '特斯拉', 'Tesla', 'OpenAI', '博通', '美光', '超微', 'AMD',
    'Intel', '英特爾', 'SpaceX', '衛星', '光通訊', '矽光子', 'CPO', 'HBM', '記憶體',
    '半導體', '晶片', '伺服器', '機器人', '訂單', '大單', '擴產', '漲價', '缺貨',
    '關稅', '聯準會', 'Fed', '降息', '升息', '油價', '甲骨文', 'Oracle', '資料中心', '液冷', '散熱'
]

def fetch_us_quote(sym, zh_name, theme):
    url = f'https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d'
    try:
        data = json.loads(fetch(url, timeout=10))
        res = (data.get('chart') or {}).get('result') or []
        if not res:
            return None
        raw_closes = (res[0].get('indicators') or {}).get('quote', [{}])[0].get('close') or []
        closes = [c for c in raw_closes if c is not None and c > 0]
        if len(closes) < 2:
            return None
        cur, prev = closes[-1], closes[-2]
        pct = round((cur - prev) / prev * 100, 2)
        return {'sym': sym, 'name': zh_name, 'theme': theme, 'close': round(cur, 2), 'pct': pct}
    except Exception:
        return None

def fetch_global_news(days=3):
    cutoff_ts = (NOW - timedelta(days=days)).timestamp()
    items = []
    try:
        url = 'https://api.cnyes.com/media/api/v1/newslist/category/us_stock?limit=45&page=1'
        data = json.loads(fetch(url, timeout=15))
        rows = (data.get('items') or {}).get('data') or []
        for r in rows:
            ts = r.get('publishAt') or 0
            if ts < cutoff_ts:
                continue
            title = html_lib.unescape((r.get('title') or '').strip())
            summary = html_lib.unescape(re.sub(r'<[^>]+>', '', r.get('summary') or '')).strip()[:180]
            blob = title + ' ' + summary
            if not any(kw.lower() in blob.lower() for kw in GLOBAL_KW):
                continue
            dt = datetime.fromtimestamp(ts, tz=TPE)
            items.append({
                'title': title,
                'link': f"https://news.cnyes.com/news/id/{r.get('newsId')}",
                'pubDate': dt.isoformat(),
                'src': '鉅亨美股',
                'sectors': sorted(set(find_sectors(blob))),
            })
    except Exception as e:
        print('鉅亨美股新聞抓取失敗:', e)
    return items[:12]

us_bellwethers = []
with ThreadPoolExecutor(max_workers=8) as ex:
    futs = [ex.submit(fetch_us_quote, sym, nm, th) for sym, nm, th in US_BELLWETHERS]
    for f in as_completed(futs):
        r = f.result()
        if r:
            us_bellwethers.append(r)
us_bellwethers.sort(key=lambda x: -(x['pct']))
global_news = fetch_global_news(days=3)
print(f'早盤全球大事: 美股風向球 {len(us_bellwethers)} 檔｜焦點新聞 {len(global_news)} 則')

# ---------- 10. 第二波模組 B：公司大動靜（MOPS 重訊＋近 7 天買地／擴廠新聞） ----------
BIG_MOVE_KW = [
    '取得不動產', '購買土地', '買地', '購地', '擴廠', '建廠', '新建廠房', '廠房工程',
    '資本支出', '重大契約', '簽訂契約', '策略聯盟', '合作協議', '併購', '轉型', '新廠'
]
BIG_MOVE_EXCLUDE = ('使用權資產', '租賃', '續租', '承租', '展延租期', '解除租約')

mops_all = []
try:
    for row in json.loads(fetch('https://openapi.twse.com.tw/v1/opendata/t187ap04_L', timeout=15)):
        mops_all.append({
            'code': (row.get('公司代號') or '').strip(),
            'name': (row.get('公司名稱') or '').strip(),
            'market': '上市',
            'date': roc_to_iso(row.get('發言日期')) or today_iso,
            'event_date': roc_to_iso(row.get('事實發生日')),
            'title': re.sub(r'\s+', ' ', (row.get('主旨 ') or row.get('主旨') or '').strip()),
            'desc': re.sub(r'\s+', ' ', (row.get('說明') or '').strip()),
        })
except Exception as e:
    print('MOPS 上市重訊抓取失敗:', e)

try:
    for row in json.loads(fetch('https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O', timeout=15)):
        mops_all.append({
            'code': (row.get('SecuritiesCompanyCode') or '').strip(),
            'name': (row.get('CompanyName') or '').strip(),
            'market': '上櫃',
            'date': roc_to_iso(row.get('發言日期')) or today_iso,
            'event_date': roc_to_iso(row.get('事實發生日')),
            'title': re.sub(r'\s+', ' ', (row.get('主旨') or row.get('主旨 ') or '').strip()),
            'desc': re.sub(r'\s+', ' ', (row.get('說明') or '').strip()),
        })
except Exception as e:
    print('MOPS 上櫃重訊抓取失敗:', e)

big_moves_mops = []
seen_mops = set()
for m in mops_all:
    blob = m['title'] + ' ' + m['desc'][:250]
    tags = [kw for kw in BIG_MOVE_KW if kw in blob]
    if not tags:
        continue
    # 排除單純辦公室／廠房續租（除非同時提到購買土地／建廠／擴廠）
    if any(ex_kw in m['title'] for ex_kw in BIG_MOVE_EXCLUDE) and not any(k in blob for k in ('購買土地', '買地', '購地', '建廠', '擴廠')):
        continue
    key = (m['code'], norm_key(m['title'][:25]))
    if key in seen_mops:
        continue
    seen_mops.add(key)
    q = quotes.get(m['code'], {})
    big_moves_mops.append({
        'kind': 'MOPS',
        'code': m['code'],
        'name': m['name'] or q.get('name', ''),
        'market': m['market'],
        'date': m['date'],
        'title': m['title'],
        'tags': tags[:4],
        'close': q.get('close'),
        'pct': q.get('pct'),
        'vol': q.get('vol'),
        'link': f"https://www.google.com/search?q={quote(m['code'] + ' ' + m['name'] + ' ' + m['title'][:20])}",
        'src': 'MOPS 重訊',
    })

big_moves_news = []
try:
    q_bm = '("買地" OR "購地" OR "取得不動產" OR "擴廠" OR "建廠") ("台股" OR "上市" OR "上櫃" OR "億元" OR "重訊") when:7d'
    raw_bm = fetch(f'https://news.google.com/rss/search?q={quote(q_bm)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant', timeout=15)
    seen_bm_news = set()
    for item in ET.fromstring(raw_bm).iter('item'):
        source = (item.findtext('source') or '').strip()
        raw_title = html_lib.unescape(item.findtext('title') or '')
        if source in ('CMoney', '591新聞', '好房網News', '住展房屋網') or any(
            bad in raw_title for bad in ('房市', '房價', '預售屋', '房貸', '購屋', '股市爆料同學會', '重劃區', '建案', '建商')
        ):
            continue
        title = clean_title(raw_title, source)
        desc = html_lib.unescape(re.sub(r'<[^>]+>', '', item.findtext('description') or '')).strip()[:180]
        blob = title + ' ' + desc
        stks = find_stocks(blob)
        secs = sorted(set(find_sectors(blob)))
        tags = [kw for kw in BIG_MOVE_KW if kw in blob]
        if not (stks or secs) or not tags:
            continue
        nk = norm_key(title)
        if nk in seen_bm_news:
            continue
        seen_bm_news.add(nk)
        try:
            dt = parsedate_to_datetime((item.findtext('pubDate') or '').strip())
            dt = dt.replace(tzinfo=TPE) if dt.tzinfo is None else dt.astimezone(TPE)
        except Exception:
            dt = NOW
        big_moves_news.append({
            'kind': 'NEWS',
            'date': dt.strftime('%Y-%m-%d'),
            'pubDate': dt.isoformat(),
            'title': title,
            'tags': tags[:4],
            'stocks': [{'code': c, 'name': quotes.get(c, {}).get('name', ''), 'pct': quotes.get(c, {}).get('pct')} for c in stks[:4]],
            'sectors': secs[:3],
            'link': (item.findtext('link') or '').strip(),
            'src': source or '財經新聞',
        })
except Exception as e:
    print('公司大動靜新聞抓取失敗:', e)

big_moves_news.sort(key=lambda x: x.get('pubDate', ''), reverse=True)
big_moves = {
    'mops': big_moves_mops[:10],
    'news': big_moves_news[:8],
    'mops_total_scanned': len(mops_all),
}
print(f"公司大動靜: MOPS 命中 {len(big_moves['mops'])} 則（掃描 {len(mops_all)} 則）｜近 7 天新聞 {len(big_moves['news'])} 則")

# ---------- 11. 第二波模組 C：龍頭法說會追蹤（台積電 2330、大立光 3008） ----------
LEADERS = [
    ('2330', '台積電'),
    ('3008', '大立光'),
]

def fetch_leader_earnings(code, name):
    # 1. 檢查 MOPS 有無即將召開法說會公告
    upcoming = None
    for m in mops_all:
        if m['code'] == code and '法人說明會' in m['title']:
            upcoming = {'date': m.get('event_date') or m.get('date'), 'title': m['title']}
            break
    # 2. 抓標題同時含公司名＋「法說」的近 90 天新聞（涵蓋最新一季法說會；若 intitle 空回則降級一般查詢）
    items = []
    seen_l = set()
    queries = [f'intitle:"{name}" intitle:"法說" when:90d', f'"{name}" "法說會" when:90d']
    for q_l in queries:
        if items:
            break
        try:
            raw_l = fetch(f'https://news.google.com/rss/search?q={quote(q_l)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant', timeout=15)
            for item in ET.fromstring(raw_l).iter('item'):
                source = (item.findtext('source') or '').strip()
                raw_title = html_lib.unescape(item.findtext('title') or '')
                if source in ('CMoney',) or any(bad in raw_title for bad in ('股市爆料同學會', '歡迎訂閱', '討論牆')):
                    continue
                title = clean_title(raw_title, source)
                if not re.search(rf'{re.escape(name)}.{{0,4}}法說', title):
                    continue
                nk = norm_key(title)
                if nk in seen_l:
                    continue
                seen_l.add(nk)
                desc = html_lib.unescape(re.sub(r'<[^>]+>', '', item.findtext('description') or '')).strip()[:200]
                blob = title + ' ' + desc
                try:
                    dt = parsedate_to_datetime((item.findtext('pubDate') or '').strip())
                    dt = dt.replace(tzinfo=TPE) if dt.tzinfo is None else dt.astimezone(TPE)
                except Exception:
                    dt = NOW
                mentioned_codes = [c for c in find_stocks(blob) if c != code]
                items.append({
                    'title': title,
                    'link': (item.findtext('link') or '').strip(),
                    'pubDate': dt.isoformat(),
                    'src': source or '財經新聞',
                    'sectors': sorted(set(find_sectors(blob))),
                    'stocks': [{'code': c, 'name': quotes.get(c, {}).get('name', ''), 'pct': quotes.get(c, {}).get('pct')} for c in mentioned_codes[:5]],
                })
        except Exception as e:
            print(f'{name} 法說會新聞抓取失敗:', e)

    items.sort(key=lambda x: x['pubDate'], reverse=True)
    items = items[:5]
    all_secs = sorted({s for it in items for s in it['sectors']})
    seen_st = {}
    for it in items:
        for st in it['stocks']:
            seen_st.setdefault(st['code'], st)
    q = quotes.get(code, {})
    return {
        'code': code,
        'name': name,
        'close': q.get('close'),
        'pct': q.get('pct'),
        'vol': q.get('vol'),
        'upcoming': upcoming,
        'sectors': all_secs,
        'stocks': list(seen_st.values())[:8],
        'news': items,
    }

leader_earnings = [fetch_leader_earnings(c, nm) for c, nm in LEADERS]
print('龍頭法說會:', ', '.join(f"{x['name']}({len(x['news'])}則)" for x in leader_earnings))

for n in news:
    n.pop('_dt', None)
    n.pop('q', None)

OUT = {
    'generated_at': NOW.strftime('%Y-%m-%d %H:%M'),
    'quote_date': quote_date_label,
    'weather': weather,
    'limit_up': limit_up_qualified,
    'limit_up_filtered': limit_up_filtered,
    'limit_up_min_vol': LIMIT_UP_MIN_VOL,
    'hot_groups': hot_groups,
    'sectors': sectors_out,
    'news': news[:200],
    'global_intel': {
        'bellwethers': us_bellwethers,
        'news': global_news,
    },
    'big_moves': big_moves,
    'leader_earnings': leader_earnings,
    'ebc': [
        {
            'ts': r.get('ts'),
            'label': r.get('label'),
            'text': r.get('text'),
            'codes': [
                {
                    'code': c,
                    'name': ebc_code_names.get(c, ''),
                    'pct': ((r.get('quotes') or {}).get(c) or {}).get('change_pct'),
                }
                for c in r.get('codes', [])
            ],
        }
        for r in ebc_today[:40]
    ],
    'picked': picked,
    'dropped': dropped,
    'hot_min_days': HOT_MIN_DAYS,
    'hot_threshold': HOT_MIN_COUNT,
    'news_days': NEWS_DAYS,
}

here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, 'data.js'), 'w', encoding='utf-8') as f:
    f.write('const DATA = ')
    json.dump(OUT, f, ensure_ascii=False, indent=1)
    f.write(';\n')

print(f'已輸出 data.js（特別火熱族群：{len(hot_groups)} 組｜帶量漲停合格：{len(limit_up_qualified)} 檔）')
for s in sectors_out[:10]:
    print(('🔥' if s['hot'] else '  ') + ('🟡' if s['cross'] else '  '), s['name'], f"跨{s['days']}天/{s['count']}則", s['dates'])
