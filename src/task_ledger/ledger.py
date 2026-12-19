import json
import hashlib
import sqlite3
import re
from io import StringIO
from pathlib import Path

from . import research

class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class Ledger:
    def __init__(self, path):
        self.path = str(path)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, root TEXT NOT NULL, plan TEXT NOT NULL, current_step TEXT);
                CREATE TABLE IF NOT EXISTS steps(project TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, anchor TEXT NOT NULL DEFAULT '', PRIMARY KEY(project,id), FOREIGN KEY(project) REFERENCES projects(id));
                CREATE TABLE IF NOT EXISTS tasks(project TEXT NOT NULL, id TEXT NOT NULL, step TEXT, PRIMARY KEY(project,id), FOREIGN KEY(project) REFERENCES projects(id), FOREIGN KEY(project,step) REFERENCES steps(project,id));
                CREATE TABLE IF NOT EXISTS assignments(id INTEGER PRIMARY KEY, project TEXT NOT NULL, task TEXT NOT NULL, role TEXT NOT NULL, brief TEXT NOT NULL, criterion TEXT NOT NULL, version INTEGER, FOREIGN KEY(project,task) REFERENCES tasks(project,id));
                CREATE TABLE IF NOT EXISTS submissions(project TEXT NOT NULL, task TEXT NOT NULL, version INTEGER NOT NULL, summary TEXT NOT NULL, limitations TEXT NOT NULL, evidence TEXT NOT NULL, PRIMARY KEY(project,task,version), FOREIGN KEY(project,task) REFERENCES tasks(project,id));
                CREATE TABLE IF NOT EXISTS result_links(project TEXT NOT NULL, earlier_task TEXT NOT NULL, earlier_version INTEGER NOT NULL, later_task TEXT NOT NULL, later_version INTEGER NOT NULL, explanation TEXT NOT NULL, PRIMARY KEY(project,earlier_task,earlier_version,later_task,later_version), FOREIGN KEY(project,earlier_task,earlier_version) REFERENCES submissions(project,task,version), FOREIGN KEY(project,later_task,later_version) REFERENCES submissions(project,task,version));
                CREATE INDEX IF NOT EXISTS result_links_later ON result_links(project,later_task,later_version);
                CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY, project TEXT NOT NULL, task TEXT NOT NULL, version INTEGER NOT NULL, verdict TEXT NOT NULL, summary TEXT NOT NULL, evidence TEXT NOT NULL, FOREIGN KEY(project,task,version) REFERENCES submissions(project,task,version));
                CREATE TABLE IF NOT EXISTS operations(project TEXT NOT NULL, request_id TEXT NOT NULL, payload TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(project,request_id));
                CREATE TABLE IF NOT EXISTS notes(project TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY(project,id), FOREIGN KEY(project) REFERENCES projects(id));
                CREATE TABLE IF NOT EXISTS required_notes(project TEXT NOT NULL, note TEXT NOT NULL, PRIMARY KEY(project,note), FOREIGN KEY(project,note) REFERENCES notes(project,id));
                CREATE TABLE IF NOT EXISTS topics(project TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL, PRIMARY KEY(project,id), FOREIGN KEY(project) REFERENCES projects(id));
                CREATE TABLE IF NOT EXISTS material_topics(
                    project TEXT PRIMARY KEY, topic TEXT NOT NULL,
                    FOREIGN KEY(project,topic) REFERENCES topics(project,id)
                );
                CREATE TABLE IF NOT EXISTS topic_plans(
                    project TEXT NOT NULL, topic TEXT NOT NULL, path TEXT NOT NULL,
                    PRIMARY KEY(project,topic), FOREIGN KEY(project,topic) REFERENCES topics(project,id)
                );
                CREATE TABLE IF NOT EXISTS task_topics(project TEXT NOT NULL, task TEXT NOT NULL, topic TEXT NOT NULL, PRIMARY KEY(project,task), FOREIGN KEY(project,task) REFERENCES tasks(project,id), FOREIGN KEY(project,topic) REFERENCES topics(project,id));
                CREATE TABLE IF NOT EXISTS note_topics(project TEXT NOT NULL, note TEXT NOT NULL, topic TEXT NOT NULL, PRIMARY KEY(project,note), FOREIGN KEY(project,note) REFERENCES notes(project,id), FOREIGN KEY(project,topic) REFERENCES topics(project,id));
                CREATE TABLE IF NOT EXISTS submission_topics(project TEXT NOT NULL, task TEXT NOT NULL, version INTEGER NOT NULL, topic TEXT NOT NULL, primary_topic INTEGER NOT NULL, explanation TEXT NOT NULL, PRIMARY KEY(project,task,version,topic), FOREIGN KEY(project,task,version) REFERENCES submissions(project,task,version), FOREIGN KEY(project,topic) REFERENCES topics(project,id));
                CREATE TABLE IF NOT EXISTS projections(project TEXT PRIMARY KEY, summary TEXT NOT NULL, FOREIGN KEY(project) REFERENCES projects(id));
                CREATE TABLE IF NOT EXISTS migrations(project TEXT PRIMARY KEY, payload TEXT NOT NULL, FOREIGN KEY(project) REFERENCES projects(id));
                CREATE TABLE IF NOT EXISTS migration_backups(id INTEGER PRIMARY KEY, project TEXT NOT NULL, payload TEXT NOT NULL, FOREIGN KEY(project) REFERENCES projects(id));
                CREATE TABLE IF NOT EXISTS sources(project TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL, location TEXT NOT NULL, revision TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', PRIMARY KEY(project,id), FOREIGN KEY(project) REFERENCES projects(id));
                CREATE TABLE IF NOT EXISTS links(id INTEGER PRIMARY KEY, project TEXT NOT NULL, target TEXT NOT NULL, source TEXT NOT NULL, locator TEXT NOT NULL, purpose TEXT NOT NULL, FOREIGN KEY(project,source) REFERENCES sources(project,id));
                CREATE VIRTUAL TABLE IF NOT EXISTS source_index USING fts5(project UNINDEXED, link_id UNINDEXED, title, locator, description, purpose, tokenize='unicode61');
            ''')
            db.execute('BEGIN IMMEDIATE')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(steps)')}
            for name, declaration in (('parent_step', 'TEXT'), ('plan_path', "TEXT NOT NULL DEFAULT ''"), ('item_text', "TEXT NOT NULL DEFAULT ''")):
                if name not in columns:
                    db.execute(f'ALTER TABLE steps ADD COLUMN {name} {declaration}')

            if 'is_report' not in {row['name'] for row in db.execute('PRAGMA table_info(sources)')}:
                db.execute('ALTER TABLE sources ADD COLUMN is_report INTEGER NOT NULL DEFAULT 0')
            if 'display_name' not in {row['name'] for row in db.execute('PRAGMA table_info(projects)')}:
                db.execute('ALTER TABLE projects ADD COLUMN display_name TEXT')
            db.execute('UPDATE projects SET display_name=id WHERE display_name IS NULL')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS project_display_name ON projects(display_name)')
            from .topic_documents import initialize
            initialize(db)
            research.initialize(db)
        self._migrate_tasks()
        self.research = research.Research(self)

    def _migrate_tasks(self):
        with self.connect() as db:
            db.execute('PRAGMA foreign_keys=OFF')
            db.execute('BEGIN IMMEDIATE')
            columns = {row['name']: row for row in db.execute('PRAGMA table_info(tasks)')}
            if columns['step']['notnull']:
                db.execute('CREATE TABLE tasks_new(project TEXT NOT NULL, id TEXT NOT NULL, step TEXT, PRIMARY KEY(project,id), FOREIGN KEY(project) REFERENCES projects(id), FOREIGN KEY(project,step) REFERENCES steps(project,id))')
                db.execute('INSERT INTO tasks_new(rowid,project,id,step) SELECT rowid,project,id,step FROM tasks ORDER BY rowid')
                db.execute('DROP TABLE tasks')
                db.execute('ALTER TABLE tasks_new RENAME TO tasks')
                if db.execute('PRAGMA foreign_key_check').fetchone():
                    raise ValueError('Миграция задач нарушает ссылки базы данных')

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30, factory=ClosingConnection)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=30000')
        return db

    @staticmethod
    def _project_index(db, project):
        table = 'source_idx_' + hashlib.sha256(project.encode('utf-8')).hexdigest()
        exists = db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?', ('table', table)).fetchone()
        if not exists:
            db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5(link_id UNINDEXED, title, locator, description, purpose, tokenize='unicode61')")
            db.execute(f'INSERT INTO {table} SELECT l.id,s.title,l.locator,s.description,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=?', (project,))
        return table

    def register_project(self, project, root, plan=None):
        name = Path(root.rstrip('/\\')).name
        if not name:
            raise ValueError('Не удалось определить имя папки проекта')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            row = db.execute('SELECT root,plan FROM projects WHERE id=?', (project,)).fetchone()
            if row:
                if row['root'] != root or (plan is not None and row['plan'] != plan):
                    raise ValueError('Проект уже зарегистрирован с другими параметрами')
            else:
                if db.execute('SELECT 1 FROM projects WHERE id IN (?,?) OR display_name IN (?,?)', (project, name, project, name)).fetchone():
                    raise ValueError('Имя проекта уже занято')
                db.execute('INSERT INTO projects(id,root,plan,display_name) VALUES(?,?,?,?)', (project, root, plan or '', name))

    def resolve_project(self, project):
        with self.connect() as db:
            row = db.execute('SELECT id FROM projects WHERE id=? OR display_name=?', (project, project)).fetchone()
            if not row:
                raise ValueError('Проект не найден')
            return row['id']

    def list_projects(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT display_name AS name, root FROM projects ORDER BY display_name')]

    def use_folder_name(self, project):
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()
            name = Path(row['root'].rstrip('/\\')).name
            if not name:
                raise ValueError('Не удалось определить имя папки проекта')
            if db.execute('SELECT 1 FROM projects WHERE id<>? AND (id=? OR display_name=?)', (project, name, name)).fetchone():
                raise ValueError('Имя папки уже занято другим проектом')
            db.execute('UPDATE projects SET display_name=? WHERE id=?', (name, project))
            return name

    def register_step(self, project, step, title, anchor='', parent_step=None, plan_path='', item_text=''):
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            if not step or any(c in step for c in '\r\n<>'):
                raise ValueError('Некорректный ID шага')
            if parent_step == step or (parent_step and not db.execute('SELECT 1 FROM steps WHERE project=? AND id=?', (project, parent_step)).fetchone()):
                raise ValueError('Родительский шаг не найден')
            if item_text and ('\n' in item_text or '\r' in item_text or not anchor):
                raise ValueError('Для пункта укажите заголовок раздела и текст первой строки')
            row = db.execute('SELECT title,anchor,parent_step,plan_path,item_text FROM steps WHERE project=? AND id=?', (project, step)).fetchone()
            if row:
                if (row['title'], row['anchor'], row['parent_step'], row['plan_path'], row['item_text']) != (title, anchor, parent_step, plan_path, item_text):
                    raise ValueError('Шаг уже зарегистрирован с другими параметрами')
            else:
                db.execute('INSERT INTO steps(project,id,title,anchor,parent_step,plan_path,item_text) VALUES(?,?,?,?,?,?,?)', (project, step, title, anchor, parent_step, plan_path, item_text))

    def _write(self, project, request_id, payload, operation):
        if not request_id or not request_id.strip():
            raise ValueError('Требуется непустой request_id')
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            old = db.execute('SELECT payload,result FROM operations WHERE project=? AND request_id=?', (project, request_id)).fetchone()
            if old:
                if old['payload'] != encoded:
                    raise ValueError('request_id уже использован с другими данными')
                result = json.loads(old['result'])
            else:
                result = operation(db)
                db.execute('INSERT INTO operations VALUES(?,?,?,?)', (project, request_id, encoded, json.dumps(result, ensure_ascii=False)))
            sync = payload[0] in ('step', 'assign', 'submit', 'review', 'note', 'link', 'update_link', 'update_source') and db.execute('SELECT 1 FROM projections WHERE project=?', (project,)).fetchone()
        if sync:
            from .projection import reconcile
            try:
                reconcile(self, project)
            except (OSError, ValueError) as exc:
                raise RuntimeError('Данные сохранены, но Markdown не обновлён; повторите запрос или восстановите отображения') from exc
        return result

    @staticmethod
    def _ensure_no_migration(db, project):
        if db.execute('SELECT 1 FROM migrations WHERE project=?', (project,)).fetchone():
            raise RuntimeError('Перенос проекта не завершён: сначала восстановите его')

    def set_current_step(self, project, step, reason, request_id):
        project = self.resolve_project(project)
        def write(db):
            if not db.execute('SELECT 1 FROM steps WHERE project=? AND id=?', (project, step)).fetchone():
                raise ValueError('Шаг не найден')
            db.execute('UPDATE projects SET current_step=? WHERE id=?', (step, project))
            return {'step': step, 'reason': reason}
        return self._write(project, request_id, ['step', step, reason], write)

    def assign(self, project, role, step, brief, criterion, request_id, task=None, version=None, topic=None):
        project = self.resolve_project(project)
        def write(db):
            if topic is not None:
                self._check_topic(db, project, topic)
            task_id = task
            if not task_id:
                task_id = str(db.execute('SELECT COALESCE(MAX(CAST(id AS INTEGER)),0)+1 FROM tasks WHERE project=?', (project,)).fetchone()[0])
            existing = db.execute('SELECT step FROM tasks WHERE project=? AND id=?', (project, task_id)).fetchone()
            if step is not None and not db.execute('SELECT 1 FROM steps WHERE project=? AND id=?', (project, step)).fetchone():
                raise ValueError(f'Шаг «{step}» не зарегистрирован в проекте. Для задачи в теме опустите step или зарегистрируйте шаг через register_step.')
            if existing and step is not None and existing['step'] != step:
                raise ValueError('Задание относится к другому шагу')
            if not existing:
                if step is None and topic is None:
                    raise ValueError('Для новой задачи укажите тему или зарегистрированный шаг')
                db.execute('INSERT INTO tasks VALUES(?,?,?)', (project, task_id, step))
            if version is not None and not db.execute('SELECT 1 FROM submissions WHERE project=? AND task=? AND version=?', (project, task_id, version)).fetchone():
                raise ValueError('Версия сдачи не найдена')
            db.execute('INSERT INTO assignments(project,task,role,brief,criterion,version) VALUES(?,?,?,?,?,?)', (project, task_id, role, brief, criterion, version))
            if topic is not None:
                db.execute('INSERT INTO task_topics VALUES(?,?,?) ON CONFLICT(project,task) DO UPDATE SET topic=excluded.topic', (project, task_id, topic))
            return {'task': task_id, 'version': version}
        payload = ['assign', role, step, brief, criterion, task, version]
        return self._write(project, request_id, payload if topic is None else payload + [topic], write)

    def submit(self, project, task, summary, limitations, evidence, request_id, topic=None, affected_topics=None):
        project = self.resolve_project(project)
        def write(db):
            primary = topic
            if primary is None:
                row = db.execute('SELECT topic FROM task_topics WHERE project=? AND task=?', (project, task)).fetchone()
                primary = row['topic'] if row else None
            if primary is not None:
                self._check_topic(db, project, primary)
            for other, explanation in (affected_topics or {}).items():
                self._check_topic(db, project, other)
                if other == primary or not isinstance(explanation, str) or not explanation.strip():
                    raise ValueError('Для каждой дополнительной темы требуется непустое пояснение; основная тема не повторяется')
            version = db.execute('SELECT COALESCE(MAX(version),0)+1 FROM submissions WHERE project=? AND task=?', (project, task)).fetchone()[0]
            db.execute('INSERT INTO submissions VALUES(?,?,?,?,?,?)', (project, task, version, summary, limitations, json.dumps(evidence, ensure_ascii=False)))
            if primary is not None:
                db.execute('INSERT INTO submission_topics VALUES(?,?,?,?,?,?)', (project, task, version, primary, 1, ''))
            for other, explanation in (affected_topics or {}).items():
                db.execute('INSERT INTO submission_topics VALUES(?,?,?,?,?,?)', (project, task, version, other, 0, explanation))
            return {'task': task, 'version': version}
        payload = ['submit', task, summary, limitations, evidence]
        return self._write(project, request_id, payload if topic is None and not affected_topics else payload + [topic, affected_topics or {}], write)

    def link_results(self, project, earlier_task, earlier_version, later_task, later_version, explanation, request_id):
        project = self.resolve_project(project)
        earlier_task = str(earlier_task).removeprefix('task:')
        later_task = str(later_task).removeprefix('task:')
        if not isinstance(explanation, str) or not explanation.strip():
            raise ValueError('Требуется непустое пояснение')
        if (earlier_task, earlier_version) == (later_task, later_version):
            raise ValueError('Нельзя связать версию с самой собой')
        def write(db):
            for task, version in ((earlier_task, earlier_version), (later_task, later_version)):
                if not db.execute('SELECT 1 FROM submissions WHERE project=? AND task=? AND version=?', (project, task, version)).fetchone():
                    raise ValueError('Версия результата не найдена')
            key = (project, earlier_task, earlier_version, later_task, later_version)
            old = db.execute('SELECT explanation FROM result_links WHERE project=? AND earlier_task=? AND earlier_version=? AND later_task=? AND later_version=?', key).fetchone()
            if old and old['explanation'] != explanation:
                raise ValueError('Связь уже существует с другим пояснением')
            if not old:
                db.execute('INSERT INTO result_links VALUES(?,?,?,?,?,?)', (*key, explanation))
            return {'earlier_task': earlier_task, 'earlier_version': earlier_version, 'later_task': later_task, 'later_version': later_version, 'explanation': explanation}
        return self._write(project, request_id, ['link_results', earlier_task, earlier_version, later_task, later_version, explanation], write)

    def review(self, project, task, version, verdict, summary, evidence, request_id):
        project = self.resolve_project(project)
        def write(db):
            cur = db.execute('INSERT INTO reviews(project,task,version,verdict,summary,evidence) VALUES(?,?,?,?,?,?)', (project, task, version, verdict, summary, json.dumps(evidence, ensure_ascii=False)))
            return {'review': cur.lastrowid, 'task': task, 'version': version}
        return self._write(project, request_id, ['review', task, version, verdict, summary, evidence], write)

    def get_context(self, project, role=None, topic=None, *, include_root=False):
        project = self.resolve_project(project)
        if topic is not None:
            return self._topic_context(project, topic, include_root=include_root)
        with self.connect() as db:
            db.execute('BEGIN')
            p = db.execute('SELECT p.id,p.display_name,p.root,p.current_step,s.title FROM projects p LEFT JOIN steps s ON s.project=p.id AND s.id=p.current_step WHERE p.id=?', (project,)).fetchone()
            if not p:
                raise ValueError('Проект не найден')
            lines = [f"Каталог проекта: {p['root']}"] if include_root else []
            lines.append(f"Проект: {p['display_name']}")
            if p['current_step']:
                lines[-1] += f"; шаг: {p['current_step']} — {p['title'] or ''}"
            for item in db.execute('SELECT id,title,description FROM topics WHERE project=? ORDER BY rowid', (project,)):
                lines.append(f"Тема {item['id']}: {item['title']} — {item['description']}")
            tasks = db.execute('SELECT * FROM tasks WHERE project=? ORDER BY rowid', (project,)).fetchall()
            for task in tasks:
                task_id = task['id']
                step_label = f" · шаг {task['step']}" if task['step'] is not None else ''
                lines.append(f"Задача {task_id}{step_label} · task:{task_id}")
                assignment = db.execute('SELECT * FROM assignments WHERE project=? AND task=? ORDER BY id DESC LIMIT 1', (project, task_id)).fetchone()
                if assignment:
                    lines.append(f"Описание: {assignment['brief']}\nУсловие завершения: {assignment['criterion']}")
                result = db.execute('SELECT * FROM submissions WHERE project=? AND task=? ORDER BY version DESC LIMIT 1', (project, task_id)).fetchone()
                if result:
                    lines.append(f"Результат v{result['version']}: {result['summary']}\nОграничения: {result['limitations']}")
                    lines.extend(f"Подтверждение: {item}" for item in json.loads(result['evidence']))
                for review in db.execute('SELECT r.* FROM reviews r WHERE r.project=? AND r.task=? AND r.id=(SELECT MAX(r2.id) FROM reviews r2 WHERE r2.project=r.project AND r2.task=r.task AND r2.version=r.version) ORDER BY r.version', (project, task_id)):
                    lines.append(f"Проверка результата v{review['version']}: {review['verdict']} — {review['summary']}")
                    lines.extend(f"Подтверждение проверки: {item}" for item in json.loads(review['evidence']))
            notes = db.execute("SELECT id,title,body,status FROM notes WHERE project=? AND status IN ('open','info') ORDER BY status,id", (project,)).fetchall()
            for note in notes:
                label = 'Открыто' if note['status'] == 'open' else 'Сведения'
                lines.append(f"{label} [{note['id']}]: {note['title']} — {note['body']}")
            return '\n'.join(lines)

    @staticmethod
    def _check_topic(db, project, topic):
        if not db.execute('SELECT 1 FROM topics WHERE project=? AND id=?', (project, topic)).fetchone():
            raise ValueError('Тема проекта не найдена')

    def list_topic_tasks(self, project, topic, cursor=0, limit=60):
        project = self.resolve_project(project)
        if cursor < 0 or limit <= 0:
            raise ValueError('Некорректный курсор или размер страницы')
        with self.connect() as db:
            db.execute('BEGIN')
            self._check_topic(db, project, topic)
            root = db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()['root']
            where = '''t.project=? AND (EXISTS (SELECT 1 FROM task_topics x WHERE x.project=t.project AND x.task=t.id AND x.topic=?) OR EXISTS (SELECT 1 FROM submission_topics x WHERE x.project=t.project AND x.task=t.id AND x.topic=?))'''
            params = (project, topic, topic)
            total = db.execute(f'SELECT COUNT(*) FROM tasks t WHERE {where}', params).fetchone()[0]
            rows = db.execute(f'''SELECT t.id, (SELECT a.brief FROM assignments a WHERE a.project=t.project AND a.task=t.id ORDER BY a.id DESC LIMIT 1) AS brief FROM tasks t WHERE {where} ORDER BY t.rowid LIMIT ? OFFSET ?''', (*params, limit, cursor)).fetchall()
            tasks = []
            for row in rows:
                brief = ' '.join((row['brief'] or '').split())
                tasks.append({'id': row['id'], 'brief': brief[:125] + ('…' if len(brief) > 125 else '')})
            return {'root': root, 'topic': topic, 'total': total, 'tasks': tasks, 'next_cursor': cursor + len(rows) if cursor + len(rows) < total else None}

    def get_task_card(self, project, task, topic=None, version=None, cursor=0, limit=None):
        project = self.resolve_project(project)
        task = str(task).removeprefix('task:')
        if cursor < 0 or (limit is not None and limit <= 0):
            raise ValueError('Некорректный курсор или размер части')
        with self.connect() as db:
            db.execute('BEGIN')
            if topic is not None:
                self._check_topic(db, project, topic)
            root = db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()['root']
            if not db.execute('SELECT 1 FROM tasks WHERE project=? AND id=?', (project, task)).fetchone():
                raise ValueError('Задача не найдена')
            if version is not None:
                selected = db.execute('SELECT version FROM submissions WHERE project=? AND task=? AND version=?', (project, task, version)).fetchone()
                if not selected:
                    raise ValueError('Указанная версия результата не найдена')
            elif topic is not None:
                selected = db.execute('SELECT version FROM submission_topics WHERE project=? AND task=? AND topic=? ORDER BY version DESC LIMIT 1', (project, task, topic)).fetchone()
            else:
                selected = db.execute('SELECT version FROM submissions WHERE project=? AND task=? ORDER BY version DESC LIMIT 1', (project, task)).fetchone()
            selected_version = selected['version'] if selected else None
            if selected:
                result = db.execute('SELECT summary,limitations,evidence FROM submissions WHERE project=? AND task=? AND version=?', (project, task, selected_version)).fetchone()
                lines = [f"Результат: {result['summary']}", f"Ограничения: {result['limitations']}"]
                for link in db.execute('SELECT later_task,later_version,explanation FROM result_links WHERE project=? AND earlier_task=? AND earlier_version=? ORDER BY rowid', (project, task, selected_version)):
                    lines.append(f"Уточнено в задаче {link['later_task']}, версия {link['later_version']}: {link['explanation']}")
                for link in db.execute('SELECT earlier_task,earlier_version,explanation FROM result_links WHERE project=? AND later_task=? AND later_version=? ORDER BY rowid', (project, task, selected_version)):
                    lines.append(f"Уточняет задачу {link['earlier_task']}, версия {link['earlier_version']}: {link['explanation']}")
                lines.extend(f'Подтверждение: {item}' for item in json.loads(result['evidence']))
                review = db.execute('SELECT verdict,summary,evidence FROM reviews WHERE project=? AND task=? AND version=? ORDER BY id DESC LIMIT 1', (project, task, selected_version)).fetchone()
                if review:
                    lines.append(f"Проверка: {review['verdict']} — {review['summary']}")
                    lines.extend(f'Подтверждение проверки: {item}' for item in json.loads(review['evidence']))
            else:
                exists = db.execute('SELECT 1 FROM submissions WHERE project=? AND task=? LIMIT 1', (project, task)).fetchone()
                lines = ['В этой теме результат не зарегистрирован' if topic is not None and exists else 'Результат не зарегистрирован']
                assignment = db.execute('SELECT brief,criterion FROM assignments WHERE project=? AND task=? ORDER BY id DESC LIMIT 1', (project, task)).fetchone()
                if assignment:
                    lines.extend([f"Поручение: {assignment['brief']}", f"Условие завершения: {assignment['criterion']}"])
            content = '\n'.join(lines)
            end = len(content) if limit is None else min(len(content), cursor + limit)
            return {'root': root, 'task': f'task:{task}', 'topic': topic, 'version': selected_version, 'content': content[cursor:end], 'next_cursor': end if end < len(content) else None}

    def list_topics(self, project):
        project = self.resolve_project(project)
        with self.connect() as db:
            if not db.execute('SELECT 1 FROM projects WHERE id=?', (project,)).fetchone():
                raise ValueError('Проект не найден')
            return [dict(row) for row in db.execute('''
                SELECT t.id,t.title,t.description,
                       CASE WHEN r.topic IS NULL THEN 'regular' ELSE 'research' END AS mode
                FROM topics t LEFT JOIN research_topics r ON (t.project,t.id)=(r.project,r.topic)
                WHERE t.project=? ORDER BY t.rowid
            ''', (project,))]

    def save_topic(self, project, topic, title, description, plan=None, mode=None, research_limitations=None):
        project = self.resolve_project(project)
        if not all(isinstance(value, str) and value.strip() for value in (topic, title, description)):
            raise ValueError('Укажите идентификатор, название и описание темы')
        if mode not in (None, 'research'):
            raise ValueError('Для включения исследования укажите mode=research')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            db.execute('INSERT INTO topics VALUES(?,?,?,?) ON CONFLICT(project,id) DO UPDATE SET title=excluded.title,description=excluded.description', (project, topic, title, description))

            self._ensure_topic_plan(db, project, topic, plan)
            if mode == 'research':
                db.execute('INSERT OR IGNORE INTO research_topics(project,topic) VALUES(?,?)', (project, topic))
            if research_limitations is not None:
                updated = db.execute('UPDATE research_topics SET limitations=? WHERE project=? AND topic=?',
                                     (research_limitations, project, topic))
                if not updated.rowcount:
                    raise ValueError('Ограничения исследования требуют режима research')

    @staticmethod
    def _topic_plan_path(db, project, topic):
        row = db.execute('SELECT path FROM topic_plans WHERE project=? AND topic=?', (project, topic)).fetchone()
        if row:
            return row['path']
        # Старый тематический план хранился как основной план в каталоге темы.
        row = db.execute('SELECT p.plan,p.root FROM projects p JOIN material_topics m ON m.project=p.id '
                         'WHERE p.id=? AND m.topic=?', (project, topic)).fetchone()
        if row and row['plan']:
            root = Path(row['root']).resolve()
            path = (root / row['plan']).resolve()
            if path.is_relative_to(root / '.task_ledger' / 'themes') and path.suffix.lower() in ('.md', '.txt'):
                return path.relative_to(root).as_posix()
        return None

    def read_topic_document(self, project, topic, kind):
        from .topic_documents import read, contract_paths
        from .projection import _within_root
        project = self.resolve_project(project)
        with self.connect() as db:
            self._check_topic(db, project, topic)
            document = read(db, project, topic, kind)
            paths = contract_paths(db, project, topic) if kind == 'contract' else []
            if document or kind != 'contract':
                return document
            if not paths:
                return None
            path = next(iter(paths))
            root = Path(db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()['root']).resolve()
            data = _within_root(root, path).read_bytes()
            return {'id': None, 'kind': kind, 'path': path, 'content': data.decode('utf-8-sig'),
                    'revision': hashlib.sha256(data).hexdigest()}

    def import_topic_document(self, project, topic, kind, content, revision=None):
        from .topic_documents import read, write, contract_paths
        from .projection import _within_root
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            self._check_topic(db, project, topic)
            candidates = contract_paths(db, project, topic) if kind == 'contract' else []
            if not read(db, project, topic, kind):
                path = self._topic_plan_path(db, project, topic) if kind == 'plan' else None
                if kind == 'contract':
                    path = candidates[0] if candidates else None
                if path:
                    root = Path(db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()['root'])
                    data = _within_root(root.resolve(), path).read_bytes()
                    old_content = data.decode('utf-8-sig')
                    if content != old_content and revision != hashlib.sha256(data).hexdigest():
                        raise ValueError('Существующий документ отличается: укажите его текущую ревизию')
                    revision = None
            return write(db, project, topic, kind, content, revision)

    def get_topic_plan(self, project, topic):
        project = self.resolve_project(project)
        with self.connect() as db:
            self._check_topic(db, project, topic)
            from .topic_documents import read
            document = read(db, project, topic, 'plan')
            if document:
                return 'document:' + document['id']
            return self._topic_plan_path(db, project, topic)

    def _ensure_topic_plan(self, db, project, topic, path):
        from .projection import _within_root
        from .topic_documents import read, write
        document = read(db, project, topic, 'plan')
        if document:
            if path and path != 'document:' + document['id']:
                raise ValueError('План хранится в базе. Используйте импорт с проверкой ревизии.')
            return 'document:' + document['id']
        current = self._topic_plan_path(db, project, topic)
        root = Path(db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()['root']).resolve()
        if current and path and path != current:
            raise ValueError('План уже привязан. Используйте импорт с проверкой ревизии.')
        if path or current:
            plan = _within_root(root, path or current)
        else:
            item = db.execute('SELECT title,description FROM topics WHERE project=? AND id=?',
                              (project, topic)).fetchone()
            text = (f"# {item['title']}\n\n## Цель\n\n{item['description']}\n\n"
                    "## Прочитать обязательно\n\nЭтот план и технический контракт темы, если он задан "
                    "(read_topic_document, вид contract).\n\n## План работы\n\n"
                    "1. **Текущий шаг.** Уточнить по поручению пользователя.\n\n"
                    "Записывайте согласованные завершённые и будущие этапы, основания решений и проверки. "
                    "При смене шага сохраняйте весь маршрут и оставляйте одну отметку текущего шага.\n\n"
                    "## По необходимости\n")
            document = write(db, project, topic, 'plan', text)
            return 'document:' + document['id']
        if plan.suffix.lower() not in ('.md', '.txt') or not plan.is_file():
            raise ValueError('План должен быть существующим файлом .md или .txt')
        relative = plan.relative_to(root).as_posix()
        db.execute('INSERT INTO topic_plans VALUES(?,?,?) ON CONFLICT(project,topic) DO UPDATE SET path=excluded.path',
                   (project, topic, relative))
        if not current:
            document = write(db, project, topic, 'plan', plan.read_bytes().decode('utf-8-sig'))
            return 'document:' + document['id']
        return relative

    def set_topic_plan(self, project, topic, path=''):
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            self._check_topic(db, project, topic)
            return self._ensure_topic_plan(db, project, topic, path)

    def read_topic_plan(self, project, topic, cursor=0, limit=None):
        from .projection import _within_root
        if cursor < 0 or (limit is not None and not 1 <= limit <= 20000):
            raise ValueError('Укажите неотрицательный курсор и размер части от 1 до 20000.')
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN')
            self._check_topic(db, project, topic)
            notes = self._topic_notes(db, project, topic, 'open')
            required = [dict(row) for row in db.execute('''SELECT n.id, n.title, n.body, n.status FROM notes n
                JOIN note_topics t ON t.project=n.project AND t.note=n.id
                JOIN required_notes r ON r.project=n.project AND r.note=n.id
                WHERE n.project=? AND t.topic=? AND n.status='open' ORDER BY n.id''', (project, topic))]
            from .topic_documents import read
            document = read(db, project, topic, 'plan')
            if document:
                end = len(document['content']) if limit is None else cursor + limit
                return {'path': 'document:' + document['id'], 'id': document['id'],
                        'content': document['content'][cursor:end], 'revision': document['revision'],
                        'next_cursor': end if end < len(document['content']) else None,
                        'open_notes': notes, 'required_notes': required}
            path = self._topic_plan_path(db, project, topic)
            if path is None:
                return None
            root = Path(db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()['root']).resolve()
            data = _within_root(root, path).read_bytes()
        content = data.decode('utf-8-sig').replace('\r\n', '\n')
        end = len(content) if limit is None else cursor + limit
        return {'path': path, 'content': content[cursor:end], 'revision': hashlib.sha256(data).hexdigest(),
                'next_cursor': end if end < len(content) else None,
                'open_notes': notes, 'required_notes': required}

    def edit_topic_plan(self, project, topic, path, revision, before, after):
        from .projection import _within_root
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            self._check_topic(db, project, topic)
            from .topic_documents import read, write
            document = read(db, project, topic, 'plan')
            if document:
                if path != 'document:' + document['id'] or revision != document['revision']:
                    raise ValueError('Версия рабочего плана изменилась. Перечитайте план перед правкой.')
                if not before.strip() or document['content'].count(before) != 1:
                    raise ValueError('Исходный фрагмент должен встречаться ровно один раз. Перечитайте план.')
                write(db, project, topic, 'plan', document['content'].replace(before, after, 1), revision)
                return
            if not path or path != self._topic_plan_path(db, project, topic):
                raise ValueError('Изменилась привязка плана. Снова прочитайте план темы.')
            root = Path(db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()['root']).resolve()
            plan = _within_root(root, path)
            try:
                data = plan.read_bytes()
                original = data.decode('utf-8-sig')
            except (OSError, UnicodeError) as exc:
                raise ValueError('Не удалось перенести исходный план в базу; правка не выполнена.') from exc
            if hashlib.sha256(data).hexdigest() != revision:
                raise ValueError('Версия рабочего плана изменилась. Перечитайте раздел перед правкой.')
            # Поддерживаем текст из read_material и сохраняем окончания строк вокруг правки.
            fragment = before.replace('\r\n', '\n')
            if not fragment.strip():
                raise ValueError('Укажите исходный фрагмент.')
            pattern = r'\r?\n'.join(re.escape(line) for line in fragment.split('\n'))
            matches = re.finditer(pattern, original)
            match = next(matches, None)
            if not match or next(matches, None):
                raise ValueError('Исходный фрагмент должен встречаться ровно один раз. Перечитайте план.')
            newline = '\r\n' if '\r\n' in match.group() or '\r\n' in original else '\n'
            updated = original[:match.start()] + after.replace('\r\n', '\n').replace('\n', newline) + original[match.end():]
            if not updated.lstrip('\ufeff').strip():
                raise ValueError('Рабочий план не может быть пустым.')
            write(db, project, topic, 'plan', updated)

    def set_material_topic(self, project, topic):
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            self._check_topic(db, project, topic)
            db.execute('INSERT INTO material_topics VALUES(?,?) ON CONFLICT(project) DO UPDATE SET topic=excluded.topic',
                       (project, topic))

    def link_topic(self, project, topic, kind, record, version=None, explanation=''):
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._ensure_no_migration(db, project)
            self._check_topic(db, project, topic)
            if kind == 'note':
                if not db.execute('SELECT 1 FROM notes WHERE project=? AND id=?', (project, record)).fetchone():
                    raise ValueError('Заметка не найдена')
                db.execute('INSERT INTO note_topics VALUES(?,?,?) ON CONFLICT(project,note) DO UPDATE SET topic=excluded.topic', (project, record, topic))
            elif kind == 'submission':
                if version is None or not db.execute('SELECT 1 FROM submissions WHERE project=? AND task=? AND version=?', (project, record, version)).fetchone():
                    raise ValueError('Версия результата не найдена')
                existing = db.execute('SELECT primary_topic FROM submission_topics WHERE project=? AND task=? AND version=? AND topic=?', (project, record, version, topic)).fetchone()
                primary = db.execute('SELECT 1 FROM submission_topics WHERE project=? AND task=? AND version=? AND primary_topic=1', (project, record, version)).fetchone()
                is_primary = existing['primary_topic'] if existing else int(not primary)
                if not is_primary and not explanation.strip():
                    raise ValueError('Для дополнительной темы требуется пояснение')
                db.execute('INSERT INTO submission_topics VALUES(?,?,?,?,?,?) ON CONFLICT(project,task,version,topic) DO UPDATE SET explanation=excluded.explanation', (project, record, version, topic, is_primary, explanation))
            else:
                raise ValueError('Неизвестный тип записи')

    def _topic_context(self, project, topic, *, include_root):
        with self.connect() as db:
            db.execute('BEGIN')
            self._check_topic(db, project, topic)
            item = db.execute('SELECT * FROM topics WHERE project=? AND id=?', (project, topic)).fetchone()
            p = db.execute('SELECT display_name,root FROM projects WHERE id=?', (project,)).fetchone()
            lines = [f"Каталог проекта: {p['root']}"] if include_root else []
            lines.append(f"Проект: {p['display_name']}; тема: {item['title']} ({topic}) — {item['description']}")
            from .topic_documents import read
            document = read(db, project, topic, 'plan')
            plan = 'document:' + document['id'] if document else self._topic_plan_path(db, project, topic)
            if plan:
                lines.append(f"Рабочий план темы: {plan}")
            for task in db.execute('SELECT t.* FROM tasks t JOIN task_topics x ON x.project=t.project AND x.task=t.id WHERE t.project=? AND x.topic=? ORDER BY t.rowid', (project, topic)):
                assignment = db.execute('SELECT * FROM assignments WHERE project=? AND task=? ORDER BY id DESC LIMIT 1', (project, task['id'])).fetchone()
                step_label = f" · шаг {task['step']}" if task['step'] is not None else ''
                lines.append(f"Задача {task['id']}{step_label} · task:{task['id']}")
                if assignment:
                    lines.append(f"Описание: {assignment['brief']}\nУсловие завершения: {assignment['criterion']}")
            results = db.execute('SELECT s.*,x.explanation FROM submissions s JOIN submission_topics x ON x.project=s.project AND x.task=s.task AND x.version=s.version WHERE x.project=? AND x.topic=? ORDER BY s.rowid', (project, topic)).fetchall()
            for result in results:
                lines.append(f"Результат task:{result['task']} v{result['version']}: {result['summary']}\nОграничения: {result['limitations']}")
                if result['explanation']:
                    lines.append(f"Отношение к теме: {result['explanation']}")
                lines.extend(f"Подтверждение: {item}" for item in json.loads(result['evidence']))
                for review in db.execute('SELECT * FROM reviews WHERE project=? AND task=? AND version=? ORDER BY id DESC LIMIT 1', (project, result['task'], result['version'])):
                    lines.append(f"Проверка: {review['verdict']} — {review['summary']}")
                    lines.extend(f"Подтверждение проверки: {item}" for item in json.loads(review['evidence']))
            for note in db.execute("SELECT n.* FROM notes n JOIN note_topics x ON x.project=n.project AND x.note=n.id WHERE n.project=? AND x.topic=? AND n.status IN ('open','info') ORDER BY n.status,n.id", (project, topic)):
                label = 'Открыто' if note['status'] == 'open' else 'Сведения'
                lines.append(f"{label} [{note['id']}]: {note['title']} — {note['body']}")
            return '\n'.join(lines)

    def _topic_notes(self, db, project, topic, status=None):
        query = '''SELECT n.id, n.title, n.status, (r.note IS NOT NULL) AS required FROM notes n
            JOIN note_topics t ON t.project=n.project AND t.note=n.id
            LEFT JOIN required_notes r ON r.project=n.project AND r.note=n.id
            WHERE n.project=? AND t.topic=?'''
        params = [project, topic]
        if status is not None:
            query += ' AND n.status=?'
            params.append(status)
        return [dict(row) for row in db.execute(query + ' ORDER BY n.id', params)]

    def list_notes(self, project, topic, status=None):
        project = self.resolve_project(project)
        if status is not None and status not in ('open', 'closed', 'info'):
            raise ValueError('Статус должен быть open, closed или info')
        with self.connect() as db:
            self._check_topic(db, project, topic)
            return self._topic_notes(db, project, topic, status)

    def get_note(self, project, note):
        project = self.resolve_project(project)
        with self.connect() as db:
            row = db.execute('''SELECT n.id, n.title, n.body, n.status, t.topic,
                (r.note IS NOT NULL) AS required FROM notes n
                LEFT JOIN note_topics t ON t.project=n.project AND t.note=n.id
                LEFT JOIN required_notes r ON r.project=n.project AND r.note=n.id
                WHERE n.project=? AND n.id=?''', (project, note)).fetchone()
            return dict(row) if row else None

    def set_note(self, project, note, title, body, status, request_id, topic=None, required=None):
        project = self.resolve_project(project)
        if status not in ('open', 'closed', 'info'):
            raise ValueError('Статус должен быть open, closed или info')
        def write(db):
            if topic is not None:
                self._check_topic(db, project, topic)
            db.execute('INSERT INTO notes VALUES(?,?,?,?,?) ON CONFLICT(project,id) DO UPDATE SET title=excluded.title,body=excluded.body,status=excluded.status', (project, note, title, body, status))
            if topic is not None:
                db.execute('INSERT INTO note_topics VALUES(?,?,?) ON CONFLICT(project,note) DO UPDATE SET topic=excluded.topic', (project, note, topic))
            if required is not None:
                if required:
                    db.execute('INSERT OR IGNORE INTO required_notes VALUES(?,?)', (project, note))
                else:
                    db.execute('DELETE FROM required_notes WHERE project=? AND note=?', (project, note))
            return {'note': note, 'status': status}
        payload = ['note', note, title, body, status]
        if topic is not None:
            payload += [topic]
        if required is not None:
            payload += [{'required': required}]
        return self._write(project, request_id, payload, write)

    def link_source(self, project, target, source, title, kind, location, locator, purpose, request_id, revision='', description='', is_report=None):
        original_project = project
        project = self.resolve_project(project)
        if target == 'project:' + original_project:
            target = 'project:' + project
        def write(db):
            return self._link_source(db, project, target, source, title, kind, location, locator,
                                     purpose, revision, description, is_report)
        return self._write(project, request_id, ['link', target, source, title, kind, location, locator, purpose, revision, description] + ([] if is_report is None else [is_report]), write)

    @staticmethod
    def _link_source(db, project, target, source, title, kind, location, locator, purpose,
                     revision, description, is_report=None):
        target_kind, separator, target_id = target.partition(':')
        if not separator:
            raise ValueError('Укажите тип объекта и его ID через двоеточие')
        if target_kind == 'project':
            found = target_id == project and db.execute('SELECT 1 FROM projects WHERE id=?', (project,)).fetchone()
        elif target_kind in ('topic', 'step', 'task', 'review'):
            table = {'topic': 'topics', 'step': 'steps', 'task': 'tasks', 'review': 'reviews'}[target_kind]
            found = db.execute(f'SELECT 1 FROM {table} WHERE project=? AND id=?', (project, target_id)).fetchone()
        elif target_kind == 'submission':
            task_id, sep, version = target_id.rpartition(':')
            found = sep and db.execute('SELECT 1 FROM submissions WHERE project=? AND task=? AND version=?', (project, task_id, version)).fetchone()
        elif target_kind == 'research':
            found = research.check_source_target(db, project, target)
        else:
            found = False
        if not found:
            raise ValueError('Объект связи не найден в проекте')
        index = Ledger._project_index(db, project)
        existing = db.execute('SELECT * FROM sources WHERE project=? AND id=?', (project, source)).fetchone()
        if existing:
            if any((title, kind, location, revision, description)) and (existing['title'], existing['kind'], existing['location'], existing['revision'], existing['description']) != (title, kind, location, revision, description):
                raise ValueError('Метаданные существующего источника отличаются')
        else:
            if not title or not kind or not location:
                raise ValueError('Для нового источника требуются название, тип и путь или URL')
            db.execute('INSERT INTO sources(project,id,title,kind,location,revision,description,is_report) VALUES(?,?,?,?,?,?,?,?)', (project, source, title, kind, location, revision, description, int(bool(is_report))))
        cur = db.execute('INSERT INTO links(project,target,source,locator,purpose) VALUES(?,?,?,?,?)', (project, target, source, locator, purpose))
        db.execute('INSERT INTO source_index VALUES(?,?,?,?,?,?)', (project, cur.lastrowid, existing['title'] if existing else title, locator, existing['description'] if existing else description, purpose))
        db.execute(f'INSERT INTO {index} VALUES(?,?,?,?,?)', (cur.lastrowid, existing['title'] if existing else title, locator, existing['description'] if existing else description, purpose))
        return {'link': cur.lastrowid, 'source': source}

    def rebuild_index(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM source_index')
            db.execute('INSERT INTO source_index SELECT l.project,l.id,s.title,l.locator,s.description,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source')
            for row in db.execute('SELECT id FROM projects').fetchall():
                index = self._project_index(db, row['id'])
                db.execute(f'DELETE FROM {index}')
                db.execute(f'INSERT INTO {index} SELECT l.id,s.title,l.locator,s.description,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=?', (row['id'],))

    def update_link(self, project, link, locator, purpose, request_id):
        project = self.resolve_project(project)
        def write(db):
            index = self._project_index(db, project)
            row = db.execute('SELECT s.title,s.description FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=? AND l.id=?', (project, link)).fetchone()
            if not row:
                raise ValueError('Связь не найдена')
            db.execute('UPDATE links SET locator=?,purpose=? WHERE project=? AND id=?', (locator, purpose, project, link))
            db.execute('DELETE FROM source_index WHERE project=? AND link_id=?', (project, link))
            db.execute('INSERT INTO source_index VALUES(?,?,?,?,?,?)', (project, link, row['title'], locator, row['description'], purpose))
            db.execute(f'DELETE FROM {index} WHERE link_id=?', (link,))
            db.execute(f'INSERT INTO {index} VALUES(?,?,?,?,?)', (link, row['title'], locator, row['description'], purpose))
            return {'link': link}
        return self._write(project, request_id, ['update_link', link, locator, purpose], write)

    def update_source(self, project, source, title, description, request_id, is_report=None):
        project = self.resolve_project(project)
        def write(db):
            index = self._project_index(db, project)
            cur = db.execute('UPDATE sources SET title=?,description=? WHERE project=? AND id=?', (title, description, project, source))
            if not cur.rowcount:
                raise ValueError('Источник не найден')
            if is_report is not None:
                db.execute('UPDATE sources SET is_report=? WHERE project=? AND id=?', (int(bool(is_report)), project, source))
            db.execute('DELETE FROM source_index WHERE project=? AND link_id IN (SELECT id FROM links WHERE project=? AND source=?)', (project, project, source))
            db.execute('INSERT INTO source_index SELECT l.project,l.id,s.title,l.locator,s.description,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=? AND l.source=?', (project, source))
            db.execute(f'DELETE FROM {index} WHERE link_id IN (SELECT id FROM links WHERE project=? AND source=?)', (project, source))
            db.execute(f'INSERT INTO {index} SELECT l.id,s.title,l.locator,s.description,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=? AND l.source=?', (project, source))
            return {'source': source}
        return self._write(project, request_id, ['update_source', source, title, description] + ([] if is_report is None else [is_report]), write)

    def list_sources(self, project, target, cursor=0):
        original_project = project
        project = self.resolve_project(project)
        if target == 'project:' + original_project:
            target = 'project:' + project
        with self.connect() as db:
            if target.startswith('research:'):
                research.check_source_target(db, project, target)
            rows = db.execute('SELECT l.id,l.source,s.title,s.kind,s.location,s.revision,l.locator,l.purpose FROM links l JOIN sources s ON s.project=l.project AND s.id=l.source WHERE l.project=? AND l.target=? AND l.id>? ORDER BY l.id LIMIT 6', (project, target, int(cursor))).fetchall()
            result = {'items': [dict(r) for r in rows[:5]], 'next_cursor': rows[4]['id'] if len(rows) > 5 else None}
            if target.startswith('research:'):
                result['total'] = db.execute('SELECT count(*) FROM links WHERE project=? AND target=?',
                                             (project, target)).fetchone()[0]
            return result

    def document_materials(self, project):
        from .topic_documents import contract_paths
        project = self.resolve_project(project)
        with self.connect() as db:
            rows = db.execute('SELECT id,topic,kind,content FROM topic_documents WHERE project=? ORDER BY topic,kind',
                              (project,)).fetchall()
            documents = []
            owners = {}
            for row in rows:
                paths = []
                if row['kind'] == 'plan':
                    path = self._topic_plan_path(db, project, row['topic'])
                    if path:
                        paths.append(path)
                else:
                    paths.extend(contract_paths(db, project, row['topic']))
                for path in paths:
                    key = path.replace('\\', '/').casefold()
                    if key in owners and owners[key] != row['id']:
                        raise ValueError('Один путь связан с несколькими встроенными документами: ' + path)
                    owners[key] = row['id']
                documents.append({'path': 'document:' + row['id'], 'content': row['content'], 'aliases': paths})
            return documents

    def material_paths(self, project) -> tuple[Path, list[str]]:
        project = self.resolve_project(project)
        with self.connect() as db:
            db.execute('BEGIN')
            row = db.execute('SELECT root FROM projects WHERE id=?', (project,)).fetchone()
            if not row:
                raise ValueError('Проект не найден')
            root = Path(row['root'])
            if not root.is_absolute():
                raise ValueError('Для поиска материалов нужен абсолютный каталог проекта')
            locations = db.execute('''
                SELECT plan FROM projects WHERE id=? AND plan<>''
                UNION SELECT plan_path FROM steps WHERE project=? AND plan_path<>''
                UNION SELECT location FROM sources WHERE project=?
                UNION SELECT path FROM topic_plans WHERE project=?
            ''', (project, project, project, project)).fetchall()
        return root.resolve(), [row[0] for row in locations]

    def search_sources(self, project, query, cursor=0):
        project = self.resolve_project(project)
        terms = re.findall(r'[^\W_]+', query, re.UNICODE)
        if not terms:
            return {'items': [], 'message': 'В каталоге проекта совпадений нет', 'next_cursor': None}
        match = ' AND '.join('"' + t.replace('"', '""') + '"' for t in terms)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM projects WHERE id=?', (project,)).fetchone():
                raise ValueError('Проект не найден')
            index = self._project_index(db, project)
            rows = db.execute(f"SELECT l.id,l.source,s.title,l.locator,substr(l.purpose,1,240) AS purpose, snippet({index},-1,'','','…',18) AS excerpt, bm25({index}) AS score FROM {index} JOIN links l ON l.id={index}.link_id JOIN sources s ON s.project=l.project AND s.id=l.source WHERE {index} MATCH ? AND l.project=? ORDER BY score,l.id LIMIT 6 OFFSET ?", (match, project, int(cursor))).fetchall()
            items = [dict(r) for r in rows[:5]]
            for item in items:
                item['excerpt'] = item['excerpt'][:240]
            return {'items': items, 'message': None if rows else 'В каталоге проекта совпадений нет', 'next_cursor': int(cursor) + 5 if len(rows) > 5 else None}

    def get_detail(self, project, ref, cursor=0, limit=None):
        project = self.resolve_project(project)
        if cursor < 0 or (limit is not None and limit <= 0):
            raise ValueError('Некорректный курсор или размер части')
        kind, _, ident = ref.partition(':')
        with self.connect() as db:
            tables = {'source': ('sources', 'id'), 'task': ('tasks', 'id'), 'link': ('links', 'id'), 'review': ('reviews', 'id')}
            if kind not in tables or not ident:
                raise ValueError('Неизвестный формат ссылки')
            table, key = tables[kind]
            row = db.execute(f'SELECT * FROM {table} WHERE project=? AND {key}=?', (project, ident)).fetchone()
            if not row:
                raise ValueError('Запись не найдена')
            result = dict(row)
            if kind == 'task':
                result['assignments'] = [dict(r) for r in db.execute('SELECT * FROM assignments WHERE project=? AND task=? ORDER BY id', (project, ident))]
                result['submissions'] = [dict(r) for r in db.execute('SELECT * FROM submissions WHERE project=? AND task=? ORDER BY version', (project, ident))]
                result['reviews'] = [dict(r) for r in db.execute('SELECT * FROM reviews WHERE project=? AND task=? ORDER BY id', (project, ident))]
            if kind == 'source':
                result['availability'] = 'Доступна только ссылка; содержимое не открывалось'
            if kind == 'link':
                source = db.execute('SELECT s.*,p.root FROM sources s JOIN projects p ON p.id=s.project WHERE s.project=? AND s.id=?', (project, row['source'])).fetchone()
                result.update({'title': source['title'], 'kind': source['kind'], 'location': source['location'], 'revision': source['revision']})
                result['availability'] = 'Доступна только ссылка'
                if source['kind'].lower() in ('markdown', 'md') and row['locator']:
                    from .materials import document_for_path
                    document = document_for_path(self.document_materials(project), source['location'])
                    root = Path(source['root']).resolve()
                    path = (root / source['location']).resolve()
                    if document or (path.is_relative_to(root) and path.is_file()):
                        offset = max(0, int(cursor))
                        chunks = []
                        used = 0
                        found = False
                        remaining = offset
                        with (StringIO(document['content']) if document else path.open(encoding='utf-8')) as stream:
                            for line in stream:
                                heading = re.match(r'^#{1,6}\s+(.+?)\s*#*\s*$', line)
                                if heading:
                                    if found:
                                        break
                                    if heading.group(1).strip() == row['locator'].strip():
                                        found = True
                                    continue
                                if not found:
                                    continue
                                if remaining >= len(line):
                                    remaining -= len(line)
                                    continue
                                line = line[remaining:]
                                remaining = 0
                                part = line if limit is None else line[:limit + 1 - used]
                                chunks.append(part)
                                used += len(part)
                                if limit is not None and used > limit:
                                    break
                        if found:
                            content = ''.join(chunks)
                            result.update({'content': content if limit is None else content[:limit], 'next_cursor': offset + limit if limit is not None and len(content) > limit else None, 'availability': 'Локальный раздел'})
            return result
