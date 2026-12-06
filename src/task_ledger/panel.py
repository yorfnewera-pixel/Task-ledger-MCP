"""Отображение плана и зарегистрированных отчётов без чтения их содержимого."""

import re
from pathlib import Path
from urllib.parse import quote, urlsplit

from .projection import _clear_marker, _slug, _within_root
from .dashboard import e


def plan_tree(project, steps):
    by_id = {s['id']: s for s in steps}
    chain, seen = [], set()
    node = by_id.get(project['current_step'])
    while node and node['id'] not in seen:
        seen.add(node['id'])
        chain.append(node)
        node = by_id.get(node['parent_step'])
    chain.reverse()

    def render_file(path, relevant):
        try:
            file = _within_root(Path(project['root']).resolve(), path)
            if file.stat().st_size > 1_000_000:
                raise ValueError('План слишком большой')
            text, _ = _clear_marker(file.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError):
            return '<p class="plan-warning">Не удалось прочитать план.</p>'
        sections, current, fence, last_item = [], None, None, None
        for line in text.splitlines():
            marker = re.match(r'^\s*(`{3,}|~{3,})', line)
            if marker:
                symbol = marker.group(1)[0]
                fence = None if fence == symbol else (symbol if fence is None else fence)
                continue
            if fence:
                continue
            heading = re.match(r'^(#{1,6})\s+(.+?)\s*#*\s*$', line)
            if heading:
                current = {'level': len(heading[1]), 'title': heading[2], 'items': []}
                sections.append(current)
                last_item = None
            elif current:
                item = re.match(r'^\s*(?:[-+*]|\d+[.)])\s+(.+?)\s*$', line)
                if item:
                    last_item = [item[1], item[1]]
                    current['items'].append(last_item)
                elif last_item and re.match(r'^\s+\S', line):
                    last_item[1] += ' ' + line.strip()
                elif line.strip():
                    last_item = None
        if not sections:
            return '<p class="plan-warning">В плане не найдены заголовки.</p>'
        active = relevant[-1] if relevant else None
        matches = [section for section in sections if active and _slug(section['title']) == active['anchor']]
        selected = matches[0] if len(matches) == 1 else None
        item_ok = active is not None and selected is not None and (not active['item_text'] or sum(item[0] == active['item_text'] for item in selected['items']) == 1)
        result = []
        if active and not item_ok:
            result.append('<p class="plan-warning">Не удалось однозначно определить пункт плана: ' + e(active['title']) + '.</p>')
        # Раскрываем все заголовки-предки найденного раздела.
        stack = []
        for section in sections:
            while stack and stack[-1]['level'] >= section['level']:
                result.append('</details>')
                stack.pop()
            section['ancestors'] = list(stack)
            opened = item_ok and (section is selected or section in selected['ancestors']) if selected and 'ancestors' in selected else section is selected and item_ok
            # Для будущего выбранного раздела определяем предков по порядку заголовков.
            if item_ok and selected and section is not selected:
                pos, target = sections.index(section), sections.index(selected)
                opened = pos < target and section['level'] < selected['level'] and all(x['level'] > section['level'] for x in sections[pos + 1:target])
            result.append(f'<details{" open" if opened else ""}><summary>{e(section["title"])}</summary>')
            stack.append(section)
            if section['items']:
                result.append('<ul>')
                for first_line, item_text in section['items']:
                    active_item = bool(active and item_ok and section is selected and first_line == active['item_text'])
                    result.append(f'<li{" class=plan-selected" if active_item else ""}>{e(item_text)}</li>')
                result.append('</ul>')
            for step in relevant:
                if step['parent_step'] and section is selected and step is not active:
                    result.append(f'<p>{e(step["title"])}</p>')
        result.extend('</details>' for _ in stack)
        return ''.join(result)

    result = ['<section class="plan-tree"><h2>План проекта</h2>', render_file(project['plan'], [s for s in chain if not s['plan_path']])]
    for step in chain:
        if step['plan_path']:
            result.append(f'<details open><summary>{e(step["title"])} — вложенный план</summary>')
            result.append(render_file(step['plan_path'], [step]))
            result.append('</details>')
    result.append('</section>')
    return ''.join(result)


def source_label(project, source):
    location = source['location']
    parsed = urlsplit(location)
    if parsed.scheme.lower() in ('http', 'https') and parsed.netloc:
        return f'<a href="{e(location)}">{e(source["title"])}</a>'
    if source['kind'].lower() in ('markdown', 'md') or (source['kind'].lower() == 'text' and Path(location).suffix.lower() in ('.md', '.txt')):
        try:
            path = _within_root(Path(project['root']).resolve(), location)
            if path.is_file():
                href = '/material?project=' + quote(project['id'], safe='') + '&source=' + quote(source['id'], safe='')
                return f'<a href="{e(href)}">{e(source["title"])}</a>'
        except (OSError, ValueError):
            pass
    return f'{e(source["title"])} — {e(location)}'


def reports(project, sources, links):
    report_sources = {s['id']: s for s in sources if s['is_report']}
    by_source = {key: [] for key in report_sources}
    for link in links:
        if link['source'] in by_source:
            by_source[link['source']].append(link)
    current = 'step:' + str(project['current_step']) if project['current_step'] else None
    parts = ['<section><h2>Отчёты по шагу</h2><ul>']
    found = False
    for source_id, source_links in by_source.items():
        for link in source_links:
            if link['target'] == current:
                found = True
                parts.append(f'<li>{source_label(project, report_sources[source_id])} — {e(link["purpose"])}</li>')
    if not found:
        parts.append('<li>К этому шагу пока не привязаны отчёты</li>')
    parts.append('</ul></section><section><h2>Все отчёты проекта</h2><ul>')
    for source_id, source in report_sources.items():
        bindings = '; '.join(e(link['target']) + (': ' + e(link['purpose']) if link['purpose'] else '') for link in by_source[source_id])
        parts.append(f'<li>{source_label(project, source)}<br><small>{bindings}</small></li>')
    if not report_sources:
        parts.append('<li>Отчётов пока нет</li>')
    parts.append('</ul></section>')
    return ''.join(parts)
