"""
Build the 가격 맵 (prices.json) for 홈밥러 (fridge-app F120; specs/food-cost.md AC1–AC3).

Inputs
  - data.go.kr file datasets, downloaded through the portal's own download flow (no key):
      참가격 생필품 가격 (15083256, monthly) and KAMIS 월별 농축수산물 소매가격 (15087482, yearly)
    or local copies with --chamga / --kamis.
  - mapping.csv (hand-reviewed ingredient -> source keys) and manual*.csv (hand-researched prices).
Output
  - prices.json: { version, built, sources, items: { ingredientId: { per100g?, perPiece?, packGrams?, packPieces?,
    src, asOf, detail, where?, url? } } }. Regional values are added once a keyed API is configured.
Rules
  - KAMIS: rows of the 상품 grade; a pair without 상품 uses the first grade in GRADE_FALLBACK. Value = median over
    the 12 monthly averages of all mapped pairs. Weight units give per100g; count units (개, 마리, 포기…) perPiece.
  - 참가격: regular-price rows only (no sale, no 1+1). Per product: median over stores, divided by the capacity in
    its name (g/ml/L/kg -> per100g; 개/개입/입/구/매/봉/캔/팩 -> perPiece). Per ingredient: median across products.
  - Both sources: KAMIS for fresh food; 참가격 for packaged goods (KAMIS codes 8xx are packaged).
  - manual rows fill ingredients no survey covers; they keep their own date and store.
  - Inflation (F256, specs/price-inflation.md): with the env var KOSIS_API_KEY, each manual price is multiplied by
    CPI(latest month) / CPI(checked month) of its cpi_group (농산물, 축산물, 수산물, 가공식품) from KOSIS table
    DT_1J22112 (품목성질별 소비자물가지수, 2020=100) and rounded to 10원; the entry then carries adjusted (CPI month)
    and factor. The series is saved to cpi.json; when KOSIS fails the build uses that file and warns. Without either,
    hand prices stay as checked.
  - Regions (F121), only with the env var DATA_GO_KR_KEY (data.go.kr key, a GitHub Actions secret):
      KAMIS comes from the monthly API (B552845/perYearMonth, 소매, the last 12 finished months, 22 cities mapped to
      시·도); 전국 = per month the median over cities, then the 12-month median. 참가격 stores get their 시·도 from
      the store API (B551919 getStoreInfoSvc). A region's value = the same rules over that region's rows; a region
      needs MIN_REGION_ROWS observations. If an API call keeps failing, the build falls back to the files (전국 only)
      and says so.
Run
  python build_prices.py [--chamga file.csv] [--kamis file.csv] [--out prices.json]
  (DATA_GO_KR_KEY and KOSIS_API_KEY optional)
Fails loudly (non-zero exit) on a download, parse or check problem; the old prices.json is then left as it was.
"""
import argparse
import csv
import datetime as dt
import glob
import io
import json
import os
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
UA = {'User-Agent': 'Mozilla/5.0 (homebabler price build)'}
CHAMGA_PK, KAMIS_PK = '15083256', '15087482'
GRADE_FALLBACK = ['상품', '中', '중품', 'M과', 'L과', '중멸', '大', '小', 'S과']
COUNT_UNITS_KAMIS = {'개': 1, '마리': 1, '포기': 1, '장': 1, '묶음': 1, '봉': 1, '손': 2}
COUNT_WORDS = '개입|개|입|구|매|봉|캔|팩|롤|인|번들|세트'
MIN_REGION_ROWS = 3
# KAMIS survey cities -> the app's 시·도 (price-map.ts REGIONS)
CITY_REGION = {'서울': '서울', '부산': '부산', '대구': '대구', '인천': '인천', '광주': '광주', '대전': '대전', '울산': '울산',
               '세종': '세종', '수원': '경기', '성남': '경기', '고양': '경기', '용인': '경기', '의정부': '경기', '춘천': '강원',
               '강릉': '강원', '청주': '충북', '천안': '충남', '전주': '전북', '순천': '전남', '포항': '경북', '안동': '경북',
               '창원': '경남', '제주': '제주'}
