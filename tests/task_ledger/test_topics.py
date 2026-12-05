import asyncio
import os
import re
import sqlite3
import sys
from html import unescape
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest
from mcp import Client, StdioServerParameters

from task_ledger.dashboard import make_handler, render_project
from task_ledger.ledger import Ledger
from task_ledger.projection import configure_projection, reconcile


def test_topics_versions_atomicity_and_old_requests(tmp_path):
    path = tmp_path / 'old.db'
    ledger = Ledger(path)
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.set_current_step('p', 's', 'начало', 'step')
    ledger.assign('p', '', 's', 'старое', 'готово', 'old-task', 'old')
    ledger.submit('p', 'old', 'старый результат', '', ['old.md'], 'old-submit')
    ledger.set_note('p', 'scale', 'Масштаб', 'Открытый вопрос', 'open', 'old-note')
    with ledger.connect() as db:
        for table in ('submission_topics', 'note_topics', 'task_topics', 'topics'):
            db.execute(f'DROP TABLE {table}')
    ledger = Ledger(path)
    ledger.save_topic('p', 'buckets', 'Бакеты', 'Таблицы')
    ledger.save_topic('p', 'cfr', 'CFR', 'Обучение')
    assert ledger.submit('p', 'old', 'старый результат', '', ['old.md'], 'old-submit')['version'] == 1
    ledger.link_topic('p', 'cfr', 'submission', 'old', 1)
    ledger.link_topic('p', 'cfr', 'note', 'scale')
    ledger.assign('p', '', 's', 'формат', 'готово', 'a', 't', topic='cfr')
    ledger.submit('p', 't', 'формат', 'предел', ['proof.md'], 'b', affected_topics={'buckets': 'Изменены таблицы'})
    ledger.submit('p', 't', 'тренер', '', [], 'c')
    cfr = ledger.get_context('p', topic='cfr')
    buckets = ledger.get_context('p', topic='buckets')
    assert all(x in cfr for x in ('старый результат', 'old.md', 'Масштаб', 'формат', 'proof.md', 'тренер'))
    assert all(x in buckets for x in ('формат', 'proof.md', 'Изменены таблицы'))
    assert 'тренер' not in buckets
    assert 'старый результат' in ledger.get_context('p')
    with pytest.raises(ValueError):
        ledger.submit('p', 't', 'не сохранять', '', [], 'bad', affected_topics={'missing': 'ошибка'})
    with ledger.connect() as db:
        assert not db.execute("SELECT 1 FROM submissions WHERE summary='не сохранять'").fetchone()
        assert not db.execute("SELECT 1 FROM operations WHERE request_id='bad'").fetchone()
        assert db.execute("SELECT current_step FROM projects WHERE id='p'").fetchone()[0] == 's'


def test_fresh_mcp_and_panel_two_topics(tmp_path):
    path = tmp_path / 'test.db'
    (tmp_path / 'proof.md').write_text('подтверждение', encoding='utf-8')
    ledger = Ledger(path)
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    http = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(ledger))
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{http.server_port}'
    try:
        for topic in ('buckets', 'cfr'):
            data = urlencode(dict(project='p', topic=topic, title=topic, description='описание')).encode()
            with urlopen(Request(base + '/topic', data=data, headers={'Origin': base})) as response:
                assert response.status == 200

        async def run():
            env = dict(os.environ, TASK_LEDGER_DB=str(path), PYTHONPATH=os.path.abspath('src'))
            params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
            async with Client(params) as first, Client(params) as second:
                assert not (await first.call_tool('set_task', dict(project='p', step='s', brief='задача', criterion='готово', request_id='a', task='t', topic='cfr'))).is_error
                result = await first.call_tool('submit', dict(project='p', task='t', summary='новый формат', limitations='предел', evidence=['proof.md'], request_id='b', affected_topics={'buckets': 'таблицы изменены'}))
                assert not result.is_error
                assert 'новый формат' in str(await second.call_tool('get_context', dict(project='p', topic='buckets')))
                assert 'новый формат' in str(await first.call_tool('get_context', dict(project='p', topic='cfr')))
                assert 'новый формат' in str(await first.call_tool('get_context', dict(project='p', topic='buckets')))
                assert 'cfr' in str(await second.call_tool('list_topics', dict(project='p')))
                assert (await first.call_tool('submit', dict(project='p', task='t', summary='ошибка', limitations='', evidence=[], request_id='bad', topic='absent'))).is_error
        asyncio.run(run())
        with urlopen(base + '/?project=p&topic=buckets') as response:
            page = response.read().decode()
        run_link = re.search(r'href="([^"]+&amp;task=t)"', page)
        assert run_link
        with urlopen(base + unescape(run_link[1])) as response:
            page = response.read().decode()
            assert 'новый формат' in page and 'таблицы изменены' in page
            assert '/evidence?project=p&amp;path=proof.md' in page
        with urlopen(base + '/evidence?project=p&path=proof.md') as response:
            assert 'подтверждение' in response.read().decode()
    finally:
        http.shutdown()
        http.server_close()
        thread.join()


