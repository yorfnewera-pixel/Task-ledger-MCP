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
