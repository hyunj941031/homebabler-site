"""Temporary: check the 참가격 API shapes and the latest KAMIS month (key never printed)."""
import json
import os
import re
import time
import urllib.parse
import urllib.request

KEY = os.environ['DATA_GO_KR_KEY']


def call(base, params, tries=4):
    q = urllib.parse.urlencode({**params, 'serviceKey': KEY, 'ServiceKey': KEY})
    for i in range(tries):
        try:
            return urllib.request.urlopen(base + '?' + q, timeout=120).read().decode('utf-8', 'replace').replace(KEY, '***')
        except Exception as e:
            print('retry', i + 1, type(e).__name__)
            time.sleep(5 * (i + 1))
    raise RuntimeError('gave up')


KM = 'https://apis.data.go.kr/B552845/perYearMonth/price'
for m in ['202611', '202612']:
    d = json.loads(call(KM, {'pageNo': 1, 'numOfRows': 1, 'returnType': 'JSON', 'cond[exmn_ym::GTE]': m,
                             'cond[exmn_ym::LTE]': m, 'cond[se_cd::EQ]': '01'}))
    print('month', m, 'total', d['response']['body']['totalCount'])

CG = 'https://apis.data.go.kr/B551919/ProductPriceInfoService/'
x = call(CG + 'getProductPriceInfoSvc', {'goodInspectDay': '20261023'})
print('===== 참가격 prices 20261023 chars', len(x), 'rows', x.count('<goodId>'))
print(x[:700])
x = call(CG + 'getProductPriceInfoSvc', {'goodInspectDay': '20261120'})
print('===== 참가격 prices 20261120 rows', x.count('<goodId>'))
x = call(CG + 'getProductInfoSvc.do', {})
names = re.findall(r'<goodName>([^<]*)</goodName>', x)
print('===== 참가격 products', len(names), names[:12])
print(x[:900])
x = call(CG + 'getStoreInfoSvc.do', {})
print('===== stores', x.count('<entpId>'))
print('area top codes', sorted(set(re.findall(r'<entpAreaCode>([^<]*)</entpAreaCode>', x))))
x = call(CG + 'getStandardInfoSvc.do', {'classCode': 'AR'})
print('areas', [(c, n) for c, n, h in re.findall(r'<code>([^<]*)</code>\s*<codeName>([^<]*)</codeName>\s*<highCode>([^<]*)</highCode>', x) if h == '020000000'])
x = call(CG + 'getStandardInfoSvc.do', {'classCode': 'UT'})
print('units', re.findall(r'<code>([^<]*)</code>\s*<codeName>([^<]*)</codeName>', x)[:20])
