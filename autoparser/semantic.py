"""Optional local E5 index. Only the explicit installer makes network requests."""
import asyncio
import hashlib
import logging
import os
import threading
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from .config import database_path
from .documents import clean_text, readable
from .model import SourceError

MODEL = 'intfloat/multilingual-e5-small'
REVISION = '614241f622f53c4eeff9890bdc4f31cfecc418b3'
FILES = {
    'onnx/model_qint8_avx512_vnni.onnx': (118346824, 'dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88'),
    'tokenizer.json': (17082730, '0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39'),
}
INDEX_VERSION = REVISION + ':256:1'
LOG = logging.getLogger(__name__)


def model_dir():
    return Path(os.getenv('HSE_MODEL_DIR') or database_path().parent / 'multilingual-e5-small')


def valid_file(path, size, sha):
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == sha


def install():
    """Pin both the release and hashes. Never load Python code or pickles from a repository."""
    root = model_dir()
    root.mkdir(parents=True, exist_ok=True)
    try:
        import numpy, onnxruntime, tokenizers  # noqa: F401
    except (ImportError, OSError) as exc:
        raise SourceError('Установи зависимости из requirements-neural.txt') from exc
    with httpx.Client(follow_redirects=True, timeout=90) as client:
        for name, (size, digest) in FILES.items():
            target = root / Path(name).name
            if valid_file(target, size, digest):
                continue
            url = f'https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}'
            LOG.info('Загрузка %s · %.1f МБ', name, size / 1e6)
            tmp = None
            try:
                with client.stream('GET', url) as response:
                    response.raise_for_status()
                    with NamedTemporaryFile(dir=root, delete=False) as out:
                        tmp = Path(out.name)
                        for chunk in response.iter_bytes(1024 * 256):
                            if out.tell() + len(chunk) > size:
                                raise SourceError('Размер файла модели не совпадает')
                            out.write(chunk)
                if not valid_file(tmp, size, digest):
                    raise SourceError('Контрольная сумма файла модели не совпадает')
                tmp.replace(target)
            except httpx.HTTPError as exc:
                raise SourceError('Не удалось скачать ' + name + ' с Hugging Face') from exc
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)
    _encoder.cache_clear()