# 참가격 area names -> 시·도 (first word found wins; "(구)" names still map)
AREA_WORDS = [('서울', '서울'), ('부산', '부산'), ('대구', '대구'), ('인천', '인천'), ('대전', '대전'), ('울산', '울산'),
              ('세종', '세종'), ('경기', '경기'), ('강원', '강원'), ('충청북', '충북'), ('충북', '충북'), ('충청남', '충남'),
              ('충남', '충남'), ('전북', '전북'), ('전라북', '전북'), ('경상북', '경북'), ('경북', '경북'), ('경상남', '경남'),
              ('경남', '경남'), ('제주', '제주'), ('전라남', '전남'), ('전남', '전남'), ('광주', '광주')]
SPACES = re.compile(r'\s+')
# F256: CPI by commodity nature on KOSIS; groups are found by their names, so codes need not be hard-coded
KOSIS_URL = 'https://kosis.kr/openapi/Param/statisticsParameterData.do'
KOSIS_TABLE = 'DT_1J22112'
CPI_GROUPS = ('농산물', '축산물', '수산물', '가공식품')
CPI_MONTHS = 60  # months fetched; a price checked before that keeps factor 1
CPI_FILE = os.path.join(HERE, 'cpi.json')


def api_get(base, params, key, tries=5):
    """GET a data.go.kr API with retries (its gateway drops connections now and then); the key is never logged."""
    q = urllib.parse.urlencode({**params, 'serviceKey': key, 'ServiceKey': key})
    last = None
    for i in range(tries):
        try:
            return urllib.request.urlopen(base + '?' + q, timeout=120).read().decode('utf-8', 'replace')
        except Exception as e:  # noqa: BLE001 - retried, then raised without the URL (it holds the key)
            last = f'{type(e).__name__}: {str(e)[:120]}'.replace(key, '***')
            time.sleep(5 * (i + 1))
    raise RuntimeError(f'{base.split("/")[-2]}: gave up after {tries} tries ({last})')


def kamis_api_rows(key, today=None):
    """Retail rows of the last 12 finished months from the KAMIS monthly API, normalised like the file rows."""
    today = today or dt.date.today()
    end = month_minus(today, 1).replace('-', '')
    start = month_minus(today, 12).replace('-', '')
    rows, page = [], 1
    while True:
        d = json.loads(api_get('https://apis.data.go.kr/B552845/perYearMonth/price', {
            'pageNo': page, 'numOfRows': 1000, 'returnType': 'JSON', 'cond[exmn_ym::GTE]': start,
            'cond[exmn_ym::LTE]': end, 'cond[se_cd::EQ]': '01',
            'selectable': 'exmn_ym,item_cd,item_nm,vrty_nm,grd_nm,sgg_nm,unit,unit_sz,pmm_avgprc'}, key))
        head = d['response'].get('header', {})
        if str(head.get('resultCode', '0')) not in ('0', '00'):
            raise RuntimeError(f'KAMIS API: {head}')
        body = d['response']['body']
        items = (body.get('items') or {}).get('item') or []
        items = items if isinstance(items, list) else [items]
        for r in items:
            region = CITY_REGION.get(r['sgg_nm'])
            if region is None:
                continue
            rows.append({'ym': r['exmn_ym'], 'code': r['item_cd'], 'pair': (r['item_nm'], r['vrty_nm']),
                         'grade': r['grd_nm'], 'price': r['pmm_avgprc'], 'weight': r['unit_sz'], 'unit': r['unit'],
                         'region': region})
        if page * 1000 >= int(body['totalCount']):
            break
        page += 1
    if not rows:
        raise RuntimeError('KAMIS API returned no retail rows')
    return rows, f'{start[:4]}-{start[4:]}~{end[:4]}-{end[4:]}'


def chamga_store_regions(key):
    """{store name without spaces: 시·도} from the 참가격 store and area-code APIs."""
    base = 'https://apis.data.go.kr/B551919/ProductPriceInfoService/'
    areas = re.findall(r'<code>([^<]*)</code>\s*<codeName>([^<]*)</codeName>',
                       api_get(base + 'getStandardInfoSvc.do', {'classCode': 'AR'}, key))
    area_region = {}
    for code, name in areas:
        hit = next((r for w, r in AREA_WORDS if w in name), None)
        if hit:
            area_region[code] = hit
    stores = re.findall(r'<entpName>([^<]*)</entpName>\s*<entpTypeCode>[^<]*</entpTypeCode>\s*'
                        r'<entpAreaCode>([^<]*)</entpAreaCode>', api_get(base + 'getStoreInfoSvc.do', {}, key))
    out = {SPACES.sub('', n): area_region[a] for n, a in stores if a in area_region}
    if len(out) < 100:
        raise RuntimeError(f'참가격 store API: only {len(out)} stores with a region')
    return out


