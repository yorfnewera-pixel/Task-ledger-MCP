from task_ledger.dashboard import render_project
from task_ledger.ledger import Ledger
import pytest


def test_research_panel_navigation_and_escaping(tmp_path):
    from http.server import ThreadingHTTPServer
    from threading import Thread
    from urllib.request import urlopen

    from task_ledger.dashboard import make_handler
    from task_ledger.storage import ProjectStore

    store = ProjectStore(tmp_path / 'registry.sqlite3')
    root = tmp_path / 'project'
    root.mkdir()
    store.register_project('p', str(root), 'plan.md')
    ledger = store.for_project('p')
    ledger.save_topic('p', 't', 'Исследование ширины', 'Проверить хвосты', mode='research')
    research = ledger.research
    text = '\n' + r'$\sigma$ <script>alert(1)</script>'
    basis = research.save_entry('p', 't', 'basis', 'hypothesis', 'Основание', 'Гипотеза', text, 'basis')
    research.save_entry('p', 't', 'check', 'counterexample', 'Контрпример', 'Условия', '120–122', 'check')
    research.save_synthesis('p', 't', 'v', 'Пример', 'Ограничения', [
        {'id': 'section', 'title': 'Ширина', 'body': 'Проверка', 'foundations': [basis]},
    ], 'synthesis')
    research.link_entries('p', 't', 'check', 1, 'basis', 1, 'contradicts', 'objection')
    ledger.link_source('p', basis['source_target'], 'source', 'Расчёт', 'web', 'https://example.org/',
                       '§ 2', 'Проверка', 'source')

    with ThreadingHTTPServer(('127.0.0.1', 0), make_handler(store)) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            def page(path):
                with urlopen(f'http://127.0.0.1:{server.server_port}{path}', timeout=5) as response:
                    return response.read().decode()

            assert 'Исследования' in page('/?project=p')
            root = '/research?project=p&topic=t'
            context = research.context('p', 't')
            overview = page(root)
            assert 'Проверить хвосты' in overview and 'Пересмотр' in overview
            assert context['reviews']['total'] == 2
            section = page(root + '&variant=v&version=1&section=section')
            assert 'Основание' in section and 'check' in section
            entry = page(root + '&entry=basis&version=1&back_variant=v&back_version=1&back_section=section')
            assert 'К разделу синтеза' in entry and 'contradicts' in entry and '§ 2' in entry
            assert r'$\sigma$ &lt;script&gt;' in entry and '<script>' not in entry
            assert page(root + '&entry=basis&version=1&raw=1') == text
        finally:
            server.shutdown()
            thread.join()


def test_topic_plans_and_task_sources(tmp_path):
    from task_ledger.materials import search, read

    (tmp_path / 'project.md').write_text('# Общий план', encoding='utf-8')
    (tmp_path / 'topic.txt').write_text('Содержимое плана', encoding='utf-8')
    (tmp_path / 'other.md').write_text('# Другой план', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'project.md')
    ledger.save_topic('p', 'buckets', 'Бакеты', 'Работа')
    ledger.save_topic('p', 'research', 'Исследование', 'Поиск')
    ledger.set_material_topic('p', 'buckets')
    ledger.register_step('p', 's', 'Шаг')
    ledger.assign('p', '', 's', 'Исследовать', 'Результат', 'a', task='task', topic='research')
    ledger.link_source('p', 'task:task', 'plan', 'План', 'text', 'topic.txt', '', 'Источник', 'source')
    generated = ledger.get_topic_plan('p', 'research')
    assert 'Поиск' in ledger.read_topic_plan('p', 'research')['content']
    assert generated in render_project(ledger, 'p', 'research')
    initial = ledger.read_topic_plan('p', 'research')
    ledger.import_topic_document('p', 'research', 'plan', 'Содержимое плана', initial['revision'])
    assert ledger.read_topic_plan('p', 'research')['content'] == 'Содержимое плана'
    assert 'План проекта' in render_project(ledger, 'p', 'buckets')
    assert '/material?' in render_project(ledger, 'p', 'research', task='task')
    root, paths = ledger.material_paths('p')
    assert sum(path == 'topic.txt' for path in paths) == 1
    assert search(root, paths, 'Содержимое плана', 0)['items']
    assert read(root, paths, 'topic.txt', 1, 1)
    for path in ('../outside.txt', 'missing.txt', 'ledger.db'):
        with pytest.raises(ValueError):
            ledger.set_topic_plan('p', 'research', path)
    with pytest.raises(ValueError):
        ledger.set_topic_plan('p', 'research', 'other.md')
    ledger.set_topic_plan('p', 'research', '')
    assert ledger.get_topic_plan('p', 'research') == generated
    assert (tmp_path / 'other.md').is_file()


