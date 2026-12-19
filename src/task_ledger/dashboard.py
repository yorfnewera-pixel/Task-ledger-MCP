"""Локальная страница для просмотра журнала без вызовов модели."""

from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from uuid import uuid4, uuid5, NAMESPACE_URL
from typing import cast
from pathlib import Path
from email import policy
from email.parser import BytesParser
import re
import json
import sqlite3

from .server import ledger as open_ledger
from .storage import ProjectStore
from .projection import _slug, _within_root


def e(value):
    return escape(str(value or ''))


def stage_count(count):
    if count % 100 in range(11, 15):
        word = 'этапов'
    elif count % 10 == 1:
        word = 'этап'
    elif count % 10 in (2, 3, 4):
        word = 'этапа'
    else:
        word = 'этапов'
    return f'{count} {word}'


def render_plan_timeline(project, steps):
    """Показать разделы плана и только подтверждённое положение."""
    by_id = {step['id']: step for step in steps}
    current = by_id.get(project['current_step'])
    chain = []
    seen = set()
    node = current
    while node and node['id'] not in seen:
        seen.add(node['id'])
        chain.append(node)
        node = by_id.get(node['parent_step'])
    chain.reverse()
    root = Path(project['root']).resolve()
    try:
        plan = _within_root(root, project['plan'])
        if plan.stat().st_size > 1_000_000:
            raise ValueError('План слишком большой')
        headings = []
        fence = None
        with plan.open(encoding='utf-8') as file:
            for line in file:
                marker = re.match(r'^\s*(`{3,}|~{3,})', line)
                if marker:
                    symbol = marker.group(1)[0]
                    if fence is None:
                        fence = symbol
                    elif fence == symbol:
                        fence = None
                    continue
                if fence:
                    continue
                heading = re.match(r'^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$', line.rstrip('\r\n'))
                if heading:
                    headings.append((len(heading.group(1)), heading.group(2)))
        levels = [level for level, _ in headings if level > 1]
        level = min(levels, default=1)
        sections = [title for depth, title in headings if depth == level]
    except (OSError, UnicodeError, ValueError):
        sections = []
        warning = 'Не удалось прочитать план. Текущий шаг показан по данным журнала.'
    else:
        warning = '' if sections else 'В плане не найдены заголовки этапов.'

    selected = None
    for step in reversed(chain):
        if step['plan_path']:
            continue
        matches = [i for i, title in enumerate(sections) if _slug(title) == step['anchor']]
        if len(matches) == 1:
            selected = matches[0]
            break
    if current and sections and selected is None:
        warning = 'Не удалось однозначно определить раздел текущего шага.'

    parts = ['<section class="plan-map" aria-labelledby="plan-map-title"><div class="plan-map-head"><div><p class="plan-eyebrow">ПЛАН ПРОЕКТА</p><h2 id="plan-map-title">Где мы сейчас</h2></div><span class="plan-count">', stage_count(len(sections)), '</span></div>']
    if sections:
        parts.append('<div class="plan-scroll" tabindex="0" aria-label="Этапы плана"><ol class="plan-track">')
        for i, title in enumerate(sections):
            active = i == selected
            state_class = ' is-current' if active else ''
            aria = ' aria-current="step"' if active else ''
            badge = '<span class="plan-now">Сейчас</span>' if active else ''
            index = '' if re.match(r'^\d+[.)]\s', title) else f'<span class="plan-index">{i + 1:02}</span>'
            parts.append(f'<li class="plan-stop{state_class}"{aria}><span class="plan-dot" aria-hidden="true"></span>{index}<span class="plan-label">{e(title)}</span>{badge}</li>')
        parts.append('</ol></div>')
    if warning:
        parts.append(f'<p class="plan-warning">{e(warning)}</p>')
    if current:
        path = ' <span aria-hidden="true">/</span> '.join(e(step['title']) for step in chain)
        parts.append(f'<div class="plan-current"><span class="plan-current-label">ТЕКУЩИЙ ШАГ</span><p>{path}</p></div>')
    else:
        parts.append('<p class="plan-warning">Текущий шаг ещё не выбран.</p>')
    parts.append('</section>')
    return ''.join(parts)


def submit_form(ledger, route, values):
    def required(name):
        value = values.get(name, '').strip()
        if not value:
            raise ValueError(f'Заполните поле «{name}»')
        return value

    project = values.get('project', '').strip()
    if route == '/project':
        root = required('root')
        project = project or Path(root.rstrip('/\\')).name
        ledger.register_project(project, root, values.get('plan', '').strip() or None)
        return project
    if route == '/folder-name':
        instance = ledger.for_project(project) if isinstance(ledger, ProjectStore) else ledger
        project = instance.resolve_project(project)
        ledger.use_folder_name(project)
        return project
    if isinstance(ledger, ProjectStore):
        ledger = ledger.for_project(project)
    if route == '/topic':
        ledger.save_topic(project, required('topic'), required('title'), required('description'),
                          values.get('plan'), mode=values.get('mode') or None)
    elif route == '/material-topic':
        ledger.set_material_topic(project, required('topic'))
    elif route == '/topic-plan':
        ledger.set_topic_plan(project, required('topic'), values.get('path', '').strip())
    elif route == '/topic-document':
        ledger.import_topic_document(project, required('topic'), required('kind'),
                                     values.get('content', ''), values.get('revision') or None)
    elif route == '/topic-link':
        kind = required('kind')
        raw_version = values.get('version', '').strip()
        ledger.link_topic(project, required('topic'), kind, required('record'), int(raw_version) if raw_version else None, values.get('explanation', '').strip())
    elif route == '/plan':
        project = ledger.resolve_project(project)
        with ledger.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            ledger._ensure_no_migration(db, project)
            if db.execute('SELECT 1 FROM projections WHERE project=?', (project,)).fetchone():
                raise ValueError('Перед сменой плана отключите синхронизацию Markdown')
            result = db.execute('UPDATE projects SET plan=? WHERE id=?', (required('plan'), project))
            if not result.rowcount:
                raise ValueError('Проект не найден')
    elif route == '/report':
        project = ledger.resolve_project(project)
        with ledger.connect() as db:
            source = db.execute('SELECT title,description FROM sources WHERE project=? AND id=?', (project, required('source'))).fetchone()
        if not source:
            raise ValueError('Источник не найден')
        ledger.update_source(project, required('source'), source['title'], source['description'], required('request_id'), values.get('is_report') == '1')
    elif route == '/step':
        ledger.register_step(project, required('step'), required('title'), values.get('anchor', '').strip(), values.get('parent_step', '').strip() or None, values.get('plan_path', '').strip(), values.get('item_text', '').strip())
    elif route == '/source':
        project = ledger.resolve_project(project)
        request_id = required('request_id')
        source = 'manual-' + uuid5(NAMESPACE_URL, project + ':' + request_id).hex
        target = values.get('target', '').strip() or 'project:' + project
        ledger.link_source(project, target, source, required('title'), required('kind'), required('location'), values.get('locator', '').strip(), values.get('purpose', '').strip(), request_id, values.get('revision', '').strip(), values.get('description', '').strip(), values.get('is_report') == '1')
    else:
        raise ValueError('Неизвестная операция')
    return project


