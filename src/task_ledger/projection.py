"""Восстанавливаемые отображения состояния в Markdown."""

import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit

SUMMARY_HEADER = '<!-- task-ledger:generated-summary -->'
MARKER_START = '<!-- task-ledger:current-step -->'
MARKER_END = '<!-- /task-ledger:current-step -->'
_UNSET = object()
INLINE_MARKER = re.compile(r' <!-- task-ledger:current-step --> ← Текущий шаг: [^\r\n]*? <!-- /task-ledger:current-step -->')


def _clear_marker(text):
    starts, ends = text.count(MARKER_START), text.count(MARKER_END)
    if (starts, ends) not in ((0, 0), (1, 1)):
        raise ValueError('Маркеры текущего шага повреждены')
    if not starts:
        return text, 0
    text, count = INLINE_MARKER.subn('', text)
    if count:
        return text, 1
    pattern = re.escape(MARKER_START) + r'[^\r\n]*\r?\n.*?' + re.escape(MARKER_END) + r'[^\r\n]*(?:\r?\n)?'
    text, count = re.subn(pattern, '', text, count=1, flags=re.DOTALL)
    if count != 1:
        raise ValueError('Маркеры текущего шага повреждены')
    return text, 1


def _mark_step(text, anchor, item_text, step):
    headings = list(re.finditer(r'^(#{1,6})[ \t]+([^\r\n]*?)[ \t]*\r?$', text, re.MULTILINE))
    matches = [m for m in headings if _slug(m.group(2)) == anchor]
    if len(matches) != 1:
        raise ValueError('Якорь шага отсутствует или неоднозначен')
    heading = matches[0]
    newline = '\r\n' if '\r\n' in text else '\n'
    if item_text:
        end = next((h.start() for h in headings if h.start() > heading.start() and len(h.group(1)) <= len(heading.group(1))), len(text))
        section = text[heading.end():end]
        candidates = [m for m in re.finditer(r'^[ \t]*(?:[-+*]|\d+[.)])[ \t]+([^\r\n]*?)[ \t]*\r?$', section, re.MULTILINE) if m.group(1) == item_text]
        if len(candidates) != 1:
            raise ValueError('Пункт списка отсутствует или неоднозначен')
        pos = heading.end() + candidates[0].end(1)
        marker = f' {MARKER_START} ← Текущий шаг: {step} {MARKER_END}'
    else:
        pos = text.find('\n', heading.end())
        pos = len(text) if pos < 0 else pos + 1
        marker = f'{MARKER_START}{newline}Текущий шаг: {step}{newline}{MARKER_END}{newline}'
        if pos == len(text) and not text.endswith(('\n', '\r')):
            marker = newline + marker
    return text[:pos] + marker + text[pos:]


def configure_projection(ledger, project, summary):
    reconcile(ledger, project, summary_override=summary, dry_run=True)
    with ledger.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        ledger._ensure_no_migration(db, project)
        db.execute('CREATE TABLE IF NOT EXISTS projections(project TEXT PRIMARY KEY, summary TEXT NOT NULL, FOREIGN KEY(project) REFERENCES projects(id))')
        if not db.execute('SELECT 1 FROM projects WHERE id=?', (project,)).fetchone():
            raise ValueError('Проект не найден')
        db.execute('INSERT INTO projections VALUES(?,?) ON CONFLICT(project) DO UPDATE SET summary=excluded.summary', (project, summary))


def disable_projection(ledger, project):
    with ledger.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        ledger._ensure_no_migration(db, project)
        db.execute('DELETE FROM projections WHERE project=?', (project,))


def _within_root(root, path):
    result = (root / path).resolve()
    if not result.is_relative_to(root):
        raise ValueError('Отображение должно находиться в каталоге проекта')
    return result


def _slug(text):
    text = re.sub(r'[^\w\- ]', '', text.lower())
    return re.sub(r' +', '-', text.strip())


def _atomic_write(path, text, expected=_UNSET):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='', dir=path.parent, delete=False) as file:
            temp = Path(file.name)
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        if expected is not _UNSET:
            if path.exists():
                with path.open(encoding='utf-8', newline='') as existing:
                    current = existing.read()
            else:
                current = None
            if current != expected:
                raise ValueError(f'Файл изменился во время записи: {path}')
        os.replace(temp, path)
    finally:
        if temp and temp.exists():
            temp.unlink()