def test_existing_topic_work_plans(tmp_path):
    store = Ledger(tmp_path / 'ledger.db')
    path = '.task_ledger/themes/Libratus_buckets/План blueprint Libratus.md'
    document = tmp_path / path
    document.parent.mkdir(parents=True)
    document.write_bytes(b'\xef\xbb\xbf' + 'Цель\r\nПроверить группу\r\n'.encode())
    store.register_project('p', str(tmp_path), path)
    with store.connect() as db:
        db.executemany('INSERT INTO topics VALUES(?,?,?,?)',
                       [('p', 'buckets', 'Бакеты', 'Таблицы'), ('p', 'cfr', 'CFR', 'Исследование')])
    store.set_material_topic('p', 'buckets')
    assert store.read_topic_plan('p', 'cfr') is None
    assert store.get_topic_plan('p', 'buckets') == path
    assert path in render_project(store, 'p', 'buckets')
    initial = store.read_topic_plan('p', 'buckets')
    store.edit_topic_plan('p', 'buckets', path, initial['revision'], 'Проверить группу',
                          'Проверить группу\nПри успехе перейти к сборке')
    assert document.read_bytes() == b'\xef\xbb\xbf' + 'Цель\r\nПроверить группу\r\n'.encode()
    assert 'При успехе перейти к сборке' in store.read_topic_plan('p', 'buckets')['content']
    new_path = store.set_topic_plan('p', 'cfr')
    assert new_path != path
    assert store.set_topic_plan('p', 'cfr') == new_path
    assert 'сборке' not in store.read_topic_plan('p', 'cfr')['content']


