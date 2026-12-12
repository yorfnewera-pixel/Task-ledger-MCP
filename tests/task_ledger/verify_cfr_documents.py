"""Проверка рабочих документов CFR без изменения рабочей базы."""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from mcp import Client, StdioServerParameters
from task_ledger.ledger import Ledger
from task_ledger.materials import document_for_path


def main():
    root = Path(r'C:\Users\Cassmall\Desktop\CFR-NLHE-6max-test')
    source = root / '.task_ledger' / 'ledger.sqlite3'
    with tempfile.TemporaryDirectory(prefix='ledger-cfr-verify-') as directory:
        copy = Path(directory) / 'ledger.sqlite3'
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db, closing(sqlite3.connect(copy)) as target:
            db.backup(target)
        ledger = Ledger(copy)
        project = ledger.resolve_project('CFR-NLHE-6max-test')
        documents = ledger.document_materials(project)
        expected = [('buckets', 'plan'), ('buckets', 'contract'), ('cfr-training', 'plan'),
                    ('correlated-chance-sampling', 'plan'), ('postflop-coverage', 'plan'),
                    ('postflop-coverage', 'contract'), ('ssd_cfr', 'plan'), ('ssd_cfr', 'contract')]
        for topic, kind in expected:
            document = ledger.read_topic_document(project, topic, kind)
            material = next(d for d in documents if d['path'] == 'document:' + document['id'])
            assert len(material['aliases']) == 1, (topic, kind, material['aliases'])
            path = material['aliases'][0]
            assert document_for_path(documents, path)['path'] == material['path']
            original = (root / path).read_bytes().decode('utf-8-sig')
            if (topic, kind) == ('ssd_cfr', 'plan'):
                addition = ' Перед пользовательским запуском 100 + 100 выполнить предварительную приёмку по заметке `ssd-cfr-page-profile-acceptance-20261208`: малые побитовые контроли, проверка категорий и накладных расходов, runner и отчёт; при расхождении остановиться. Большую копию и запуск выполняет пользователь.'
                assert document['content'].replace(addition, '', 1) == original
            else:
                assert document['content'] == original, (topic, kind)
        print('Проверены тексты и прежние пути: 8 документов; в плане SSD только предусмотренное дополнение.')
        async def verify_entry():
            env = dict(os.environ, TASK_LEDGER_DB=str(copy), PYTHONPATH=os.path.abspath('src'))
            params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
            async with Client(params) as client:
                result = await client.call_tool('read_topic_plan', {'project': project, 'topic': 'ssd_cfr'})
                assert not result.is_error
                plan = json.loads(result.content[0].text)
                note = next(n for n in plan['required_notes'] if n['id'] == 'ssd-cfr-page-profile-acceptance-20261208')
                assert 'При расхождении' in note['body'] and 'выполняет пользователь' in note['body']
                assert note['id'] in plan['content'] and '100 + 100' in plan['content']
        asyncio.run(verify_entry())
        print('Новый MCP: поручение, остановка и пользовательский запуск видны без get_context.')


if __name__ == '__main__':
    main()
