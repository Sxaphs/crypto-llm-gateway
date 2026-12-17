from pathlib import Path
import runpy

from openpyxl import load_workbook

from controller.schemas import load_rows


MAKE_WORKBOOK = Path(__file__).parent / 'fixtures' / 'make_workbook.py'


def test_mock_catalog(tmp_path):
    path = tmp_path / 'mock.xlsx'
    runpy.run_path(str(MAKE_WORKBOOK))['create'](path)
    rows = load_rows(path)
    assert [r['brand'] for r in rows] == ['claude'] * 3 + ['seedance']
    assert [r['tier'] for r in rows[:3]] == ['premium', 'standard', 'economy']
    assert rows[0]['supplier'] == 'mock'
    assert rows[0]['tpm'] == 100_000


def test_risk_overrides_official_and_prefixes_do_not_multiply_rows(tmp_path):
    path = tmp_path / 'catalog.xlsx'
    runpy.run_path(str(MAKE_WORKBOOK))['create'](path)
    book = load_workbook(path)
    sheet = book['Sheet1']
    book.create_sheet('Cover', 0)
    book.active = 0
    sheet['G2'] = '不保稳定'
    sheet['H2'] = 'wrong-'
    sheet['I2'] = 'one- / two-'
    sheet['I3'] = None
    for _ in range(110):
        sheet.append(['Other', None, 'supplier'])
    book.save(path)
    book.close()

    rows = load_rows(path)
    assert len(rows) == 114
    assert rows[0]['tier'] == 'economy'
    assert rows[0]['prefix'] == 'one- / two-'
    assert rows[0]['prefixes'] == ['one-', 'two-']
    assert rows[1]['prefixes'] == []
    assert rows[-1]['brand'] == 'other'


def test_physical_rows_aliases_and_purpose(tmp_path):
    path = tmp_path / 'labels.xlsx'
    runpy.run_path(str(MAKE_WORKBOOK))['create'](path)
    book = load_workbook(path)
    sheet = book['Sheet1']
    sheet['A2'] = ' Claude\nOPENAI／claude '
    sheet['F2'] = '0注入'
    sheet['H3'] = '0注入 / 逆向'
    sheet['B4'] = '对话 / 音频'
    for col, label in [('D', '绘图'), ('G', '视频'), ('I', 'text-embedding-3')]:
        index = sheet.max_row + 2
        sheet[f'A{index}'] = 'OpenAI'
        sheet[f'{col}{index}'] = label
    book.save(path)
    book.close()
    rows = load_rows(path)
    assert [r['row_number'] for r in rows] == [2, 3, 4, 5, 7, 9, 11]
    assert rows[1]['brands'] == ['claude', 'openai']
    assert [r['purpose'] for r in rows] == ['chat'] * 2 + ['non_chat'] * 5
    assert [r['tier'] for r in rows[:2]] == ['premium', 'economy']


def test_corrupt_numeric_cells(tmp_path):
    path = tmp_path / 'numeric.xlsx'
    runpy.run_path(str(MAKE_WORKBOOK))['create'](path)
    book = load_workbook(path)
    sheet = book['Sheet1']
    for index, val in enumerate(('NaN', 'Inf', 'broken', '-1'), 2):
        for col in 'EJK':
            sheet[f'{col}{index}'] = val
    sheet['K3'] = '1e308'  # finite before converting from ten-thousands
    book.save(path)
    book.close()
    rows = load_rows(path)
    assert len(rows) == 4
    assert all(r[k] is None for r in rows for k in ('stability', 'svip', 'tpm_wan', 'tpm'))
    assert all(r['tier'] is None and r['skip_reason'] == 'invalid_stability' for r in rows)


def test_official_source_substrings_not_loose_synonyms(tmp_path):
    path = tmp_path / 'sources.xlsx'
    runpy.run_path(str(MAKE_WORKBOOK))['create'](path)
    book = load_workbook(path)
    for source, note in [('长期官方代理渠道', ''), ('原厂 正宗官 Key 渠道', ''),
                         ('官方', ''), ('官方直连', ''), ('官代', '官方代理'), ('官方代理', '逆向')]:
        book['Sheet1'].append(['Claude', None, 'mock', source, '100%', note])
    book.save(path)
    book.close()
    assert [r['tier'] for r in load_rows(path)[-6:]] == [
        'premium', 'premium', 'standard', 'standard', 'standard', 'economy']