def fetch(pk):
    """Download the current file of a data.go.kr file dataset; returns (bytes, dataset file name)."""
    def get(url, data=None):
        return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=UA), timeout=180).read()

    page = get(f'https://www.data.go.kr/data/{pk}/fileData.do').decode('utf-8', 'ignore')
    m = re.search(r"fn_fileDataDown\('%s',\s*'([^']+)'" % pk, page)
    if not m:
        raise RuntimeError(f'{pk}: download button not found on the dataset page')
    q = urllib.parse.urlencode({'publicDataPk': pk, 'publicDataDetailPk': m.group(1), 'fileDetailSn': 1,
                                'publicDataTyCode': 'PR0051'})
    info = json.loads(get('https://www.data.go.kr/tcs/dss/selectFileDataDownload.do?' + q))
    if not info.get('status'):
        raise RuntimeError(f'{pk}: portal refused the download: {info}')
    form = urllib.parse.urlencode({'atchFileId': info['atchFileId'], 'fileDetailSn': info['fileDetailSn']}).encode()
    if json.loads(get('https://www.data.go.kr/cmm/cmm/check-limit.json', form)).get('needCaptcha'):
        raise RuntimeError(f'{pk}: the portal asks for a captcha; try again later')
    body = get(f"https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId={info['atchFileId']}"
               f"&fileDetailSn={info['fileDetailSn']}")
    return body, info['dataSetFileDetailInfo'].get('dataNm', '')


def kosis_cpi(key, months=CPI_MONTHS):
    """{group: {'YYYY-MM': index}} for CPI_GROUPS from KOSIS. Raises on any problem (the caller falls back)."""
    params = {'method': 'getList', 'apiKey': key, 'orgId': '101', 'tblId': KOSIS_TABLE, 'objL1': 'ALL',
              'itmId': 'ALL', 'prdSe': 'M', 'newEstPrdCnt': str(months), 'format': 'json', 'jsonVD': 'Y'}
    req = urllib.request.Request(KOSIS_URL + '?' + urllib.parse.urlencode(params), headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode('utf-8'))
    return cpi_series(data)


def cpi_series(data):
    """Parses a KOSIS statisticsParameterData JSON answer into {group: {'YYYY-MM': index}}."""
    if isinstance(data, dict):  # KOSIS reports errors as {"err": "...", "errMsg": "..."}
        raise RuntimeError(f"KOSIS error {data.get('err')}: {data.get('errMsg')}")
    out = {g: {} for g in CPI_GROUPS}
    for row in data:
        name = SPACES.sub('', str(row.get('C1_NM', '')))
        item = SPACES.sub('', str(row.get('ITM_NM', '')))
        value = str(row.get('DT', '')).strip()
        if name in out and item in ('지수', '소비자물가지수') and value not in ('', '-'):
            p = str(row['PRD_DE'])
            out[name][f'{p[:4]}-{p[4:6]}'] = float(value)
    missing = [g for g, s in out.items() if not s]
    if missing:
        raise RuntimeError(f'KOSIS {KOSIS_TABLE}: no index rows for {missing}')
    return out


def load_cpi(key):
    """CPI series from KOSIS (then saved to CPI_FILE) or, if that fails, the last saved file; None without either."""
    if key:
        try:
            series = kosis_cpi(key)
            with open(CPI_FILE, 'w', encoding='utf-8') as f:
                json.dump({'table': KOSIS_TABLE, 'series': series}, f, ensure_ascii=False, indent=1, sort_keys=True)
                f.write('\n')
            print(f"KOSIS CPI: latest {max(series['가공식품'])}")
            return series
        except Exception as e:  # noqa: BLE001 - inflation is optional (AC4); the saved series is used instead
            print(f'warning: KOSIS CPI failed, using the saved {os.path.basename(CPI_FILE)}: {e}', file=sys.stderr)
    if os.path.exists(CPI_FILE):
        with open(CPI_FILE, encoding='utf-8') as f:
            return json.load(f)['series']
    if key:
        print('warning: no saved CPI either; hand prices stay as checked', file=sys.stderr)
    return None


