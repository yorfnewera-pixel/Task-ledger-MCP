import pytest

from task_ledger.ledger import Ledger
from task_ledger.dashboard import make_handler
from task_ledger import server
from task_ledger.migrate_topic_documents import migrate
import json
import asyncio
import os
import sys
from pathlib import Path
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen
from mcp import Client, StdioServerParameters


def test_context_and_plan_share_document_after_legacy_edit(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    fresh = ledger.read_topic_plan('p', 't')
    assert fresh['path'] == ledger.get_topic_plan('p', 't')
    assert fresh['path'] in ledger.get_context('p', topic='t')
    old_file = tmp_path / 'old.md'
    old_file.write_bytes(b'\xef\xbb\xbfFirst\r\nSecond\r\n')
    original = old_file.read_bytes()
    with ledger.connect() as db:
        db.execute("DELETE FROM topic_documents WHERE project='p' AND topic='t'")
        db.execute("INSERT INTO topic_plans VALUES('p','t','old.md')")
    old = ledger.read_topic_plan('p', 't')
    assert old['path'] in ledger.get_context('p', topic='t')
    old_file.unlink()
    with pytest.raises(ValueError, match='Не удалось перенести'):
        ledger.edit_topic_plan('p', 't', old['path'], old['revision'], 'First', 'Changed')
    old_file.write_bytes(original)
    with pytest.raises(ValueError):
        ledger.edit_topic_plan('p', 't', old['path'], 'stale', 'First', 'Changed')
    assert old_file.read_bytes() == original
    ledger.edit_topic_plan('p', 't', old['path'], old['revision'], 'First', 'Changed')
    current = ledger.read_topic_plan('p', 't')
    assert current['path'] == ledger.get_topic_plan('p', 't')
    assert current['path'] in ledger.get_context('p', topic='t')
    assert old_file.read_bytes() == original
    old_file.unlink()
    assert 'Changed' in ledger.read_topic_plan('p', 't')['content']
    assert migrate(tmp_path / 'ledger.sqlite3', 'p')['items'][0]['status'] == 'preserved'


def test_contract_exact_name_and_conflict(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    (tmp_path / 'old_technical_contract.md').write_text('Старый отчёт', encoding='utf-8')
    ledger.link_source('p', 'topic:t', 'old', 'Отчёт', 'markdown', 'old_technical_contract.md', '', '', 'old')
    migrate(tmp_path / 'ledger.sqlite3', 'p')
    assert ledger.read_topic_document('p', 't', 'contract') is None
    (tmp_path / 'technical_contract.md').write_text('Действующий контракт', encoding='utf-8')
    ledger.link_source('p', 'topic:t', 'new', 'Контракт', 'markdown', 'technical_contract.md', '', '', 'new')
    migrate(tmp_path / 'ledger.sqlite3', 'p')
    assert ledger.read_topic_document('p', 't', 'contract')['content'] == 'Действующий контракт'
    assert (tmp_path / 'old_technical_contract.md').read_text(encoding='utf-8') == 'Старый отчёт'
    (tmp_path / 'other').mkdir()
    (tmp_path / 'other' / 'technical_contract.md').write_text('Другой', encoding='utf-8')
    ledger.link_source('p', 'topic:t', 'other', 'Контракт', 'markdown', 'other/technical_contract.md', '', '', 'other')
    with pytest.raises(ValueError, match='несколько контрактов'):
        ledger.read_topic_document('p', 't', 'contract')
    with pytest.raises(ValueError, match='несколько контрактов'):
        ledger.document_materials('p')
    from task_ledger.archive_scan import scan
    with pytest.raises(ValueError, match='несколько контрактов'):
        scan(tmp_path / 'ledger.sqlite3', 'p', 't', 'контракт')
    assert any(x['status'] == 'skipped' for x in migrate(tmp_path / 'ledger.sqlite3', 'p')['items'])


def test_plan_transition_preserves_route(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    original = ledger.read_topic_plan('p', 't')
    content = ('Цель\n1. Готово: основание — проверка.\n'
               '2. Текущий шаг: реализация.\n3. Будущий этап: проверка.\n')
    ledger.import_topic_document('p', 't', 'plan', content, original['revision'])
    plan = ledger.read_topic_plan('p', 't')
    ledger.edit_topic_plan('p', 't', plan['path'], plan['revision'],
                           '2. Текущий шаг: реализация.\n3. Будущий этап: проверка.',
                           '2. Завершено: реализация.\n3. Текущий шаг: проверка.')
    result = ledger.read_topic_plan('p', 't')['content']
    assert '1. Готово: основание — проверка.' in result
    assert '2. Завершено: реализация.' in result
    assert '3. Текущий шаг: проверка.' in result
    assert result.count('Текущий шаг') == 1


def test_topic_document_revision_and_persistence(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    original = ledger.import_topic_document('p', 't', 'contract', 'Текст\r\nконец')
    assert ledger.import_topic_document('p', 't', 'contract', original['content']) == original
    with pytest.raises(ValueError, match='ревизию'):
        ledger.import_topic_document('p', 't', 'contract', 'Другая версия')
    updated = ledger.import_topic_document('p', 't', 'contract', 'Новая версия', original['revision'])
    assert updated['id'] == original['id']
    with pytest.raises(ValueError, match='ревизию'):
        ledger.import_topic_document('p', 't', 'contract', 'Устаревшая правка', original['revision'])
    assert Ledger(tmp_path / 'ledger.sqlite3').read_topic_document('p', 't', 'contract') == updated
    with pytest.raises(ValueError):
        ledger.import_topic_document('p', 't', 'unknown', 'Текст')
    with pytest.raises(ValueError):
        ledger.import_topic_document('p', 'missing', 'plan', 'Текст')


def test_panel_import_and_plan_revision(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    (tmp_path / 'old.md').write_text('Старый план', encoding='utf-8')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    with ledger.connect() as db:
        db.execute("DELETE FROM topic_documents WHERE project='p' AND topic='t'")
        db.execute("INSERT INTO topic_plans VALUES('p','t','old.md')")
    old = ledger.read_topic_plan('p', 't')
    source = tmp_path / old['path']
    original = source.read_bytes()
    http = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(ledger))
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{http.server_port}'
    boundary = 'ledger-test-boundary'
    pieces = []
    for key, value in dict(project='p', topic='t', kind='plan', revision=old['revision']).items():
        pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    text = 'Начало\n' + 'строка\n' * 2000 + 'конец'
    pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="plan.md"\r\nContent-Type: text/markdown\r\n\r\n'.encode() + text.encode() + b'\r\n')
    pieces.append(f'--{boundary}--\r\n'.encode())
    try:
        request = Request(base + '/topic-document', data=b''.join(pieces), headers={
            'Origin': base, 'Content-Type': f'multipart/form-data; boundary={boundary}'})
        with urlopen(request) as response:
            assert response.status == 200
        current = ledger.read_topic_plan('p', 't')
        assert current['content'] == text
        assert current['path'].startswith('document:')
        assert source.read_bytes() == original
        ledger.edit_topic_plan('p', 't', current['path'], current['revision'], 'конец', 'новый конец')
        with pytest.raises(ValueError):
            ledger.edit_topic_plan('p', 't', current['path'], current['revision'], 'конец', 'ошибка')
        with urlopen(base + '/topic-plan?project=p&topic=t') as response:
            assert 'новый конец' in response.read().decode()
        monkeypatch.setattr(server, 'ledger', lambda project: ledger)
        found = json.loads(server.search_materials('p', 'новый конец'))
        assert found['items'][0]['path'] == current['path']
        material = json.loads(server.read_material('p', old['path']))
        assert material['path'] == current['path']
        assert material['items'][-1]['text'] == 'новый конец'
        assert Ledger(tmp_path / 'ledger.sqlite3').read_topic_plan('p', 't')['content'].endswith('новый конец')
    finally:
        http.shutdown()
        http.server_close()
        thread.join()


def test_migration_backup_and_repeated_run_preserves_edits(tmp_path):
    path = tmp_path / 'ledger.sqlite3'
    ledger = Ledger(path)
    ledger.register_project('p', str(tmp_path), 'plan.md')
    (tmp_path / 'old.md').write_text('Старый план', encoding='utf-8')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    with ledger.connect() as db:
        db.execute("DELETE FROM topic_documents WHERE project='p' AND topic='t'")
        db.execute("INSERT INTO topic_plans VALUES('p','t','old.md')")
    old = ledger.read_topic_plan('p', 't')
    source = tmp_path / old['path']
    original = source.read_bytes()
    result = migrate(path, 'p')
    assert Path(result['backup']).is_file()
    assert result['items'][0]['status'] == 'imported'
    doc = ledger.read_topic_document('p', 't', 'plan')
    updated = ledger.import_topic_document('p', 't', 'plan', 'Изменённый план', doc['revision'])
    repeated = migrate(path, 'p')
    assert repeated['items'][0]['status'] == 'preserved'
    assert ledger.read_topic_document('p', 't', 'plan') == updated
    assert source.read_bytes() == original


def test_migrated_contract_links_work_without_source_file(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    path = 'technical_contract.md'
    (tmp_path / path).write_text('# Требования\nПолный текст контракта\n', encoding='utf-8')
    ledger.link_source('p', 'topic:t', 'contract', 'Контракт', 'markdown', path,
                       'Требования', 'Контракт темы', 'request')
    migrate(tmp_path / 'ledger.sqlite3', 'p')
    monkeypatch.setattr(server, 'ledger', lambda project: ledger)
    from task_ledger import projection
    monkeypatch.setattr(projection, '_within_root', lambda *args: (_ for _ in ()).throw(OSError('Недоступен')))
    assert ledger.read_topic_document('p', 't', 'contract')['content'].splitlines()[-1] == 'Полный текст контракта'
    assert json.loads(server.read_material('p', path))['items'][1]['text'] == 'Полный текст контракта'
    link = ledger.list_sources('p', 'topic:t')['items'][0]['id']
    assert ledger.get_detail('p', f'link:{link}')['content'].strip() == 'Полный текст контракта'


def test_full_cross_interface_restart(tmp_path, monkeypatch):
    db_path = tmp_path / 'ledger.sqlite3'
    ledger = Ledger(db_path)
    ledger.register_project('p', str(tmp_path), 'project.md')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    plan = 'План\n' + 'Строка плана\n' * 2000 + 'КОНЕЦ ПЛАНА'
    contract = 'Контракт\n' + 'Требование\n' * 2000 + 'КОНЕЦ КОНТРАКТА'
    plan_file, contract_file = tmp_path / 'plan.md', tmp_path / 'contract.md'
    plan_file.write_bytes(plan.encode())
    contract_file.write_bytes(contract.encode())
    original_plan, original_contract = plan_file.read_bytes(), contract_file.read_bytes()
    initial = ledger.read_topic_plan('p', 't')
    http = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(ledger))
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{http.server_port}'
    boundary = 'ledger-cross-check'
    body = []
    for key, value in dict(project='p', topic='t', kind='plan', revision=initial['revision']).items():
        body.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    body.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="plan.md"\r\n\r\n'.encode() + original_plan + b'\r\n')
    body.append(f'--{boundary}--\r\n'.encode())
    env = dict(os.environ, TASK_LEDGER_DB=str(db_path), PYTHONPATH=os.path.abspath('src'))

    async def run_mcp():
        params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
        async with Client(params) as client:
            imported = await client.call_tool('import_topic_document', dict(project='p', topic='t', kind='contract', content=contract))
            assert not imported.is_error
        code = ("from task_ledger import projection; "
                "projection._within_root=lambda *a: (_ for _ in ()).throw(OSError('недоступен')); "
                "from task_ledger.server import main; main()")
        restarted = StdioServerParameters(command=sys.executable, args=['-c', code], env=env)
        async with Client(restarted) as client:
            page = await client.call_tool('read_topic_plan', dict(project='p', topic='t'))
            doc = await client.call_tool('read_topic_document', dict(project='p', topic='t', kind='contract'))
            assert not page.is_error and not doc.is_error
            page_data = json.loads(page.content[0].text)
            assert page_data['content'] == plan
            assert json.loads(doc.content[0].text)['content'] == contract
            edit = dict(project='p', topic='t', path=page_data['path'], revision=page_data['revision'],
                        before='КОНЕЦ ПЛАНА', after='ИЗМЕНЁННЫЙ КОНЕЦ')
            assert not (await client.call_tool('edit_topic_plan', edit)).is_error
            assert (await client.call_tool('edit_topic_plan', edit)).is_error

    try:
        request = Request(base + '/topic-document', data=b''.join(body), headers={
            'Origin': base, 'Content-Type': f'multipart/form-data; boundary={boundary}'})
        with urlopen(request) as response:
            assert response.status == 200
        asyncio.run(run_mcp())
        from task_ledger import projection
        monkeypatch.setattr(projection, '_within_root', lambda *args: (_ for _ in ()).throw(OSError('недоступен')))
        with urlopen(base + '/topic-plan?project=p&topic=t') as response:
            assert 'ИЗМЕНЁННЫЙ КОНЕЦ' in response.read().decode()
        with urlopen(base + '/topic-document?project=p&topic=t&kind=contract') as response:
            assert 'КОНЕЦ КОНТРАКТА' in response.read().decode()
        assert plan_file.read_bytes() == original_plan and contract_file.read_bytes() == original_contract
    finally:
        http.shutdown()
        http.server_close()
        thread.join()


def test_long_record_full_and_explicit_ranges(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    ledger.register_project('p', str(tmp_path), 'project.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.save_topic('p', 't', 'Тема', 'Описание')
    ledger.assign('p', '', 's', 'Задача', 'Готово', 'assign', task='one', topic='t')
    long_text = 'а' * 70000 + 'ЗАВЕРШЕНИЕ'
    ledger.submit('p', 'one', long_text, '', [], 'submit')
    (tmp_path / 'long.txt').write_bytes(long_text.encode())
    ledger.link_source('p', 'topic:t', 'long', 'Материал', 'text', 'long.txt', '', 'Проверка', 'source')
    monkeypatch.setattr(server, 'ledger', lambda project: ledger)
    card = ledger.get_task_card('p', 'one')
    assert card['content'].endswith('Ограничения: ')
    assert 'ЗАВЕРШЕНИЕ' in card['content']
    assert ledger.get_task_card('p', 'one', cursor=11, limit=20)['content'] == card['content'][11:31]
    detail = json.loads(server.get_detail('p', 'task:one'))
    assert 'ЗАВЕРШЕНИЕ' in detail['fragment']
    part = json.loads(server.get_detail('p', 'task:one', cursor=7, limit=20))
    assert part['fragment'] == detail['fragment'][7:27]
    material = json.loads(server.read_material('p', 'long.txt'))
    assert material['items'][0]['text'] == long_text
    part = json.loads(server.read_material('p', 'long.txt', start_line=1, line_count=1, start_offset=69995))
    assert part['items'][0]['text'] == long_text[69995:]


def test_context_route_and_bidirectional_result_links(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.sqlite3')
    ledger.register_project('p', str(tmp_path), 'project.md')
    ledger.register_step('p', 's', 'Шаг')
    ledger.save_topic('p', 't', 'Тема', 'Цель')
    ledger.import_topic_document('p', 't', 'contract', 'Обязательный контракт')
    (tmp_path / 'report.txt').write_text('ДОПОЛНИТЕЛЬНЫЙ ОТЧЁТ', encoding='utf-8')
    ledger.link_source('p', 'topic:t', 'report', 'Отчёт', 'text', 'report.txt', '', 'Дополнительно', 'source')
    initial = ledger.read_topic_plan('p', 't')
    assert initial['content'].count('Текущий шаг') == 1
    assert all(title in initial['content'] for title in ('## Цель', '## Прочитать обязательно', '## План работы', '## По необходимости'))
    assert 'ДОПОЛНИТЕЛЬНЫЙ ОТЧЁТ' not in initial['content']
    assert ledger.read_topic_document('p', 't', 'contract')['content'] == 'Обязательный контракт'
    ledger.assign('p', '', 's', 'Основание', 'Готово', 'assign', task='x', topic='t')
    ledger.submit('p', 'x', 'Прежний вывод', 'Старое условие', [], 'first')
    ledger.submit('p', 'x', 'Уточнённый вывод', 'Условие осталось', [], 'second')
    ledger.link_results('p', 'x', 1, 'x', 2, 'Изменён вывод; условие осталось', 'link')
    old = ledger.get_task_card('p', 'x', version=1)['content']
    new = ledger.get_task_card('p', 'x', version=2)['content']
    assert 'версия 2' in old and 'условие осталось' in old
    assert 'версия 1' in new and 'условие осталось' in new
