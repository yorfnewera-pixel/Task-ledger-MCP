import asyncio
import json
import os
import sys

from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult, TextContent
import pytest

from task_ledger.ledger import Ledger


def result_text(result: CallToolResult) -> str:
    assert not result.is_error
    content, = result.content
    assert isinstance(content, TextContent)
    return content.text


@pytest.mark.parametrize('shared_database', [False, True])
def test_research_resumes_after_stdio_restart(tmp_path, shared_database):
    async def run():
        root = tmp_path / 'project'
        root.mkdir()
        env = dict(os.environ, TASK_LEDGER_REGISTRY=str(tmp_path / 'registry.sqlite3'),
                   PYTHONPATH=os.path.abspath('src'))
        env.pop('TASK_LEDGER_DB', None)
        if shared_database:
            env['TASK_LEDGER_DB'] = str(tmp_path / 'shared.sqlite3')
        params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
        scope = {'project': 'p', 'topic': 'final'}
        formula = r'$p=2\Phi(0.5/(288\sigma))-1$'

        async def call(client, tool, **args):
            return json.loads(result_text(await client.call_tool(tool, {**scope, **args})))

        async with Client(params, mode='legacy') as client:
            result_text(await client.call_tool('register_project', {'project': 'p', 'root': str(root), 'plan': 'plan.md'}))
            result_text(await client.call_tool('save_topic', {
                **scope, 'title': 'Final', 'description': 'Изменится ли выплата?', 'mode': 'research'}))
            for entry, kind, body in (
                ('width', 'hypothesis', f'Гипотеза о монотонности. {formula}'),
                ('recommendation', 'idea', 'Пример. Увеличить ширину.'),
                ('payout', 'question', 'Как ширина влияет на выплату?'),
                ('independent', 'conclusion', 'Независимый вывод.'),
                ('check', 'counterexample', '120–122, центр 121, D=288. σ=0,05 → 0,10. 0,800597 → 0,756577 нат.'),
            ):
                await call(client, 'save_research_entry', entry=entry, kind=kind, title=entry, summary=entry,
                           body=body, request_id=entry)
            await call(client, 'link_research_entries', source='recommendation', source_version=1,
                       target='width', target_version=1, relation='depends_on', request_id='dependency')
            for variant, basis in [('a', 'recommendation'), ('b', 'independent')]:
                await call(client, 'save_research_synthesis', variant=variant, title='Пример',
                           limitations='Эффект на выплату неизвестен', request_id=f'synthesis-{variant}',
                           questions=[{'entry': 'payout', 'version': 1}],
                           sections=[{'id': 'width', 'title': 'Ширина', 'body': 'Пример концепции.',
                                      'foundations': [{'entry': basis, 'version': 1}]}])
            await call(client, 'link_research_entries', source='check', source_version=1, target='width',
                       target_version=1, relation='contradicts', request_id='counterexample')

        async with Client(params, mode='legacy') as client:
            context = await call(client, 'get_research_context')
            assert context['questions']['items'][0]['entry'] == 'payout'
            section, = [item for item in context['reviews']['items'] if item['kind'] == 'section']
            assert section['variant'] == 'a' and section['section'] == 'width'
            assert section['path'] == [{'entry': 'recommendation', 'version': 1}, {'entry': 'width', 'version': 1}]
            basis = await call(client, 'read_research_entry', **section['path'][-1])
            assert formula in basis['content']
            counterexample = await call(client, 'read_research_entry', **section['cause'])
            assert '0,800597 → 0,756577' in counterexample['content']
            await call(client, 'save_research_synthesis', variant='a', title='Уточнение', base_version=1,
                       limitations='Требуется проверка выплаты', request_id='revision',
                       sections=[{'id': 'width', 'title': 'Ширина', 'body': 'Проверять исполнительную энтропию.'}],
                       decisions=[{'section': 'width', 'event': section['event'], 'decision': 'clarify',
                                   'explanation': 'Условия контрпримера исключают общий вывод.'}])
            old = await call(client, 'read_research_synthesis', variant='a', version=1, section='width')
            assert old['foundations']['items'][0]['entry'] == 'recommendation'
            assert old['content'] == 'Пример концепции.'
    asyncio.run(run())


