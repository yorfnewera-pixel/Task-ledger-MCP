import sqlite3

import pytest

from task_ledger.archive_project_plan import archive_plan
from task_ledger.dashboard import render_project, submit_form
from task_ledger.ledger import Ledger


def test_archive_keeps_topic_plan_and_source(tmp_path):
    plan = tmp_path / 'old.md'
    plan.write_text('# Прежний план', encoding='utf-8')
    db_path = tmp_path / 'ledger.sqlite3'
    ledger = Ledger(db_path)
    ledger.register_project('p', str(tmp_path), plan.name)
    ledger.register_project('p', str(tmp_path))
    with pytest.raises(ValueError, match='зарегистрирован'):
        ledger.register_project('p', str(tmp_path), 'other.md')
    ledger.save_topic('p', 'one', 'Первая тема', 'Описание')
    ledger.save_topic('p', 'two', 'Вторая тема', 'Описание')
    before = [ledger.read_topic_plan('p', topic) for topic in ('one', 'two')]
    assert archive_plan(db_path, 'p', plan.name)['status'] == 'ready'
    with pytest.raises(ValueError):
        archive_plan(db_path, 'p', 'other.md', apply=True)
    with ledger.connect() as db:
        db.execute("""CREATE TRIGGER refuse_detach BEFORE UPDATE OF plan ON projects
                   BEGIN SELECT RAISE(ABORT, 'Проверка отката'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        archive_plan(db_path, 'p', plan.name, apply=True)
    assert not ledger.search_sources('p', 'Архив')['items']
    assert archive_plan(db_path, 'p', plan.name)['status'] == 'ready'
    with ledger.connect() as db:
        db.execute('DROP TRIGGER refuse_detach')
    for _ in range(2):
        assert archive_plan(db_path, 'p', plan.name, apply=True)['status'] == 'archived'
    other_plan = tmp_path / 'other.md'
    other_plan.write_text('# Другой план', encoding='utf-8')
    with pytest.raises(ValueError, match='архивная ссылка не найдена'):
        archive_plan(db_path, 'p', other_plan.name, apply=True)
    assert [ledger.read_topic_plan('p', topic) for topic in ('one', 'two')] == before
    assert len(ledger.search_sources('p', 'Архив')['items']) == 1
    assert 'История задач' not in render_project(ledger, 'p')
    full = render_project(ledger, 'p', full=True)
    assert 'План проекта' not in full
    assert '/material?' in full and 'Прежний план проекта' in full
    assert plan.read_text(encoding='utf-8') == '# Прежний план'


@pytest.mark.parametrize(('mode', 'fallback'), [(None, False), ('research', False), ('research', True)])
def test_archive_refuses_plan_used_by_topic(tmp_path, mode, fallback):
    location = '.task_ledger/themes/old.md' if fallback else 'old.md'
    plan = tmp_path / location
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text('# Общий и тематический план', encoding='utf-8')
    db_path = tmp_path / 'ledger.sqlite3'
    ledger = Ledger(db_path)
    ledger.register_project('p', str(tmp_path), location)
    ledger.save_topic('p', 'one', 'Тема', 'Описание', mode=mode)
    with ledger.connect() as db:
        db.execute("DELETE FROM topic_documents WHERE project='p' AND topic='one' AND kind='plan'")
        if fallback:
            db.execute("INSERT INTO material_topics VALUES ('p', 'one')")
        else:
            db.execute("INSERT INTO topic_plans VALUES ('p', 'one', './old.md')")
    with pytest.raises(ValueError, match='используется как рабочий план темы one'):
        archive_plan(db_path, 'p', location, apply=True)
    assert not ledger.search_sources('p', 'Архив')['items']
    with ledger.connect() as db:
        assert db.execute("SELECT plan FROM projects WHERE id='p'").fetchone()[0] == location


def test_registration_and_topic_creation_without_project_plan(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    submit_form(ledger, '/project', {'project': 'p', 'root': str(tmp_path)})
    for topic, mode in [('work', ''), ('study', 'research')]:
        submit_form(ledger, '/topic', {'project': 'p', 'topic': topic, 'title': topic,
                                      'description': 'Описание', 'mode': mode})
    assert [row['mode'] for row in ledger.list_topics('p')] == ['regular', 'research']
    assert 'шаг: не указан' not in ledger.get_context('p')