def cpi_factor(series, group, checked):
    """(factor, CPI month) for a price checked in 'YYYY-MM'; (1.0, None) when there is nothing to apply (AC3)."""
    s = (series or {}).get(group)
    if not s:
        return 1.0, None
    latest = max(s)
    if checked >= latest or checked not in s:
        return 1.0, None
    return s[latest] / s[checked], latest


def read_csv(raw):
    for enc in ('utf-8-sig', 'cp949'):
        try:
            return list(csv.reader(io.StringIO(raw.decode(enc))))
        except UnicodeDecodeError:
            continue
    raise RuntimeError('CSV is neither UTF-8 nor CP949')


def file_date(name):
    m = re.search(r'(\d{8})\s*$', name or '')
    return dt.date(int(m.group(1)[:4]), int(m.group(1)[4:6]), int(m.group(1)[6:])) if m else None


def month_minus(d, months):
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return f'{y:04d}-{m + 1:02d}'


# ---------- KAMIS ----------
def kamis_file_rows(rows):
    """The yearly KAMIS file as normalised rows (national only)."""
    head, data = rows[0], rows[1:]
    col = {h: i for i, h in enumerate(head)}
    need = ['가격등록연월', '품목코드', '품목명', '품종명', '평균가격', '등급명', '유통단계별무게', '유통단계별단위']
    missing = [h for h in need if h not in col]
    if missing:
        raise RuntimeError(f'KAMIS columns missing: {missing}')
    return [{'ym': r[col['가격등록연월']], 'code': r[col['품목코드']], 'pair': (r[col['품목명']], r[col['품종명']]),
             'grade': r[col['등급명']], 'price': r[col['평균가격']], 'weight': r[col['유통단계별무게']],
             'unit': r[col['유통단계별단위']], 'region': None} for r in data]


def _unit_value(r):
    """('g', per100g, grams) or ('pc', perPiece, None) for one normalised KAMIS row; None when unusable."""
    try:
        price, weight = float(r['price']), float(r['weight'])
    except (TypeError, ValueError):
        return None
    if price <= 0 or weight <= 0:
        return None
    if r['unit'] in ('g', 'kg'):
        grams = weight * (1000 if r['unit'] == 'kg' else 1)
        return 'g', price / grams * 100, grams
    if r['unit'] in COUNT_UNITS_KAMIS:
        return 'pc', price / (weight * COUNT_UNITS_KAMIS[r['unit']]), None
    return None


def kamis_values(rows):
    """{(item, kind): {'code', 'grade', 'per100g': [...], 'perPiece': [...], 'grams': [...], 'regional': {...}}}.
    National values: per month the median over regions (one row when there are none); regional: every row of that
    region. The grade is 상품, else the first in GRADE_FALLBACK."""
    by_pair = {}
    for r in rows:
        by_pair.setdefault(r['pair'], []).append(r)
    out = {}
    for pair, rs in by_pair.items():
        grades = {r['grade'] for r in rs}
        grade = next((g for g in GRADE_FALLBACK if g in grades), None)
        if grade is None:
            continue
        v = {'code': rs[0]['code'], 'grade': grade, 'per100g': [], 'perPiece': [], 'grams': [], 'regional': {}}
        months = {}
        for r in rs:
            if r['grade'] != grade:
                continue
            uv = _unit_value(r)
            if not uv:
                continue
            kind, value, grams = uv
            months.setdefault((r['ym'], kind), []).append(value)
            if grams:
                v['grams'].append(grams)
            if r['region']:
                v['regional'].setdefault(r['region'], {'g': [], 'pc': []})[kind].append(value)
        for (_ym, kind), values in months.items():
            v['per100g' if kind == 'g' else 'perPiece'].append(statistics.median(values))
        if v['per100g'] or v['perPiece']:
            out[pair] = v
    return out