def render_topic(ledger, db, project, public_id, topic, owner, project_row, task_id):
    item = db.execute('SELECT title,description FROM topics WHERE project=? AND id=?',
                      (project, topic)).fetchone()
    if not item:
        raise ValueError('Тема не найдена')
    topic_url = f'/?project={public_id}&amp;topic={quote(topic, safe="")}'
    home = f'<a href="/?project={public_id}">{e(project_row["display_name"])}</a>'
    membership = """
        WITH topic_tasks(id) AS (
            SELECT task FROM task_topics WHERE project=? AND topic=?
            UNION
            SELECT task FROM submission_topics WHERE project=? AND topic=?
        )
    """
    scope = (project, topic, project, topic)
    if task_id is not None:
        member = db.execute(membership + 'SELECT 1 FROM topic_tasks WHERE id=?',
                            (*scope, task_id)).fetchone()
        if not member:
            raise ValueError('Задача не найдена в теме')
        explanations = dict(db.execute(
            'SELECT version,explanation FROM submission_topics WHERE project=? AND task=? AND topic=?',
            (project, task_id, topic),
        ).fetchall())
        detail = ledger.get_detail(project, f'task:{task_id}')
        from .panel import source_label
        sources = db.execute('SELECT s.* FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=? AND l.target=? ORDER BY l.id', (project, f'task:{task_id}')).fetchall()
        source_html = '<h2>Источники</h2><ul>' + ''.join('<li>' + source_label(project_row, source) + '</li>' for source in sources) + '</ul>' if sources else ''
        return (
            f'<nav aria-label="Расположение">{home} / <a href="{topic_url}">{e(item["title"])}</a></nav>'
            f'<h1>Прогон {e(task_id)}</h1>'
            + (f'<p>Шаг {e(detail["step"])}</p>' if detail['step'] is not None else '')
            + render_run(project, detail, explanations) + source_html
        )

    runs = db.execute(membership + """
        SELECT t.id, t.step, MAX(s.version) AS version
        FROM topic_tasks x JOIN tasks t ON t.project=? AND t.id=x.id
        LEFT JOIN submissions s ON s.project=t.project AND s.task=t.id
        GROUP BY t.id ORDER BY t.rowid
    """, (*scope, project))
    parts = [f'<p>{home}</p><h1>{e(item["title"])}</h1><p>{e(item["description"])}</p>']
    topic_plan = ledger.get_topic_plan(project, topic)
    if topic_plan:
        plan_url = '/topic-plan?project=' + quote(project, safe='') + '&topic=' + quote(topic, safe='')
        parts.append(f'<section><h2>Рабочий план темы</h2><a href="{e(plan_url)}">{e(topic_plan)}</a></section>')
    if not topic_plan or not topic_plan.startswith('document:'):
        parts.append(f'<details><summary>Указать рабочий план темы</summary><form method="post" action="/topic-plan">'
                     f'<input type="hidden" name="project" value="{e(project)}"><input type="hidden" name="topic" value="{e(topic)}">'
                     f'<label>Файл в проекте (.md или .txt) <input name="path" value="{e(topic_plan or "")}"></label>'
                     '<p>Без пути будет использован имеющийся рабочий план или создан начальный.</p>'
                     '<button>Сохранить</button></form></details>')
    for kind, label in (('plan', 'Рабочий план'), ('contract', 'Технический контракт')):
        document = ledger.read_topic_document(project, topic, kind)
        if kind == 'plan' and not document:
            document = ledger.read_topic_plan(project, topic)
        revision = document['revision'] if document else ''
        if kind == 'contract' and document:
            url = '/topic-document?project=' + quote(project, safe='') + '&topic=' + quote(topic, safe='') + '&kind=contract'
            parts.append(f'<p><a href="{e(url)}">Технический контракт</a></p>')
        parts.append(f'<details><summary>Загрузить: {label}</summary>'
                     '<form method="post" action="/topic-document" enctype="multipart/form-data">'
                     f'<input type="hidden" name="project" value="{e(project)}">'
                     f'<input type="hidden" name="topic" value="{e(topic)}">'
                     f'<input type="hidden" name="kind" value="{kind}">'
                     f'<input type="hidden" name="revision" value="{e(revision)}">'
                     '<label>Файл UTF-8 (.md или .txt)<input type="file" name="file" accept=".md,.txt" required></label>'
                     '<button>Импортировать</button></form></details>')
    if owner and owner['topic'] == topic:
        parts.append(render_materials(db, project_row))
    else:
        from .panel import source_label
        sources = db.execute('''SELECT DISTINCT s.* FROM sources s JOIN links l
            ON (s.project,s.id)=(l.project,l.source) WHERE s.project=? AND l.target=?
            ORDER BY s.title,s.id''', (project, 'topic:' + topic)).fetchall()
        if sources:
            parts.append('<h2>Источники темы</h2><ul>')
            parts.extend(f'<li>{source_label(project_row, source)}</li>' for source in sources)
            parts.append('</ul>')
    parts.append('<h2>Прогоны</h2><ul class="run-list">')
    for run in runs:
        url = f'{topic_url}&amp;task={quote(run["id"], safe="")}'
        status = f'Результат v{run["version"]}' if run['version'] else 'Результата пока нет'
        step_label = f' · {e(run["step"])}' if run['step'] is not None else ''
        parts.append(f'<li><a href="{url}">{e(run["id"])}</a>{step_label} · {status}</li>')
    parts.append('</ul>')
    notes = db.execute("""
        SELECT n.* FROM notes n JOIN note_topics x ON x.project=n.project AND x.note=n.id
        WHERE n.project=? AND x.topic=? AND n.status IN ('open','info') ORDER BY n.status,n.id
    """, (project, topic)).fetchall()
    if notes:
        parts.append('<h2>Заметки темы</h2>')
        for note in notes:
            status = 'Открыто' if note['status'] == 'open' else 'Сведения'
            parts.append(f'<h3>{e(note["title"])}</h3><div class="run-text">{status} · {e(note["id"])}\n{e(note["body"])}</div>')
    return ''.join(parts)


