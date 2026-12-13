import pytest
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from task_ledger.ledger import Ledger


def test_legacy_tasks_migration_preserves_history(tmp_path):
    path = tmp_path / 'ledger.db'
    ledger = Ledger(path)
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.assign('p', '', 's', 'Работа', 'Готово', 'old', task='one')
    ledger.submit('p', 'one', 'Результат', '', [], 'result')
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA foreign_keys=OFF')
        db.execute('CREATE TABLE old_tasks(project TEXT NOT NULL, id TEXT NOT NULL, step TEXT NOT NULL, PRIMARY KEY(project,id), FOREIGN KEY(project,step) REFERENCES steps(project,id))')
        db.execute('INSERT INTO old_tasks(rowid,project,id,step) SELECT rowid,project,id,step FROM tasks')
        db.execute('DROP TABLE tasks')
        db.execute('ALTER TABLE old_tasks RENAME TO tasks')
    with ThreadPoolExecutor(max_workers=2) as pool:
        migrated, _ = list(pool.map(Ledger, [path, path]))
    assert migrated.assign('p', '', 's', 'Работа', 'Готово', 'old', task='one')['task'] == 'one'
    assert migrated.get_detail('p', 'task:one')['submissions'][0]['summary'] == 'Результат'
    with migrated.connect() as db:
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute('PRAGMA foreign_keys').fetchone()[0] == 1
        assert db.execute('SELECT rowid FROM tasks WHERE id=?', ('one',)).fetchone()[0] == 1
    migrated.assign('p', '', None, 'Уточнение', 'Готово', 'update', task='one')
    assert migrated.get_detail('p', 'task:one')['step'] == 's'
    with pytest.raises(ValueError):
        migrated.assign('p', '', None, 'Работа', 'Готово', 'missing', task='two')


def test_task_migration_rolls_back_on_invalid_foreign_key(tmp_path):
    path = tmp_path / 'ledger.db'
    Ledger(path)
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA foreign_keys=OFF')
        db.execute('CREATE TABLE old_tasks(project TEXT NOT NULL, id TEXT NOT NULL, step TEXT NOT NULL, PRIMARY KEY(project,id), FOREIGN KEY(project,step) REFERENCES steps(project,id))')
        db.execute("INSERT INTO old_tasks VALUES('missing', 'one', 'missing')")
        db.execute('DROP TABLE tasks')
        db.execute('ALTER TABLE old_tasks RENAME TO tasks')
    with pytest.raises(ValueError, match='нарушает ссылки'):
        Ledger(path)
    with sqlite3.connect(path) as db:
        columns = db.execute('PRAGMA table_info(tasks)').fetchall()
        assert next(row for row in columns if row[1] == 'step')[3] == 1
        assert db.execute('SELECT project,id,step FROM tasks').fetchall() == [('missing', 'one', 'missing')]