def test_task_without_step_over_stdio(tmp_path):
    async def run():
        root = tmp_path / 'project'
        root.mkdir()
        env = dict(os.environ, TASK_LEDGER_REGISTRY=str(tmp_path / 'registry.sqlite3'), PYTHONPATH=os.path.abspath('src'))
        env.pop('TASK_LEDGER_DB', None)
        params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
        async with Client(params, mode='legacy') as client:
            await client.call_tool('register_project', {'project': 'p', 'root': str(root), 'plan': 'plan.md'})
            await client.call_tool('save_topic', {'project': 'p', 'topic': 't', 'title': 'Тема', 'description': 'План'})
            args = {'project': 'p', 'topic': 't', 'task': 'one', 'brief': 'Работа', 'criterion': 'Готово', 'request_id': 'task-one'}
            first = result_text(await client.call_tool('set_task', args))
            assert result_text(await client.call_tool('set_task', args)) == first
            invalid = await client.call_tool('set_task', {**args, 'task': 'two', 'request_id': 'bad', 'step': 'название'})
            assert invalid.is_error
            assert 'не зарегистрирован' in invalid.content[0].text
            cards = await client.call_tool('list_topic_tasks', {'project': 'p', 'topic': 't'})
            assert json.loads(result_text(cards))['total'] == 1
            result_text(await client.call_tool('submit', {'project': 'p', 'task': 'one', 'summary': 'Готово', 'limitations': '', 'evidence': [], 'request_id': 'result'}))
            card = json.loads(result_text(await client.call_tool('get_task_card', {'project': 'p', 'topic': 't', 'task': 'one'})))
            assert card['task'] == 'task:one'
    asyncio.run(run())