# ---------- 참가격 ----------
def capacity(name):
    """(grams_or_ml, pieces) from a product name like '두부(300g*2)', '계란(10구)', '라면(120g*5개)'."""
    inner = re.findall(r'\(([^()]*)\)', name)
    text = inner[-1] if inner else name
    text = text.replace('×', '*').replace('x', '*').replace('X', '*')
    grams = pieces = None
    m = re.search(r'([\d.]+)\s*~\s*([\d.]+)\s*(kg|g)', text)
    if m:
        grams = (float(m.group(1)) + float(m.group(2))) / 2 * (1000 if m.group(3) == 'kg' else 1)
    else:
        m = re.search(r'([\d.]+)\s*(kg|g|ml|L|l)\b', text)
        if m:
            grams = float(m.group(1)) * (1000 if m.group(2) in ('kg', 'L', 'l') else 1)
    mult = re.search(r'\*\s*(\d+)\s*(%s)?' % COUNT_WORDS, text)
    count = re.search(r'(\d+)\s*(%s)\b' % COUNT_WORDS, text)
    if mult:
        pieces = int(mult.group(1))
        if grams:
            grams *= pieces
    elif count and not re.search(r'\d\s*(kg|g|ml|L)\b', text[count.end():count.end() + 3]):
        pieces = int(count.group(1))
    return grams, pieces


def chamga_values(rows, store_region=None):
    """{product name: {'median', 'stores', 'grams', 'pieces', 'regional': {시·도: [prices]}}} from regular-price rows;
    regions only when `store_region` (store name without spaces -> 시·도) is given."""
    head, data = rows[0], rows[1:]
    col = {h: i for i, h in enumerate(head)}
    for h in ('상품명', '판매가격', '세일여부', '원플러스원', '조사일', '판매업소'):
        if h not in col:
            raise RuntimeError(f'참가격 column missing: {h}')
    prices, days, regional = {}, set(), {}
    for r in data:
        if r[col['세일여부']].strip() or r[col['원플러스원']].strip():
            continue
        try:
            p = float(r[col['판매가격']])
        except ValueError:
            continue
        if p > 0:
            prices.setdefault(r[col['상품명']], []).append(p)
            days.add(r[col['조사일']])
            region = store_region.get(SPACES.sub('', r[col['판매업소']])) if store_region else None
            if region:
                regional.setdefault(r[col['상품명']], {}).setdefault(region, []).append(p)
    out = {}
    for name, ps in prices.items():
        grams, pieces = capacity(name)
        out[name] = {'median': statistics.median(ps), 'stores': len(ps), 'grams': grams, 'pieces': pieces,
                     'regional': regional.get(name, {})}
    return out, sorted(days)


# ---------- assemble ----------
def regional_values(reg, min_rows=MIN_REGION_ROWS):
    """{시·도: {'g': [...], 'pc': [...]}} -> {시·도: {per100g?, perPiece?}} for regions with enough observations."""
    out = {}
    for region, d in sorted(reg.items()):
        v = {}
        if len(d['g']) >= min_rows:
            v['per100g'] = won(statistics.median(d['g']))
        if len(d['pc']) >= min_rows:
            v['perPiece'] = won(statistics.median(d['pc']))
        if v:
            out[region] = v
    return out

def med(xs):
    return round(statistics.median(xs)) if xs else None


def won(x):
    return int(round(x)) if x else None


