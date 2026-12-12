"""Локальный подсчёт совпадений в результатах темы и связанных материалах."""

import argparse
import io
import json
import re
import sqlite3
import tempfile
from pathlib import Path

from .materials import _local_file
from .topic_documents import contract_paths


def count_stream(stream, query):
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    count = 0
    buffer = ''
    while chunk := stream.read(65536):
        buffer += chunk
        safe = max(0, len(buffer) - len(query) + 1)
        end = 0
        for match in pattern.finditer(buffer):
            if match.start() >= safe:
                break
            count += 1
            end = match.end()
        buffer = buffer[max(safe, end):]
    return count + sum(1 for _ in pattern.finditer(buffer))


def scan(database, project, topic, query, tasks=None, version=None):
    if not query or '\n' in query or '\r' in query:
        raise ValueError('Укажите непустую строку поиска')
    uri = Path(database).resolve(strict=True).as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute('BEGIN')
        row = db.execute('SELECT id,root FROM projects WHERE id=? OR display_name=?', (project, project)).fetchone()
        if not row:
            raise ValueError('Проект не найден')
        project = row['id']
        root = Path(row['root']).resolve(strict=True)
        if not db.execute('SELECT 1 FROM topics WHERE project=? AND id=?', (project, topic)).fetchone():
            raise ValueError('Тема не найдена')
        topic_tasks = {r['task'] for r in db.execute(
            'SELECT task FROM task_topics WHERE project=? AND topic=? UNION SELECT task FROM submission_topics WHERE project=? AND topic=?',
            (project, topic, project, topic))}
        if tasks:
            unknown = set(tasks) - topic_tasks
            if unknown:
                raise ValueError('Задачи отсутствуют в теме: ' + ', '.join(sorted(unknown)))
            topic_tasks &= set(tasks)
        cache = {}
        results = []
        empty_tasks = []
        task_materials = []
        documents = {}
        contracts = contract_paths(db, project, topic)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_documents'").fetchone():
            for doc in db.execute('SELECT id,kind,content FROM topic_documents WHERE project=? AND topic=?', (project, topic)):
                canonical = 'document:' + doc['id']
                documents[canonical] = (canonical, doc['content'])
                if doc['kind'] == 'plan':
                    paths = [r['path'] for r in db.execute('SELECT path FROM topic_plans WHERE project=? AND topic=?', (project, topic))]
                else:
                    paths = contracts
                for path in paths:
                    key = path.replace('\\', '/').casefold()
                    if key in documents and documents[key][0] != canonical:
                        raise ValueError('Неоднозначный путь документа: ' + path)
                    documents[key] = (canonical, doc['content'])

        def inspect(location):
            document = documents.get(location.replace('\\', '/').casefold())
            key = document[0] if document else location
            if key not in cache:
                try:
                    if document:
                        stream = io.StringIO(document[1])
                    else:
                        stream = _local_file(root, location).open(encoding='utf-8-sig')
                    with stream:
                        cache[key] = {'status': 'checked', 'matches': count_stream(stream, query)}
                except (ValueError, OSError, UnicodeError) as exc:
                    cache[key] = {'status': 'skipped', 'reason': str(exc)}
            return {'path': location, **cache[key]}

        topic_materials = [inspect(r['location']) for r in db.execute('''SELECT DISTINCT s.location FROM sources s
            JOIN links l ON l.project=s.project AND l.source=s.id WHERE l.project=? AND l.target=?''',
            (project, 'topic:' + topic))]
        linked = {documents.get(item['path'].replace('\\', '/').casefold(), (item['path'], ''))[0]
                  for item in topic_materials}
        for key, (canonical, _) in documents.items():
            if key == canonical and canonical not in linked:
                topic_materials.append(inspect(canonical))
        for task in sorted(topic_tasks):
            task_locations = [r['location'] for r in db.execute('''SELECT s.location FROM sources s JOIN links l
                ON l.project=s.project AND l.source=s.id WHERE l.project=? AND l.target=?''',
                (project, 'task:' + task))]
            task_materials.append({'task': task, 'materials': [inspect(location) for location in dict.fromkeys(task_locations)]})
            task_topic = db.execute('SELECT 1 FROM task_topics WHERE project=? AND topic=? AND task=?',
                                    (project, topic, task)).fetchone()
            versions = db.execute('''SELECT s.* FROM submissions s WHERE s.project=? AND s.task=?
                AND (? IS NULL OR s.version=?) AND (? OR EXISTS
                (SELECT 1 FROM submission_topics t WHERE t.project=s.project AND t.task=s.task
                 AND t.version=s.version AND t.topic=?)) ORDER BY s.version''',
                (project, task, version, version, bool(task_topic), topic)).fetchall()
            if not versions:
                empty_tasks.append(task)
            for item in versions:
                v = item['version']
                text = item['summary'] + '\n' + item['limitations']
                matches = len(re.findall(re.escape(query), text, re.IGNORECASE))
                locations = list(json.loads(item['evidence']))
                locations.extend(r['location'] for r in db.execute('''SELECT s.location FROM sources s JOIN links l
                    ON l.project=s.project AND l.source=s.id WHERE l.project=? AND l.target IN (?,?)''',
                    (project, 'task:' + task, f'submission:{task}:{v}')))
                for review in db.execute('SELECT id,evidence FROM reviews WHERE project=? AND task=? AND version=?',
                                         (project, task, v)):
                    locations.extend(json.loads(review['evidence']))
                    locations.extend(r['location'] for r in db.execute('''SELECT s.location FROM sources s JOIN links l
                        ON l.project=s.project AND l.source=s.id WHERE l.project=? AND l.target=?''',
                        (project, 'review:' + str(review['id']))))
                files = []
                for location in dict.fromkeys(locations):
                    files.append(inspect(location))
                links = [dict(r) for r in db.execute('''SELECT earlier_task,earlier_version,later_task,later_version,explanation
                    FROM result_links WHERE project=? AND ((earlier_task=? AND earlier_version=?)
                    OR (later_task=? AND later_version=?))''', (project, task, v, task, v))]
                results.append({'task': task, 'version': v, 'text_matches': matches, 'materials': files, 'links': links})
        return {'project': project, 'topic': topic, 'query': query, 'task_filter': tasks, 'version_filter': version,
                'tasks': len(topic_tasks), 'results': len(results), 'tasks_without_selected_results': empty_tasks,
                'text_matches': sum(r['text_matches'] for r in results), 'unique_materials': len(cache),
                'checked_materials': sum(v['status'] == 'checked' for v in cache.values()),
                'skipped_materials': sum(v['status'] == 'skipped' for v in cache.values()),
                'material_matches': sum(v.get('matches', 0) for v in cache.values()),
                'topic_materials': topic_materials, 'task_materials': task_materials, 'details': results}
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description='Поиск по результатам и связанным материалам темы')
    parser.add_argument('database')
    parser.add_argument('project')
    parser.add_argument('topic')
    parser.add_argument('query')
    parser.add_argument('--task', action='append', dest='tasks')
    parser.add_argument('--version', type=int)
    parser.add_argument('--detail-output')
    args = parser.parse_args()
    result = scan(args.database, args.project, args.topic, args.query, args.tasks, args.version)
    if (len(result['details']) > 30 or result['unique_materials'] > 30
            or len(result['task_materials']) > 30
            or len(json.dumps(result, ensure_ascii=False)) > 50000 or args.detail_output):
        details = {'results': result['details'], 'topic_materials': result['topic_materials'],
                   'task_materials': result['task_materials'],
                   'tasks_without_selected_results': result['tasks_without_selected_results']}
        if args.detail_output:
            path = Path(args.detail_output)
            with path.open('x', encoding='utf-8') as out:
                json.dump(details, out, ensure_ascii=False, indent=2)
        else:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', suffix='.json', prefix='ledger-scan-', delete=False) as out:
                json.dump(details, out, ensure_ascii=False, indent=2)
                path = Path(out.name)
        result['details'] = []
        result['topic_materials'] = []
        result['task_materials'] = []
        result['tasks_without_selected_results_count'] = len(result['tasks_without_selected_results'])
        result['tasks_without_selected_results'] = []
        result['detail_path'] = str(path.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