def test_stdio_round_trip(tmp_path):
    async def run():
        root = tmp_path / 'проект с пробелами'
        root.mkdir()
        db_path = root / '.task_ledger' / 'ledger.sqlite3'
        env = dict(os.environ, TASK_LEDGER_REGISTRY=str(tmp_path / 'registry.sqlite3'), PYTHONPATH=os.path.abspath('src'))
        env.pop('TASK_LEDGER_DB', None)
        params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
        async with Client(params, mode='legacy') as client:
            instructions = client.session.instructions
            assert instructions and 'list_topics' in instructions
            assert 'только для поиска и чтения' in instructions
            assert 'Тема поиска и тема отдельной записи не становятся темой чата' in instructions
            assert 'уточни её перед записью' in instructions
            assert 'контракт' in instructions and 'import_topic_document' in instructions
            assert 'list_topic_tasks' in instructions and 'get_task_card' in instructions
            assert 'list_sources' in instructions and 'project:<ID>' in instructions
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert 'set_task' in names and 'assign' not in names and 'review' not in names
            result = await client.call_tool('register_project', {'project': 'test', 'root': str(root), 'plan': 'plan.md'})
            assert not result.is_error
            result = await client.call_tool('get_context', {'project': 'test'})
            assert result_text(result).splitlines()[0] == f'Каталог проекта: {root}'
            assert {'save_topic', 'set_material_topic', 'link_topic', 'set_project_plan', 'use_folder_name'} <= names
            result = await client.call_tool('save_topic', {'project': 'test', 'topic': 'code', 'title': 'Код', 'description': 'Поиск по коду'})
            assert not result.is_error
            (root / 'план.txt').write_text('План исследования', encoding='utf-8')
            assert {'get_topic_plan', 'set_topic_plan'} <= names
            scope = {'project': 'test', 'topic': 'code'}
            page = json.loads(result_text(await client.call_tool('read_topic_plan', scope)))
            result = await client.call_tool('import_topic_document', dict(scope, kind='plan', content='План исследования', revision=page['revision']))
            assert not result.is_error
            result = await client.call_tool('get_topic_plan', scope)
            assert json.loads(result_text(result)).startswith('document:')
            contract = '.task_ledger/themes/code/technical_contract.md'
            assert not (root / contract).exists()
            (root / contract).parent.mkdir(parents=True)
            contract_text = 'Общий формат таблиц\n' + 'условие\n' * 2000 + 'конец контракта'
            (root / contract).write_bytes(contract_text.encode('utf-8'))
            binding = dict(project='test', source='contract', title='Контракт', location=contract,
                           kind='markdown', locator='', purpose='Требования к формату', request_id='contract')
            assert (await client.call_tool('link_source', dict(binding, target='topic:missing'))).is_error
            result_text(await client.call_tool('link_source', dict(binding, target='topic:code')))
            result_text(await client.call_tool('import_topic_document', dict(scope, kind='contract', content=contract_text)))
            contract_result = json.loads(result_text(await client.call_tool('read_topic_document', dict(scope, kind='contract'))))
            assert contract_result['content'] == contract_text
            sources = await client.call_tool('list_sources', {'project': 'test', 'target': 'topic:code'})
            assert json.loads(result_text(sources))['items'][0]['location'] == contract
            material = await client.call_tool('read_material', dict(project='test', path=contract, start_line=1))
            assert 'Общий формат таблиц' in result_text(material) and 'конец контракта' in result_text(material)
            page = json.loads(result_text(await client.call_tool('read_topic_plan', scope)))
            patch = dict(scope, path=page['path'], revision=page['revision'], before=page['content'],
                         after=page['content'] + '\nТекущий шаг — замер. При недостаточном выигрыше выбрать резерв.')
            result_text(await client.call_tool('edit_topic_plan', patch))
            assert (await client.call_tool('edit_topic_plan', patch)).is_error
            assert 'выбрать резерв' in json.loads(result_text(await client.call_tool('read_topic_plan', scope)))['content']
            result = await client.call_tool('search_materials', {'project': 'test', 'query': 'План исследования'})
            assert not result.is_error and 'document:' in result_text(result)
            result = await client.call_tool('set_material_topic', {'project': 'test', 'topic': 'code'})
            assert not result.is_error
            result = await client.call_tool('set_project_plan', {'project': 'test', 'plan': 'new-plan.md'})
            assert not result.is_error
            result = await client.call_tool('save_topic', {'project': 'test', 'topic': 'related', 'title': 'Связанная', 'description': 'Связанные результаты'})
            assert not result.is_error
            await client.call_tool('register_step', {'project': 'test', 'step': 's', 'title': 'шаг'})
            child = await client.call_tool('register_step', {'project': 'test', 'step': 'nested', 'title': 'подпункт', 'anchor': 'раздел', 'parent_step': 's', 'plan_path': 'подплан.md', 'item_text': 'Нужный пункт'})
            assert not child.is_error
            await client.call_tool('set_task', {'project': 'test', 'step': 's', 'brief': 'сделать', 'criterion': 'готово', 'request_id': 'a', 'task': '1', 'topic': 'code'})
            result = await client.call_tool('submit', {'project': 'test', 'task': '1', 'summary': 'готово' * 2000, 'limitations': '', 'evidence': [], 'request_id': 'b'})
            assert not result.is_error
            result = await client.call_tool('link_topic', {'project': 'test', 'topic': 'missing', 'kind': 'submission', 'record': '1', 'version': 1})
            assert result.is_error
            result = await client.call_tool('link_topic', {'project': 'test', 'topic': 'related', 'kind': 'submission', 'record': '1', 'version': 1, 'explanation': 'Уточняет результат'})
            assert not result.is_error
            result = await client.call_tool('link_source', {'project': 'test', 'target': 'task:1', 'source': 'paper', 'title': 'Статья', 'kind': 'url', 'location': 'https://example.com/paper', 'locator': '', 'purpose': 'Источник', 'request_id': 'paper-1'})
            assert not result.is_error
            result = await client.call_tool('use_folder_name', {'project': 'test'})
            assert not result.is_error
        async with Client(params) as client:
            for args in ({'project': 'test'}, {'project': 'test', 'topic': 'code'}):
                result = await client.call_tool('get_context', args)
                assert result.structured_content is None
                context = result_text(result)
                assert context.splitlines()[0] == f'Каталог проекта: {root}'
                assert 'v1' in context
                assert 'готово' * 2000 in context
            result = await client.call_tool('get_detail', {'project': 'test', 'ref': 'task:1'})
            full = json.loads(result_text(result))
            assert full['next_cursor'] is None
            assert json.loads(full['fragment'])['submissions'][0]['summary'] == 'готово' * 2000
            result = await client.call_tool('get_detail', {'project': 'test', 'ref': 'task:1', 'limit': 500})
            record = ''
            while True:
                page = json.loads(result_text(result))
                record += page['fragment']
                if page['next_cursor'] is None:
                    break
                result = await client.call_tool('get_detail', {'project': 'test', 'ref': 'task:1', 'cursor': page['next_cursor'], 'limit': 500})
                assert not result.is_error
            assert json.loads(record)['submissions'][0]['summary'] == 'готово' * 2000
    asyncio.run(run())


