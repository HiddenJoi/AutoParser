"""Bounded plain-text extraction. No archive member is written to disk or executed."""
import io
import json
import logging
import re
import sys
import zipfile
from functools import lru_cache
from hashlib import sha256
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

from .model import SourceError, normalize

MAX_BYTES = 16 * 1024 * 1024
MAX_EXPANDED = 48 * 1024 * 1024
MAX_PAGES = 600
MAX_TEXT = 1_500_000
TEXT_FORMATS = {'.txt', '.md', '.csv', '.tsv', '.tex', '.py', '.cpp', '.h', '.ipynb'}
FORMATS = TEXT_FORMATS | {'.pdf', '.docx', '.pptx', '.xlsx'}
SCAN_PREFIX = 'Указатель тем рукописной страницы · '


@lru_cache(maxsize=1)
def page_topics():
    """Short manually reviewed topic labels for known scans. Only an exact PDF digest can select them."""
    path = Path(__file__).with_name('scanned_topics.json')
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def _xml(data):
    if b'<!' in data.replace(b'\x00', b''):
        raise SourceError('Неподдерживаемая структура XML')
    return ElementTree.fromstring(data)


def _text(root, tag):
    return [normalize(''.join(node.itertext())) for node in root.iter() if node.tag.split('}')[-1] == tag]


def _office(archive, names):
    if 'word/document.xml' in names:
        yield 1, '\n'.join(_text(_xml(archive.read('word/document.xml')), 'p'))
        return
    slides = sorted((int(m[1]), name) for name in names
                    if (m := re.fullmatch(r'ppt/slides/slide(\d+)\.xml', name)))
    if slides:
        for number, name in slides:
            yield number, '\n'.join(_text(_xml(archive.read(name)), 'p'))
        return
    shared = 'xl/sharedStrings.xml'
    strings = _text(_xml(archive.read(shared)), 'si') if shared in names else []
    for number, name in sorted((int(m[1]), name) for name in names
                               if (m := re.fullmatch(r'xl/worksheets/sheet(\d+)\.xml', name))):
        rows = []
        for row in _xml(archive.read(name)).findall('.//{*}row'):
            values = []
            for cell in row.findall('{*}c'):
                value = cell.findtext('{*}v') or ''
                if cell.get('t') == 's' and value.isdecimal() and int(value) < len(strings):
                    value = strings[int(value)]
                if cell.get('t') == 'inlineStr':
                    value = ' '.join(_text(cell, 't'))
                values.append(normalize(value))
            rows.append(' | '.join(values))
        yield number, '\n'.join(rows)


def _pages(data, name, *, depth=0, allow_archives=True):
    if data.startswith(b'%PDF-'):
        from pypdf import PdfReader
        pdf = PdfReader(io.BytesIO(data))
        if pdf.is_encrypted or len(pdf.pages) > MAX_PAGES:
            raise SourceError(f'Нужен незашифрованный PDF до {MAX_PAGES} страниц')
        topics = page_topics().get(sha256(data).hexdigest())
        if topics and len(topics) == len(pdf.pages) and all(isinstance(t, str) and t.strip() for t in topics):
            for number, topic in enumerate(topics, 1):
                yield name, number, SCAN_PREFIX + topic
            return
        for number, page in enumerate(pdf.pages, 1):
            yield name, number, page.extract_text() or ''
        return
    if data.startswith(b'PK'):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if (len(infos) > 600 or sum(i.file_size for i in infos) > MAX_EXPANDED
                    or any(i.flag_bits & 1 or i.file_size > MAX_BYTES for i in infos)):
                raise SourceError('Архив защищён паролем или превышает лимит распаковки')
            names = set(archive.namelist())
            if '[Content_Types].xml' in names:
                for number, text in _office(archive, names):
                    yield name, number, text
            elif not allow_archives:
                raise SourceError('Вместо архива прикрепи отдельные файлы.')
            elif not depth:
                for info in infos:
                    file = PurePosixPath(info.filename.replace('\\', '/'))
                    if (info.is_dir() or file.is_absolute() or '..' in file.parts or '__MACOSX' in file.parts
                            or file.suffix.casefold() not in FORMATS or file.name.startswith(('.', '~$'))):
                        continue
                    content = archive.read(info)
                    if content.startswith(b'PK') and file.suffix.casefold() not in {'.docx', '.pptx', '.xlsx'}:
                        continue
                    yield from _pages(content, str(file)[:240], depth=1)
        return
    suffix = PurePosixPath(name).suffix.casefold()
    if suffix not in TEXT_FORMATS or data.lstrip().lower().startswith((b'<!doctype html', b'<html')):
        raise SourceError('Неподдерживаемый тип файла или страница входа вместо документа')
    if b'\0' in data or len(data) > MAX_TEXT * 4:
        raise SourceError('Файл не похож на текст')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = data.decode('cp1251')
    if suffix == '.ipynb':
        cells = json.loads(text)['cells']
        for index, cell in enumerate(cells, 1):
            if cell.get('cell_type') in ('markdown', 'code'):
                yield name, index, ''.join(cell.get('source', ''))
    else:
        yield name, 1, text


def clean_text(text):
    # PDF glyphs for layout and code listings often map to non-printing controls.
    text = text.translate(str.maketrans({'ﬁ': 'fi', 'ﬀ': 'ff', 'ﬂ': 'fl', 'ﬃ': 'ffi', 'ﬄ': 'ffl'}))
    return re.sub(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]', '', text.replace('\r', '\n'))


def readable(text):
    """Keep the original available, but avoid citing mixed-alphabet OCR noise or isolated glyphs."""
    words = re.findall(r'[a-z]{3,}|[а-яё]{3,}', text.casefold())
    return len(words) >= 2 and (len(text) < 80 or sum(map(len, words)) >= .20 * len(text))


def extract_document(data, name, *, chat=False):
    if not data or len(data) > MAX_BYTES:
        raise SourceError('Выбери непустой файл до 16 МБ')
    passages = []
    size = 0
    try:
        for count, (filename, number, body) in enumerate(_pages(data, name, allow_archives=not chat), 1):
            size += len(body)
            if size > MAX_TEXT or count > MAX_PAGES or number > MAX_PAGES:
                raise SourceError('Документ слишком большой для локального поиска')
            text = clean_text(body.replace('\r\n', '\n'))
            if chat and PurePosixPath(filename).suffix.casefold() in TEXT_FORMATS:
                # Indentation, empty lines and tabs matter in code and tables.
                text = text.rstrip()
            else:
                text = '\n'.join(normalize(line) for line in text.splitlines() if line.strip())
            while text:
                end = len(text)
                if end > 1250:
                    end = max(text.rfind('\n', 650, 1250), 0) or max(text.rfind(' ', 650, 1250), 0) or 1250
                passages.append((filename, number, text[:end]))
                text = text[end:].lstrip('\n') if chat else text[end:].lstrip()
    except SourceError:
        raise
    except Exception as exc:
        raise SourceError('Не удалось прочитать документ') from exc
    if not passages:
        raise SourceError('Нет текстового слоя или поддерживаемых файлов в папке')
    return passages


def worker():
    # The parent enforces a wall-clock timeout. Also limit address space on Linux.
    if sys.platform.startswith('linux'):
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    logging.disable(logging.CRITICAL)
    try:
        name = json.loads(sys.stdin.buffer.readline(4096))
        result = {'passages': extract_document(sys.stdin.buffer.read(MAX_BYTES + 1), name, chat='--chat' in sys.argv)}
    except SourceError as exc:
        result = {'error': str(exc)}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))


if __name__ == '__main__':
    worker()
