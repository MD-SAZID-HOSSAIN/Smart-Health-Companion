"""The health report as a PDF.

The report is HTML written by an AI, so it is sanitized first, and the converter is
told to fetch nothing: no network and no local files.
"""
import html
import io
import logging
import re
from functools import lru_cache
from pathlib import Path

from reportlab.lib.fonts import addMapping
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from xhtml2pdf import pisa
from xhtml2pdf.config.resources import ResourceAccessPolicy
from xhtml2pdf.default import DEFAULT_FONT

from .sanitize import sanitize_plan

logger = logging.getLogger(__name__)

FONT_DIR = Path(__file__).resolve().parent / 'pdf_fonts'
FONT = 'DejaVu'
FACES = (  # file, font name, bold, italic
    ('DejaVuSans.ttf', FONT, 0, 0),
    ('DejaVuSans-Bold.ttf', f'{FONT}-Bold', 1, 0),
    ('DejaVuSans-Oblique.ttf', f'{FONT}-Oblique', 0, 1),
    ('DejaVuSans-BoldOblique.ttf', f'{FONT}-BoldOblique', 1, 1),
)

# What the converter draws properly. Everything else (flex, grid, shadows...) is dropped.
STYLES = {
    'font-size', 'font-weight', 'font-style', 'text-align', 'text-decoration', 'line-height',
    'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
    'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
    'border', 'border-top', 'border-right', 'border-bottom', 'border-left',
}
COLOR = re.compile(r'#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b|\b(?:white|black)\b')

PAGE_START = ('<html><head><style>@page { size: a4; margin: 1.6cm; } '
              'body { font-family: dejavu; font-size: 10pt; line-height: 1.4; }</style></head><body>')
PAGE_END = '</body></html>'


@lru_cache(maxsize=None)
def _font():
    """Register the bundled font once. It covers far more symbols than the built-in PDF fonts."""
    for file, name, bold, italic in FACES:
        pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / file)))
        addMapping(FONT, bold, italic, name)
    DEFAULT_FONT[FONT.lower()] = FONT
    return pdfmetrics.getFont(FONT)


def _declarations(style):
    for declaration in style.split(';'):
        name, colon, value = declaration.partition(':')
        name, value = name.strip().lower(), value.strip()
        if not colon or 'url(' in value.lower():
            continue
        if name in ('color', 'background', 'background-color'):
            # A gradient becomes its first color, so white text on it stays readable.
            color = COLOR.search(value)
            if color:
                yield ('color' if name == 'color' else 'background-color'), color.group()
        elif name in STYLES and '(' not in value:
            yield name, value


def _clean_style(match):
    kept = ';'.join(f'{name}:{value}' for name, value in _declarations(html.unescape(match.group(1))))
    return f'style="{html.escape(kept)}"'


def prepare(plan_html):
    """Turn a saved report into HTML the converter can draw."""
    body = re.sub(r'style="([^"]*)"', _clean_style, sanitize_plan(plan_html))
    # The converter only paints a background behind a <div>, not behind HTML5 elements.
    body = re.sub(r'<(/?)(?:header|footer|section|article)\b', r'<\1div', body)
    # Leave out characters the font cannot draw (emoji), instead of printing empty boxes.
    glyphs = _font().face.charToGlyph
    return ''.join(char for char in body if char in '\n\r\t' or ord(char) in glyphs)


def render(body):
    _font()
    output = io.BytesIO()
    result = pisa.CreatePDF(
        PAGE_START + body + PAGE_END, dest=output, encoding='utf-8',
        resource_policy=ResourceAccessPolicy.server(allow_remote=False, max_resources=0),
    )
    if result.err:
        raise ValueError('The PDF converter reported errors')
    return output.getvalue()


def _plain(body):
    """Every line of text as its own paragraph, which always fits on a page."""
    text = re.sub(r'</(?:p|li|h\d|tr|div|td|th|table|ul|ol)>|<br\s*/?>', '\n', body)
    text = html.unescape(re.sub(r'<[^>]+>', ' ', text))
    return ''.join(f'<p>{html.escape(line.strip())}</p>' for line in text.splitlines() if line.strip())


def report_pdf(plan_html):
    body = prepare(plan_html)
    try:
        return render(body)
    except Exception:
        # For example a table cell taller than a page. The words matter more than the layout.
        logger.exception("Could not lay out the report; writing it as plain text")
        return render(_plain(body))