def test_materials_stdio_search_and_read(tmp_path):
    db_path = tmp_path / 'ledger.sqlite3'
    root = tmp_path / 'проект с пробелами'
    root.mkdir()
    sibling = tmp_path / 'other'
    sibling.mkdir()
    (sibling / 'plan.md').write_text('Сигнал другого проекта', encoding='utf-8')
    (root / 'unregistered.md').write_text('Сигнал без регистрации', encoding='utf-8')
    (root / '01-план.md').write_text('# Сигнал главного плана\n', encoding='utf-8')
    (root / '02-подплан.md').write_text('# Сигнал подплана\n', encoding='utf-8')
    (root / '03-статья.tex').write_text('Сигнал статьи из другой темы\n', encoding='utf-8')
    (root / 'article.pdf').write_bytes(b'%PDF-1.7\nASCII probe\n')
    ledger = Ledger(db_path)
    ledger.register_project('demo-project', str(root), '01-план.md')
    ledger.register_project('other', str(sibling), 'plan.md')
    ledger.register_step('demo-project', 'b', 'Подплан', plan_path='02-подплан.md')
    ledger.save_topic('demo-project', 'reference', 'Справка', 'Материалы')
    ledger.save_topic('demo-project', 'implementation', 'Обучение', 'Задачи')
    ledger.set_material_topic('demo-project', 'reference')

    def register(source, location, kind='file'):
        ledger.link_source('demo-project', 'project:demo-project', source, source, kind, location, '§1', 'Материал', source)

    register('paper', '03-статья.tex')
    register('duplicate', './03-статья.tex')
    register('missing', 'missing.md')
    register('outside', '../other/plan.md')
    register('pdf', 'article.pdf', 'pdf')
    register('url', 'https://example.com/paper', 'url')

    async def run():
        env = dict(os.environ, TASK_LEDGER_DB=str(db_path), PYTHONPATH=os.path.abspath('src'))
        params = StdioServerParameters(command=sys.executable, args=['-m', 'task_ledger.server'], env=env)
        async with Client(params) as client:
            topic = await client.call_tool('get_context', {'project': 'demo-project', 'topic': 'implementation'})
            assert 'implementation' in result_text(topic)
            search_args = {'project': 'demo-project', 'query': 'сИгНаЛ'}
            first = json.loads(result_text(await client.call_tool('search_materials', search_args)))
            assert [item['path'] for item in first['items']] == ['01-план.md', '02-подплан.md', '03-статья.tex']
            assert first['next_cursor'] is None
            assert {item['path'] for item in first['unavailable']} == {
                'missing.md', '../other/plan.md', 'article.pdf', 'https://example.com/paper',
            }
            (root / '04-новый.md').write_text('Сигнал нового источника\n', encoding='utf-8')
            register('new', '04-новый.md')
            (root / '03-статья.tex').write_text('обновлённый текст\n', encoding='utf-8')
            fresh = json.loads(result_text(await client.call_tool('search_materials', search_args)))
            assert [item['path'] for item in fresh['items']] == ['01-план.md', '02-подплан.md', '04-новый.md']
            for path in ('unregistered.md', '../other/plan.md', 'article.pdf'):
                result = await client.call_tool('read_material', {'project': 'demo-project', 'path': path, 'start_line': 1})
                assert result.is_error

            lines = ['x' * 1024 + '\n'] * 1024
            lines.extend(['x' * (65536 - 3) + 'МаРкЕр' + 'x' * 65536 + '\n'] + ['маркер\n'] * 5)
            with (root / 'big.md').open('w', encoding='utf-8') as file:
                file.writelines(lines)
            assert (root / 'big.md').stat().st_size > 1_000_000
            register('big', 'big.md')
            query = {'project': 'demo-project', 'query': 'маркер'}
            page = json.loads(result_text(await client.call_tool('search_materials', query)))
            assert [item['line'] for item in page['items']] == list(range(1025, 1030))
            assert 'маркер' in page['items'][0]['excerpt'].lower()
            assert len(page['items'][0]['excerpt']) <= 240
            next_page = json.loads(result_text(await client.call_tool('search_materials', {**query, 'cursor': page['next_cursor']})))
            assert [item['line'] for item in next_page['items']] == [1030]
            assert next_page['next_cursor'] is None
            read_args = {'project': 'demo-project', 'path': 'big.md', 'start_line': 1025, 'line_count': 2}
            chunk = json.loads(result_text(await client.call_tool('read_material', read_args)))
            assert [item['line'] for item in chunk['items']] == [1025, 1026]
            assert chunk['items'][0]['truncated']
            assert chunk['items'][1]['text'] == 'маркер'
            assert len(chunk['items'][0]['text']) <= 400
            assert chunk['next_line'] == 1027
            assert chunk['items'][0]['next_offset'] == 400

            full_lines = ['строка'] * 56 + ['ю' * 131075, '', 'конец']
            (root / '04-новый.md').write_bytes('\r\n'.join(full_lines).encode('utf-8-sig'))
            full_args = {**read_args, 'path': '04-новый.md', 'start_line': 1}
            for count in (58, None):
                result = await client.call_tool('read_material', {**full_args, 'line_count': count, 'start_offset': 0})
                answer = json.loads(result_text(result))
                assert [item['text'] for item in answer['items']] == full_lines[:count]
                assert not any(item['truncated'] for item in answer['items'])
                assert answer['next_cursor'] == ({'start_line': 59, 'start_offset': 0} if count else None)
            entire = await client.call_tool('read_material', {**full_args, 'line_count': None})
            assert [item['text'] for item in json.loads(result_text(entire))['items']] == full_lines
            for count in (0, -1):
                invalid = await client.call_tool('read_material', {**full_args, 'line_count': count})
                assert invalid.is_error

            async def read_to_end(cursor):
                reconstructed = {}
                while cursor is not None:
                    args = {**read_args, 'line_count': 50, **cursor}
                    answer = json.loads(result_text(await client.call_tool('read_material', args)))
                    for item in answer['items']:
                        reconstructed[item['line']] = reconstructed.get(item['line'], '') + item['text']
                    cursor = answer['next_cursor']
                return list(reconstructed.values())

            tail = await read_to_end({'start_line': 1025, 'start_offset': chunk['items'][0]['next_offset']})
            tail[0] = chunk['items'][0]['text'] + tail[0]
            assert tail == [line.rstrip('\n') for line in lines[1024:]]
            boundary_lines = ['Ж🙂' * 10000, '', 'я' * 65536, 'конец']
            (root / 'big.md').write_bytes('\r\n'.join(boundary_lines).encode('utf-8-sig'))
            assert await read_to_end({'start_line': 1, 'start_offset': 0}) == boundary_lines
            invalid = await client.call_tool('read_material', {**read_args, 'start_line': 2, 'start_offset': 1})
            assert invalid.is_error

    asyncio.run(run())
