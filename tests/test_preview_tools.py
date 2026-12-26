import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from miniapp import generate_graph_sample, local_preview


class PreviewTools(IsolatedAsyncioTestCase):
    def setUp(self):
        self.row = dict(kind='topic', id='one', title='Дифференцирование', body='x', course='calculus')
        self.link = dict(from_kind='topic', from_id='one', kind='document', target_id='two')
        self.graph = dict(nodes=[self.row], edges=[self.link])

    def test_graph_bounds_and_duplicate_identities(self):
        nodes, links = local_preview.parse_example(self.graph)
        self.assertEqual(nodes[0].ref, ('topic', 'one'))
        self.assertIn(frozenset({('topic', 'one'), ('document', 'two')}), links)
        for data in (dict(nodes=[self.row] * 2), dict(nodes=[self.row] * 1001),
                     dict(edges=[self.link] * 8001), dict(nodes='one'),
                     *(dict(nodes=[self.row | change]) for change in (
                         dict(id=''), dict(title=7), dict(body='x' * 701), dict(title='a\0b'), dict(kind='secret')))):
            with self.assertRaises(ValueError):
                local_preview.parse_example(self.graph | data)

    async def test_no_external_preview_and_recoverable_unavailable_model(self):
        async with local_preview.preview(b'local page') as url, httpx.AsyncClient(trust_env=False) as client:
            origin = url.rsplit('/', 1)[0]
            response = await client.get(url)
            self.assertEqual(response.content, b'local page')
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertEqual((await client.get(url, headers={'Host': 'other.invalid'})).status_code, 403)
            self.assertEqual((await client.post(url, json=self.graph)).status_code, 403)
            client.headers['Origin'] = origin
            self.assertEqual((await client.post(url, content=b'text')).status_code, 403)
            self.assertEqual((await client.post(url, json={})).status_code, 400)
            with patch.object(local_preview, 'suggestions', side_effect=[RuntimeError(), (['math'], [])]):
                self.assertFalse((await client.post(url, json=self.graph)).json()['available'])
                self.assertEqual((await client.post(url, json=self.graph)).json(),
                                 dict(available=True, tags=['math'], edges=[]))

    async def test_missing_prerequisites(self):
        with patch.object(local_preview.semantic, 'configured', return_value=False):
            with self.assertRaises(SystemExit):
                await local_preview.main(False)
            with self.assertRaises(SystemExit):
                generate_graph_sample.main()
        with patch.object(local_preview.semantic, 'configured', return_value=True), \
                patch.object(local_preview.semantic, 'local_encoder', side_effect=[None, object()]), \
                patch.object(local_preview.subprocess, 'check_output', side_effect=FileNotFoundError):
            for reason in ('файлы модели', 'Node.js'):
                with self.assertRaisesRegex(SystemExit, reason):
                    await local_preview.main(False)

    def test_sample_writes_titles_and_links_without_source_bodies(self):
        with TemporaryDirectory() as temp, patch.object(generate_graph_sample, '__file__', str(Path(temp) / 'gen.py')), \
                patch.object(generate_graph_sample.semantic, 'configured', return_value=True), \
                patch.object(generate_graph_sample.subprocess, 'check_output', return_value=json.dumps(self.graph)), \
                patch.object(generate_graph_sample, 'suggestions', return_value=(['math'], [])), redirect_stdout(io.StringIO()):
            target = Path(temp) / 'demo'
            target.mkdir()
            generate_graph_sample.main()
            sample = json.loads((target / 'graph-sample.json').read_text(encoding='utf8'))
            self.assertEqual(sample['titles'], {'topic:one': self.row['title']})
            self.assertEqual(sample['tags'], ['math'])
            self.assertNotIn('nodes', sample)