def test_versions_and_project_isolation(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    for project in ('alpha', 'beta'):
        ledger.register_project(project, str(tmp_path / project), 'plan.md')
        ledger.register_step(project, 's1', 'Первый шаг')
        ledger.set_current_step(project, 's1', 'Старт', 'step-' + project)
        ledger.assign(project, 'executor', 's1', 'Работа', 'Готово', 'assign-' + project, task='1')
    ledger.submit('alpha', '1', 'Первая сдача', '', [], 'submit-1')
    ledger.submit('alpha', '1', 'Вторая сдача', '', [], 'submit-2')
    ledger.review('alpha', '1', 1, 'принято', 'Проверено', [], 'review-1')
    card = ledger.get_context('alpha')
    assert 'v2' in card and 'v1' in card
    assert 'Вторая сдача' not in ledger.get_context('beta')
    assert ledger.submit('alpha', '1', 'Вторая сдача', '', [], 'submit-2')['version'] == 2
    with pytest.raises(ValueError):
        ledger.submit('alpha', '1', 'Другая сдача', '', [], 'submit-2')


def test_source_search_and_direct_links_are_project_scoped(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    for project in ('alpha', 'beta'):
        ledger.register_project(project, str(tmp_path / project), 'plan.md')
    ledger.link_source('alpha', 'project:alpha', 'paper', 'Статья', 'pdf', 'paper.pdf', '§1', 'восстановление обучения', 'link-1')
    ledger.link_source('alpha', 'project:alpha', 'paper', 'Статья', 'pdf', 'paper.pdf', '§2', 'оценка памяти', 'link-2')
    assert ledger.search_sources('alpha', 'восстановление')['items'][0]['locator'] == '§1'
    assert ledger.search_sources('beta', 'восстановление')['items'] == []
    assert len(ledger.list_sources('alpha', 'project:alpha')['items']) == 2
    assert ledger.get_detail('alpha', 'source:paper')['title'] == 'Статья'
    ledger.rebuild_index()
    assert len(ledger.search_sources('alpha', 'памяти')['items']) == 1


def test_context_preserves_complete_tasks_when_text_is_long(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'шаг')
    for role in ('executor', 'reviewer'):
        ledger.assign('p', role, 's', 'а' * 10000, 'б' * 10000, 'assign-' + role, task=role)
        ledger.submit('p', role, 'в' * 10000, '', [], 'submit-' + role)
        ledger.review('p', role, 1, 'ok', '', [], 'review-' + role)
    card = ledger.get_context('p')
    assert 'а' * 10000 in card and 'б' * 10000 in card and 'в' * 10000 in card
    assert 'Задача executor' in card and 'Задача reviewer' in card
    assert card.count('Проверка результата v1') == 2


def test_local_markdown_detail_only_returns_requested_section(tmp_path):
    (tmp_path / 'report.md').write_text('# Начало\nСекрет до\n## Нужный раздел\nНужный текст\n## Соседний раздел\nСекрет после\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    link = ledger.link_source('p', 'project:p', 'doc', 'Отчёт', 'markdown', 'report.md', 'Нужный раздел', 'пример', 'one')
    detail = ledger.get_detail('p', 'link:' + str(link['link']))
    assert 'Нужный текст' in detail['content']
    assert 'Секрет' not in detail['content']


def test_parallel_submissions_create_distinct_versions(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'шаг')
    ledger.assign('p', 'executor', 's', 'работа', 'готово', 'assignment', task='1')
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: ledger.submit('p', '1', str(i), '', [], f'req-{i}'), range(2)))
    assert {x['version'] for x in results} == {1, 2}


def test_source_link_cannot_refer_to_missing_task(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    with pytest.raises(ValueError):
        ledger.link_source('p', 'task:absent', 'source', 'Материал', 'url', 'https://example.com', '', 'ссылка', 'req')


def test_edit_link_updates_index_atomically(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    link = ledger.link_source('p', 'project:p', 'doc', 'Материал', 'url', 'https://example.com', 'старое', 'прошлый', 'create')
    ledger.update_link('p', link['link'], 'новое', 'будущий', 'update')
    assert not ledger.search_sources('p', 'прошлый')['items']
    assert ledger.search_sources('p', 'будущий')['items'][0]['locator'] == 'новое'


def test_long_step_title_does_not_remove_version_identifiers(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'д' * 4000)
    ledger.set_current_step('p', 's', 'старт', 'step')
    ledger.assign('p', 'reviewer', 's', 'поручение', 'критерий', 'assign', task='1')
    ledger.submit('p', '1', 'результат', '', [], 'submit')
    ledger.review('p', '1', 1, 'готово', '', [], 'review')
    card = ledger.get_context('p')
    assert 'д' * 4000 in card and 'Задача 1' in card and 'Проверка результата v1' in card


def test_renamed_source_is_reindexed(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.link_source('p', 'project:p', 'doc', 'Старое', 'url', 'https://example.com', 'раздел', 'назначение', 'create')
    ledger.update_source('p', 'doc', 'Новое', 'описание', 'update')
    assert not ledger.search_sources('p', 'Старое')['items']
    assert ledger.search_sources('p', 'Новое')['items']


def test_task_detail_contains_assignment_and_submissions(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.assign('p', 'executor', 's', 'поручение', 'критерий', 'a', task='1')
    ledger.submit('p', '1', 'результат', '', [], 'b')
    detail = ledger.get_detail('p', 'task:1')
    assert detail['assignments'][0]['brief'] == 'поручение'
    assert detail['submissions'][0]['summary'] == 'результат'


def test_registration_can_be_retried_without_changing_existing_data(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.register_step('p', 's', 'Шаг')
    with pytest.raises(ValueError):
        ledger.register_step('p', 's', 'Другой шаг')


def test_existing_source_can_be_linked_by_id(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.link_source('p', 'project:p', 'doc', 'Материал', 'url', 'https://example.com', 'a', 'первое', 'a')
    ledger.link_source('p', 'project:p', 'doc', '', '', '', 'b', 'второе', 'b')
    assert len(ledger.list_sources('p', 'project:p')['items']) == 2


def test_legacy_role_does_not_filter_shared_state(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.assign('p', 'executor', 's', 'Работа', 'Готово', 'a', task='1')
    ledger.submit('p', '1', 'Первая', '', [], 'b')
    ledger.assign('p', 'reviewer', 's', 'Проверить', 'Проверено', 'c', task='1', version=1)
    ledger.submit('p', '1', 'Вторая', '', [], 'd')
    card = ledger.get_context('p', 'reviewer')
    assert 'v2' in card and card == ledger.get_context('p')
    assert ledger.get_detail('p', 'task:1')['assignments'][-1]['version'] == 1


def test_database_connection_is_closed_after_transaction(tmp_path):
    import sqlite3
    ledger = Ledger(tmp_path / 'ledger.db')
    with ledger.connect() as db:
        db.execute('SELECT 1')
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute('SELECT 1')


def test_many_unrelated_catalog_entries_do_not_change_card(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.assign('p', 'executor', 's', 'Поручение', 'Готово', 'a', task='1')
    before = ledger.get_context('p')
    with ledger.connect() as db:
        db.executemany('INSERT INTO sources(project,id,title,kind,location) VALUES(?,?,?,?,?)', [('p', f'doc{i}', f'Источник {i}', 'file', f'path{i}') for i in range(1000)])
        db.executemany('INSERT INTO links(project,target,source,locator,purpose) VALUES(?,?,?,?,?)', [('p', 'project:p', f'doc{i}', '', 'посторонний материал') for i in range(1000)])
        db.execute('INSERT INTO source_index SELECT l.project,l.id,s.title,l.locator,s.description,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source')
    def fail_open(*args, **kwargs):
        raise AssertionError('Карточка не должна открывать документы')
    monkeypatch.setattr('builtins.open', fail_open)
    assert ledger.get_context('p') == before


def test_search_returns_short_excerpt_for_long_purpose(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.link_source('p', 'project:p', 'doc', 'Документ', 'url', 'https://example.com', 'раздел', 'ключ ' + 'текст ' * 1000, 'a')
    item = ledger.search_sources('p', 'ключ')['items'][0]
    assert len(item['purpose']) <= 240


def test_context_preserves_latest_description_and_historical_checks(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    for role in ('executor', 'reviewer'):
        ledger.assign('p', role, 's', f'Поручение {role}' + 'а' * 500, 'Критерий' + 'б' * 300, role, task='1')
    ledger.submit('p', '1', 'Результат' + 'в' * 500, '', [], 'submit')
    ledger.review('p', '1', 1, 'принято', 'Вывод ревьюера' + 'г' * 300, [], 'review')
    for i in range(3):
        ledger.set_note('p', str(i), 'Открытая ветка', 'д' * 500, 'open', f'note{i}')
    card = ledger.get_context('p')
    assert 'а' * 500 in card
    assert 'Поручение reviewer' in card
    assert card.count('Задача 1') == 1
    assert 'Вывод ревьюера' in card and 'Проверка результата v1' in card


def test_search_ranking_is_not_affected_by_another_project(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    for project in ('a', 'b'):
        ledger.register_project(project, str(tmp_path / project), 'plan.md')
    ledger.link_source('a', 'project:a', 'x', 'red blue blue blue', 'url', 'x', '', '', '1')
    ledger.link_source('a', 'project:a', 'y', 'red red red blue', 'url', 'y', '', '', '2')
    before = [x['source'] for x in ledger.search_sources('a', 'red blue')['items']]
    with ledger.connect() as db:
        db.executemany('INSERT INTO sources(project,id,title,kind,location) VALUES(?,?,?,?,?)', [('b', str(i), 'blue', 'url', 'url') for i in range(1000)])
        db.executemany('INSERT INTO links(project,target,source,locator,purpose) VALUES(?,?,?,?,?)', [('b', 'project:b', str(i), '', '') for i in range(1000)])
        db.execute('INSERT INTO source_index SELECT l.project,l.id,s.title,l.locator,s.description,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=?', ('b',))
    after = [x['source'] for x in ledger.search_sources('a', 'red blue')['items']]
    assert before == after


def test_context_includes_all_notes_and_tasks_with_same_legacy_role(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    for i in range(5):
        ledger.assign('p', 'executor', 's', f'Описание {i}', 'Готово', f'task-{i}', task=str(i))
        ledger.set_note('p', str(i), f'Вопрос {i}', 'Ограничение целиком ' * 100, 'open', f'note-{i}')
        ledger.set_note('p', f'info-{i}', f'Решение {i}', 'Подтверждено', 'info', f'info-{i}')
    card = ledger.get_context('p')
    for i in range(5):
        assert f'Задача {i}' in card and f'Вопрос {i}' in card and f'Решение {i}' in card
    assert 'Ограничение целиком ' * 100 in card


def test_markdown_detail_is_complete_and_supports_explicit_paging(tmp_path):
    body = 'Строка с данными и ограничениями\n' * 500
    (tmp_path / 'report.md').write_text('# Отчёт\n## Данные\n' + body + '## Далее\nСоседний раздел\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    link = ledger.link_source('p', 'project:p', 'doc', 'Отчёт', 'md', 'report.md', 'Данные', 'данные', 'link')
    ref = f"link:{link['link']}"
    detail = ledger.get_detail('p', ref)
    assert detail['content'] == body and detail['next_cursor'] is None
    text = ''
    cursor = 0
    while True:
        page = ledger.get_detail('p', ref, cursor, limit=500)
        text += page['content']
        if page['next_cursor'] is None:
            break
        cursor = page['next_cursor']
    assert text == body
