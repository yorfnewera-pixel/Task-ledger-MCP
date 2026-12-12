"""Перенос привязанных документов темы с резервной копией базы."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .ledger import Ledger
from .projection import _within_root
from .topic_documents import read, write, contract_paths


def backup_database(path):
    path = Path(path).resolve(strict=True)
    backup = path.with_name(path.stem + '-before-documents-' + uuid4().hex + path.suffix)
    with closing(sqlite3.connect(str(path))) as source, closing(sqlite3.connect(str(backup))) as destination:
        source.backup(destination)
        if destination.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Проверка резервной копии не пройдена')
    return backup


def migrate(path, project):
    initial_backup = backup_database(path)
    ledger = Ledger(path)
    project = ledger.resolve_project(project)
    with ledger.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        ledger._ensure_no_migration(db, project)
        backup = backup_database(path)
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
        pending = []
        for topic, kind, location in candidates:
            item = {'topic': topic, 'kind': kind, 'path': location}
            try:
                existing = read(db, project, topic, kind)
                if location is None:
                    item.update(status='skipped', reason='Несколько связанных контрактов')
                elif existing:
                    item.update(status='preserved', id=existing['id'])
                elif len(owners[location.replace('\\', '/').casefold()]) > 1:
                    item.update(status='skipped', reason='Путь связан с несколькими документами')
                else:
                    content = _within_root(root, location).read_bytes().decode('utf-8-sig')
                    pending.append((item, topic, kind, content))
            except (OSError, UnicodeError, ValueError, sqlite3.Error) as exc:
                item.update(status='skipped', reason=str(exc))
            results.append(item)
        if any(item.get('status') == 'skipped' for item in results):
            for item, _, _, _ in pending:
                item.update(status='skipped', reason='Перенос отменён из-за ошибки другого документа')
        else:
            for item, topic, kind, content in pending:
                document = write(db, project, topic, kind, content, None)
                item.update(status='imported', id=document['id'], revision=document['revision'])
    return {'backup': str(backup), 'initial_backup': str(initial_backup), 'items': results}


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