def reconcile(ledger, project, summary_override=None, dry_run=False):
    with ledger.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        ledger._ensure_no_migration(db, project)
        row = db.execute('SELECT p.root,p.plan,p.current_step,s.title,s.anchor,s.plan_path,s.item_text,COALESCE(?,x.summary) AS summary FROM projects p JOIN steps s ON s.project=p.id AND s.id=p.current_step LEFT JOIN projections x ON x.project=p.id WHERE p.id=?', (summary_override, project)).fetchone()
        if not row or not row['summary']:
            raise ValueError('Не настроено отображение или не выбран шаг')
        if not row['plan']:
            raise ValueError('Для синхронизации Markdown нужен общий план проекта')
        root = Path(row['root']).resolve()
        main_plan = _within_root(root, row['plan'])
        plan_path = _within_root(root, row['plan_path'] or row['plan'])
        summary_path = _within_root(root, row['summary'])
        paths = {main_plan, plan_path}
        paths.update(_within_root(root, r['plan_path']) for r in db.execute("SELECT DISTINCT plan_path FROM steps WHERE project=? AND plan_path<>''", (project,)))
        if summary_path in paths:
            raise ValueError('План и сводка должны быть разными файлами')
        if summary_path.exists():
            with summary_path.open(encoding='utf-8', newline='') as file:
                previous_summary = file.read()
        else:
            previous_summary = None
        if previous_summary is not None and not previous_summary.startswith(SUMMARY_HEADER):
            raise ValueError('Сводка существует и не принадлежит Task Ledger')
        originals, clean = {}, {}
        marker_count = 0
        for path in paths:
            with path.open(encoding='utf-8', newline='') as file:
                originals[path] = file.read()
            clean[path], count = _clear_marker(originals[path])
            marker_count += count
        if marker_count > 1:
            raise ValueError('В планах найдено несколько маркеров текущего шага')
        updated = _mark_step(clean[plan_path], row['anchor'], row['item_text'], row['current_step'])
        plan_link = quote(Path(os.path.relpath(main_plan, summary_path.parent)).as_posix(), safe='/')
        summary = f'{SUMMARY_HEADER}\n# Состояние проекта {project}\n\n[Основной план](<{plan_link}>)\n\n{ledger.get_context(project)}\n'
        if (summary_path.parent / 'PROJECT.md').is_file():
            summary += '\nПеред сверкой состояния и сохранением результатов соблюдай [процедуры проекта](PROJECT.md).\n'

        links = db.execute('SELECT s.title,s.kind,s.location,l.locator,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=? AND l.target IN (?,?) ORDER BY l.id', (project, 'project:' + project, 'step:' + row['current_step'])).fetchall()
        if links:
            summary += '\n## Связанные материалы\n\n'
            for link in links:
                location = link['location']
                if urlsplit(location).scheme not in ('http', 'https'):
                    location = quote(Path(os.path.relpath(root / location, summary_path.parent)).as_posix(), safe='/')
                if link['kind'].lower() in ('markdown', 'md') and link['locator'] and '#' not in location:
                    location += '#' + quote(_slug(link['locator']))
                if link['kind'].lower() == 'pdf' and '#' not in location:
                    page = re.fullmatch(r'(?:стр\.?|page|p\.?)\s*(\d+)', link['locator'], re.IGNORECASE)
                    if page:
                        location += '#page=' + page.group(1)
                label = link['title'].replace(']', '\\]')
                summary += f"- [{label}](<{location}>) — {link['locator']}: {link['purpose']}\n"
        if not dry_run:
            for path in paths - {plan_path}:
                if clean[path] != originals[path]:
                    _atomic_write(path, clean[path], expected=originals[path])
            _atomic_write(plan_path, updated, expected=originals[plan_path])
            _atomic_write(summary_path, summary, expected=previous_summary)


def recover(ledger):
    with ledger.connect() as db:
        projects = [row[0] for row in db.execute('SELECT project FROM projections')]
    errors = {}
    for project in projects:
        try:
            reconcile(ledger, project)
        except (OSError, ValueError) as exc:
            errors[project] = str(exc)
    return errors
