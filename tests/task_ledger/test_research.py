import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

import pytest

from task_ledger.ledger import Ledger


@pytest.fixture
def ledger(tmp_path):
    db = Ledger(tmp_path / 'ledger.sqlite3')
    db.register_project('p', str(tmp_path), 'plan.md')
    db.save_topic('p', 't', 'Исследование', 'Цель')
    db.save_topic('p', 't', 'Исследование', 'Цель', mode='research', research_limitations='Без новых измерений')
    return db


def entry(ledger, key, kind='conclusion', **kwargs):
    return ledger.research.save_entry('p', 't', key, kind, key, 'Аннотация',
                                      r'$\sigma$ и формула', request_id=key, **kwargs)


def test_versions_and_atomic_write(ledger):
    ledger.save_topic('p', 't', 'Название', 'Цель')
    assert ledger.list_topics('p')[0]['mode'] == 'research'
    assert ledger.research.context('p', 't')['limitations'] == 'Без новых измерений'
    assert entry(ledger, 'result') == entry(ledger, 'result')
    with pytest.raises(ValueError, match='request_id'):
        entry(ledger, 'result', 'idea')
    with pytest.raises(ValueError, match='версия'):
        ledger.research.save_entry('p', 't', 'result', 'conclusion', 'Новый',
                                   'Аннотация', 'Текст', request_id='edit')
    with pytest.raises(ValueError):
        ledger.research.save_entry('p', 't', 'result', 'conclusion', 'Новый',
                                   'Аннотация', 'Текст', request_id='edit',
                                   base_version=1, decisions=[{'event': 99}])
    assert ledger.research.read_entry('p', 't', 'result')['version'] == 1
    ledger.research.save_entry('p', 't', 'result', 'conclusion', 'Новый',
                               'Аннотация', 'Текст', request_id='edit', base_version=1)
    reopened = Ledger(ledger.path)
    assert reopened.research.read_entry('p', 't', 'result', version=1)['content'] == r'$\sigma$ и формула'
    def revise(key):
        return reopened.research.save_entry('p', 't', 'result', 'conclusion', key, 'Аннотация',
                                            'Текст', request_id=key, base_version=2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        authors = [pool.submit(revise, key) for key in ('author-a', 'author-b')]
    winners = [future.result() for future in authors if future.exception() is None]
    conflicts = [future.exception() for future in authors if future.exception() is not None]
    assert [row['version'] for row in winners] == [3]
    assert len(conflicts) == 1 and 'актуальная версия — 3' in str(conflicts[0])
    with reopened.connect() as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert not db.execute('PRAGMA foreign_key_check').fetchall()


def test_counterexample_reaches_diamond_and_synthesis(ledger):
    for key in ('basis', 'left', 'right', 'advice', 'aside'):
        entry(ledger, key)
    entry(ledger, 'check', 'counterexample')
    research = ledger.research
    for source, target in [('left', 'basis'), ('right', 'basis'), ('advice', 'left'),
                           ('advice', 'right'), ('basis', 'advice')]:
        research.link_entries('p', 't', source, 1, target, 1, 'depends_on',
                              request_id=f'{source}:{target}')
    research.save_synthesis('p', 't', 'a', 'Вариант', 'Границы', [
        {'id': 'recommendation', 'title': 'Рекомендация', 'body': 'Пример',
         'foundations': [{'entry': 'advice', 'version': 1}]},
    ], request_id='synthesis')
    research.link_entries('p', 't', 'check', 1, 'basis', 1, 'contradicts',
                          request_id='contradiction')
    context = Ledger(ledger.path).research.context('p', 't')
    reviews = context['reviews']['items']
    assert {row['entry'] for row in reviews if row['kind'] == 'entry'} == {'basis', 'left', 'right', 'advice'}
    section, = [row for row in reviews if row['kind'] == 'section']
    assert section['section'] == 'recommendation'
    assert [node['entry'] for node in section['path']] == ['advice', 'left', 'basis']
    assert section['cause']['entry'] == 'check'


def test_new_foundation_version_reaches_consumer_of_previous_version(ledger):
    research = ledger.research
    for key in ('basis', 'advice', 'aside'):
        entry(ledger, key)
    research.link_entries('p', 't', 'advice', 1, 'basis', 1, 'depends_on', 'dependency')
    research.link_entries('p', 't', 'aside', 1, 'basis', 1, 'refines', 'neighbor')
    research.save_entry('p', 't', 'basis', 'conclusion', 'Уточнение', 'Границы', 'Текст', 'revision',
                        base_version=1)
    page = research.context('p', 't', limit=1)['reviews']
    row, = page['items']
    assert page['total'] == 1
    assert row['entry'] == 'advice' and row['reason'] == 'new_version'
    assert row['cause'] == {'entry': 'basis', 'version': 2}
    assert row['path'][-1] == {'entry': 'basis', 'version': 1}


def test_open_legacy_database_twice(tmp_path):
    path = tmp_path / 'legacy.sqlite3'
    old = Ledger(path)
    old.register_project('p', str(tmp_path), 'plan.md')
    old.save_topic('p', 't', 'Исследование', 'Цель')
    old.assign('p', '', None, 'Поручение', 'Условие', 'task', task='task', topic='t')
    old.set_note('p', 'note', 'Заметка', 'Основание', 'open', 'note', topic='t', required=True)
    old.import_topic_document('p', 't', 'contract', '# Контракт')
    old.link_source('p', 'topic:t', 'source', 'Источник', 'web', 'https://example.org/', '§ 1', 'Данные', 'source')
    before = (old.read_topic_plan('p', 't'), old.read_topic_document('p', 't', 'contract'),
              old.get_note('p', 'note'), old.list_topic_tasks('p', 't'), old.list_sources('p', 'topic:t'))
    with sqlite3.connect(path) as db:
        # Убираем новые пустые таблицы, чтобы открыть старую схему с заполненными данными.
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'research_*'").fetchall()
        for (table,) in tables:
            db.execute(f'DROP TABLE "{table}"')

    for _ in range(2):
        current = Ledger(path)
        assert current.list_topics('p')[0]['mode'] == 'regular'
        assert before == (current.read_topic_plan('p', 't'), current.read_topic_document('p', 't', 'contract'),
                          current.get_note('p', 'note'), current.list_topic_tasks('p', 't'),
                          current.list_sources('p', 'topic:t'))
        with current.connect() as db:
            assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
            assert not db.execute('PRAGMA foreign_key_check').fetchall()

    current.save_topic('p', 't', 'Исследование', 'Цель', mode='research')
    assert current.research.context('p', 't')['required_notes']['items'][0]['id'] == 'note'
    assert before == (current.read_topic_plan('p', 't'), current.read_topic_document('p', 't', 'contract'),
                      current.get_note('p', 'note'), current.list_topic_tasks('p', 't'),
                      current.list_sources('p', 'topic:t'))


def test_scopes_sources_and_partial_synthesis(ledger, tmp_path):
    research = ledger.research
    own = entry(ledger, 'own')
    another = tmp_path / 'another'
    another.mkdir()
    ledger.register_project('q', str(another), 'plan.md')
    ledger.save_topic('q', 't', 'Тема другого проекта', 'Цель', mode='research')
    ledger.save_topic('p', 'u', 'Другая тема', 'Цель', mode='research')
    research.save_entry('q', 't', 'elsewhere', 'idea', 'Другая запись', 'Тезис', 'Текст', 'other-project')
    research.save_entry('p', 'u', 'elsewhere', 'idea', 'Другая тема', 'Тезис', 'Текст', 'other-topic')
    for version, target in [(1, 'elsewhere'), (2, 'own')]:
        with pytest.raises(ValueError, match='не найдена'):
            research.link_entries('p', 't', 'own', 1, target, version, 'depends_on', f'bad-{version}')
    sections = [
        {'id': 'complete', 'title': 'Раздел', 'body': 'Текст', 'foundations': [own]},
        {'id': 'invalid', 'title': 'Раздел', 'body': 'Текст', 'foundations': [{'entry': 'elsewhere', 'version': 1}]},
    ]
    with pytest.raises(ValueError):
        research.save_synthesis('p', 't', 'a', 'Синтез', '', sections, 'synthesis')
    assert research.context('p', 't')['syntheses']['total'] == 0
    research.save_synthesis('p', 't', 'a', 'Синтез', '', sections[:1], 'synthesis')
    ledger.link_source('p', own['source_target'], 'article', 'Статья', 'web', 'https://example.org/',
                       '§ 2', 'Исходная формула', 'source')
    assert ledger.list_sources('p', own['source_target'])['items'][0]['locator'] == '§ 2'
    with pytest.raises(ValueError):
        ledger.list_sources('p', 'research:t:own:99')
    with ledger.connect() as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO research_foundations VALUES('p','t','a',1,'complete','elsewhere',1)""")


def test_decision_is_per_objection_and_correction_preserves_history(ledger):
    research = ledger.research
    for key in ('basis', 'check-a', 'check-b'):
        entry(ledger, key)
    for key in ('check-a', 'check-b'):
        research.link_entries('p', 't', key, 1, 'basis', 1, 'contradicts', request_id=f'link-{key}')
    first, second = research.context('p', 't')['reviews']['items']
    research.save_synthesis('p', 't', 'a', 'Синтез', '', [
        {'id': 's', 'title': 'Раздел', 'body': 'Текст', 'foundations': [{'entry': 'basis', 'version': 1}]},
    ], 'synthesis')
    sections = [{'id': 's', 'title': 'Раздел', 'body': 'Уточнение',
                 'foundations': [{'entry': 'basis', 'version': 1}]}]
    research.save_synthesis('p', 't', 'a', 'Синтез', '', sections, 'edit', base_version=1,
                            decisions=[{'section': 's', 'event': first['event'], 'decision': 'retain',
                                        'explanation': 'Уточнены условия.'}])
    research.link_entries('p', 't', 'check-a', 1, 'basis', 1, 'contradicts', request_id='fix',
                          explanation='Уточнён раздел источника', replaces=first['link'])
    research.link_entries('p', 't', 'check-a', 1, 'basis', 1, 'contradicts', request_id='repeat')
    result = research.read_synthesis('p', 't', 'a', section='s')
    assert [row['event'] for row in result['reviews']['items']] == [second['event']]
    assert result['decisions']['items'][0]['event'] == first['event']
    graph = research.graph('p', 't', 'basis', history=True)
    assert [row['replaced'] for row in graph['items']] == [1, 0, 0]


def test_entry_revision_keeps_the_other_objection_open(ledger):
    research = ledger.research
    for key in ('basis', 'evidence', 'first', 'second'):
        entry(ledger, key)
    research.link_entries('p', 't', 'basis', 1, 'evidence', 1, 'depends_on', 'dependency')
    for key in ('first', 'second'):
        research.link_entries('p', 't', key, 1, 'basis', 1, 'contradicts', f'link-{key}')
    first, second = research.context('p', 't')['reviews']['items']
    research.save_entry('p', 't', 'basis', 'conclusion', 'Уточнение', 'Ограничение', 'Текст', 'revision',
                        base_version=1, decisions=[{'event': first['event'], 'decision': 'clarify',
                                                     'explanation': 'Уточнён случай из первого примера.'}])
    remaining = research.context('p', 't')['reviews']['items']
    assert [(row['event'], row['version']) for row in remaining] == [(second['event'], 2)]
    current = research.graph('p', 't', 'basis', direction='outgoing')
    assert [row['target'] for row in current['items']] == ['evidence']


def test_restored_foundation_requires_review_for_new_version(ledger):
    research = ledger.research
    for key in ('basis', 'check', 'advice'):
        entry(ledger, key)
    research.link_entries('p', 't', 'advice', 1, 'basis', 1, 'depends_on', 'dependency')
    research.link_entries('p', 't', 'check', 1, 'basis', 1, 'contradicts', 'objection')
    advice, = [row for row in research.context('p', 't')['reviews']['items'] if row['entry'] == 'advice']
    research.save_entry('p', 't', 'advice', 'conclusion', 'Снятый вывод', 'Ограничение', 'Текст',
                        'withdraw', base_version=1, foundations=[],
                        decisions=[{'event': advice['event'], 'decision': 'withdraw',
                                    'explanation': 'Убрано оспоренное основание.'}])
    research.save_entry('p', 't', 'advice', 'conclusion', 'Новый вывод', 'Условия', 'Текст',
                        'restore', base_version=2, foundations=[{'entry': 'basis', 'version': 1}])
    reopened, = [row for row in research.context('p', 't')['reviews']['items'] if row['entry'] == 'advice']
    assert (reopened['event'], reopened['version']) == (advice['event'], 3)
    historical = research.read_entry('p', 't', 'advice', version=2)['decisions']['items'][0]
    assert historical['cause'] == 'check' and historical['cause_version'] == 1
    assert historical['target'] == 'basis' and historical['target_version'] == 1


def test_unresolved_objection_follows_new_foundation_version(ledger):
    research = ledger.research
    for key in ('basis', 'advice', 'first', 'second'):
        entry(ledger, key)
    research.link_entries('p', 't', 'advice', 1, 'basis', 1, 'depends_on', 'original')
    for key in ('first', 'second'):
        research.link_entries('p', 't', key, 1, 'basis', 1, 'contradicts', f'link-{key}')
    first, second = [row for row in research.context('p', 't')['reviews']['items'] if row['entry'] == 'basis']
    research.save_entry('p', 't', 'basis', 'conclusion', 'Уточнение', 'Границы', 'Текст', 'basis2',
                        base_version=1, decisions=[{'event': first['event'], 'decision': 'clarify',
                                                     'explanation': 'Устранено первое возражение.'}])
    research.save_entry('p', 't', 'advice', 'conclusion', 'Рекомендация', 'Границы', 'Текст', 'advice2',
                        base_version=1, foundations=[{'entry': 'basis', 'version': 2}])
    research.save_synthesis('p', 't', 's', 'Синтез', '', [
        {'id': 'section', 'title': 'Раздел', 'body': 'Текст', 'foundations': [{'entry': 'advice', 'version': 2}]},
    ], 'synthesis')
    reviews = research.context('p', 't')['reviews']['items']
    assert {row['event'] for row in reviews} == {second['event']}
    section, = [row for row in reviews if row['kind'] == 'section']
    assert section['path'] == [{'entry': 'advice', 'version': 2}, {'entry': 'basis', 'version': 2},
                               {'entry': 'basis', 'version': 1}]
    assert {row['entry'] for row in reviews if row['kind'] == 'entry'} == {'advice', 'basis'}


def test_synthesis_carries_decisions_only_for_unchanged_sections(ledger):
    research = ledger.research
    entry(ledger, 'basis')
    entry(ledger, 'check', 'counterexample')
    research.link_entries('p', 't', 'check', 1, 'basis', 1, 'contradicts', 'objection')
    event = research.context('p', 't')['reviews']['items'][0]['event']
    subject = {'id': 'subject', 'title': 'Раздел', 'body': 'Текст', 'foundations': [{'entry': 'basis', 'version': 1}]}
    another = {'id': 'another', 'title': 'Другая часть', 'body': 'Другой материал'}
    research.save_synthesis('p', 't', 's', 'Синтез', '', [subject, another], 's1')
    research.save_synthesis('p', 't', 's', 'Синтез', '', [subject, another], 's2', base_version=1,
                            decisions=[{'section': 'subject', 'event': event, 'decision': 'retain',
                                        'explanation': 'Контрпример вне области применения.'}])
    research.save_synthesis('p', 't', 's', 'Синтез', '', [{**another, 'body': 'Новая часть'}, subject],
                            's3', base_version=2)
    current = research.read_synthesis('p', 't', 's', section='subject')
    assert current['reviews']['total'] == 0
    assert current['decisions']['items'][0]['cause'] == 'check'
    assert current['decisions']['items'][0]['reviewed_version'] == 1
    research.save_synthesis('p', 't', 's', 'Синтез', '', [another, {**subject, 'body': 'Другой вывод'}],
                            's4', base_version=3)
    assert research.read_synthesis('p', 't', 's', section='subject')['reviews']['total'] == 1


def test_synthesis_pins_transitive_foundations(ledger):
    research = ledger.research
    for key in ('a', 'b', 'advice', 'intermediate'):
        entry(ledger, key)
    old = research.link_entries('p', 't', 'intermediate', 1, 'a', 1, 'depends_on', 'old')
    with pytest.raises(ValueError, match='новую версию'):
        research.link_entries('p', 't', 'intermediate', 1, 'b', 1, 'depends_on', 'replace', replaces=old['link'])
    research.link_entries('p', 't', 'advice', 1, 'intermediate', 1, 'depends_on', 'indirect')
    research.save_synthesis('p', 't', 's', 'Синтез', '', [
        {'id': 'section', 'title': 'Раздел', 'body': 'Текст', 'foundations': [{'entry': 'advice', 'version': 1}]},
    ], 'synthesis')
    with pytest.raises(ValueError, match='новую версию'):
        research.link_entries('p', 't', 'intermediate', 1, 'b', 1, 'depends_on', 'replace', replaces=old['link'])
    with pytest.raises(ValueError, match='новую версию'):
        research.link_entries('p', 't', 'intermediate', 1, 'b', 1, 'depends_on', 'append')
    research.save_entry('p', 't', 'intermediate', 'conclusion', 'Исправление', 'Границы', 'Текст', 'revision',
                        base_version=1, foundations=[{'entry': 'b', 'version': 1}])
    reopened = Ledger(ledger.path).research
    assert [row['entry'] for row in reopened.read_entry('p', 't', 'intermediate', version=1)['foundations']['items']] == ['a']
    assert [row['entry'] for row in reopened.read_entry('p', 't', 'intermediate')['foundations']['items']] == ['b']
    graph = reopened.graph('p', 't', 'advice', version=1, direction='outgoing', depth=2)
    assert [row['target'] for row in graph['items']] == ['intermediate', 'a']


@pytest.mark.parametrize(('objection_count', 'changed'), [(2, 'body'), (3, 'conditions'), (3, 'foundations')])
def test_entry_keeps_sequential_decisions_after_reopening(ledger, objection_count, changed):
    research = ledger.research
    for key in ('basis-a', 'basis-b'):
        entry(ledger, key)
    foundations = [{'entry': key, 'version': 1} for key in ('basis-a', 'basis-b')]
    content = {'title': 'Гипотеза', 'summary': 'Тезис', 'body': 'Исходный вывод.',
               'conditions': 'Условия применимости'}
    research.save_entry('p', 't', 'claim', 'hypothesis', **content,
                        foundations=foundations, request_id='claim-1')
    for index in range(objection_count):
        key = f'check-{index}'
        entry(ledger, key, 'counterexample')
        research.link_entries('p', 't', key, 1, 'claim', 1, 'contradicts', f'objection-{index}')

    def update_consumers(research, version):
        base = version - 1 or None
        research.save_entry('p', 't', 'advice', 'idea', 'Рекомендация', 'Аннотация', 'Текст',
                            f'advice-{version}', base_version=base,
                            foundations=[{'entry': 'claim', 'version': version}])
        research.save_synthesis('p', 't', 's', 'Синтез', '', [
            {'id': 'recommendation', 'title': 'Раздел', 'body': 'Текст',
             'foundations': [{'entry': 'advice', 'version': version}]},
        ], f'synthesis-{version}', base_version=base)

    def check_open(research, expected):
        reviews = research.context('p', 't')['reviews']['items']
        for field, key in [('entry', 'claim'), ('entry', 'advice'), ('section', 'recommendation')]:
            assert {row['cause']['entry'] for row in reviews
                    if row.get(field) == key and row['reason'] == 'contradicts'} == expected

    update_consumers(research, 1)
    events = {row['cause']['entry']: row['event'] for row in research.context('p', 't')['reviews']['items']
              if row.get('entry') == 'claim'}
    pending = set(events)
    check_open(research, pending)
    for version, cause in enumerate(events, 1):
        research.save_entry('p', 't', 'claim', 'hypothesis', **content, request_id=f'claim-{version + 1}',
                            base_version=version, foundations=foundations[::-1] if version % 2 == 0 else None,
                            decisions=[{'event': events[cause], 'decision': 'retain',
                                        'explanation': f'Рассмотрено {cause}.'}])
        update_consumers(research, version + 1)
        research = Ledger(ledger.path).research
        pending.remove(cause)
        check_open(research, pending)

    decisions = research.read_entry('p', 't', 'claim')['decisions']['items']
    assert {row['cause']: row['reviewed_version'] for row in decisions} == {
        cause: version for version, cause in enumerate(events, 1)
    }
    if changed == 'foundations':
        research.save_entry('p', 't', 'basis-a', 'conclusion', 'Уточнённое основание', 'Аннотация',
                            'Текст', 'basis-a-2', base_version=1)
        content['foundations'] = [{'entry': 'basis-a', 'version': 2}, foundations[1]]
    else:
        content[changed] = 'Содержательная правка.'
    research.save_entry('p', 't', 'claim', 'hypothesis', **content,
                        request_id='substantive-change', base_version=objection_count + 1)
    update_consumers(research, objection_count + 2)
    check_open(Ledger(ledger.path).research, set(events))


def test_reviewed_entry_requires_new_version_for_extra_foundation(ledger):
    research = ledger.research
    entry(ledger, 'claim', 'hypothesis')
    entry(ledger, 'check', 'counterexample')
    entry(ledger, 'proof', 'proof')
    research.link_entries('p', 't', 'check', 1, 'claim', 1, 'contradicts', 'objection')
    event = research.context('p', 't')['reviews']['items'][0]['event']
    research.save_entry('p', 't', 'claim', 'hypothesis', 'claim', 'Аннотация', r'$\sigma$ и формула',
                        'review', base_version=1,
                        decisions=[{'event': event, 'decision': 'retain', 'explanation': 'Уточнена граница.'}])
    with pytest.raises(ValueError, match='новую версию'):
        research.link_entries('p', 't', 'claim', 2, 'proof', 1, 'depends_on', 'add-proof')


def test_scale_pages_and_text_round_trip(ledger):
    research = ledger.research
    body = 'Данные для σ: ' + r'$\sigma$ и формула' * 800 + '\r\n'
    for index in range(500):
        key = f'e{index:03}'
        research.save_entry('p', 't', key, 'idea', key, 'Аннотация', body, key)
    for index in range(1, 500):
        research.link_entries('p', 't', f'e{index:03}', 1, f'e{index - 1:03}', 1,
                              'depends_on', f'l{index}')
    start = perf_counter()
    initial = research.context('p', 't')
    initial_ms = (perf_counter() - start) * 1000
    # Имитация роста корпуса с теми же заголовками, аннотациями, версиями и индексами.
    with ledger.connect() as db:
        db.execute('UPDATE research_versions SET body=body||body||body')
    start = perf_counter()
    expanded = research.context('p', 't')
    expanded_ms = (perf_counter() - start) * 1000
    start = perf_counter()
    first_page = research.search('p', 't', 'ДАННЫЕ ДЛЯ Σ', limit=37)
    search_ms = (perf_counter() - start) * 1000
    start = perf_counter()
    graph = research.graph('p', 't', 'e000', direction='incoming', depth=499)
    graph_ms = (perf_counter() - start) * 1000
    assert graph['total'] == 499 and graph['next_cursor'] == 20
    consumers = []
    while True:
        consumers.extend(item['source'] for item in graph['items'])
        if graph['next_cursor'] is None:
            break
        graph = research.graph('p', 't', 'e000', version=1, direction='incoming',
                               depth=499, cursor=graph['next_cursor'])
    assert consumers == [f'e{index:03}' for index in range(1, 500)]
    size = len(json.dumps(initial, ensure_ascii=False).encode())
    assert expanded == initial and first_page['total'] == 500
    seen = []
    row = first_page
    while True:
        seen.extend(item['entry'] for item in row['items'])
        if row['next_cursor'] is None:
            break
        row = research.search('p', 't', 'ДАННЫЕ ДЛЯ σ', limit=37, cursor=row['next_cursor'])
    assert seen == [f'e{index:03}' for index in range(500)]
    parts = []
    row = research.read_entry('p', 't', 'e000', limit=1234)
    while True:
        parts.append(row['content'])
        if row['next_cursor'] is None:
            break
        row = research.read_entry('p', 't', 'e000', version=row['version'], cursor=row['next_cursor'], limit=1234)
    assert ''.join(parts) == body * 3
    research.link_entries('p', 't', 'e499', 1, 'e000', 1, 'contradicts', 'scale-objection')
    start = perf_counter()
    reviews = research.context('p', 't', limit=10)['reviews']
    review_ms = (perf_counter() - start) * 1000
    assert reviews['total'] == 500 and reviews['next_cursor'] == 10 and len(reviews['items']) == 10
    print(f'500 records, {len(body)} -> {len(body) * 3} chars each; context {size} bytes, '
          f'{initial_ms:.1f} -> {expanded_ms:.1f} ms; search {search_ms:.1f} ms; '
          f'graph {graph_ms:.1f} ms; 500 reviews {review_ms:.1f} ms')