def render_evidence(project, evidence, label):
    paths = json.loads(evidence)
    if not paths:
        return ''
    project_param = quote(project, safe='')
    items = ''.join(
        f'<li><a href="/evidence?project={project_param}&amp;path={quote(path, safe="")}">{e(path)}</a></li>'
        for path in paths
    )
    return f'<p>{label}</p><ul>{items}</ul>'


def render_run(project, detail, explanations):
    parts = []
    for assignment in reversed(detail['assignments']):
        parts.append(
            f'<h2>Описание</h2><div class="run-text">{e(assignment["brief"])}</div>'
            f'<h3>Условие завершения</h3><div class="run-text">{e(assignment["criterion"])}</div>'
        )
    if not detail['submissions']:
        parts.append('<p>Результата пока нет</p>')
    reviews_by_version = {}
    for review in reversed(detail['reviews']):
        reviews_by_version.setdefault(review['version'], []).append(review)
    for result in reversed(detail['submissions']):
        version = result['version']
        parts.append(
            f'<section><h2>Результат v{version}</h2><div class="run-text">{e(result["summary"])}</div>'
            f'<h3>Ограничения</h3><div class="run-text">{e(result["limitations"] or "—")}</div>'
        )
        if explanations.get(version):
            parts.append(f'<p class="run-text">Отношение к теме: {e(explanations[version])}</p>')
        parts.append(render_evidence(project, result['evidence'], 'Подтверждения'))
        for review in reviews_by_version.get(version, ()):
            parts.append(f'<h3>Проверка</h3><div class="run-text">{e(review["verdict"])} — {e(review["summary"])}</div>')
            parts.append(render_evidence(project, review['evidence'], 'Подтверждения проверки'))
        parts.append('</section>')
    return ''.join(parts)