def build(chamga_rows, chamga_name, kamis_rows, kamis_as_of, mapping, manual, store_region=None, kamis_name='',
          kamis_fallback=None, cpi=None):
    """kamis_rows: normalised rows (kamis_file_rows or kamis_api_rows). kamis_fallback: (file rows, period) used for
    pairs the API doesn't have (it names a few kinds differently, e.g. 단감/부유 vs 단감/단감)."""
    kv = kamis_values(kamis_rows)
    for v in kv.values():
        v['asOf'] = kamis_as_of
    if kamis_fallback:
        for pair, v in kamis_values(kamis_fallback[0]).items():
            if pair not in kv:
                v['asOf'] = kamis_fallback[1]
                kv[pair] = v
    cv, days = chamga_values(chamga_rows, store_region)
    chamga_as_of = max(days)[:7] if days else 'unknown'
    items, problems = {}, []

    by_id = {}
    for row in mapping:
        by_id.setdefault(row['ingredient_id'], {})[row['source']] = row
    for iid, srcs in by_id.items():
        candidates = {}
        if 'kamis' in srcs:
            pairs = [tuple(k.split('/', 1)) for k in srcs['kamis']['keys'].split(';') if k.strip()]
            vals = [kv[p] for p in pairs if p in kv]
            lost = [p for p in pairs if p not in kv]
            if lost:
                problems.append(f'{iid}: KAMIS pairs not found / no usable grade {lost}')
            if vals:
                p100 = [x for v in vals for x in v['per100g']]
                ppc = [x for v in vals for x in v['perPiece']]
                grams = [x for v in vals for x in v['grams']]
                reg = {}
                for v in vals:
                    for region, d in v['regional'].items():
                        slot = reg.setdefault(region, {'g': [], 'pc': []})
                        slot['g'] += d['g']
                        slot['pc'] += d['pc']
                candidates['kamis'] = {
                    'asOf': max(v['asOf'] for v in vals),
                    'regional': regional_values(reg),
                    'per100g': won(med(p100)), 'perPiece': won(med(ppc)),
                    'packGrams': med(grams) if grams and med(grams) >= 150 else None,
                    'packaged': all(v['code'].startswith('8') for v in vals),
                    'detail': f"{len(vals)}개 품종 · {'/'.join(sorted({v['grade'] for v in vals}))} · 12개월 중앙값",
                }
        if 'chamga' in srcs:
            names = [k for k in srcs['chamga']['keys'].split(';') if k]
            found = [cv[n] for n in names if n in cv]
            lost = [n for n in names if n not in cv]
            if len(lost) == len(names):
                problems.append(f'{iid}: none of its 참가격 products are in this month\'s file')
            p100 = [f['median'] / f['grams'] * 100 for f in found if f['grams']]
            ppc = [f['median'] / f['pieces'] for f in found if f['pieces'] and not f['grams']]
            if p100 or ppc:
                grams = [f['grams'] for f in found if f['grams']]
                pcs = [f['pieces'] for f in found if f['pieces'] and not f['grams']]
                reg = {}
                for f in found:
                    for region, ps in f['regional'].items():
                        slot = reg.setdefault(region, {'g': [], 'pc': []})
                        if len(ps) < 2:  # one store is not a regional price
                            continue
                        if f['grams']:
                            slot['g'].append(statistics.median(ps) / f['grams'] * 100)
                        elif f['pieces']:
                            slot['pc'].append(statistics.median(ps) / f['pieces'])
                candidates['chamga'] = {
                    'regional': regional_values(reg, min_rows=1),
                    'per100g': won(med(p100)), 'perPiece': won(med(ppc)),
                    # a pack priced per 100 g (meat counters) is not what people buy; the app then uses its own unit
                    'packGrams': med(grams) if grams and med(grams) >= 150 else None, 'packPieces': med(pcs),
                    'detail': f"상품 {len(found)}개 · 매장 중앙값",
                }
        pick = None
        if 'kamis' in candidates and not ('chamga' in candidates and candidates['kamis']['packaged']):
            pick = 'kamis'
        elif 'chamga' in candidates:
            pick = 'chamga'
        if not pick:
            continue
        c = candidates[pick]
        entry = {k: c[k] for k in ('per100g', 'perPiece', 'packGrams', 'packPieces') if c.get(k)}
        entry.update(src=pick, asOf=c['asOf'] if pick == 'kamis' else chamga_as_of, detail=c['detail'])
        if c.get('regional'):
            entry['regional'] = c['regional']
        items[iid] = entry

    for row in manual:
        iid = row['ingredient_id']
        if iid in items or not row['price_won'].strip():
            continue
        price, qty, unit = float(row['price_won']), float(row['qty'] or 1), row['unit']
        if price <= 0 or qty <= 0:
            problems.append(f'{iid}: manual price or qty not positive')
            continue
        group = (row.get('cpi_group') or '').strip()
        if group not in CPI_GROUPS:
            problems.append(f'{iid}: cpi_group {group!r} not one of {CPI_GROUPS}')
        checked = row['checked_on'][:7]
        factor, cpi_month = cpi_factor(cpi, group, checked)
        entry = {'src': 'manual', 'asOf': checked, 'where': row['where'], 'url': row['url'],
                 'detail': row['note'][:60]}
        if cpi_month:
            entry.update(adjusted=cpi_month, factor=round(factor, 4))
        scaled = (lambda x: max(10, int(round(x * factor / 10)) * 10)) if cpi_month else won
        if unit in ('g', 'ml'):
            entry.update(per100g=scaled(price / qty * 100), packGrams=round(qty))
        elif unit == 'piece':
            entry.update(perPiece=scaled(price / qty), packPieces=round(qty))
        else:
            problems.append(f'{iid}: manual unit {unit!r}')
            continue
        items[iid] = entry

    return {
        'version': 1,
        'built': dt.date.today().isoformat(),
        'sources': {
            'kamis': {'name': 'KAMIS(aT) 월별 농축수산물 소매가격', 'file': kamis_name,
                      'url': 'https://www.data.go.kr/data/15156060/openapi.do' if kamis_name == 'API'
                      else f'https://www.data.go.kr/data/{KAMIS_PK}/fileData.do'},
            'chamga': {'name': '한국소비자원 참가격 생필품 가격', 'file': chamga_name, 'regional': bool(store_region),
                       'url': f'https://www.data.go.kr/data/{CHAMGA_PK}/fileData.do'},
            'manual': {'name': '직접 조사 (판매처와 조사일은 재료마다 표시)' + (
                f' · 물가 반영: 국가데이터처 품목성질별 소비자물가지수 (KOSIS {KOSIS_TABLE})' if cpi else '')},
        },
        'items': dict(sorted(items.items())),
    }, problems


