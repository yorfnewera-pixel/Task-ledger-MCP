import pytest
from task_ledger.ledger import Ledger
from task_ledger.projection import configure_projection, reconcile


def test_reconcile_updates_marker_and_recovers_from_missing_summary(tmp_path):
    plan = tmp_path / 'plan.md'
    plan.write_text('# План\n\n## Первый\nТекст\n\n## Второй\nСохранить этот текст\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 'first', 'Первый', 'первый')
    ledger.register_step('p', 'second', 'Второй', 'второй')
    ledger.set_current_step('p', 'first', 'старт', 'one')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    ledger.set_current_step('p', 'second', 'переход', 'two')
    (tmp_path / 'summary.md').unlink()
    reconcile(ledger, 'p')
    content = plan.read_text(encoding='utf-8')
    assert content.count('task-ledger:current-step') == 2
    assert content.index('task-ledger:current-step') > content.index('## Второй')
    assert 'Сохранить этот текст' in content
    assert 'Второй' in (tmp_path / 'summary.md').read_text(encoding='utf-8')


def test_reconcile_refuses_to_overwrite_user_summary(tmp_path):
    (tmp_path / 'plan.md').write_text('## Шаг\n', encoding='utf-8')
    (tmp_path / 'summary.md').write_text('Мой документ', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'one')
    with pytest.raises(ValueError):
        configure_projection(ledger, 'p', 'summary.md')
    assert (tmp_path / 'summary.md').read_text(encoding='utf-8') == 'Мой документ'
    assert (tmp_path / 'plan.md').read_text(encoding='utf-8') == '## Шаг\n'
    ledger.set_note('p', 'n', 'Ветка', 'Проверка', 'open', 'after-failed-config')


def test_step_transition_updates_configured_projection(tmp_path):
    (tmp_path / 'plan.md').write_text('## Первый\n\n## Второй\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 'one', 'Первый', 'первый')
    ledger.register_step('p', 'two', 'Второй', 'второй')
    ledger.set_current_step('p', 'one', 'начало', 'a')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    ledger.set_current_step('p', 'two', 'переход', 'b')
    assert 'Второй' in (tmp_path / 'summary.md').read_text(encoding='utf-8')
    plan = (tmp_path / 'plan.md').read_text(encoding='utf-8')
    assert plan.index('Текущий шаг: two') > plan.index('## Второй')


def test_retry_after_failed_projection_does_not_repeat_submission(tmp_path):
    plan = tmp_path / 'plan.md'
    plan.write_text('## Шаг\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    ledger.assign('p', 'executor', 's', 'работа', 'готово', 'b', task='1')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    plan.write_text('## Другой заголовок\n', encoding='utf-8')
    with pytest.raises(RuntimeError, match='Данные сохранены'):
        ledger.submit('p', '1', 'готово', '', [], 'submission')
    plan.write_text('## Шаг\n', encoding='utf-8')
    assert ledger.submit('p', '1', 'готово', '', [], 'submission')['version'] == 1
    assert 'v1' in (tmp_path / 'summary.md').read_text(encoding='utf-8')


def test_startup_recovery_repairs_missing_display(tmp_path):
    from task_ledger.projection import recover
    (tmp_path / 'plan.md').write_text('## Шаг\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    configure_projection(ledger, 'p', 'summary.md')
    assert recover(ledger) == {}
    assert (tmp_path / 'summary.md').exists()


def test_disabled_projection_leaves_existing_files_untouched(tmp_path):
    from task_ledger.projection import disable_projection
    (tmp_path / 'plan.md').write_text('## Шаг\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    configure_projection(ledger, 'p', 'summary.md')
    disable_projection(ledger, 'p')
    ledger.set_note('p', 'n', 'Открыто', 'Текст', 'open', 'b')
    assert not (tmp_path / 'summary.md').exists()


def test_generated_summary_contains_sources_and_open_branches(tmp_path):
    (tmp_path / 'plan.md').write_text('## Шаг\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    ledger.set_note('p', 'n', 'Проверка', 'Осталось сделать', 'open', 'b')
    ledger.link_source('p', 'step:s', 'report', 'Отчёт', 'markdown', 'report.md', 'Вывод', 'Результат проверки', 'c')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    summary = (tmp_path / 'summary.md').read_text(encoding='utf-8')
    assert 'Проверка' in summary and 'Осталось сделать' in summary
    assert 'Отчёт' in summary and 'report.md' in summary and 'Результат проверки' in summary
    assert '#%D0%B2%D1%8B%D0%B2%D0%BE%D0%B4' in summary
    assert 'Основной план' in summary and 'plan.md' in summary


def test_new_link_refreshes_summary(tmp_path):
    (tmp_path / 'plan.md').write_text('## Шаг\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    ledger.link_source('p', 'project:p', 'report', 'Отчёт', 'markdown', 'report.md', '', 'Результат', 'b')
    assert 'Отчёт' in (tmp_path / 'summary.md').read_text(encoding='utf-8')


def test_summary_links_project_procedures_when_present(tmp_path):
    (tmp_path / 'plan.md').write_text('## Шаг\n', encoding='utf-8')
    (tmp_path / 'PROJECT.md').write_text('Процедуры', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    assert 'PROJECT.md' in (tmp_path / 'summary.md').read_text(encoding='utf-8')


def test_summary_keeps_all_informational_notes(tmp_path):
    (tmp_path / 'plan.md').write_text('## Шаг\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    ledger.set_note('p', 'n1', 'Цель', 'Проверить весь путь', 'info', 'b')
    ledger.set_note('p', 'n2', 'Входы', 'Проверены таблицы', 'info', 'c')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    text = (tmp_path / 'summary.md').read_text(encoding='utf-8')
    assert 'Проверить весь путь' in text and 'Проверены таблицы' in text


def test_summary_preserves_open_branch_without_card_truncation(tmp_path):
    (tmp_path / 'plan.md').write_text('## Шаг\n', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    note = 'x' * 300 + 'важное условие'
    ledger.set_note('p', 'n', 'Ветка', note, 'open', 'b')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    assert 'важное условие' in (tmp_path / 'summary.md').read_text(encoding='utf-8')


def test_heading_without_final_newline_is_preserved(tmp_path):
    (tmp_path / 'plan.md').write_text('## Шаг', encoding='utf-8')
    ledger = Ledger(tmp_path / 'db.sqlite')
    ledger.register_project('p', str(tmp_path), 'plan.md')
    ledger.register_step('p', 's', 'Шаг', 'шаг')
    ledger.set_current_step('p', 's', 'старт', 'a')
    configure_projection(ledger, 'p', 'summary.md')
    reconcile(ledger, 'p')
    assert (tmp_path / 'plan.md').read_text(encoding='utf-8').startswith('## Шаг\n<!--')


def test_atomic_write_refuses_unexpected_external_change(tmp_path):
    from task_ledger.projection import _atomic_write
    path = tmp_path / 'doc.md'
    path.write_text('изменено пользователем', encoding='utf-8')
    with pytest.raises(ValueError, match='изменился'):
        _atomic_write(path, 'новый текст', expected='исходный текст')
    assert path.read_text(encoding='utf-8') == 'изменено пользователем'