def render_project(ledger, project, topic=None, *, task=None, full=False):
    project = ledger.resolve_project(project)
    with ledger.connect() as db:
        p = db.execute('SELECT * FROM projects WHERE id=?', (project,)).fetchone()
        if not p:
            return '<h1>Проект не найден</h1>'
        owner = db.execute('SELECT topic FROM material_topics WHERE project=?', (project,)).fetchone()
        public_id = quote(p['display_name'], safe='')
        if topic:
            body = render_topic(ledger, db, project, public_id, topic, owner, p, task)
            if task is None and db.execute('SELECT 1 FROM research_topics WHERE project=? AND topic=?',
                                           (project, topic)).fetchone():
                body += _research_link('Открыть исследование', p['display_name'], topic)
            return body
        if task is not None:
            raise ValueError('Не указана тема')
        topics = ledger.list_topics(project)
        if not full and (topics or not p['plan']):
            research_heading = '<p>Исследования доступны в списке тем.</p>' if any(item['mode'] == 'research' for item in topics) else ''
            parts = [f'<h1>{e(p["display_name"])}</h1>', research_heading, '<h2>Темы проекта</h2><ul>']
            for item in topics:
                url = f'/?project={public_id}&amp;topic={quote(item["id"], safe="")}'
                parts.append(f'<li><a href="{url}">{e(item["title"])}</a> — {e(item["description"])}')
                if item['mode'] == 'research':
                    parts.append(' · ' + _research_link('Открыть исследование', p['display_name'], item['id']))
                parts.append('</li>')
            parts.append('</ul>')
            parts.append(f'<details><summary>Создать тему</summary><form method="post" action="/topic"><input type="hidden" name="project" value="{e(project)}"><label>ID <input name="topic" required></label><label>Название <input name="title" required></label><label>Описание <textarea name="description" required></textarea></label><label>Вид темы <select name="mode"><option value="">Рабочая</option><option value="research">Исследование</option></select></label><button>Сохранить</button></form></details>')
            parts.append(f'<p><a href="/?project={public_id}&amp;view=full">Материалы и история проекта</a></p>')
            return ''.join(parts)
        topic_links = ''.join(f'<li><a href="/?project={public_id}&amp;topic={quote(t["id"], safe="")}">{e(t["title"])}</a> ({e(t["id"])}): {e(t["description"])}</li>' for t in topics)
        topic_forms = ''.join(f'<details><summary>Изменить описание: {e(t["title"])}</summary><form method="post" action="/topic"><input type="hidden" name="project" value="{e(project)}"><input type="hidden" name="topic" value="{e(t["id"])}"><label>Название <input name="title" value="{e(t["title"])}" required></label><label>Описание <textarea name="description" required>{e(t["description"])}</textarea></label><button>Сохранить</button></form></details>' for t in topics)
        options = ''.join(f'<option value="{e(t["id"])}">{e(t["title"])}</option>' for t in topics)
        topic_panel = f'<h2>Темы проекта</h2><ul>{topic_links}</ul>{topic_forms}<details><summary>Создать тему</summary><form method="post" action="/topic"><input type="hidden" name="project" value="{e(project)}"><label>ID <input name="topic" required></label><label>Название <input name="title" required></label><label>Описание <textarea name="description" required></textarea></label><label>Файл рабочего плана (если есть) <input name="plan"></label><button>Сохранить</button></form></details><details><summary>Привязать прежнюю запись</summary><form method="post" action="/topic-link"><input type="hidden" name="project" value="{e(project)}"><label>Тема <select name="topic">{options}</select></label><label>Тип <select name="kind"><option value="submission">Результат</option><option value="note">Заметка</option></select></label><label>ID задачи или заметки <input name="record" required></label><label>Версия результата <input name="version" type="number" min="1"></label><label>Пояснение для дополнительной темы <textarea name="explanation"></textarea></label><button>Привязать</button></form></details>'
        research_links = [
            _research_link(t['title'], p['display_name'], t['id']) for t in topics if t['mode'] == 'research'
        ]
        if research_links:
            topic_panel = '<h2>Исследования</h2>' + _research_list(research_links) + topic_panel
        if topics:
            selected = owner['topic'] if owner else None
            choices = ''.join(
                f'<option value="{e(item["id"])}"{" selected" if item["id"] == selected else ""}>{e(item["title"])}</option>'
                for item in topics
            )
            topic_panel += (
                '<details><summary>Размещение плана и источников</summary>'
                '<form method="post" action="/material-topic">'
                f'<input type="hidden" name="project" value="{e(project)}">'
                f'<label>Тема <select name="topic">{choices}</select></label>'
                '<button>Сохранить</button></form></details>'
            )
        if owner and not full:
            return f'<h1>{e(p["display_name"])}</h1>{topic_panel}'
        tasks = db.execute('SELECT * FROM tasks WHERE project=? ORDER BY rowid DESC', (project,)).fetchall()
        parts = [f'<h1>{e(p["display_name"])}</h1><p>Каталог: {e(p["root"])}</p><form method="post" action="/folder-name"><input type="hidden" name="project" value="{e(project)}"><button>Использовать имя папки</button></form>', topic_panel,
                 '<h2>Открытые ветки</h2><ul>']
        if full:
            parts.insert(0, f'<nav><a href="/?project={public_id}">Обзор проекта</a></nav>')
        for note in db.execute("SELECT title,body FROM notes WHERE project=? AND status='open' ORDER BY id", (project,)):
            parts.append(f'<li>{e(note["title"])}: {e(note["body"])}</li>')
        parts += ['</ul><h2>Актуальное состояние</h2>', f'<pre>{e(ledger.get_context(project))}</pre>', '<h2>История задач</h2>']
        for task in tasks:
            step_label = f' · шаг {e(task["step"])}' if task['step'] is not None else ''
            parts.append(f'<details><summary>Задача {e(task["id"])}{step_label}</summary>')
            for a in db.execute('SELECT * FROM assignments WHERE project=? AND task=? ORDER BY id', (project, task['id'])):
                parts.append(f'<p>Описание: {e(a["brief"])}; условие завершения: {e(a["criterion"])}</p>')
            for s in db.execute('SELECT * FROM submissions WHERE project=? AND task=? ORDER BY version DESC', (project, task['id'])):
                parts.append(f'<p>Результат v{s["version"]}: {e(s["summary"])}; ограничения: {e(s["limitations"])}; доказательства: {e(s["evidence"])}</p>')
            for r in db.execute('SELECT * FROM reviews WHERE project=? AND task=? ORDER BY id DESC', (project, task['id'])):
                parts.append(f'<p>Проверка результата v{r["version"]}: {e(r["verdict"])} — {e(r["summary"])}; доказательства: {e(r["evidence"])}</p>')
            parts.append('</details>')
        parts.append(render_materials(db, p))
        return ''.join(parts)


