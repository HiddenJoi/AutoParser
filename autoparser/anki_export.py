"""Build a text-only Anki package from an authorized study digest, entirely in memory."""
import hashlib
import html
import io
import re
import sqlite3
import time
from contextlib import closing
from itertools import count
from zipfile import ZIP_DEFLATED, ZipFile

import genanki

from .learning import COURSES
from .study_digest import MATH


def _formula(match):
    # Keep HTML line breaks out of MathJax expressions.
    value = match[0].replace('\n', ' ')
    if value.startswith('$$'):
        return r'\[' + value[2:-2] + r'\]'
    if value.startswith('$'):
        return r'\(' + value[1:-1] + r'\)'
    return value


def _field(text, *, math=True):
    # Anki stores fields separated by U+001F and interprets media/LaTeX
    # markers even in otherwise plain text. Keep source material inert.
    text = re.sub(r'[\x00-\x08\x0b-\x1f]', ' ', text.replace('\r\n', '\n'))
    if math:
        text = MATH.sub(_formula, text)
    text = html.escape(text, quote=False)
    text = re.sub(r'\[(?=sound:|/?latex\]|/?\${1,2}\])', '&#91;', text, flags=re.I)
    return text.replace('\n', '<br>')


def anki_package(notes):
    # genanki reloads model keys from JSON between decks. Use the same string
    # key for every deck so a multi-course package defines the model only once.
    model = genanki.Model(
        '1834951578', 'AutoParser',
        fields=[{'name': name} for name in ('Question', 'Answer', 'Source')],
        templates=[dict(name='AutoParser', qfmt='{{Question}}',
                        afmt='{{FrontSide}}<hr id="answer">{{Answer}}<div class="source">{{Source}}</div>')],
        css='.card {font: 20px/1.5 sans-serif; text-align: left; overflow-wrap: anywhere}'
            '.source {margin-top: 1.5em; font-size: .75em; opacity: .7}',
    )
    decks = {}
    seen = set()
    for note in notes:
        course = note['course'] if note['course'] in COURSES else 'other'
        if course not in decks:
            digest = hashlib.sha256(('AutoParser:' + course).encode()).digest()
            deck_id = (1 << 30) | (int.from_bytes(digest[:4]) >> 2)
            decks[course] = genanki.Deck(deck_id, 'AutoParser::' + COURSES[course])
        for card in note['cards']:
            if card['id'] in seen:
                continue
            seen.add(card['id'])
            source = note['title'] + (f" · стр. {card['page']}" if card.get('page') else '')
            decks[course].add_note(genanki.Note(
                model=model, guid=genanki.guid_for('AutoParser', card['id']), due=len(seen),
                fields=[_field(card['front']), _field(card['back']), _field(source, math=False)],
            ))

    # Package.write_to_file uses a temporary SQLite file. Do not leave a copy
    # of a student's questions and answers in the server's temp directory.
    package = genanki.Package(list(decks.values()))
    timestamp = time.time()
    output = io.BytesIO()
    with closing(sqlite3.connect(':memory:')) as db, ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        package.write_to_db(db.cursor(), timestamp, count(int(timestamp * 1000)))
        db.commit()
        archive.writestr('collection.anki2', db.serialize())
        archive.writestr('media', '{}')
    return output.getvalue()
