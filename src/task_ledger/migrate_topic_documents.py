"""Перенос привязанных документов темы с резервной копией базы."""

import argparse
import json
import sqlite3
from pathlib import Path
from uuid import uuid4

from .ledger import Ledger
from .projection import _within_root
from .topic_documents import read, contract_paths


def backup_database(path):
    path = Path(path).resolve(strict=True)
    backup = path.with_name(path.stem + '-before-documents-' + uuid4().hex + path.suffix)
    with sqlite3.connect(str(path)) as source, sqlite3.connect(str(backup)) as destination:
        source.backup(destination)
    return backup


def migrate(path, project):
    backup = backup_database(path)
    ledger = Ledger(path)
    project = ledger.resolve_project(project)
    with ledger.connect() as db:
        root = Path(db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()['root']).resolve()
        topics = [row['id'] for row in db.execute('SELECT id FROM topics WHERE project=? ORDER BY id', (project,))]
        candidates = []
        for topic in topics:
            plan = ledger._topic_plan_path(db, project, topic)
            if plan:
                candidates.append((topic, 'plan', plan))
            try:
                contracts = contract_paths(db, project, topic)
            except ValueError:
                candidates.append((topic, 'contract', None))
            else:
                if contracts:
                    candidates.append((topic, 'contract', contracts[0]))
    owners = {}
    for topic, kind, location in candidates:
        if location:
            owners.setdefault(location.replace('\\', '/').casefold(), set()).add((topic, kind))
    results = []
    for topic, kind, location in candidates:
        item = {'topic': topic, 'kind': kind, 'path': location}
        try:
            with ledger.connect() as db:
                existing = read(db, project, topic, kind)
            if location is None:
                item.update(status='skipped', reason='Несколько связанных контрактов')
            elif existing:
                item.update(status='preserved', id=existing['id'])
            elif len(owners[location.replace('\\', '/').casefold()]) > 1:
                item.update(status='skipped', reason='Путь связан с несколькими документами')
            else:
                content = _within_root(root, location).read_bytes().decode('utf-8-sig')
                document = ledger.import_topic_document(project, topic, kind, content)
                item.update(status='imported', id=document['id'], revision=document['revision'])
        except (OSError, UnicodeError, ValueError, sqlite3.Error) as exc:
            item.update(status='skipped', reason=str(exc))
        results.append(item)
    return {'backup': str(backup), 'items': results}


def main():
    parser = argparse.ArgumentParser(description='Перенос документов темы в SQLite с предварительной резервной копией')
    parser.add_argument('database')
    parser.add_argument('project')
    args = parser.parse_args()
    result = migrate(args.database, args.project)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if any(item['status'] == 'skipped' for item in result['items']):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