def render_materials(db, p):
    from .panel import plan_tree, reports, source_label

    project = p["id"]
    steps = db.execute('SELECT * FROM steps WHERE project=? ORDER BY rowid', (project,)).fetchall()
    links = db.execute('SELECT l.*,s.title FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=? ORDER BY l.id', (project,)).fetchall()
    sources = db.execute('SELECT * FROM sources WHERE project=? ORDER BY rowid', (project,)).fetchall()
    targets = f'<option value="project:{e(project)}">Весь проект</option>' + ''.join(f'<option value="step:{e(s["id"])}">Шаг {e(s["id"])}: {e(s["title"])}</option>' for s in steps)
    parts = ([f'<p>План: {e(p["plan"])}</p>', render_plan_timeline(p, steps), plan_tree(p, steps)]
             if p['plan'] else [])
    parts += [reports(p, sources, links),
            f'<details><summary>Указать основной план</summary><form method="post" action="/plan"><input type="hidden" name="project" value="{e(project)}"><label>Путь к плану <input name="plan" value="{e(p["plan"])}" required></label><button>Сохранить</button></form></details>',
            f'<details><summary>Добавить исходный материал</summary><form method="post" action="/source"><input type="hidden" name="project" value="{e(project)}"><input type="hidden" name="request_id" value="{uuid4()}"><label>Название <input name="title" required></label><label>Путь к файлу или URL <input name="location" required></label><label>Тип <select name="kind"><option value="markdown">Markdown</option><option value="pdf">PDF</option><option value="url">Веб-страница</option><option value="repository">Репозиторий</option><option value="file">Другой файл</option></select></label><label><input type="checkbox" name="is_report" value="1"> Это отчёт</label><label>Относится к <select name="target">{targets}</select></label><label>Раздел или страница <input name="locator"></label><label>Зачем нужен <input name="purpose"></label><label>Версия или commit <input name="revision"></label><label>Описание <textarea name="description"></textarea></label><button>Добавить</button></form></details>',
            f'<details><summary>Добавить шаг плана</summary><form method="post" action="/step"><input type="hidden" name="project" value="{e(project)}"><label>ID шага <input name="step" required></label><label>Название шага <input name="title" required></label><label>Якорь раздела <input name="anchor"></label><label>ID родительского шага <input name="parent_step"></label><label>Путь к вложенному плану (от каталога проекта) <input name="plan_path"></label><label>Первая строка пункта списка без знака списка <input name="item_text"></label><button>Добавить</button></form></details>']
    parts.append('<h2>Источники</h2><ul>')
    sources_by_id = {source['id']: source for source in sources}
    for link in links:
        source = sources_by_id[link['source']]
        label = e(source['title']) if source['is_report'] else source_label(p, source)
        parts.append(f'<li>{e(link["target"])}: {label} — {e(link["locator"])}: {e(link["purpose"])}</li>')
    parts.append('</ul><details><summary>Изменить признак отчёта</summary>')
    for source in sources:
        checked = ' checked' if source['is_report'] else ''
        parts.append(f'<form method="post" action="/report"><input type="hidden" name="project" value="{e(project)}"><input type="hidden" name="source" value="{e(source["id"])}"><input type="hidden" name="request_id" value="{uuid4()}"><label><input type="checkbox" name="is_report" value="1"{checked}> {e(source["title"])} — отчёт</label><button>Сохранить</button></form>')
    parts.append('</details>')
    return ''.join(parts)


def render_index(ledger):
    projects = ledger.list_projects()
    return '<h1>Проекты</h1><ul>' + ''.join(f'<li><a href="/?project={quote(p["name"], safe="")}">{e(p["name"])}</a></li>' for p in projects) + '</ul><details><summary>Добавить проект</summary><form method="post" action="/project"><label>Корневой каталог <input name="root" required></label><label>Путь к плану (необязательно) <input name="plan"></label><button>Добавить</button></form></details>'


def _research_link(label, project, topic, **params):
    query = {'project': project, 'topic': topic, **{key: value for key, value in params.items() if value is not None}}
    return f'<a href="/research?{e(urlencode(query))}">{e(label)}</a>'


def _research_list(items, next_link=''):
    items = list(items)
    if not items:
        return '<p>Нет записей.</p>'
    return '<ul class="run-list">' + ''.join(f'<li>{item}</li>' for item in items) + '</ul>' + next_link


def _research_page(items, page, link, **params):
    items = list(items)
    cursor = page['next_cursor']
    if cursor is not None:
        params['at'] = cursor
    pagination = f'<p>Всего: {page["total"]}</p>' if 'total' in page else ''
    if cursor is not None:
        pagination += '<p>' + link('Следующая страница', **params) + '</p>'
    return _research_list(items, pagination) if items else f'<p>Нет записей на этой странице.</p>{pagination}'


def _research_reviews(page, link, entry_link, reason_link, **params):
    reasons = {'new_version': 'Новая версия основания', 'contradicts': 'Возражение', 'supersedes': 'Замещающее утверждение'}
    items = []
    for row in page['items']:
        if row['kind'] == 'section':
            subject = link(f'{row["variant"]} / {row["section"]} · v{row["version"]}', variant=row['variant'],
                           version=row['version'], section=row['section'])
        else:
            subject = entry_link(row)
        path = ' → '.join(entry_link(node) for node in row['path'])
        items.append(f'{subject}<br>{path}<br>{reasons[row["reason"]]}: {reason_link(row["cause"])}')
    return _research_page(items, page, link, **params)


