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
Run
  python build_prices.py [--chamga file.csv] [--kamis file.csv] [--out prices.json]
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
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
UA = {'User-Agent': 'Mozilla/5.0 (homebabler price build)'}
CHAMGA_PK, KAMIS_PK = '15083256', '15087482'
GRADE_FALLBACK = ['상품', '中', '중품', 'M과', 'L과', '중멸', '大', '小', 'S과']
COUNT_UNITS_KAMIS = {'개': 1, '마리': 1, '포기': 1, '장': 1, '묶음': 1, '봉': 1, '손': 2}
COUNT_WORDS = '개입|개|입|구|매|봉|캔|팩|롤|인|번들|세트'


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
def kamis_values(rows):
    """{(item, kind): {'code', 'per100g': [...], 'perPiece': [...], 'grams': [...]}} using the chosen grade."""
    head, data = rows[0], rows[1:]
    col = {h: i for i, h in enumerate(head)}
    need = ['가격등록연월', '품목코드', '품목명', '품종명', '평균가격', '등급명', '유통단계별무게', '유통단계별단위']
    missing = [h for h in need if h not in col]
    if missing:
        raise RuntimeError(f'KAMIS columns missing: {missing}')
    by_pair = {}
    for r in data:
        by_pair.setdefault((r[col['품목명']], r[col['품종명']]), []).append(r)
    out = {}
    for pair, rs in by_pair.items():
        grades = {r[col['등급명']] for r in rs}
        grade = next((g for g in GRADE_FALLBACK if g in grades), None)
        if grade is None:
            continue
        v = {'code': rs[0][col['품목코드']], 'grade': grade, 'per100g': [], 'perPiece': [], 'grams': []}
        for r in rs:
            if r[col['등급명']] != grade:
                continue
            try:
                price, weight = float(r[col['평균가격']]), float(r[col['유통단계별무게']])
            except ValueError:
                continue
            unit = r[col['유통단계별단위']]
            if price <= 0 or weight <= 0:
                continue
            if unit in ('g', 'kg'):
                grams = weight * (1000 if unit == 'kg' else 1)
                v['per100g'].append(price / grams * 100)
                v['grams'].append(grams)
            elif unit in COUNT_UNITS_KAMIS:
                v['perPiece'].append(price / (weight * COUNT_UNITS_KAMIS[unit]))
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


def chamga_values(rows):
    """{product name: {'median': won, 'stores': n, 'grams': g|None, 'pieces': n|None}} from regular-price rows."""
    head, data = rows[0], rows[1:]
    col = {h: i for i, h in enumerate(head)}
    for h in ('상품명', '판매가격', '세일여부', '원플러스원', '조사일'):
        if h not in col:
            raise RuntimeError(f'참가격 column missing: {h}')
    prices, days = {}, set()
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
    out = {}
    for name, ps in prices.items():
        grams, pieces = capacity(name)
        out[name] = {'median': statistics.median(ps), 'stores': len(ps), 'grams': grams, 'pieces': pieces}
    return out, sorted(days)


# ---------- assemble ----------
def med(xs):
    return round(statistics.median(xs)) if xs else None


def won(x):
    return int(round(x)) if x else None


def build(chamga_rows, chamga_name, kamis_rows, kamis_name, mapping, manual):
    kv = kamis_values(kamis_rows)
    cv, days = chamga_values(chamga_rows)
    kd = file_date(kamis_name)
    kamis_as_of = f'{month_minus(kd, 11)}~{month_minus(kd, 0)}' if kd else 'KAMIS'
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
                problems.append(f'{iid}: KAMIS pairs without a usable grade {lost}')
            if vals:
                p100 = [x for v in vals for x in v['per100g']]
                ppc = [x for v in vals for x in v['perPiece']]
                grams = [x for v in vals for x in v['grams']]
                candidates['kamis'] = {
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
                candidates['chamga'] = {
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
        entry.update(src=pick, asOf=kamis_as_of if pick == 'kamis' else chamga_as_of, detail=c['detail'])
        items[iid] = entry

    for row in manual:
        iid = row['ingredient_id']
        if iid in items or not row['price_won'].strip():
            continue
        price, qty, unit = float(row['price_won']), float(row['qty'] or 1), row['unit']
        if price <= 0 or qty <= 0:
            problems.append(f'{iid}: manual price or qty not positive')
            continue
        entry = {'src': 'manual', 'asOf': row['checked_on'][:7], 'where': row['where'], 'url': row['url'],
                 'detail': row['note'][:60]}
        if unit in ('g', 'ml'):
            entry.update(per100g=won(price / qty * 100), packGrams=round(qty))
        elif unit == 'piece':
            entry.update(perPiece=won(price / qty), packPieces=round(qty))
        else:
            problems.append(f'{iid}: manual unit {unit!r}')
            continue
        items[iid] = entry

    return {
        'version': 1,
        'built': dt.date.today().isoformat(),
        'sources': {
            'kamis': {'name': 'KAMIS(aT) 월별 농축수산물 소매가격', 'file': kamis_name,
                      'url': f'https://www.data.go.kr/data/{KAMIS_PK}/fileData.do'},
            'chamga': {'name': '한국소비자원 참가격 생필품 가격', 'file': chamga_name,
                       'url': f'https://www.data.go.kr/data/{CHAMGA_PK}/fileData.do'},
            'manual': {'name': '직접 조사 (판매처와 조사일은 재료마다 표시)'},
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
    if a.kamis:
        kamis_raw, kamis_name = open(a.kamis, 'rb').read(), os.path.basename(a.kamis)
    else:
        kamis_raw, kamis_name = fetch(KAMIS_PK)
    mapping = read_rows(os.path.join(HERE, 'mapping.csv'))
    manual = [r for p in sorted(glob.glob(os.path.join(HERE, 'manual*.csv'))) for r in read_rows(p)]
    result, problems = build(read_csv(chamga_raw), chamga_name, read_csv(kamis_raw), kamis_name, mapping, manual)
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
    print(f'{n} ingredients priced {by} -> {a.out}')


if __name__ == '__main__':
    main()
