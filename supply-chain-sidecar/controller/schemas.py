"""Read the supplier quote catalog; loading a row does not enable a channel."""
from pathlib import Path
import re

from openpyxl import load_workbook


_HEADERS = {
    '品牌商': 'brand', '供应商': 'supplier', '资源来源': 'source',
    '参考稳定性': 'stability', '分组说明': 'note', '匹配需求': 'demand',
    'c端分组': 'consumer_group', 'b端分组': 'prefix', 'svip': 'svip',
    '参考tpm/万': 'tpm_wan',
}


def _text(value):
    return '' if value is None else str(value).strip()


def _number(value, *, scale=1):
    from math import isfinite
    try:
        number = float(value) * scale
    except (ValueError, TypeError, OverflowError):
        return None
    return number if isfinite(number) and number >= 0 else None


_NON_CHAT = re.compile(
    r'非对话|视频|音频|语音|音乐|转录|绘图|绘画|画图|生图|图像生成|图片生成|文生图|图生图|'
    r'嵌入|向量|重排|video|audio|speech|music|image|embedding|rerank|whisper|'
    r'seedance|seedream|midjourney|dall[ -]?e|stable.diffusion|sora|kling|suno|'
    r'(?<![a-z])(?:tts|asr|veo|flux)(?![a-z])'
)
_CHAT_BRANDS = {'claude', 'anthropic', 'openai', 'gpt', 'chatgpt', 'gemini', 'deepseek',
                'grok', 'qwen', 'kimi', 'glm', 'llama', 'mistral', 'doubao', '豆包'}


def _purpose(labels, brands):
    if _NON_CHAT.search(labels):
        return 'non_chat'
    if _CHAT_BRANDS.intersection(brands) or re.search(r'对话|聊天|文本生成|chat|llm', labels):
        return 'chat'
    return 'non_chat'


def _tier(row, labels):
    notes = re.sub(r'(?<![\d.])(?:0|零|无|没有)\s*注入', '', labels)
    stability = row['stability']
    if stability is None:
        return None  # Unrated rows remain in the audit catalog, never in a pool.
    if any(word in notes for word in ('注入', '不保稳定', '不稳定', '逆向')) or stability < 0.9:
        return 'economy'
    source = ''.join(row['source'].casefold().split())
    if stability == 1 and any(marker in source for marker in ('官方代理', '正宗官key')):
        return 'premium'
    return 'standard'


def load_rows(path: str | Path) -> list[dict]:
    """Return one record per data row in Sheet1, in workbook order."""
    book = load_workbook(path, data_only=True)
    try:
        sheet = book['Sheet1']
        columns = {}
        for cell in sheet[1]:
            name = _HEADERS.get(''.join(_text(cell.value).lower().split()))
            if name:
                columns[name] = cell.column
        missing = set(_HEADERS.values()) - columns.keys()
        if missing:
            raise ValueError(f'Sheet1 missing columns: {sorted(missing)}')

        # Only propagate explicit vertical merges, never blanks in unrelated rows.
        inherited = {}
        for area in sheet.merged_cells.ranges:
            if area.min_col == area.max_col and area.min_row > 1:
                value = sheet.cell(area.min_row, area.min_col).value
                for index in range(area.min_row + 1, area.max_row + 1):
                    inherited[index, area.min_col] = value

        rows = []
        for index in range(2, sheet.max_row + 1):
            row = {name: _text(inherited.get((index, col), sheet.cell(index, col).value))
                   for name, col in columns.items()}
            if not any(row.values()):
                continue
            row['row_number'] = index
            row['brand'] = row['brand'].lower()
            row['brands'] = list(dict.fromkeys(p.strip() for p in re.split(
                r'[\r\n/／,，、;；|]+', row['brand']) if p.strip()))
            row['prefixes'] = [p.strip() for p in re.split(r'[/／]', row['prefix']) if p.strip()]
            # Column B is unlabeled; it may still contain a classification tag.
            labels = ' '.join([_text(inherited.get((index, 2), sheet.cell(index, 2).value)),
                               *(row[k] for k in ('brand', 'source', 'note', 'demand',
                                                   'consumer_group', 'prefix', 'supplier'))]).lower()
            row['purpose'] = _purpose(labels, row['brands'])
            stability = row['stability']
            row['stability'] = (_number(stability[:-1], scale=0.01) if stability.endswith('%')
                                else _number(stability))
            if row['stability'] is not None and row['stability'] > 1:
                row['stability'] = None
            row['svip'] = _number(row['svip'])
            tpm = _number(row['tpm_wan'], scale=10_000)
            row['tpm_wan'] = _number(row['tpm_wan']) if tpm is not None else None
            row['tpm'] = int(tpm) if tpm is not None else None
            row['tier'] = _tier(row, labels)
            if row['tier'] is None:
                row['skip_reason'] = 'invalid_stability' if stability else 'missing_stability'
            rows.append(row)
        return rows
    finally:
        book.close()
