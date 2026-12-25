from html import escape
from urllib.parse import urlsplit

from markdown_it import MarkdownIt


def https_link(url: str) -> bool:
    try:
        target = urlsplit(url)
        return target.scheme == 'https' and bool(target.hostname) and not (target.username or target.password)
    except ValueError:
        return False


MARKDOWN = MarkdownIt('js-default', {'breaks': True}).enable('table').disable('image')
MARKDOWN.validateLink = https_link


def answer_payload(answer, sources=(), model=None, *, markdown=False):
    html = MARKDOWN.render(answer) if markdown else '<p>' + escape(answer).replace('\n', '<br>') + '</p>'
    return {'answer': answer, 'answer_html': html, 'sources': list(sources), 'model': model}