def render_research(ledger, project, public_id, topic, params):
    research = ledger.research
    entry, variant, section = (params.get(key) for key in ('entry', 'variant', 'section'))
    version = int(params['version']) if 'version' in params else None
    offset = int(params.get('at', '0'))
    cursor = int(params.get('part', '0'))
    panel = params.get('panel')

    def link(label, **query):
        return _research_link(label, public_id, topic, **query)

    def entry_link(ref, **query):
        return link(f'{ref.get("title", ref["entry"])} · v{ref["version"]}', entry=ref['entry'],
                    version=ref['version'], **query)

    nav = (
        f'<nav aria-label="Расположение"><a href="/?{e(urlencode({"project": public_id}))}">{e(public_id)}</a>'
        f' / {link("Исследование")} / <a href="/?{e(urlencode({"project": public_id, "topic": topic}))}">'
        'Задачи и документы темы</a></nav>'
    )
    if entry:
        selected = research.read_entry(project, topic, entry, version, cursor,
                                       history_cursor=offset if panel == 'history' else 0)
        pinned = {'entry': entry, 'version': selected['version']}
        back = {key: params[key] for key in ('back_variant', 'back_version', 'back_section') if key in params}
        if 'back_variant' in back:
            nav += '<p>' + link('К разделу синтеза' if 'back_section' in back else 'К синтезу',
                                **{key.removeprefix('back_'): value for key, value in back.items()}) + '</p>'
        graph = research.graph(project, topic, **pinned, cursor=offset if panel == 'graph' else 0)
        sources = ledger.list_sources(project, selected['source_target'], offset if panel == 'sources' else 0)
        title = f'<h1>{e(selected["title"])} · v{selected["version"]}</h1>'
        conditions = f'<p><strong>Условия.</strong> {e(selected["conditions"])}</p>' if selected['conditions'] else ''
        body = f'<pre class="material"><code>{e(selected["content"])}</code></pre>'
        if selected['next_cursor'] is not None:
            body += link('Следующая часть текста', **pinned, **back, part=selected['next_cursor'])
        link_rows = []
        for relation in graph['items']:
            source = entry_link({'entry': relation['source'], 'version': relation['source_version']}, **back)
            target = entry_link({'entry': relation['target'], 'version': relation['target_version']}, **back)
            explanation = f' · {e(relation["explanation"])}' if relation['explanation'] else ''
            link_rows.append(f'{source} → <code>{e(relation["relation"])}</code> → {target}{explanation}')
        source_rows = []
        for source in sources['items']:
            label = e(source['title'])
            if urlsplit(source['location']).scheme in ('http', 'https'):
                label = f'<a href="{e(source["location"])}" rel="noreferrer">{label}</a>'
            elif source['kind'].lower() in ('markdown', 'md', 'text'):
                href = urlencode({'project': public_id, 'source': source['source']})
                label = f'<a href="/material?{e(href)}">{label}</a>'
            source_rows.append(f'{label} · {e(source["locator"])} · {e(source["purpose"])}')
        history = selected['history']
        return (nav + title + f'<p>{e(selected["summary"])}</p>' + conditions
                + link('Открыть исходный Markdown и LaTeX', **pinned, raw=1) + body
                + '<h2>Связи записи</h2>' + _research_page(link_rows, graph, link, **pinned, **back, panel='graph')
                + '<h2>Источники</h2>' + _research_page(source_rows, sources, link, **pinned, **back, panel='sources')
                + '<h2>Версии</h2>' + _research_page((entry_link(ref, **back) for ref in history['items']),
                                                    history, link, **pinned, **back, panel='history'))
    if variant:
        selected = research.read_synthesis(project, topic, variant, version, section, cursor, list_cursor=offset)
        pinned = {'variant': variant, 'version': selected['version']}
        body = f'<h1>{e(selected["title"])} · v{selected["version"]}</h1><p>{e(selected["limitations"])}</p>'
        body += '<h2>Разделы</h2>' + _research_page(
            (link(row['title'], **pinned, section=row['section']) for row in selected['sections']['items']),
            selected['sections'], link, **pinned, section=section)
        if section:
            body += f'<h2>{e(selected["section_title"])}</h2><pre class="material"><code>{e(selected["content"])}</code></pre>'
            if selected['next_cursor'] is not None:
                body += link('Следующая часть текста', **pinned, section=section, part=selected['next_cursor'])
            back = {'back_variant': variant, 'back_version': selected['version'], 'back_section': section}
            body += '<h2>Основания</h2>' + _research_page(
                (entry_link(ref, **back) for ref in selected['foundations']['items']),
                selected['foundations'], link, **pinned, section=section)
        else:
            back = {'back_variant': variant, 'back_version': selected['version']}
        body += '<h2>Вопросы синтеза</h2>' + _research_page(
            (entry_link(ref, **back) for ref in selected['questions']['items']), selected['questions'],
            link, **pinned, section=section)
        body += '<h2>Пересмотры</h2>' + _research_reviews(
            selected['reviews'], link, entry_link, lambda ref: entry_link(ref, **back), **pinned, section=section)
        body += '<h2>Версии</h2>' + _research_page(
            (link(f'{row["title"]} · v{row["version"]}', variant=variant, version=row['version'])
             for row in selected['history']['items']), selected['history'], link, **pinned, section=section)
        return nav + body

    query = params.get('q', '')
    context = research.context(project, topic, offset if panel == 'context' else 0)
    matches = research.search(project, topic, query, history=params.get('history') == '1',
                              cursor=offset if panel == 'search' else 0)
    form = (
        '<form method="get" action="/research">'
        f'<input type="hidden" name="project" value="{e(public_id)}">'
        f'<input type="hidden" name="topic" value="{e(topic)}">'
        f'<label>Поиск по записям <input name="q" value="{e(query)}" type="search"></label>'
        '<label><input type="checkbox" name="history" value="1"'
        + (' checked' if params.get('history') == '1' else '')
        + '> Искать в прежних версиях</label><button>Найти</button></form>'
    )
    syntheses = context['syntheses']
    questions = context['questions']
    limitations = f'<p><strong>Ограничения.</strong> {e(context["limitations"])}</p>' if context['limitations'] else ''
    return (nav + f'<h1>{e(context["title"])}</h1><p>{e(context["goal"])}</p>' + limitations
            + '<h2>Варианты синтеза</h2>'
            + _research_page(
                (link(f'{row["title"]} ({row["variant"]}) · v{row["version"]}', variant=row['variant'])
                 + f' <span>{e(row["limitations"])}</span>' for row in syntheses['items']),
                syntheses, link, panel='context')
            + '<h2>Открытые вопросы</h2>'
            + _research_page((entry_link(row) + f' · {e(row["summary"])}' for row in questions['items']),
                             questions, link, panel='context')
            + '<h2>Пересмотры</h2>' + _research_reviews(context['reviews'], link, entry_link, entry_link,
                                                       panel='context')
            + '<h2>Записи</h2>' + form
            + _research_page((entry_link(row) + (' (прежняя версия)' if row['historical'] else '')
                              + f' · {e(row["summary"])}' for row in matches['items']),
                             matches, link, panel='search', q=query, history=params.get('history')))


