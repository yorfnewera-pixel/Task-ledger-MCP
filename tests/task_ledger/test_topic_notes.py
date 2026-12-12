import asyncio
import json
import os
import sys

import pytest
from mcp import Client, StdioServerParameters

from task_ledger.ledger import Ledger
from task_ledger.migrate_topic_documents import migrate


def test_topic_entry_notes_and_plan_revision(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.save_topic('p', 'a', 'Тема А', 'Описание')
    ledger.save_topic('p', 'b', 'Тема Б', 'Описание')
    ledger.set_note('p', 'old', 'Старое', 'Старый текст', 'open', 'old', topic='a')
    ledger.set_note('p', 'required', 'Поручение', 'Условие приёмки', 'open', 'new', topic='a', required=True)
    ledger.set_note('p', 'other', 'Другая тема', 'Секретный архив', 'open', 'other', topic='b', required=True)
    assert ledger.set_note('p', 'old', 'Старое', 'Старый текст', 'open', 'old', topic='a')['note'] == 'old'
    plan = ledger.read_topic_plan('p', 'a')
    assert {n['id'] for n in plan['open_notes']} == {'old', 'required'}
    assert [n['body'] for n in plan['required_notes']] == ['Условие приёмки']
    assert 'Старый текст' not in str(plan) and 'Секретный архив' not in str(plan)
    assert ledger.get_note('p', 'old')['body'] == 'Старый текст'
    ledger.set_note('p', 'required', 'Поручение', 'Условие приёмки', 'closed', 'close')
    closed = ledger.read_topic_plan('p', 'a')
    assert closed['revision'] == plan['revision']
    assert closed['required_notes'] == []
    assert ledger.get_note('p', 'required')['required'] == 1
    assert {n['id'] for n in ledger.list_notes('p', 'a')} == {'old', 'required'}
    before = plan['content']
    ledger.edit_topic_plan('p', 'a', plan['path'], plan['revision'], before, before + '\nИзменение')
    with pytest.raises(ValueError):
        ledger.edit_topic_plan('p', 'a', plan['path'], plan['revision'], before, 'Устаревшая правка')


def test_document_migration_does_not_partially_import(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    (tmp_path / 'a.md').write_text('Первый план', encoding='utf-8')
    (tmp_path / 'b.md').write_text('Второй план', encoding='utf-8')
    ledger.save_topic('p', 'a', 'Тема А', 'Описание', 'a.md')
    ledger.save_topic('p', 'b', 'Тема Б', 'Описание', 'b.md')
    with ledger.connect() as db:
        db.execute("DELETE FROM topic_documents WHERE project='p'")
        db.executemany("INSERT OR REPLACE INTO topic_plans VALUES('p',?,?)", [('a', 'a.md'), ('b', 'b.md')])
    (tmp_path / 'b.md').unlink()
    result = migrate(tmp_path / 'ledger.db', 'p')
    assert all(item['status'] == 'skipped' for item in result['items'])
    assert ledger.read_topic_document('p', 'a', 'plan') is None


def test_fresh_mcp_topic_entry(tmp_path):
    path = tmp_path / 'ledger.db'
    ledger = Ledger(path)
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.save_topic('p', 'a', 'Тема', 'Описание')
    ledger.set_note('p', 'task', 'Приёмка', 'Остановиться при расхождении', 'open', 'r', topic='a', required=True)

    async def run():
        env = dict(os.environ, TASK_LEDGER_DB=str(path), PYTHONPATH=os.path.abspath('src'))
        params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
        async with Client(params) as client:
            result = await client.call_tool('read_topic_plan', {'project': 'p', 'topic': 'a'})
            assert not result.is_error
            payload = json.loads(result.content[0].text)
            assert payload['required_notes'][0]['body'] == 'Остановиться при расхождении'
            result = await client.call_tool('get_note', {'project': 'p', 'note': 'task'})
            assert not result.is_error and 'Остановиться при расхождении' in result.content[0].text
            result = await client.call_tool('list_notes', {'project': 'p', 'topic': 'a'})
            assert not result.is_error and 'task' in result.content[0].text
    asyncio.run(run())
