import io
import asyncio
import os
import sys
import json
import subprocess
from pathlib import Path

import pytest

from mcp import Client, StdioServerParameters

from task_ledger.archive_scan import count_stream, scan
from task_ledger.ledger import Ledger


@pytest.mark.parametrize('explicit_output', [False, True])
def test_cli_large_task_materials_are_only_in_detail_file(tmp_path, explicit_output):
    path = tmp_path / 'ledger.sqlite3'
    ledger = Ledger(path)
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    ledger.assign('p', '', 's', 'Задача', 'Готово', 'assign', task='task', topic='t')
    with ledger.connect() as db:
        for number in range(660):
            name = f'material-{number}.txt'
            if number != 659:
                (tmp_path / name).write_text('совпадение', encoding='utf-8')
            db.execute('INSERT INTO sources(project,id,title,kind,location) VALUES(?,?,?,?,?)',
                       ('p', str(number), name, 'text', name))
            db.execute('INSERT INTO links(project,target,source,locator,purpose) VALUES(?,?,?,?,?)',
                       ('p', 'task:task', str(number), '', ''))
    expected = scan(path, 'p', 't', 'совпадение')
    command = [sys.executable, '-m', 'task_ledger.archive_scan', str(path), 'p', 't', 'совпадение']
    detail_file = tmp_path / 'details.json'
    if explicit_output:
        command.extend(['--detail-output', str(detail_file)])
    env = dict(os.environ, PYTHONPATH=os.path.abspath('src'), PYTHONUTF8='1', TEMP=str(tmp_path), TMP=str(tmp_path))
    completed = subprocess.run(command, env=env, capture_output=True, text=True, encoding='utf-8', check=True)
    summary = json.loads(completed.stdout)
    detail_file = Path(summary['detail_path'])
    detail = json.loads(detail_file.read_text(encoding='utf-8'))
    assert len(completed.stdout) < 3000
    assert summary['task_materials'] == []
    assert summary['tasks_without_selected_results_count'] == 1
    assert summary['material_matches'] == 659
    assert summary['skipped_materials'] == 1
    assert detail['task_materials'] == expected['task_materials']
    assert detail['tasks_without_selected_results'] == ['task']
    assert len(detail['task_materials'][0]['materials']) == 660


def test_task_materials_without_results_and_shared_file(tmp_path):
    path = tmp_path / 'ledger.sqlite3'
    ledger = Ledger(path)
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    for task in ('one', 'two'):
        ledger.assign('p', '', 's', 'Задача', 'Готово', 'assign-' + task, task=task, topic='t')
        (tmp_path / (task + '.txt')).write_text('совпадение', encoding='utf-8')
        ledger.link_source('p', 'task:' + task, task, task, 'text', task + '.txt', '', '', 'link-' + task)
    (tmp_path / 'shared.txt').write_text('совпадение', encoding='utf-8')
    for task in ('one', 'two'):
        ledger.link_source('p', 'task:' + task, 'shared', 'Общий', 'text', 'shared.txt', '', '', 'shared-' + task)
    ledger.link_source('p', 'task:two', 'missing', 'Отсутствует', 'text', 'missing.txt', '', '', 'missing')
    ledger.submit('p', 'one', 'результат', '', [], 'submit')
    result = scan(path, 'p', 't', 'совпадение')
    assert result['material_matches'] == 3
    assert result['tasks_without_selected_results'] == ['two']
    assert result['skipped_materials'] == 1
    second = next(item for item in result['task_materials'] if item['task'] == 'two')
    assert any(item['path'] == 'missing.txt' and item['status'] == 'skipped' for item in second['materials'])


def test_stream_boundaries_and_missing_material(tmp_path):
    assert count_stream(io.StringIO('x' * 65535 + 'abcabc'), 'abc') == 2
    path = tmp_path / 'ledger.sqlite3'
    ledger = Ledger(path)
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    ledger.assign('p', '', 's', 'Задача', 'Готово', 'assign', task='task', topic='t')
    (tmp_path / 'source.txt').write_text('совпадение и совпадение', encoding='utf-8')
    ledger.submit('p', 'task', 'совпадение', '', ['source.txt', 'absent.txt'], 'submit')
    ledger.submit('p', 'task', 'уточнение', '', ['source.txt'], 'submit-2')
    ledger.link_results('p', 'task', 1, 'task', 2, 'Уточнено условие', 'link')
    result = scan(path, 'p', 't', 'совпадение')
    assert result['results'] == 2
    assert result['text_matches'] == 1
    assert result['checked_materials'] == 2
    assert result['material_matches'] == 2
    assert result['skipped_materials'] == 1
    assert result['unique_materials'] == result['checked_materials'] + result['skipped_materials']
    assert result['details'][0]['materials'][1]['reason']
    assert result['details'][0]['links'][0]['later_version'] == 2
    assert 'Уточнено' in ledger.get_task_card('p', 'task', version=1)['content']
    assert 'Уточняет' in ledger.get_task_card('p', 'task', version=2)['content']

    async def verify_mcp():
        env = dict(os.environ, TASK_LEDGER_DB=str(path), PYTHONPATH=os.path.abspath('src'))
        params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
        async with Client(params) as client:
            for version, marker in ((1, 'Уточнено'), (2, 'Уточняет')):
                response = await client.call_tool('get_task_card', dict(project='p', task='task', version=version))
                assert not response.is_error and marker in response.content[0].text

    asyncio.run(verify_mcp())
