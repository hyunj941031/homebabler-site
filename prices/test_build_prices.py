"""Tests for the inflation step of build_prices.py (F256, specs/price-inflation.md AC1, AC3, AC4, AC6).
Run: python -m unittest prices/test_build_prices.py   (from the site folder; no network)"""
import glob
import json
import os
import tempfile
import unittest
from unittest import mock

import build_prices as bp

HERE = os.path.dirname(os.path.abspath(__file__))


def kosis_rows(values):
    """Fake KOSIS answer: values = {group: {'YYYYMM': index}}; adds a non-index item and an unrelated group."""
    rows = []
    for group, months in values.items():
        for p, v in months.items():
            rows.append({'C1_NM': group, 'ITM_NM': '지수', 'PRD_DE': p, 'DT': str(v)})
            rows.append({'C1_NM': group, 'ITM_NM': '전월비', 'PRD_DE': p, 'DT': '0.5'})
    rows.append({'C1_NM': '외식', 'ITM_NM': '지수', 'PRD_DE': '202612', 'DT': '130'})
    return rows


SERIES = {g: {'2026-12': 100.0, '2027-01': 101.0, '2027-03': 104.0} for g in bp.CPI_GROUPS}


def manual_row(**kw):
    row = {'ingredient_id': 'tofu', 'name_ko': '두부', 'price_won': '2000', 'qty': '300', 'unit': 'g', 'where': '마켓컬리',
           'url': 'https://example.org', 'checked_on': '2026-12-02', 'cpi_group': '가공식품', 'note': 'n'}
    row.update(kw)
    return row


def build_manual(rows, cpi):
    chamga_header = [['상품명', '판매가격', '세일여부', '원플러스원', '조사일', '판매업소']]
    return bp.build(chamga_header, 'c.csv', [], '', [], rows, cpi=cpi)


class CpiTests(unittest.TestCase):
    def test_series_parses_index_rows_only(self):
        s = bp.cpi_series(kosis_rows({g: {'202612': 100, '202701': 102.5} for g in bp.CPI_GROUPS}))
        self.assertEqual(s['축산물'], {'2026-12': 100.0, '2027-01': 102.5})
        self.assertNotIn('외식', s)

    def test_series_fails_on_missing_group_or_error(self):
        with self.assertRaises(RuntimeError):
            bp.cpi_series(kosis_rows({'농산물': {'202612': 100}}))
        with self.assertRaises(RuntimeError):
            bp.cpi_series({'err': '20', 'errMsg': '필수요청변수값이 누락되었습니다.'})

    def test_factor_scales_and_rounds_to_10(self):  # AC1
        out, problems = build_manual([manual_row()], SERIES)
        e = out['items']['tofu']
        self.assertEqual(problems, [])
        self.assertEqual((e['adjusted'], e['factor'], e['asOf']), ('2027-03', 1.04, '2026-12'))
        self.assertEqual(e['per100g'], 690)  # 2000/300*100 = 666.7 * 1.04 = 693.3 -> 690

    def test_latest_month_keeps_price(self):  # AC3
        out, _ = build_manual([manual_row(checked_on='2027-03-05')], SERIES)
        e = out['items']['tofu']
        self.assertNotIn('adjusted', e)
        self.assertEqual(e['per100g'], 667)

    def test_no_cpi_keeps_price(self):
        out, _ = build_manual([manual_row()], None)
        self.assertNotIn('adjusted', out['items']['tofu'])

    def test_bad_group_is_reported(self):
        _, problems = build_manual([manual_row(cpi_group='')], SERIES)
        self.assertTrue(any('cpi_group' in p for p in problems))

    def test_every_hand_row_has_a_group(self):  # AC6
        for path in glob.glob(os.path.join(HERE, 'manual*.csv')):
            for row in bp.read_rows(path):
                self.assertIn(row['cpi_group'], bp.CPI_GROUPS, f"{os.path.basename(path)} {row['ingredient_id']}")

    def test_kosis_failure_uses_saved_series(self):  # AC4
        with tempfile.TemporaryDirectory() as d:
            saved = os.path.join(d, 'cpi.json')
            with open(saved, 'w', encoding='utf-8') as f:
                json.dump({'table': bp.KOSIS_TABLE, 'series': SERIES}, f)
            with mock.patch.object(bp, 'CPI_FILE', saved), \
                    mock.patch.object(bp, 'kosis_cpi', side_effect=OSError('timeout')):
                self.assertEqual(bp.load_cpi('key'), SERIES)

    def test_kosis_success_saves_series(self):
        with tempfile.TemporaryDirectory() as d:
            saved = os.path.join(d, 'cpi.json')
            with mock.patch.object(bp, 'CPI_FILE', saved), mock.patch.object(bp, 'kosis_cpi', return_value=SERIES):
                bp.load_cpi('key')
            with open(saved, encoding='utf-8') as f:
                self.assertEqual(json.load(f)['series'], SERIES)


if __name__ == '__main__':
    unittest.main()
