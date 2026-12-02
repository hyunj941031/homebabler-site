"""Temporary: how many 참가격 CSV store names match the store API (for regions); key never printed."""
import collections
import csv
import io
import os
import re
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
import build_prices  # noqa: E402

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


CG = 'https://apis.data.go.kr/B551919/ProductPriceInfoService/'
x = call(CG + 'getStoreInfoSvc.do', {})
stores = re.findall(r'<entpName>([^<]*)</entpName>\s*<entpTypeCode>[^<]*</entpTypeCode>\s*<entpAreaCode>([^<]*)</entpAreaCode>', x)
print('stores parsed', len(stores))
areas = dict(re.findall(r'<code>(0[0-9]{2}00000\d*)</code>\s*<codeName>([^<]*)</codeName>', call(CG + 'getStandardInfoSvc.do', {'classCode': 'AR'})))
print('top areas', {c: n for c, n in areas.items() if c.endswith('000000') and c != '020000000'})
norm = lambda s: re.sub(r'\s+', '', s)
by_name = {norm(n): a for n, a in stores}
raw, name = build_prices.fetch(build_prices.CHAMGA_PK)
rows = build_prices.read_csv(raw)
col = {h: i for i, h in enumerate(rows[0])}
names = collections.Counter(r[col['판매업소']] for r in rows[1:])
hit = {n: c for n, c in names.items() if norm(n) in by_name}
print('csv stores', len(names), 'matched', len(hit), 'rows matched', sum(hit.values()), 'of', sum(names.values()))
print('unmatched sample', [n for n in names if norm(n) not in by_name][:25])
per_area = collections.Counter(by_name[norm(n)] for n in hit)
print('stores per area', sorted(per_area.items()))
