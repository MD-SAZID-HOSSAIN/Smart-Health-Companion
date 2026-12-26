"""The AI plan is HTML written by a language model from text the user typed, so treat it as hostile."""
import nh3

TAGS = {
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'div', 'span', 'section', 'article', 'header', 'footer',
    'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption',
    'strong', 'b', 'em', 'i', 'u', 'small', 'sup', 'sub', 'br', 'hr', 'blockquote', 'a',
}
# No positioning properties: the plan must not be able to cover the rest of the page.
STYLES = {
    'color', 'background', 'background-color', 'box-shadow', 'font-family', 'font-size', 'font-style',
    'font-weight', 'letter-spacing', 'line-height', 'text-align', 'text-decoration', 'text-transform',
    'vertical-align', 'list-style', 'list-style-type', 'width', 'max-width', 'min-width', 'height',
    'display', 'flex', 'flex-wrap', 'flex-direction', 'gap', 'justify-content', 'align-items',
    'grid-template-columns', 'border', 'border-collapse', 'border-radius', 'border-color', 'border-width',
    'border-style', 'border-top', 'border-right', 'border-bottom', 'border-left',
    'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
    'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
}


def sanitize_plan(html):
    return nh3.clean(
        html or '',
        tags=TAGS,
        # Dropped together with what is inside them, instead of leaving the text behind.
        clean_content_tags={'script', 'style', 'title'},
        attributes={'*': {'style'}, 'a': {'href', 'title'}, 'td': {'colspan', 'rowspan'}, 'th': {'colspan', 'rowspan'}},
        url_schemes={'http', 'https', 'mailto'},
        filter_style_properties=STYLES,
    )
