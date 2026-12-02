"""Temporary: check that DATA_GO_KR_KEY works for the three price APIs and show their shapes (key never printed)."""
import json
import os
import urllib.parse
import urllib.request

KEY = os.environ['DATA_GO_KR_KEY']


def call(base, params):
    q = urllib.parse.urlencode({**params, 'serviceKey': KEY, 'ServiceKey': KEY})
    try:
        raw = urllib.request.urlopen(base + '?' + q, timeout=60).read().decode('utf-8', 'replace')
    except Exception as e:  # show the error kind only
        return f'ERROR {type(e).__name__}: {str(e)[:200]}'
    return raw.replace(KEY, '***')


def show(title, base, params, n=1500):
    print('=====', title)
    print(call(base, params)[:n])


show('KAMIS monthly (perYearMonth)', 'https://apis.data.go.kr/B552845/perYearMonth/price',
     {'pageNo': 1, 'numOfRows': 3, 'returnType': 'JSON', 'cond[exmn_ym::GTE]': '202610', 'cond[exmn_ym::LTE]': '202611',
      'cond[item_cd::EQ]': '245'})
show('KAMIS monthly sgg list (one item, many regions)', 'https://apis.data.go.kr/B552845/perYearMonth/price',
     {'pageNo': 1, 'numOfRows': 200, 'returnType': 'JSON', 'cond[exmn_ym::GTE]': '202610', 'cond[exmn_ym::LTE]': '202610',
      'cond[item_cd::EQ]': '245', 'selectable': 'sgg_cd,sgg_nm,se_cd,se_nm,grd_nm,vrty_nm,unit,unit_sz,pmm_avgprc'}, 6000)
show('KAMIS by region (perRegion, 서울 guess 1101)', 'https://apis.data.go.kr/B552845/perRegion/price',
     {'pageNo': 1, 'numOfRows': 3, 'returnType': 'JSON', 'cond[exmn_ymd::GTE]': '20261120', 'cond[exmn_ymd::LTE]': '20261127',
      'cond[sgg_cd::EQ]': '1101'})
show('참가격 stores', 'https://apis.data.go.kr/B551919/ProductPriceInfoService/getStoreInfoSvc.do', {}, 1200)
show('참가격 area codes', 'https://apis.data.go.kr/B551919/ProductPriceInfoService/getStandardInfoSvc.do', {'classCode': 'AR'}, 1500)
show('참가격 prices (2026-11-27)', 'https://apis.data.go.kr/B551919/ProductPriceInfoService/getProductPriceInfoSvc',
     {'goodInspectDay': '20261127'}, 800)
