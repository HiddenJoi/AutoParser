"""Rebuild only the fictional preview's graph using the installed E5 model."""
import json
from pathlib import Path
import subprocess

from autoparser import semantic
from autoparser.graph_ai import Node, Vectors, suggestions


def main():
    if not semantic.configured():
        raise SystemExit('Install the local E5 model first (study-model).')
    base = Path(__file__).parent
    sample = json.loads(subprocess.check_output(['node', str(base / 'preview.cjs'), '--graph-input']))
    nodes = [Node(**row) for row in sample['nodes']]
    manual = {frozenset(((r['from_kind'], r['from_id']), (r['kind'], r['target_id']))) for r in sample['edges']}
    tags, edges = suggestions(nodes, manual, Vectors())
    data = dict(model=semantic.MODEL, titles={n.kind + ':' + n.id: n.title for n in nodes}, tags=tags, edges=edges)
    (base / 'demo' / 'graph-sample.json').write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n',
                                                        encoding='utf8')
    print(f'E5 preview: {len(nodes)} nodes, {len(tags)} tags, {len(edges)} edges')


if __name__ == '__main__':
    main()
