"""PrismDoc 屏幕与 Word 导出共用排版契约的门禁。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from prismclaw.engine.document.export.theme import LIGHT
from prismclaw.engine.document.numbering import ORDERED_MARKER, cn_number

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'scripts/compile/document-style.json'
CSS = ROOT / 'frontend/src/components/file/docEditor/prismdoc-tokens.generated.css'


def test_generated_theme_matches_document_style_contract():
    style = json.loads(SOURCE.read_text(encoding='utf-8'))
    body = style['body']
    headings = style['headings']
    table = style['table']
    assert LIGHT.body_size == f"{body['size_pt']:g}pt"
    assert LIGHT.line_spacing == body['line_spacing']['word']
    assert LIGHT.body_align == body['align']
    assert LIGHT.title_align == headings['h1']['align']
    assert LIGHT.heading_align == headings['h2']['align']
    assert LIGHT.first_line_indent == f"{body['first_line_indent_pt']:g}pt"
    assert LIGHT.first_line_chars == body['first_line_chars']
    assert LIGHT.heading_first_line_indent == f"{headings['first_line_indent_pt']:g}pt"
    assert LIGHT.title_first_line_indent == f"{headings['title_first_line_indent_pt']:g}pt"
    assert LIGHT.heading_bold == ('true' if headings['bold'] else 'false')
    assert LIGHT.heading_keep_next == ('true' if headings['keep_next'] else 'false')
    assert LIGHT.page_width == f"{style['page']['width_mm'] / 10:g}cm"
    assert LIGHT.page_height == f"{style['page']['height_mm'] / 10:g}cm"
    assert LIGHT.page_margin == f"{style['page']['margin_pt']:g}pt"
    assert LIGHT.heading_size == f"{headings['h1']['size_pt']:g}pt"
    assert LIGHT.heading2_size == f"{headings['h2']['size_pt']:g}pt"
    assert LIGHT.heading3_size == f"{headings['h3']['size_pt']:g}pt"
    assert LIGHT.table_border == table['border']['word']
    assert LIGHT.table_padding == table['padding_twips']
    assert LIGHT.table_header_fill == table['header_fill']
    assert LIGHT.table_alt_fill == table['alt_fill']
    assert ORDERED_MARKER == style['lists']['ordered_marker']
    assert cn_number(10) == '十'
    assert cn_number(11) == '十一'
    assert cn_number(99) == '九十九'


def test_frontend_tokens_cover_page_body_headings_and_table():
    css = CSS.read_text(encoding='utf-8')
    for token in (
        '--pdoc-page-width: 793.7008px',
        '--pdoc-page-height: 1122.5197px',
        '--pdoc-page-margin: 96px',
        '--pdoc-content-width: 601.7008px',
        '--pdoc-body-size: 18.6667px',
        '--pdoc-first-line-indent: 37.3333px',
        '--pdoc-title-first-line-indent: 0px',
        '--pdoc-heading-font-weight: 400',
        '--pdoc-h1-size: 21.3333px',
        '--pdoc-h2-size: 20px',
        '--pdoc-h3-size: 18.6667px',
        '--pdoc-table-cell-padding: 10.6667px',
        '--pdoc-table-border-color: #E7E7E7',
    ):
        assert token in css


def test_frontend_tokens_follow_line_and_spacing_contract():
    """行距与段距由 JSON 派生，避免契约调整后硬编码断言失配。"""
    style = json.loads(SOURCE.read_text(encoding='utf-8'))
    body = style['body']
    headings = style['headings']
    css = CSS.read_text(encoding='utf-8')

    def token_px(value_pt: float) -> str:
        text = f'{value_pt * 96 / 72:.4f}'.rstrip('0').rstrip('.')
        return f'{text}px'

    expected = {
        '--pdoc-line-height': body['size_pt'] * body['line_spacing']['screen_multiple'],
        '--pdoc-para-gap': body['space_after_pt'],
        '--pdoc-heading-before': headings['space_before_pt'],
        '--pdoc-heading-after': headings['space_after_pt'],
    }
    for name, pt in expected.items():
        assert f'{name}: {token_px(pt)}' in css
    assert LIGHT.line_spacing == body['line_spacing']['word']
    assert LIGHT.body_space_after == f"{body['space_after_pt']:g}pt"
    assert LIGHT.heading_space_before == f"{headings['space_before_pt']:g}pt"
    assert LIGHT.heading_space_after == f"{headings['space_after_pt']:g}pt"


def test_document_style_generator_check_passes():
    result = subprocess.run(
        [sys.executable, str(ROOT / 'scripts/compile/document_style.py'), '--check'],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