def test_topic_links_to_run_with_all_versions_and_their_reviews(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    (tmp_path / 'proof.md').write_text('Подтверждение', encoding='utf-8')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.save_topic('p', 'home', 'Основная тема', 'Ход работ')
    ledger.save_topic('p', 'related', 'Другая тема', 'Связанные работы')
    ledger.assign('p', '', 's', 'Описание прогона', 'Критерий прогона', 'a', task='pilot', topic='home')
    ledger.assign('p', '', 's', 'Ожидание', 'Готово', 'b', task='pending', topic='home')
    ledger.submit('p', 'pilot', 'Первый отчёт', '', [], 'v1', topic='home')
    ledger.submit('p', 'pilot', 'Исправленный отчёт', '<ограничение>', ['proof.md'],
                  'v2', topic='home', affected_topics={'related': 'Связь с темой'})
    ledger.review('p', 'pilot', 1, 'принято', 'Проверен первый отчёт', ['proof.md'], 'r')

    index = render_project(ledger, 'p', 'home')
    assert '&amp;task=pilot' in index and '&amp;task=pending' in index
    assert 'Первый отчёт' not in index
    assert 'Результата пока нет' in index
    assert render_project(ledger, 'p', 'related').count('&amp;task=pilot') == 1

    run = render_project(ledger, 'p', 'related', task='pilot')
    assert 'Описание прогона' in run and 'Критерий прогона' in run
    assert 'Связь с темой' in run and '&lt;ограничение&gt;' in run
    assert run.index('Исправленный отчёт') < run.index('Первый отчёт') < run.index('Проверен первый отчёт')
    assert run.count('href="/evidence?project=p&amp;path=proof.md"') == 2
    with pytest.raises(ValueError):
        render_project(ledger, 'p', 'related', task='pending')


def test_plan_and_sources_appear_in_assigned_topic(tmp_path):
    from task_ledger.dashboard import submit_form

    (tmp_path / 'plan.md').write_text('# План\n## Сборка\n', encoding='utf-8')
    (tmp_path / 'report.md').write_text('# Отчёт\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Сборка', 'сборка')
    ledger.set_current_step('p', 's', 'старт', 'step')
    ledger.link_source('p', 'step:s', 'r', 'Отчёт о сборке', 'markdown', 'report.md', '', 'Проверка', 'report', is_report=True)
    ledger.save_topic('p', 'buckets', 'Бакеты', 'Сборка')
    ledger.save_topic('p', 'cfr', 'Обучение CFR', 'Пилоты')
    ledger.set_note('p', 'scale', 'Длительное обучение', 'Проверить ресурсы', 'open', 'note', topic='cfr')
    submit_form(ledger, '/material-topic', {'project': 'p', 'topic': 'buckets'})

    main = render_project(ledger, 'p')
    buckets = render_project(ledger, 'p', 'buckets')
    cfr = render_project(ledger, 'p', 'cfr')
    for title in ('Где мы сейчас', 'Отчёт о сборке', '<h2>Источники</h2>'):
        assert title in buckets
        assert title not in main
        assert title not in cfr
    assert 'aria-current="step"' in buckets
    assert 'Длительное обучение' in cfr
    assert 'topic=buckets' in main and 'topic=cfr' in main


def test_plan_timeline_shows_all_headings_and_only_current_step(tmp_path):
    (tmp_path / 'plan.md').write_text('# План\n## 1. Начало\n## 2. Сборка\n## 3. Обучение\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Точный пункт', '2-сборка')
    ledger.set_current_step('p', 's', 'старт', 'one')
    page = render_project(ledger, 'p')
    assert all(title in page for title in ('1. Начало', '2. Сборка', '3. Обучение', 'Точный пункт'))
    assert page.count('aria-current="step"') == 1
    assert 'Выполнено' not in page


def test_plan_timeline_shows_missing_plan_and_escape(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'missing.md')
    ledger.register_step('p', 's', '<Текущий>', 'раздел')
    ledger.set_current_step('p', 's', 'старт', 'one')
    page = render_project(ledger, 'p')
    assert 'Не удалось прочитать план' in page
    assert '&lt;Текущий&gt;' in page
    assert 'aria-current="step"' not in page


def test_plan_timeline_does_not_guess_ambiguous_or_missing_location(tmp_path):
    (tmp_path / 'plan.md').write_text('# План\n## Один\n## Один\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Текущий', 'один')
    ledger.set_current_step('p', 's', 'старт', 'one')
    page = render_project(ledger, 'p')
    assert 'aria-current="step"' not in page
    assert 'Не удалось однозначно определить раздел' in page


def test_plan_timeline_nested_step_shows_parent_and_current(tmp_path):
    (tmp_path / 'plan.md').write_text('# План\n## Первый\n## Второй\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 'parent', 'Второй этап', 'второй')
    ledger.register_step('p', 'child', 'Вложенное дело', 'задачи', parent_step='parent', plan_path='nested.md')
    ledger.set_current_step('p', 'child', 'старт', 'one')
    page = render_project(ledger, 'p')
    assert 'Второй этап' in page and 'Вложенное дело' in page
    assert page.count('aria-current="step"') == 1


def test_plan_timeline_escapes_headings_and_ignores_code_fences(tmp_path):
    (tmp_path / 'plan.md').write_text('# План\n## <Этап>\n```markdown\n## Ложный этап\n```\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'этап')
    ledger.set_current_step('p', 's', 'старт', 'one')
    page = render_project(ledger, 'p')
    assert '&lt;Этап&gt;' in page and '<Этап>' not in page
    assert 'Ложный этап' not in page
    assert page.count('aria-current="step"') == 1


def test_plan_timeline_without_selected_step_does_not_infer_current(tmp_path):
    (tmp_path / 'plan.md').write_text('# План\n## Первый\n## Второй\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    page = render_project(ledger, 'p')
    assert 'Текущий шаг ещё не выбран' in page
    assert 'aria-current="step"' not in page


def test_plan_timeline_uses_russian_count_and_avoids_duplicate_numbers(tmp_path):
    from task_ledger.dashboard import render_project
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    plan = tmp_path / 'plan.md'
    for count, expected in ((1, '1 этап'), (2, '2 этапа'), (3, '3 этапа'), (5, '5 этапов'), (11, '11 этапов'), (21, '21 этап')):
        plan.write_text('# План\n' + ''.join(f'## {i}. Этап\n' for i in range(1, count + 1)), encoding='utf-8')
        page = render_project(ledger, 'p')
        assert f'{expected}</span>' in page
        assert '1. Этап' in page
        assert '<span class="plan-index">01</span>' not in page


def test_browser_adds_initial_material_and_sets_plan(tmp_path):
    from task_ledger.dashboard import submit_form
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'old.md')
    submit_form(ledger, '/plan', {'project': 'p', 'plan': 'новый план.md'})
    submit_form(ledger, '/source', {'project': 'p', 'title': 'Статья', 'location': 'статья.pdf', 'kind': 'pdf', 'locator': 'стр. 7', 'purpose': 'Методика', 'request_id': 'source-1'})
    assert 'новый план.md' in render_project(ledger, 'p')
    assert ledger.search_sources('p', 'Методика')['items'][0]['locator'] == 'стр. 7'


def test_form_rejects_unknown_project_and_incomplete_source(tmp_path):
    import pytest
    from task_ledger.dashboard import submit_form
    ledger = Ledger(tmp_path / 'ledger.db')
    with pytest.raises(ValueError):
        submit_form(ledger, '/plan', {'project': 'missing', 'plan': 'plan.md'})
    ledger.register_project('p', str(tmp_path), 'plan.md')
    with pytest.raises(ValueError):
        submit_form(ledger, '/source', {'project': 'p', 'title': '', 'location': 'a', 'kind': 'pdf', 'request_id': 'x'})


def test_http_form_adds_source_and_rejects_cross_origin(tmp_path):
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.error import HTTPError
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
    import pytest
    from task_ledger.dashboard import make_handler

    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(ledger))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    data = urlencode({'project': 'p', 'title': 'Статья', 'location': 'paper.pdf', 'kind': 'pdf', 'request_id': 'http-1', 'purpose': 'Методика'}).encode()
    try:
        with urlopen(base + '/?project=p') as response:
            assert 'Добавить исходный материал' in response.read().decode()
        with pytest.raises(HTTPError) as exc:
            urlopen(Request(base + '/source', data=data, headers={'Origin': 'https://example.com'}))
        assert exc.value.code == 403
        with urlopen(Request(base + '/source', data=data, headers={'Origin': base})) as response:
            assert 'Статья' in response.read().decode()
        assert ledger.search_sources('p', 'Методика')['items']
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_browser_registers_step_and_links_source_to_it(tmp_path):
    from task_ledger.dashboard import submit_form
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    submit_form(ledger, '/step', {'project': 'p', 'step': 's1', 'title': 'Подготовка', 'anchor': 'подготовка'})
    submit_form(ledger, '/source', {'project': 'p', 'title': 'Документ', 'location': 'doc.md', 'kind': 'markdown', 'target': 'step:s1', 'request_id': 'source-1'})
    assert ledger.list_sources('p', 'step:s1')['items'][0]['title'] == 'Документ'


def test_changing_plan_is_rejected_while_markdown_sync_enabled(tmp_path):
    import pytest
    from task_ledger.dashboard import submit_form
    from task_ledger.projection import configure_projection
    (tmp_path / 'old.md').write_text('## Шаг\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'old.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    configure_projection(ledger, 'p', 'summary.md')
    with pytest.raises(ValueError):
        submit_form(ledger, '/plan', {'project': 'p', 'plan': 'new.md'})


def test_dashboard_escapes_project_and_displays_task_history(tmp_path):
    ledger = Ledger(tmp_path / 'ledger.db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', '<шаг>')
    ledger.set_current_step('p', 's', 'старт', 'step')
    ledger.assign('p', 'executor', 's', '<работа>', 'готово', 'assign', task='1')
    ledger.submit('p', '1', 'результат', '', [], 'submit')
    page = render_project(ledger, 'p')
    assert '&lt;работа&gt;' in page and '<работа>' not in page
    assert 'результат' in page and 'v1' in page


def test_reports_follow_current_step_and_deduplicate(tmp_path):
    (tmp_path / 'plan.md').write_text('# План\n## Этап\n- Первый\n- Второй\n', encoding='utf-8')
    (tmp_path / 'report.md').write_text('Содержимое', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 'a', 'Первый шаг', 'этап', item_text='Первый')
    ledger.register_step('p', 'b', 'Второй шаг', 'этап', item_text='Второй')
    ledger.link_source('p', 'step:a', 'r', 'Отчёт', 'markdown', 'report.md', '', 'Проверка', 'r1', is_report=True)
    ledger.link_source('p', 'step:b', 'r', '', '', '', '', 'Результат', 'r2')
    ledger.set_current_step('p', 'a', '', 'a')
    page = render_project(ledger, 'p')
    assert '<details open><summary>Этап</summary>' in page
    assert '<li class=plan-selected>Первый</li>' in page
    assert page.count('Отчёт</a>') == 2
    assert 'step:a: Проверка; step:b: Результат' in page
    ledger.set_current_step('p', 'b', '', 'b')
    page = render_project(ledger, 'p')
    assert '<li class=plan-selected>Второй</li>' in page
    assert 'Результат</li>' in page


def test_ambiguous_item_missing_report_and_nested_plan(tmp_path):
    (tmp_path / 'plan.md').write_text('# План\n## Главный\n- Родитель\n', encoding='utf-8')
    (tmp_path / 'nested.md').write_text('# План\n## Вложенный\n- Повтор\n- Повтор\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 'a', 'Родитель', 'главный', item_text='Родитель')
    ledger.register_step('p', 'b', 'Из журнала', 'вложенный', 'a', 'nested.md', 'Повтор')
    ledger.set_current_step('p', 'b', '', 'a')
    ledger.link_source('p', 'step:b', 'r', 'Недоступен', 'markdown', 'missing.md', '', '', 'r', is_report=True)
    page = render_project(ledger, 'p')
    assert 'Родитель — вложенный план' not in page
    assert 'Из журнала — вложенный план' in page
    assert 'Не удалось однозначно определить пункт плана: Из журнала' in page
    assert 'Недоступен — missing.md' in page


def test_material_reader_restricts_project_root(tmp_path):
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.error import HTTPError
    from urllib.request import urlopen
    import pytest
    from task_ledger.dashboard import make_handler
    ledger = Ledger(tmp_path / 'db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    (tmp_path / 'ok.md').write_text('<script>текст</script>', encoding='utf-8')
    ledger.link_source('p', 'project:p', 'ok', 'Документ', 'markdown', 'ok.md', '', '', '1')
    ledger.link_source('p', 'project:p', 'bad', 'Снаружи', 'markdown', '../outside.md', '', '', '2')
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(ledger))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}/material?project=p&source='
    try:
        with urlopen(base + 'ok') as response:
            page = response.read().decode()
            assert '&lt;script&gt;текст&lt;/script&gt;' in page
        with pytest.raises(HTTPError) as exc:
            urlopen(base + 'bad')
        assert exc.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_plan_tree_preserves_multiline_item(tmp_path):
    (tmp_path / 'plan.md').write_text('# План\n## Раздел\n- Начало пункта\n  продолжение пункта.\n- Следующий\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 'a', 'Задача', 'раздел', item_text='Начало пункта')
    ledger.set_current_step('p', 'a', '', 'a')
    assert '<li class=plan-selected>Начало пункта продолжение пункта.</li>' in render_project(ledger, 'p')
