# 台股選股儀表板 demo：抓資料＋篩選邏輯，輸出 data.json
import json, re, subprocess, xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TPE = ZoneInfo('Asia/Taipei')
NOW = datetime.now(TPE)
OUT = {}

def fetch(url, timeout=20):
    r = subprocess.run(['/usr/bin/curl', '-s', '--max-time', str(timeout), '-A', 'Mozilla/5.0', url],
                       capture_output=True, check=True)
    return r.stdout

def roc_to_iso(s):
    if not s: return None
    s = str(s).strip()
    m = re.search(r'(\d{2,3})[./](\d{1,2})[./](\d{1,2})', s) or re.match(r'^(\d{3})(\d{2})(\d{2})$', s)
    if not m: return None
    return f"{int(m.group(1))+1911}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"

# ---------- 1. 新聞源 A＋B：時報《熱門族群》＋鉅亨網〈熱門股〉〈焦點股〉 ----------
# 2026-12-12 鳳梨拍板 A＋B 抓法：
#   A（主力）：Google News RSS 鎖定 chinatimes.com＋money-link.com.tw 的時報《熱門族群》系列（跟三竹新聞同源）
#   B（補強）：鉅亨網公開 JSON API（tw_stock）的〈熱門股〉與〈焦點股〉，不靠 Google、兼作備援
import html as html_lib
from urllib.parse import quote
from email.utils import parsedate_to_datetime

NEWS_DAYS = 5  # 近 5 天（跨週末也穩穩涵蓋 3 個交易日）
HOT_MIN_DAYS = 2  # 特別火熱條件：近 5 天內至少出現在 2 個不同日期
HOT_MIN_COUNT = 3  # 特別火熱條件：且總計 >= 3 則新聞

SECTORS = ['軍工','無人機','矽光子','CPO','光通訊','光通','記憶體','DRAM','HBM','AI伺服器','伺服器','散熱','液冷','重電','機器人',
           'PCB','載板','玻璃基板','銅箔基板','CCL','玻纖布','鑽針','被動元件','半導體','封測','IC設計','晶圓代工','面板','網通','電源','BBU',
           '航運','貨櫃','散裝','航空','塑化','紡織','鋼鐵','水泥','生技','製藥','觀光','餐飲','營建','資產','金融','證券','電信',
           '電動車','汽車零組件','太陽能','儲能','風電','電池','低軌衛星','蘋概','綠能','遊戲','銅纜','高速傳輸','車用',
           '矽智財','IP','ASIC','先進封裝','CoWoS','PQC','資安','工業電腦','千金股','ETF','東協','內需','醫材','隱形眼鏡','油價','原物料','航太','造船']
# 註：SECTORS 用於第 5 節比對新聞標題／摘要貼族群標籤。

def clean_title(title, source=''):
    t = html_lib.unescape(title or '').strip()
    if source and t.endswith(' - ' + source):
        t = t[:-len(' - ' + source)].strip()
    # 去掉中時／旺得富常見的頻道尾巴（如「- 上市櫃」「- 財經」「- 證券」）
    t = re.sub(r'\s*-\s*(?:上市櫃|財經|證券|科技|焦點|即時|旺得富理財網|富聯網|中時新聞網)$', '', t).strip()
    return t

def norm_key(title):
    return re.sub(r'[\s\u3000]+', '', title)

def fetch_chinatimes_direct(pages=2):
    """直接抓中時新聞網搜尋頁，取得不經 Google 轉址的直連 URL，降低 404 風險。"""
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
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=TPE)
                else:
                    dt = dt.astimezone(TPE)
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
# 優先順序：中時直連（不經 Google 跳轉） > Google News 中時／旺得富 > Google News 富聯網 > 鉅亨網
src_a_items = (
    fetch_chinatimes_direct(pages=2)
    + fetch_gnews_hot_sectors('chinatimes.com')
    + fetch_gnews_hot_sectors('money-link.com.tw')
)
src_b_items = fetch_cnyes_hot_stocks(pages=2)
for it in src_a_items + src_b_items:
    news_by_key.setdefault(norm_key(it['title']), it)  # 同稿跨站轉載，正規化標題去重

cutoff = NOW - timedelta(days=NEWS_DAYS)
news = [e for e in news_by_key.values() if e['_dt'] >= cutoff]
# 《熱門族群》系列（時報稿）排最前，其餘照時間新→舊
news.sort(key=lambda x: ('熱門族群》' not in x['title'], -x['_dt'].timestamp()))
cnt_a = sum(1 for n in news if '熱門族群》' in n['title'])
cnt_b = len(news) - cnt_a
print(f'新聞總計（去重、近 {NEWS_DAYS} 天）: {len(news)} 則（時報《熱門族群》{cnt_a} 則＋鉅亨網熱門/焦點股 {cnt_b} 則）')

# ---------- 2. EBC 參照資料 ----------
ebc = json.loads(fetch('https://pub-e13dde58e2134b369fa04c9c56ead9f5.r2.dev/data.json'))
ebc_today = ebc['records'].get(ebc['dates'][0], [])
ebc_text_all = ' '.join(r.get('text', '') for r in ebc_today)
ebc_codes = set()
ebc_code_names = {}
for r in ebc_today:
    for c in r.get('codes', []):
        ebc_codes.add(c)
        q = (r.get('quotes') or {}).get(c) or {}
        if q.get('name'): ebc_code_names[c] = q['name']
print('EBC 今日訊息:', len(ebc_today), '｜提到個股:', len(ebc_codes))

