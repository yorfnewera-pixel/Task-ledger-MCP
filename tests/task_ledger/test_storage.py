import sqlite3
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from task_ledger.dashboard import make_handler
from task_ledger.ledger import Ledger
from task_ledger.storage import ProjectStore, import_legacy


def test_projects_use_separate_databases(tmp_path):
    registry = tmp_path / 'settings' / 'projects.sqlite3'
    store = ProjectStore(registry)
    roots = [tmp_path / name for name in ('Первый', 'Второй')]
    for root, project in zip(roots, ('one', 'two')):
        root.mkdir()
        store.register_project(project, str(root), 'PLAN.md')
        store.for_project(project).register_step(project, '1', root.name)
    reopened = ProjectStore(registry)
    assert {row['name'] for row in reopened.list_projects()} == {'Первый', 'Второй'}
    for root, project in zip(roots, ('one', 'two')):
        ledger = reopened.for_project(root.name)
        assert ledger.resolve_project(root.name) == project
        assert root.name in ledger.get_context(project)
        with sqlite3.connect(root / '.task_ledger' / 'ledger.sqlite3') as db:
            assert db.execute('SELECT id FROM projects').fetchall() == [(project,)]
    with pytest.raises(ValueError):
        store.register_project('Первый', str(roots[1]), 'PLAN.md')


def test_import_preserves_history_and_never_overwrites(tmp_path):
    root = tmp_path / 'Демо'
    root.mkdir()
    legacy = Ledger(tmp_path / 'legacy.sqlite3')
    legacy.register_project('old-id', str(root), 'PLAN.md')
    legacy.register_step('old-id', '1', 'Первый шаг')
    original = legacy.assign('old-id', '', '1', 'Задача', 'Критерий', 'same-request')
    store = ProjectStore(tmp_path / 'registry.sqlite3')
    import_legacy(store, legacy.path)
    moved = store.for_project('Демо')
    assert moved.get_context('old-id') == legacy.get_context('old-id')
    assert moved.assign('old-id', '', '1', 'Задача', 'Критерий', 'same-request') == original
    with pytest.raises(ValueError):
        import_legacy(store, legacy.path)


def test_dashboard_registers_and_routes_projects(tmp_path):
    store = ProjectStore(tmp_path / 'registry.sqlite3')
    with ThreadingHTTPServer(('127.0.0.1', 0), make_handler(store)) as http:
        worker = Thread(target=http.serve_forever)
        worker.start()
        try:
            base = f'http://127.0.0.1:{http.server_port}'
            for name in ('Карточки', 'Расписание'):
                root = tmp_path / name
                root.mkdir()
                request = Request(base + '/project',
                                  data=urlencode({'root': str(root), 'plan': 'PLAN.md'}).encode(),
                                  headers={'Origin': base, 'Content-Type': 'application/x-www-form-urlencoded'})
                with urlopen(request, timeout=5) as response:
                    assert name in response.read().decode()
            with urlopen(base, timeout=5) as response:
                page = response.read().decode()
                assert 'Карточки' in page and 'Расписание' in page
        finally:
            http.shutdown()
            worker.join()
