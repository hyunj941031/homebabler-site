"""Temporary: check shapes of the price APIs (key never printed)."""
import collections
import json
import os
import re
import urllib.parse
import urllib.request

KEY = os.environ['DATA_GO_KR_KEY']


def call(base, params):
    q = urllib.parse.urlencode({**params, 'serviceKey': KEY, 'ServiceKey': KEY})
    return urllib.request.urlopen(base + '?' + q, timeout=120).read().decode('utf-8', 'replace').replace(KEY, '***')


KM = 'https://apis.data.go.kr/B552845/perYearMonth/price'
rows, page = [], 1
while True:
    d = json.loads(call(KM, {'pageNo': page, 'numOfRows': 1000, 'returnType': 'JSON', 'cond[exmn_ym::GTE]': '202610',
                             'cond[exmn_ym::LTE]': '202610', 'cond[se_cd::EQ]': '01',
                             'selectable': 'item_cd,item_nm,vrty_nm,grd_nm,sgg_cd,sgg_nm,unit,unit_sz,pmm_avgprc'}))
    body = d['response']['body']
    items = body['items']['item'] if body.get('items') else []
    rows += items if isinstance(items, list) else [items]
    if page * 1000 >= int(body['totalCount']):
        break
    page += 1
print('===== KAMIS retail 202610 rows', len(rows))
pairs = collections.Counter((r['item_cd'], r['item_nm'], r['vrty_nm']) for r in rows)
print('pairs', len(pairs))
print(' | '.join(f'{c}:{a}/{b}' for (c, a, b) in sorted(pairs)))
print('cities', sorted({(r['sgg_cd'], r['sgg_nm']) for r in rows}))
print('units sample', collections.Counter((r['unit'], r['unit_sz']) for r in rows).most_common(12))
print('grades', collections.Counter(r['grd_nm'] for r in rows))

for m in ['202501', '202606', '202611']:
    d = json.loads(call(KM, {'pageNo': 1, 'numOfRows': 1, 'returnType': 'JSON', 'cond[exmn_ym::GTE]': m,
                             'cond[exmn_ym::LTE]': m, 'cond[se_cd::EQ]': '01'}))
    print('month', m, 'total', d['response']['body']['totalCount'])

CG = 'https://apis.data.go.kr/B551919/ProductPriceInfoService/'
x = call(CG + 'getProductPriceInfoSvc', {'goodInspectDay': '20261023'})
print('===== 참가격 prices 20261023 chars', len(x), 'rows', x.count('<goodId>'))
print(x[:900])
x = call(CG + 'getProductInfoSvc.do', {})
names = re.findall(r'<goodName>([^<]*)</goodName>', x)
print('===== 참가격 products', len(names), names[:10])
print(x[:700])
x = call(CG + 'getStoreInfoSvc.do', {})
print('===== stores', x.count('<entpId>'))
