"""Owner-scoped study intervals. The database never duplicates the source text."""
from datetime import datetime, timedelta

from aiohttp import web

from .model import SourceError, now_moscow
from .study_digest import add_digest_routes, source_version

DAY = 1440


def intervals(minutes):
    # A lapse returns the card to learning. Long intervals grow more slowly for difficult cards.
    if minutes < DAY:
        return [1 if not minutes else 10, 10 if not minutes else 30, DAY, 4 * DAY]
    days = minutes // DAY
    maximum = 3650
    return [10, *(min(maximum, max(days + 1, round(days * factor))) * DAY
                  for factor in (1.2, 2.5, 3.5))]


def schedule(row):
    return dict(version=row['version'] if row else 0, due=row['due'] if row else None,
                intervals=intervals(row['minutes'] if row else 0))


class Reviews:
    def __init__(self, database, owner_id):
        self.database = database
        self.owner = owner_id
        self.db = database.connection
        self.sources = {}

    def decorate(self, payload):
        saved = {row['card_id']: row for row in self.db.execute(
            'SELECT * FROM learning_reviews WHERE user_id=?', (self.owner,))}
        sources = {}
        notes = []
        for note in payload['notes']:
            ref = note['source_kind'], note['source_id'], note['source_version']
            cards = []
            for card in note['cards']:
                sources[card['id']] = ref
                cards.append(dict(card, **schedule(saved.get(card['id']))))
            notes.append(dict(note, cards=cards))
        self.sources = sources
        return dict(payload, notes=notes, now=now_moscow().isoformat())

    def grade(self, data):
        key, rating, version = (data.get(field) for field in ('id', 'rating', 'version'))
        if (not isinstance(key, str) or type(rating) is not int or not 1 <= rating <= 4 or
                type(version) is not int or version < 0):
            raise SourceError('Проверь карточку и оценку.')
        stale = 'Карточка изменилась. Открой колоду заново.'
        ref = self.sources.get(key)
        if not ref or source_version(self.database, self.owner, ref[0], ref[1]) != ref[2]:
            raise web.HTTPConflict(reason=stale)
        now = now_moscow()
        with self.db:
            row = self.db.execute('SELECT * FROM learning_reviews WHERE user_id=? AND card_id=?',
                                  (self.owner, key)).fetchone()
            status = schedule(row)
            if version != status['version'] or (row and datetime.fromisoformat(row['due']) > now):
                raise web.HTTPConflict(reason=stale)
            minutes = status['intervals'][rating - 1]
            due = (now + timedelta(minutes=minutes)).isoformat()
            if row:
                cursor = self.db.execute(
                    'UPDATE learning_reviews SET version=version+1,due=?,minutes=? '
                    'WHERE user_id=? AND card_id=? AND version=?', (due, minutes, self.owner, key, version))
            else:
                cursor = self.db.execute('INSERT OR IGNORE INTO learning_reviews VALUES(?,?,?,?,1)',
                                         (self.owner, key, due, minutes))
            if cursor.rowcount != 1:
                raise web.HTTPConflict(reason=stale)
        return dict(version=version+1, due=due, intervals=intervals(minutes), now=now.isoformat())


def add_flashcard_routes(app, database, owner_id, json_object, *, ai=None):
    reviews = Reviews(database, owner_id)
    digest = add_digest_routes(app, database, owner_id, json_object, decorate=reviews.decorate, ai=ai)

    async def review(request):
        result = reviews.grade(await json_object(request))
        # A successful assessment changes exactly one review row. Keep the running
        # extraction job, while still invalidating it on edits to the actual library.
        digest.review_writes += 1
        return web.json_response(result)

    app.router.add_post('/api/study-digest/review', review)