def test_topic_reads_leave_markdown_and_ledger_unchanged(tmp_path):
    plan = tmp_path / 'plan.md'
    plan.write_text('# План\n\n## Шаг\nТекст\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'начало', 'step')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    ledger.save_topic('p', 'cfr', 'CFR', 'Обучение')
    before = plan.read_bytes()
    with ledger.connect() as db:
        changes = db.execute('SELECT COUNT(*) FROM operations').fetchone()[0]
    ledger.get_context('p', topic='cfr')
    ledger.get_context('p')
    render_project(ledger, 'p', 'cfr')
    assert plan.read_bytes() == before
    assert b'task-ledger:current-step' in before
    with ledger.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM operations').fetchone()[0] == changes

def test_compact_topic_tasks_and_version_cards(tmp_path):
    ledger = Ledger(tmp_path / 'compact.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    for topic in ('a', 'b', 'empty'):
        ledger.save_topic('p', topic, topic, 'description')
    ledger.assign('p', '', 's', 'длинное\n' + 'я' * 140, 'готово', 'a1', '1', topic='a')
    ledger.assign('p', '', 's', 'без результата', 'критерий', 'a2', '2', topic='a')
    ledger.submit('p', '1', 'первая', 'ограничение', ['первое', 'последнее'], 's1', affected_topics={'b': 'связано'})
    ledger.review('p', '1', 1, 'pass', 'проверено', ['проверка'], 'r1')
    ledger.submit('p', '1', 'вторая', '', [], 's2')
    empty = ledger.list_topic_tasks('p', 'empty')
    assert empty['total'] == 0
    first = ledger.list_topic_tasks('p', 'a', 0, 1)
    assert first['total'] == 2 and first['next_cursor'] == 1
    assert first['tasks'][0]['id'] == '1' and first['tasks'][0]['brief'].endswith('…')
    assert '\n' not in first['tasks'][0]['brief']
    assert ledger.list_topic_tasks('p', 'a', 1, 1)['tasks'][0]['id'] == '2'
    card = ledger.get_task_card('p', '1', topic='b')
    assert card['version'] == 1 and 'первая' in card['content'] and 'проверено' in card['content']
    assert ledger.get_task_card('p', '1')['version'] == 2
    assert ledger.get_task_card('p', '1', version=1)['version'] == 1
    assert 'Результат не зарегистрирован' in ledger.get_task_card('p', '2')['content']
    assert 'В этой теме результат не зарегистрирован' in ledger.get_task_card('p', '1', topic='empty')['content']
    with pytest.raises(ValueError, match='верси'):
        ledger.get_task_card('p', '1', version=9)
    parts, cursor = [], 0
    while cursor is not None:
        part = ledger.get_task_card('p', '1', topic='b', cursor=cursor, limit=20)
        parts.append(part['content'])
        cursor = part['next_cursor']
    assert 'последнее' in ''.join(parts)


def test_compact_public_mcp(tmp_path):
    path = tmp_path / 'public.db'
    store = Ledger(path)
    store.register_project('p', str(tmp_path), 'plan.md')
    store.register_step('p', 's', 'Шаг')
    store.save_topic('p', 'a', 'Тема', 'Описание')
    store.assign('p', '', 's', 'Задача', 'Готово', 'a1', '1', topic='a')
    store.assign('p', '', 's', 'Посторонняя', 'Готово', 'a2', '2', topic='a')
    store.save_topic('p', 'b', 'Другая тема', 'Описание')
    store.assign('p', '', 's', 'Совсем иное название', 'Готово', 'a3', '3', topic='b')
    store.submit('p', '1', 'Итог', 'Ограничение', ['x' * 200, 'последнее подтверждение'], 's1')
    store.submit('p', '3', 'Уточнение', '', [], 's3')

    async def run():
        import json
        env = dict(os.environ, TASK_LEDGER_DB=str(path), PYTHONPATH=os.path.abspath('src'))
        params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
        async with Client(params) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert {'list_topic_tasks', 'get_task_card'} <= names
            result = await client.call_tool('list_topic_tasks', {'project': 'p', 'topic': 'a', 'limit': 1})
            assert not result.is_error and 'Задача' in str(result)
            assert len(result.content) == 1 and result.structured_content is None
            page = json.loads(result.content[0].text)
            assert page['tasks'][0]['id'] == '1' and page['next_cursor'] == 1
            page2 = await client.call_tool('list_topic_tasks', {'project': 'p', 'topic': 'a', 'cursor': page['next_cursor'], 'limit': 1})
            assert json.loads(page2.content[0].text)['tasks'][0]['id'] == '2'
            args = dict(project='p', earlier_task='1', earlier_version=1, later_task='3', later_version=1, explanation='Вывод ограничен', request_id='link')
            assert not (await client.call_tool('link_results', args)).is_error
            assert not (await client.call_tool('link_results', args)).is_error
            assert not (await client.call_tool('link_results', dict(args, request_id='link-again'))).is_error
            assert (await client.call_tool('link_results', dict(args, request_id='conflict', explanation='Другое'))).is_error
            assert (await client.call_tool('link_results', dict(args, request_id='empty', explanation='  '))).is_error
            assert (await client.call_tool('link_results', dict(args, request_id='missing', later_version=9))).is_error
            assert (await client.call_tool('link_results', dict(args, request_id='self', later_task='1'))).is_error
            assert (await client.call_tool('link_results', dict(args, explanation='Другое'))).is_error
            store.submit('p', '3', 'Новый результат', '', [], 's4')
            later = await client.call_tool('get_task_card', {'project': 'p', 'task': '3', 'version': 1})
            assert 'Уточняет задачу 1, версия 1: Вывод ограничен' in json.loads(later.content[0].text)['content']
            unrelated = await client.call_tool('get_task_card', {'project': 'p', 'task': '2', 'topic': 'a'})
            assert 'Уточн' not in json.loads(unrelated.content[0].text)['content']
            pieces, cursor = [], 0
            while cursor is not None:
                result = await client.call_tool('get_task_card', {'project': 'p', 'task': '1', 'topic': 'a', 'version': 1, 'cursor': cursor, 'limit': 30})
                assert not result.is_error
                data = json.loads(result.content[0].text)
                pieces.append(data['content'])
                cursor = data['next_cursor']
            assert 'последнее подтверждение' in ''.join(pieces)
            assert 'Уточнено в задаче 3, версия 1: Вывод ограничен' in ''.join(pieces)
            with store.connect() as db:
                assert db.execute('SELECT COUNT(*) FROM result_links').fetchone()[0] == 1
            assert 'Ограничение' in str(await client.call_tool('get_context', {'project': 'p', 'topic': 'a'}))
            assert 'последнее подтверждение' in str(await client.call_tool('get_detail', {'project': 'p', 'ref': 'task:1'}))
    asyncio.run(run())
