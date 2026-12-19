"""Каталог проектов и отдельные базы журналов."""

import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .ledger import ClosingConnection, Ledger


def registry_path():
    if path := os.environ.get('TASK_LEDGER_REGISTRY'):
        return Path(path).expanduser().resolve()
    base = os.environ.get('LOCALAPPDATA' if os.name == 'nt' else 'XDG_DATA_HOME')
    return (Path(base) if base else Path.home() / '.local' / 'share') / 'task-ledger' / 'projects.sqlite3'


def project_db(root):
    return Path(root) / '.task_ledger' / 'ledger.sqlite3'


def prepare_directory(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with (path.parent / '.gitignore').open('x', encoding='utf-8') as file:
            file.write('*\n')
    except FileExistsError:
        pass


class ProjectStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS project_paths (
                id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, root TEXT NOT NULL UNIQUE
            )''')

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30, factory=ClosingConnection)
        db.row_factory = sqlite3.Row
        return db

    def list_projects(self):
        with self._connect() as db:
            return [dict(row) for row in db.execute('SELECT name, root FROM project_paths ORDER BY name')]

    def for_project(self, project):
        with self._connect() as db:
            row = db.execute('SELECT id, root FROM project_paths WHERE id=? OR name=?', (project, project)).fetchone()
        if not row:
            raise ValueError('Проект не найден')
        path = project_db(row['root'])
        if not path.is_file():
            raise ValueError(f'База проекта недоступна: {path}')
        return Ledger(path)

    @staticmethod
    def _check_names(db, project, name, root):
        rows = db.execute('''SELECT id, name, root FROM project_paths
            WHERE id IN (?, ?) OR name IN (?, ?) OR root=?''', (project, name, project, name, root)).fetchall()
        if rows and [tuple(row) for row in rows] != [(project, name, root)]:
            raise ValueError('Имя или каталог проекта уже занят')
        return bool(rows)

    def register_project(self, project, root, plan=None):
        root = str(Path(root).resolve(strict=True))
        path = project_db(root)
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            name = Path(root).name
            if self._check_names(db, project, name, root):
                self.for_project(project).register_project(project, root, plan)
                return
            prepare_directory(path)
            instance = Ledger(path)
            with instance.connect() as local:
                ids = [row['id'] for row in local.execute('SELECT id FROM projects')]
            if ids and ids != [project]:
                raise ValueError('В каталоге уже есть база другого проекта')
            instance.register_project(project, root, plan)
            db.execute('INSERT INTO project_paths VALUES (?, ?, ?)', (project, name, root))

    def use_folder_name(self, alias):
        instance = self.for_project(alias)
        project = instance.resolve_project(alias)
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT root FROM project_paths WHERE id=?', (project,)).fetchone()
            name = Path(row['root']).name
            if db.execute('SELECT 1 FROM project_paths WHERE id<>? AND (id=? OR name=?)',
                          (project, name, name)).fetchone():
                raise ValueError('Имя проекта уже занято')
            instance.use_folder_name(project)
            db.execute('UPDATE project_paths SET name=? WHERE id=?', (name, project))


def import_legacy(store, source_path):
    """Перенести общую базу с одним проектом без изменения исходника."""
    source_path = Path(source_path).resolve(strict=True)
    with closing(sqlite3.connect(source_path.as_uri() + '?mode=ro', uri=True)) as source:
        source.execute('BEGIN')
        rows = source.execute('SELECT id, display_name, root FROM projects').fetchall()
        if len(rows) != 1:
            raise ValueError('Для переноса этим способом в исходной базе должен быть один проект')
        project, name, root = rows[0]
        if source.execute('SELECT 1 FROM migrations LIMIT 1').fetchone():
            raise ValueError('Сначала завершите начатую миграцию Markdown')
        path = project_db(root)
        with store._connect() as registry:
            registry.execute('BEGIN IMMEDIATE')
            if store._check_names(registry, project, name, root) or path.exists():
                raise ValueError('База проекта уже существует')
            prepare_directory(path)
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp) / path.name
                with closing(sqlite3.connect(staged)) as copy:
                    source.backup(copy)
                    if (copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)]
                            or copy.execute('PRAGMA foreign_key_check').fetchone() is not None
                            or any(a != b for a, b in zip(source.iterdump(), copy.iterdump(), strict=True))):
                        raise ValueError('Проверка копии SQLite не пройдена')
                os.link(staged, path)
                registry.execute('INSERT INTO project_paths VALUES (?, ?, ?)', (project, name, root))
                registry.commit()
        return path


def main():
    parser = argparse.ArgumentParser(description='Перенести старую базу Task Ledger с одним проектом')
    parser.add_argument('source', help='Путь к исходной SQLite базе')
    args = parser.parse_args()
    print(import_legacy(ProjectStore(registry_path()), args.source))


if __name__ == '__main__':
    main()
