"""Изолированная проверка переноса текущих документов CFR."""
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from task_ledger.ledger import Ledger
from task_ledger.materials import document_for_path
from task_ledger.migrate_topic_documents import migrate


def main():
    root = Path(r'C:\Users\Cassmall\Desktop\CFR-NLHE-6max-test')
    source = root / '.task_ledger' / 'ledger.sqlite3'
    with tempfile.TemporaryDirectory(prefix='ledger-cfr-rehearsal-') as directory:
        copy = Path(directory) / 'ledger.sqlite3'
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db, closing(sqlite3.connect(copy)) as target:
            db.backup(target)
        ledger = Ledger(copy)
        project = ledger.resolve_project('CFR-NLHE-6max-test')
        tables = ('notes', 'note_topics', 'submissions', 'submission_topics', 'result_links', 'links', 'projects')
        def snapshot():
            with ledger.connect() as db:
                return {table: sorted(tuple(row) for row in db.execute(f'SELECT * FROM {table}')) for table in tables}
        before = snapshot()
        first = migrate(copy, project)
        assert all(item['status'] in ('imported', 'preserved') for item in first['items']), first['items']
        assert snapshot() == before
        for item in first['items']:
            document = ledger.read_topic_document(project, item['topic'], item['kind'])
            if item['status'] == 'imported':
                assert document['content'] == (root / item['path']).read_bytes().decode('utf-8-sig')
                found = document_for_path(ledger.document_materials(project), item['path'])
                assert found and found['path'] == 'document:' + document['id']
        second = migrate(copy, project)
        assert all(item['status'] == 'preserved' for item in second['items'])
        assert snapshot() == before
        print(json.dumps(first['items'], ensure_ascii=False))


if __name__ == '__main__':
    main()
