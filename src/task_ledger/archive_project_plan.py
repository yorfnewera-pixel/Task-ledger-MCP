"""Перенос прежнего плана проекта в каталог исторических источников."""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from .ledger import ClosingConnection, Ledger
from .projection import _within_root


PURPOSE = 'Архив. Прежний общий план проекта'


def archived_plan_paths(ledger, project):
    with ledger.connect() as db:
        rows = db.execute('''SELECT s.location FROM sources s JOIN links l ON
            (s.project,s.id)=(l.project,l.source) WHERE s.project=? AND l.target=? AND l.purpose=?''',
            (project, 'project:' + project, PURPOSE))
        return {row['location'].replace('\\', '/').casefold() for row in rows}


def _inspect(db, project, expected):
    row = db.execute('SELECT root,plan,current_step FROM projects WHERE id=?', (project,)).fetchone()
    if not row or row['plan'] not in (expected, '') or not expected:
        raise ValueError('Проект или прежний путь к плану не совпадает')
    root = Path(row['root']).resolve()
    old_plan = _within_root(root, expected)
    if not old_plan.is_file():
        raise ValueError('Файл прежнего плана не найден')
    matching = db.execute(
        'SELECT id,kind FROM sources WHERE project=? AND location=?', (project, expected)
    ).fetchall()
    if len(matching) > 1 or (matching and matching[0]['kind'] not in ('markdown', 'md', 'text')):
        raise ValueError('Найдены конфликтующие источники по пути плана')
    source = matching[0]['id'] if matching else 'archived-project-plan'
    link = matching and db.execute(
        'SELECT id FROM links WHERE project=? AND source=? AND target=? AND purpose=?',
        (project, source, 'project:' + project, PURPOSE)
    ).fetchone()
    if not row['plan']:
        if not link:
            raise ValueError('Общий план отсутствует, архивная ссылка не найдена')
        return source, True, True
    for table in ('steps', 'projections', 'migrations'):
        if db.execute(f'SELECT 1 FROM {table} WHERE project=?', (project,)).fetchone():
            raise ValueError(f'В таблице {table} есть записи проекта')
    if row['current_step']:
        raise ValueError('У проекта выбран общий шаг')
    for item in db.execute('''SELECT t.id, r.topic IS NOT NULL AS research
        FROM topics t
        LEFT JOIN research_topics r ON r.project=t.project AND r.topic=t.id
        WHERE t.project=? AND NOT EXISTS (
            SELECT 1 FROM topic_documents d
            WHERE d.project=t.project AND d.topic=t.id AND d.kind='plan'
        )''', (project,)):
        path = Ledger._topic_plan_path(db, project, item['id'])
        topic_plan = _within_root(root, path) if path else None
        if topic_plan == old_plan:
            raise ValueError(f'Общий план используется как рабочий план темы {item["id"]}')
        if not item['research'] and (not topic_plan or not topic_plan.is_file()):
            raise ValueError(f'У темы {item["id"]} нет отдельного рабочего плана')
    if not matching and db.execute('SELECT 1 FROM sources WHERE project=? AND id=?',
                                   (project, source)).fetchone():
        raise ValueError('ID архивного источника уже занят')
    return source, bool(link), False


def archive_plan(db_path, project, expected, *, apply=False, backup=None):
    uri = Path(db_path).resolve(strict=True).as_uri()
    if not apply:
        with closing(sqlite3.connect(uri + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            source, _, done = _inspect(db, project, expected)
            return {'source': source, 'status': 'archived' if done else 'ready'}
    with sqlite3.connect(uri + '?mode=rw', uri=True, timeout=30, factory=ClosingConnection) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        source, linked, done = _inspect(db, project, expected)
        if not done:
            if backup is not None:
                # Отдельное соединение читает базу, пока транзакция удерживает блокировку записи.
                with Path(backup).open('xb'):
                    pass
                with closing(sqlite3.connect(uri + '?mode=ro', uri=True)) as original, \
                        closing(sqlite3.connect(backup)) as copy:
                    original.backup(copy)
                    if (copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)]
                            or copy.execute('PRAGMA foreign_key_check').fetchone()):
                        raise ValueError('Резервная копия не прошла проверку SQLite')
            exists = db.execute('SELECT 1 FROM sources WHERE project=? AND id=?',
                                (project, source)).fetchone()
            metadata = ('', '', '') if exists else ('Архив. Прежний план проекта', 'markdown', expected)
            if not linked:
                Ledger._link_source(db, project, 'project:' + project, source, *metadata, '', PURPOSE, '', '')
            db.execute("UPDATE projects SET plan='' WHERE id=?", (project,))
        return {'source': source, 'status': 'archived'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('project', help='Внутренний ID проекта')
    parser.add_argument('plan', help='Ожидаемый относительный путь к прежнему плану')
    parser.add_argument('--apply', action='store_true', help='Применить к указанной базе')
    parser.add_argument('--backup', type=Path, help='Новый файл резервной копии перед применением')
    args = parser.parse_args()
    try:
        print(archive_plan(args.database, args.project, args.plan, apply=args.apply, backup=args.backup))
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