# ---------- 3. 每日行情（收盤價、成交量） ----------
quotes = {}  # code -> {name, close, vol_lots, market}
for row in json.loads(fetch('https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL')):
    try:
        quotes[row['Code']] = {'name': row['Name'], 'close': float(row['ClosingPrice'] or 0),
                               'vol': round(int(row['TradeVolume'] or 0)/1000), 'market': '上市'}
    except (ValueError, KeyError): pass
for row in json.loads(fetch('https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes')):
    try:
        quotes[row['SecuritiesCompanyCode']] = {'name': row['CompanyName'], 'close': float(row['Close'] or 0),
                                                'vol': round(int(row['TradingShares'] or 0)/1000), 'market': '上櫃'}
    except (ValueError, KeyError): pass
print('行情檔數:', len(quotes))
name_to_code = {}
for c, q in quotes.items():
    if len(c) == 4 and c.isdigit() and len(q['name']) >= 2:  # 只用四碼普通股做名稱比對，避免權證雜訊
        name_to_code.setdefault(q['name'], c)

# ---------- 4. 注意／處置名單 ----------
today_iso = NOW.strftime('%Y-%m-%d')
d7 = (NOW - timedelta(days=7)).strftime('%Y%m%d')
d0 = NOW.strftime('%Y%m%d')
twse_notice = json.loads(fetch(f'https://www.twse.com.tw/rwd/zh/announcement/notice?response=json&startDate={d7}&endDate={d0}'))
twse_punish = json.loads(fetch('https://www.twse.com.tw/rwd/zh/announcement/punish?response=json'))
tpex_notice = json.loads(fetch('https://www.tpex.org.tw/www/zh-tw/bulletin/attention?response=json'))
tpex_punish = json.loads(fetch('https://www.tpex.org.tw/www/zh-tw/bulletin/disposal?response=json'))

watch = {}  # code -> entry
def add_watch(code, name, market, kind, detail):
    e = watch.setdefault(code, {'code': code, 'name': re.sub(r'\s*\(.*\)\s*$', '', str(name)), 'market': market,
                                'kinds': [], 'details': []})
    if kind not in e['kinds']: e['kinds'].append(kind)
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

# ---------- 5. 族群關鍵字與比對（含連燒天數計算） ----------
def find_sectors(text):
    return [s for s in SECTORS if s in text]

name_to_code_sorted = sorted(name_to_code.items(), key=lambda x: -len(x[0]))
def find_stocks(text):
    """由長股名往短股名比對並遮罩已命中字串，避免「中華電」誤配「中華／華電」。"""
    hits = []
    masked = text
    for name, code in name_to_code_sorted:
        if name in masked:
            hits.append(code)
            masked = masked.replace(name, ' ')
    return hits

sector_news = {}  # sector -> list of news items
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
                    seen_stks[c] = quotes.get(c, {}).get('name', '')
        hot_groups.append({
            'name': s,
            'count': cnt,
            'days': days_cnt,
            'dates': [d[5:].replace('-', '/') for d in day_set],
            'cross': is_cross,
            'stocks': [{'code': c, 'name': nm} for c, nm in seen_stks.items()],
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

# ---------- 6. 精選名單篩選 ----------
picked, dropped = [], []
for code, e in watch.items():
    q = quotes.get(code, {})
    e['close'] = q.get('close')
    e['vol'] = q.get('vol')
    in_news = code in news_stock_codes
    in_ebc = code in ebc_codes
    e['hit'] = ('新聞' if in_news else '') + ('＋' if in_news and in_ebc else '') + ('EBC' if in_ebc else '')
    e['news'] = [{'title': n['title'], 'link': n['link']} for n in news if code in n['stocks']][:3]
    e['sectors'] = sorted({s for n in news for s in n['sectors'] if code in n['stocks']})
    stock_hot = any(s in hot_sectors for s in e['sectors'])
    if not (in_news or in_ebc):
        e['drop_reason'] = '未上族群新聞'; dropped.append(e); continue
    low_vol = e['vol'] is not None and e['vol'] < 10000
    low_price = e['close'] is not None and e['close'] < 20
    if (low_vol or low_price) and not stock_hot:
        e['drop_reason'] = ('量<1萬張 ' if low_vol else '') + ('價<20' if low_price else ''); dropped.append(e); continue
    e['exempt'] = (low_vol or low_price) and stock_hot
    picked.append(e)
print('精選:', len(picked), '｜剔除:', len(dropped))

for n in news:
    n.pop('_dt', None)
    n.pop('q', None)

OUT = {
    'generated_at': NOW.strftime('%Y-%m-%d %H:%M'),
    'quote_date': '前一交易日' ,
    'hot_groups': hot_groups,
    'sectors': sectors_out,
    'news': news[:200],
    'ebc': [{'ts': r.get('ts'), 'label': r.get('label'), 'text': r.get('text'),
             'codes': [{'code': c, 'name': ebc_code_names.get(c, ''),
                        'pct': ((r.get('quotes') or {}).get(c) or {}).get('change_pct')} for c in r.get('codes', [])]}
            for r in ebc_today[:40]],
    'picked': picked,
    'dropped': dropped,
    'hot_min_days': HOT_MIN_DAYS,
    'hot_threshold': HOT_MIN_COUNT,
    'news_days': NEWS_DAYS,
}
import os
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, 'data.js'), 'w') as f:
    f.write('const DATA = ')
    json.dump(OUT, f, ensure_ascii=False, indent=1)
    f.write(';\n')
print(f'已輸出 data.js（特別火熱族群：{len(hot_groups)} 組）')
for s in sectors_out[:12]:
    print(('🔥' if s['hot'] else '  ') + ('🟡' if s['cross'] else '  '), s['name'], f"跨{s['days']}天/{s['count']}則", s['dates'])
