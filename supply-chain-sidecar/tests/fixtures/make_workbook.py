"""Create the synthetic quote sheet for the isolated Docker acceptance stack."""
import argparse
from pathlib import Path
from openpyxl import Workbook


def create(path: Path) -> None:
    book = Workbook()
    ws = book.active
    ws.title = 'Sheet1'
    ws.append(['品牌商', None, '供应商', '资源来源', '参考稳定性', '分组说明', '匹配需求', 'c端分组', 'B端分组', 'svip', '参考TPM/万'])
    for brand, source, stability, note, group in [
        (' Claude\n', '官方代理', 1, '官代', 'claude-of-'),
        (None, '渠道', 0.95, '主力', 'cl-cc1-'),
        (None, '渠道', 0.85, '微注入', 'cl-cc-'),
        ('seedance', '视频', 1, '异步，不应生成部署', 'video-'),
    ]:
        ws.append([brand, None, 'mock', source, stability, note, '', '', group, 0.8, 10])
    ws.merge_cells('A2:A4')
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    create(parser.parse_args().output)