def read_rows(path):
    with open(path, encoding='utf-8') as f:
        return list(csv.DictReader(f))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--chamga')
    ap.add_argument('--kamis')
    ap.add_argument('--out', default=os.path.join(HERE, 'prices.json'))
    a = ap.parse_args()
    if a.chamga:
        chamga_raw, chamga_name = open(a.chamga, 'rb').read(), os.path.basename(a.chamga)
    else:
        chamga_raw, chamga_name = fetch(CHAMGA_PK)
    key = os.environ.get('DATA_GO_KR_KEY', '').strip()
    kamis_rows = store_region = None
    kamis_name = kamis_as_of = ''
    if key and not a.kamis:
        try:
            kamis_rows, kamis_as_of = kamis_api_rows(key)
            kamis_name = 'API'
            print(f'KAMIS API: {len(kamis_rows)} retail rows {kamis_as_of}')
        except Exception as e:  # noqa: BLE001 - regional data is optional; the file still gives 전국
            print(f'warning: KAMIS API failed, using the yearly file (전국 only): {e}', file=sys.stderr)
    fallback = None
    if kamis_rows is not None:
        try:  # the file covers kinds the API names differently
            raw, fname = fetch(KAMIS_PK)
            fd = file_date(fname)
            fallback = (kamis_file_rows(read_csv(raw)), f'{month_minus(fd, 11)}~{month_minus(fd, 0)}' if fd else 'KAMIS')
        except Exception as e:  # noqa: BLE001 - only a fallback
            print(f'warning: KAMIS file fallback unavailable: {e}', file=sys.stderr)
    if kamis_rows is None:
        if a.kamis:
            kamis_raw, kamis_name = open(a.kamis, 'rb').read(), os.path.basename(a.kamis)
        else:
            kamis_raw, kamis_name = fetch(KAMIS_PK)
        kamis_rows = kamis_file_rows(read_csv(kamis_raw))
        kd = file_date(kamis_name)
        kamis_as_of = f'{month_minus(kd, 11)}~{month_minus(kd, 0)}' if kd else 'KAMIS'
    if key:
        try:
            store_region = chamga_store_regions(key)
            print(f'참가격 stores with a region: {len(store_region)}')
        except Exception as e:  # noqa: BLE001 - as above
            print(f'warning: 참가격 store API failed, no 참가격 regions: {e}', file=sys.stderr)
    mapping = read_rows(os.path.join(HERE, 'mapping.csv'))
    manual = [r for p in sorted(glob.glob(os.path.join(HERE, 'manual*.csv'))) for r in read_rows(p)]
    cpi = load_cpi(os.environ.get('KOSIS_API_KEY', '').strip())
    result, problems = build(read_csv(chamga_raw), chamga_name, kamis_rows, kamis_as_of, mapping, manual,
                             store_region, kamis_name, fallback, cpi)
    for p in problems:
        print('warning:', p, file=sys.stderr)
    n = len(result['items'])
    if n < 150:
        raise SystemExit(f'Only {n} priced ingredients; refusing to overwrite {a.out}')
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
        f.write('\n')
    by = {}
    for e in result['items'].values():
        by[e['src']] = by.get(e['src'], 0) + 1
    regional = sum(1 for e in result['items'].values() if e.get('regional'))
    adjusted = sum(1 for e in result['items'].values() if e.get('adjusted'))
    print(f'{n} ingredients priced {by}, {regional} with regional prices, {adjusted} hand prices inflation-adjusted'
          f' -> {a.out}')


if __name__ == '__main__':
    main()
