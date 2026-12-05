"""Безопасное применение проверенных копий и восстановление после прерывания."""

import hashlib
import json
import sqlite3
import argparse
from pathlib import Path

from .projection import _atomic_write, _within_root


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def read_text(path):
    with path.open(encoding='utf-8', newline='') as file:
        return file.read()


def state_fingerprint(db, project):
    tables = ('projects', 'steps', 'tasks', 'assignments', 'submissions', 'reviews', 'notes', 'sources', 'links')
    state = {}
    for table in tables:
        column = 'id' if table == 'projects' else 'project'
        state[table] = [dict(row) for row in db.execute(f'SELECT * FROM {table} WHERE {column}=? ORDER BY rowid', (project,))]
    return digest(json.dumps(state, ensure_ascii=False, sort_keys=True))


def apply(ledger, preview):
    preview = Path(preview)
    manifest = json.loads((preview / 'migration.json').read_text(encoding='utf-8'))
    project = manifest['project']
    with ledger.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        ledger._ensure_no_migration(db, project)
        row = db.execute('SELECT root,plan FROM projects WHERE id=?', (project,)).fetchone()
        if not row or row['root'] != manifest['root'] or row['plan'] != manifest['plan']:
            raise ValueError('Параметры проекта изменились после предпросмотра')
        if state_fingerprint(db, project) != manifest['state']:
            raise ValueError('Состояние проекта изменилось после предпросмотра')
        if db.execute('SELECT 1 FROM projections WHERE project=?', (project,)).fetchone():
            raise ValueError('Отображение уже настроено')
        root = Path(row['root']).resolve()
        plan = _within_root(root, manifest['plan'])
        summary = _within_root(root, manifest['summary'])
        procedures = summary.parent / 'PROJECT.md'
        files = []
        for target, name in ((procedures, 'PROJECT.md'), (plan, plan.name), (summary, summary.name)):
            if name in ('migration.json', ''):
                raise ValueError('Недопустимое имя файла')
            desired = read_text(preview / name)
            if digest(desired) != manifest['outputs'][name]:
                raise ValueError('Предпросмотр изменён после подготовки')
            original = read_text(target) if target.exists() else None
            if name == 'PROJECT.md':
                if original is not None:
                    raise ValueError('PROJECT.md уже существует')
            elif original is None or digest(original) != manifest['inputs'][name]:
                raise ValueError('Исходный файл изменился после предпросмотра')
            files.append({'path': str(target), 'original': original, 'desired': desired})
        payload = {'root': str(root), 'summary': manifest['summary'], 'files': files}
        db.execute('INSERT INTO migrations VALUES(?,?)', (project, json.dumps(payload, ensure_ascii=False)))
    _finish(ledger, project)


def _finish(ledger, project):
    with ledger.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT payload FROM migrations WHERE project=?', (project,)).fetchone()
        if not row:
            return
        payload = json.loads(row['payload'])
        root = Path(payload['root']).resolve()
        current_files = []
        for file in payload['files']:
            target = _within_root(root, file['path'])
            current = read_text(target) if target.exists() else None
            if current not in (file['original'], file['desired']):
                raise ValueError(f'Файл изменился во время переноса: {target}')
            current_files.append(current)
        for file, current in zip(payload['files'], current_files):
            _atomic_write(_within_root(root, file['path']), file['desired'], expected=current)
        db.execute('INSERT INTO projections(project,summary) VALUES(?,?)', (project, payload['summary']))
        db.execute('INSERT INTO migration_backups(project,payload) VALUES(?,?)', (project, row['payload']))
        db.execute('DELETE FROM migrations WHERE project=?', (project,))


def recover_migrations(ledger):
    with ledger.connect() as db:
        projects = [row[0] for row in db.execute('SELECT project FROM migrations')]
    errors = {}
    for project in projects:
        try:
            _finish(ledger, project)
        except (OSError, ValueError, sqlite3.Error) as exc:
            errors[project] = str(exc)
    return errors


def main():
    from .server import ledger as open_ledger
    parser = argparse.ArgumentParser(description='Применить проверенный предпросмотр переноса')
    parser.add_argument('preview')
    args = parser.parse_args()
    manifest = json.loads((Path(args.preview) / 'migration.json').read_text(encoding='utf-8'))
    apply(open_ledger(manifest['project']), args.preview)


if __name__ == '__main__':
    main()