def make_handler(ledger):
    class Handler(BaseHTTPRequestHandler):
        def local_host(self):
            port = cast(ThreadingHTTPServer, self.server).server_port
            return self.headers.get('Host') in (f'127.0.0.1:{port}', f'localhost:{port}')

        def do_GET(self):
            if not self.local_host():
                self.send_error(403)
                return
            query = parse_qs(urlsplit(self.path).query)
            project = query.get('project', [None])[0]
            public_id = project
            instance = ledger
            if project:
                try:
                    instance = ledger.for_project(project) if isinstance(ledger, ProjectStore) else ledger
                    project = instance.resolve_project(project)
                except ValueError:
                    self.send_error(404)
                    return
            if urlsplit(self.path).path == '/research':
                try:
                    if not project:
                        raise ValueError('Проект не найден')
                    params = {name: values[0] for name, values in query.items()}
                    topic = params['topic']
                    if params.get('raw') == '1':
                        text = instance.research.entry_text(project, topic, params['entry'], int(params['version']))
                        data = text.encode('utf-8')
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/plain; charset=utf-8')
                        self.send_header('X-Content-Type-Options', 'nosniff')
                        self.send_header('Content-Length', str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    body = render_research(instance, project, public_id, topic, params)
                except (KeyError, ValueError):
                    self.send_error(404)
                    return
            elif urlsplit(self.path).path == '/evidence':
                try:
                    if not project:
                        raise ValueError('Проект не найден')
                    with instance.connect() as db:
                        p = db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()
                    if not p:
                        raise ValueError('Проект не найден')
                    path = _within_root(Path(p['root']).resolve(), query.get('path', [''])[0])
                    if path.stat().st_size > 5_000_000:
                        raise ValueError('Файл слишком велик для просмотра')
                    content = path.read_text(encoding='utf-8')
                    body = f'<h1>{e(path.name)}</h1><pre class="material">{e(content)}</pre>'
                except (OSError, UnicodeError, ValueError):
                    self.send_error(404)
                    return
            elif urlsplit(self.path).path == '/topic-document':
                try:
                    document = instance.read_topic_document(project, query.get('topic', [''])[0], query.get('kind', [''])[0])
                    if not document:
                        raise ValueError('Документ не найден')
                    body = f'<h1>Документ темы</h1><pre class="material">{e(document["content"])}</pre>'
                except (ValueError, TypeError):
                    self.send_error(404)
                    return
            elif urlsplit(self.path).path == '/topic-plan':
                try:
                    topic_id = query.get('topic', [''])[0]
                    plan = instance.read_topic_plan(project, topic_id)
                    if not plan:
                        raise ValueError('План не найден')
                    content = plan['content']
                    body = f'<h1>План темы</h1><pre class="material">{e(content)}</pre>'
                except (OSError, UnicodeError, ValueError, TypeError):
                    self.send_error(404)
                    return
            elif urlsplit(self.path).path == '/material':
                source_id = query.get('source', [''])[0]
                try:
                    if not project:
                        raise ValueError('Проект не найден')
                    with instance.connect() as db:
                        source = db.execute('SELECT s.*,p.root FROM sources s JOIN projects p ON p.id=s.project WHERE s.project=? AND s.id=?', (project, source_id)).fetchone()
                    if not source or not (source['kind'].lower() in ('markdown', 'md') or (source['kind'].lower() == 'text' and Path(source['location']).suffix.lower() in ('.md', '.txt'))):
                        raise ValueError('Материал не найден')
                    from .materials import document_for_path
                    document = document_for_path(instance.document_materials(project), source['location'])
                    if document:
                        content = document['content']
                    else:
                        path = _within_root(Path(source['root']).resolve(), source['location'])
                        content = path.read_text(encoding='utf-8')
                    body = f'<h1>{e(source["title"])}</h1><pre class="material">{e(content)}</pre>'
                except (OSError, UnicodeError, ValueError):
                    self.send_error(404)
                    return
            else:
                try:
                    if project:
                        body = render_project(instance, project, query.get('topic', [None])[0],
                                              task=query.get('task', [None])[0],
                                              full=query.get('view', [''])[0] == 'full')
                    else:
                        body = render_index(ledger)
                except ValueError:
                    self.send_error(404)
                    return
            page = '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Task Ledger</title><style>body{font:16px system-ui;max-width:1000px;margin:3rem auto;padding:0 1rem;line-height:1.5;color:#152d2b;background:#f6f8f5}details{margin:1rem 0}summary{cursor:pointer}form{max-width:600px}label{display:block;margin:.75rem 0}input,textarea,select{display:block;box-sizing:border-box;width:100%;padding:.5rem}button{padding:.5rem 1rem}.plan-map{background:#fff;border:1px solid #cbd9d3;border-radius:14px;padding:24px;margin:28px 0;box-shadow:0 8px 30px #1d443714}.plan-map-head{display:flex;align-items:end;justify-content:space-between;gap:16px}.plan-map h2{font-size:24px;margin:1px 0 0;letter-spacing:-.03em}.plan-eyebrow,.plan-current-label{font-size:11px;font-weight:750;letter-spacing:.12em;color:#52746a;margin:0}.plan-count{font-size:13px;color:#577167;white-space:nowrap}.plan-scroll{overflow-x:auto;margin:26px -4px 4px;padding:0 4px 12px}.plan-track{display:flex;list-style:none;margin:0;padding:0;min-width:max-content}.plan-stop{position:relative;display:flex;flex-direction:column;gap:5px;width:190px;padding:30px 20px 0 0;box-sizing:border-box}.plan-stop:before{content:"";position:absolute;top:7px;left:0;right:0;height:2px;background:#ccdcd5}.plan-stop:last-child:before{right:calc(100% - 14px)}.plan-dot{position:absolute;top:1px;left:0;width:14px;height:14px;border-radius:50%;background:white;border:2px solid #93aba0;box-sizing:border-box}.is-current .plan-dot{background:#11735a;border-color:#11735a;box-shadow:0 0 0 5px #d6eee4}.plan-index{font-size:11px;letter-spacing:.1em;color:#658276;font-weight:700}.plan-label{font-weight:650;line-height:1.3;overflow-wrap:anywhere}.plan-now{font-size:12px;font-weight:700;color:#11684f}.plan-current{border-top:1px solid #e3ece7;padding-top:16px;margin-top:12px}.plan-current p{margin:4px 0 0;font-weight:650}.plan-warning{color:#795218;font-size:14px}.plan-scroll:focus-visible{outline:2px solid #11735a;outline-offset:3px}@media(max-width:600px){body{margin:1.5rem auto}.plan-map{padding:18px}.plan-stop{width:165px}}</style><body><a href="/">Проекты</a>' + body + '</body></html>'
            mobile_timeline = '.plan-tree details{margin:.5rem 0 .5rem 1rem}.plan-selected{font-weight:700;color:#11684f}.material{white-space:pre-wrap;overflow-wrap:anywhere}input[type=checkbox]{display:inline;width:auto} @media(max-width:600px){.plan-scroll{overflow-x:visible}.plan-track{flex-direction:column;min-width:0}.plan-stop{width:auto;padding:0 0 24px 32px}.plan-stop:before{top:0;bottom:0;left:6px;right:auto;width:2px;height:auto}.plan-stop:last-child:before{right:auto;bottom:calc(100% - 14px)}.plan-dot{top:3px}}'
            run_styles = '''
                .run-list { padding-left: 1.3rem; overflow-wrap: anywhere; }
                .run-list li { padding: .35rem 0; }
                .run-text { white-space: pre-wrap; overflow-wrap: anywhere; }
                .run-text + ul, section li, nav, h1 { overflow-wrap: anywhere; }
                section:has(> .run-text) { margin-top: 1.8rem; border-top: 1px solid #cbd9d3; }
            '''
            page = page.replace('</style>', mobile_timeline + run_styles + '</style>', 1)
            data = page.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            host = self.headers.get('Host', '')
            if not self.local_host() or self.headers.get('Origin') != 'http://' + host:
                self.send_error(403)
                return
            content_type = self.headers.get_content_type()
            if content_type not in ('application/x-www-form-urlencoded', 'multipart/form-data'):
                self.send_error(415)
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                route = urlsplit(self.path).path
                maximum = 5_000_000 if route == '/topic-document' and content_type == 'multipart/form-data' else 65536
                if length <= 0 or length > maximum:
                    raise ValueError('Недопустимый размер формы')
                data = self.rfile.read(length)
                if content_type == 'multipart/form-data':
                    if route != '/topic-document':
                        raise ValueError('Неизвестная операция загрузки')
                    message = BytesParser(policy=policy.default).parsebytes(
                        ('Content-Type: ' + self.headers['Content-Type'] + '\r\nMIME-Version: 1.0\r\n\r\n').encode('ascii') + data)
                    if not message.is_multipart():
                        raise ValueError('Некорректная форма')
                    values = {}
                    seen_fields = set()
                    for part in message.iter_parts():
                        name = part.get_param('name', header='content-disposition')
                        if not name or name in seen_fields or name not in ('project', 'topic', 'kind', 'revision', 'file'):
                            raise ValueError('Некорректные поля формы')
                        seen_fields.add(name)
                        payload = part.get_payload(decode=True)
                        if not isinstance(payload, bytes):
                            raise ValueError('Некорректное содержимое формы')
                        if name == 'file':
                            filename = part.get_filename() or ''
                            if Path(filename).suffix.lower() not in ('.md', '.txt'):
                                raise ValueError('Выберите файл .md или .txt')
                            values['content'] = payload.decode('utf-8-sig')
                        else:
                            values[name] = payload.decode('utf-8')
                else:
                    form = parse_qs(data.decode('utf-8'), keep_blank_values=True, max_num_fields=30)
                    values = {key: val[0] for key, val in form.items()}
                project = submit_form(ledger, route, values)
                instance = ledger.for_project(project) if isinstance(ledger, ProjectStore) else ledger
            except (ValueError, UnicodeError, RuntimeError, OSError, sqlite3.Error) as exc:
                self.send_error(400, explain=str(exc))
                return
            with instance.connect() as db:
                project_id = instance.resolve_project(project)
                name = db.execute('SELECT display_name FROM projects WHERE id=?', (project_id,)).fetchone()
                owner = db.execute('SELECT topic FROM material_topics WHERE project=?', (project_id,)).fetchone()
            location = '/?project=' + quote(name['display_name'] if name else project, safe='')
            if route in ('/topic-plan', '/topic-document'):
                location += '&topic=' + quote(values['topic'], safe='')
            if owner and route in ('/plan', '/step', '/source', '/report', '/material-topic'):
                location += '&topic=' + quote(owner['topic'], safe='')
            self.send_response(303)
            self.send_header('Location', location)
            self.send_header('Content-Length', '0')
            self.end_headers()

    return Handler


def main():
    ThreadingHTTPServer(('127.0.0.1', 8765), make_handler(open_ledger())).serve_forever()


if __name__ == '__main__':
    main()