class Encoder:
    def __init__(self, root):
        import onnxruntime
        from tokenizers import Tokenizer
        for name, spec in FILES.items():
            if not valid_file(root / Path(name).name, *spec):
                raise SourceError('Не пройдена проверка файлов модели')
        self.lock = threading.Lock()
        self.tokenizer = Tokenizer.from_file(str(root / 'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding(pad_id=1, pad_token='<pad>')
        opts = onnxruntime.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self.session = onnxruntime.InferenceSession(str(root / Path(next(iter(FILES))).name), opts,
                                                    providers=['CPUExecutionProvider'])

    def encode(self, texts, *, query=False):
        import numpy as np
        prefix = 'query: ' if query else 'passage: '
        with self.lock:
            tokens = self.tokenizer.encode_batch([prefix + t for t in texts])
            ids = np.array([t.ids for t in tokens], dtype=np.int64)
            mask = np.array([t.attention_mask for t in tokens], dtype=np.int64)
            inputs = {'input_ids': ids, 'attention_mask': mask, 'token_type_ids': np.zeros_like(ids)}
            hidden = self.session.run(None, {i.name: inputs[i.name] for i in self.session.get_inputs()})[0]
        pooled = (hidden * mask[:, :, None].astype(np.float32)).sum(axis=1)
        return pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)


@lru_cache(maxsize=1)
def _encoder(root):
    try:
        return Encoder(root)
    except Exception as exc:
        LOG.warning('Локальный поиск по смыслу отключён (%s). Проверь study-model.', type(exc).__name__)
        return None


def configured():
    return os.getenv('HSE_SEMANTIC', '1').strip() != '0' and all(
        (model_dir() / Path(name).name).is_file() for name in FILES)


def local_encoder():
    """Get the verified CPU model without downloading anything. Call outside the event loop."""
    return _encoder(model_dir()) if configured() else None


async def index_missing(library, owner, *, document=None, required=False):
    if not required and not configured():
        return 0
    encoder = await asyncio.to_thread(_encoder, model_dir())
    if encoder is None:
        if required:
            raise SourceError('Проверь модель и наличие зависимостей requirements-neural.txt')
        return 0
    db = library.db
    count = 0
    # SQL remains on the event-loop thread. CPU inference never holds a SQLite transaction.
    while True:
        rows = db.execute(
            'SELECT p.document,p.rowid AS pid,p.text,d.title FROM study_passage p '
            'JOIN study_document d ON d.id=p.document '
            'WHERE d.owner IN (0,?) AND d.checked IS NOT NULL AND d.error IS NULL '
            'AND (? IS NULL OR d.id=?) AND NOT EXISTS '
            '(SELECT 1 FROM study_vector v WHERE v.document=d.id AND v.passage=p.rowid AND v.version=?) '
            'ORDER BY p.rowid LIMIT 8', (owner or 0, document, document, INDEX_VERSION)).fetchall()
        if not rows:
            return count
        try:
            vectors = await asyncio.to_thread(encoder.encode, [r['title'] + '\n' + r['text'] for r in rows])
        except Exception as exc:
            if required:
                raise SourceError('Не удалось построить векторный индекс') from exc
            LOG.warning('Не удалось построить векторный индекс (%s)', type(exc).__name__)
            return count
        with db:
            for row, vec in zip(rows, vectors, strict=True):
                # A refresh or "forget" may have happened during inference. Recheck even if rowid was reused.
                saved = db.execute('INSERT OR REPLACE INTO study_vector(document,passage,version,embedding) '
                                   'SELECT document,rowid,?,? FROM study_passage WHERE rowid=? AND document=? AND text=?',
                                   (INDEX_VERSION, vec.astype('<f4').tobytes(), row['pid'], row['document'], row['text']))
                count += saved.rowcount


def _nearest(root, query, entries, limit):
    import numpy as np
    encoder = _encoder(root)
    if not encoder:
        return []
    vector = encoder.encode([query], query=True)[0]
    matrix = np.frombuffer(b''.join(row['embedding'] for row in entries), dtype='<f4').reshape(len(entries), -1)
    scores = matrix @ vector
    return [(int(i), round(float(scores[i]), 5)) for i in np.argsort(-scores, kind='stable')[:limit]]


async def search(library, owner, query, *, group, identities=(), courses=(), limit=8):
    """Rank passages already authorized for this owner, course and group. Similarity is not a fact check."""
    if not configured() or not query.strip():
        return []
    args = [INDEX_VERSION, owner, (group or '').split('-')[0]]
    filters = ['v.version=? AND d.owner IN (0,?) AND d.error IS NULL AND d.checked IS NOT NULL',
               "(d.audiences='*' OR instr(','||d.audiences||',', ','||?||',')>0)"]
    for column, values in (('d.course', courses), ('d.id', identities)):
        if values:
            filters.append(f"{column} IN ({','.join('?' for _ in values)})")
            args.extend(values)
    rows = library.db.execute('SELECT v.document,v.passage,v.embedding FROM study_vector v '
                              'JOIN study_document d ON v.document=d.id WHERE ' + ' AND '.join(filters)
                              + ' LIMIT 20000', args).fetchall()
    if not rows:
        return []
    try:
        found = await asyncio.to_thread(_nearest, model_dir(), query, rows, max(32, limit * 4))
    except Exception as exc:
        LOG.warning('Семантический поиск недоступен (%s)', type(exc).__name__)
        return []
    results = []
    for i, score in found:
        # Do not replay a deleted or superseded result across an await.
        row = library.db.execute(
            'SELECT d.*,p.filename,p.page,p.text FROM study_passage p JOIN study_document d ON p.document=d.id '
            'JOIN study_vector v ON v.document=d.id AND v.passage=p.rowid WHERE p.document=? AND p.rowid=? '
            "AND d.owner IN (0,?) AND d.error IS NULL AND (d.audiences='*' OR instr(','||d.audiences||',', ','||?||',')>0) "
            'AND v.embedding=?', (rows[i]['document'], rows[i]['passage'], owner,
                                  (group or '').split('-')[0], rows[i]['embedding'])).fetchone()
        if row and readable(row['text']) and len(row['text']) >= 55 and row['text'].count('. . .') <= 2:
            results.append(dict(row) | {'similarity': score, 'text': clean_text(row['text'])})
            if len(results) >= limit:
                break
    return results
