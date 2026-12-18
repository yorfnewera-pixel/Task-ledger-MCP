import json
import time
from collections import deque
from urllib.parse import quote, unquote


ENTRY_KINDS = ('question', 'hypothesis', 'conclusion', 'proof', 'counterexample', 'idea')
RELATIONS = ('depends_on', 'supports', 'contradicts', 'refines', 'supersedes', 'raises')
QUESTION_STATES = ('open', 'resolved', 'withdrawn')
ASSESSMENTS = ('proposed', 'supported', 'disputed', 'withdrawn')
REVIEW_DECISIONS = ('retain', 'clarify', 'withdraw')


def initialize(db):
    statements = (
        """CREATE TABLE IF NOT EXISTS research_topics(
            project TEXT NOT NULL, topic TEXT NOT NULL, limitations TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(project,topic), FOREIGN KEY(project,topic) REFERENCES topics(project,id))""",
        """CREATE TABLE IF NOT EXISTS research_entries(
            project TEXT NOT NULL, topic TEXT NOT NULL, entry TEXT NOT NULL, kind TEXT NOT NULL,
            PRIMARY KEY(project,topic,entry),
            FOREIGN KEY(project,topic) REFERENCES research_topics(project,topic))""",
        """CREATE TABLE IF NOT EXISTS research_versions(
            project TEXT NOT NULL, topic TEXT NOT NULL, entry TEXT NOT NULL, version INTEGER NOT NULL,
            title TEXT NOT NULL, summary TEXT NOT NULL, body TEXT NOT NULL, conditions TEXT NOT NULL,
            question_state TEXT, assessment TEXT, created INTEGER NOT NULL,
            PRIMARY KEY(project,topic,entry,version),
            FOREIGN KEY(project,topic,entry) REFERENCES research_entries(project,topic,entry))""",
        """CREATE INDEX IF NOT EXISTS research_version_changes ON research_versions(project,topic,created)""",
        """CREATE TABLE IF NOT EXISTS research_links(
            id INTEGER PRIMARY KEY, project TEXT NOT NULL, topic TEXT NOT NULL,
            source TEXT NOT NULL, source_version INTEGER NOT NULL,
            target TEXT NOT NULL, target_version INTEGER NOT NULL, relation TEXT NOT NULL,
            explanation TEXT NOT NULL, replaces INTEGER UNIQUE, created INTEGER NOT NULL, origin INTEGER,
            UNIQUE(project,topic,id),
            FOREIGN KEY(project,topic,source,source_version) REFERENCES research_versions(project,topic,entry,version),
            FOREIGN KEY(project,topic,target,target_version) REFERENCES research_versions(project,topic,entry,version),
            FOREIGN KEY(project,topic,replaces) REFERENCES research_links(project,topic,id),
            FOREIGN KEY(project,topic,origin) REFERENCES research_links(project,topic,id))""",
        """CREATE INDEX IF NOT EXISTS research_links_out ON research_links(project,topic,source,source_version,relation)""",
        """CREATE INDEX IF NOT EXISTS research_links_in ON research_links(project,topic,target,target_version,relation)""",
        """CREATE INDEX IF NOT EXISTS research_link_changes ON research_links(project,topic,created)""",
        """CREATE INDEX IF NOT EXISTS research_link_origin ON research_links(origin)""",
        """CREATE TABLE IF NOT EXISTS research_events(
            id INTEGER PRIMARY KEY, project TEXT NOT NULL, topic TEXT NOT NULL,
            target TEXT NOT NULL, target_version INTEGER NOT NULL,
            cause TEXT NOT NULL, cause_version INTEGER NOT NULL, reason TEXT NOT NULL, link INTEGER UNIQUE,
            UNIQUE(project,topic,id),
            FOREIGN KEY(project,topic,target,target_version) REFERENCES research_versions(project,topic,entry,version),
            FOREIGN KEY(project,topic,cause,cause_version) REFERENCES research_versions(project,topic,entry,version),
            FOREIGN KEY(project,topic,link) REFERENCES research_links(project,topic,id))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS research_revision_event
           ON research_events(project,topic,cause,cause_version) WHERE link IS NULL""",
        """CREATE TABLE IF NOT EXISTS research_syntheses(
            project TEXT NOT NULL, topic TEXT NOT NULL, variant TEXT NOT NULL, version INTEGER NOT NULL,
            title TEXT NOT NULL, limitations TEXT NOT NULL, created INTEGER NOT NULL,
            PRIMARY KEY(project,topic,variant,version),
            FOREIGN KEY(project,topic) REFERENCES research_topics(project,topic))""",
        """CREATE TABLE IF NOT EXISTS research_sections(
            project TEXT NOT NULL, topic TEXT NOT NULL, variant TEXT NOT NULL, version INTEGER NOT NULL,
            section TEXT NOT NULL, position INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY(project,topic,variant,version,section),
            FOREIGN KEY(project,topic,variant,version) REFERENCES research_syntheses(project,topic,variant,version))""",
        """CREATE TABLE IF NOT EXISTS research_foundations(
            project TEXT NOT NULL, topic TEXT NOT NULL, variant TEXT NOT NULL, version INTEGER NOT NULL,
            section TEXT NOT NULL, entry TEXT NOT NULL, entry_version INTEGER NOT NULL,
            PRIMARY KEY(project,topic,variant,version,section,entry,entry_version),
            FOREIGN KEY(project,topic,variant,version,section) REFERENCES research_sections(project,topic,variant,version,section),
            FOREIGN KEY(project,topic,entry,entry_version) REFERENCES research_versions(project,topic,entry,version))""",
        """CREATE INDEX IF NOT EXISTS research_foundations_in ON research_foundations(project,topic,entry,entry_version)""",
        """CREATE TABLE IF NOT EXISTS research_synthesis_questions(
            project TEXT NOT NULL, topic TEXT NOT NULL, variant TEXT NOT NULL, version INTEGER NOT NULL,
            entry TEXT NOT NULL, entry_version INTEGER NOT NULL,
            PRIMARY KEY(project,topic,variant,version,entry,entry_version),
            FOREIGN KEY(project,topic,variant,version) REFERENCES research_syntheses(project,topic,variant,version),
            FOREIGN KEY(project,topic,entry,entry_version) REFERENCES research_versions(project,topic,entry,version))""",
        """CREATE TABLE IF NOT EXISTS research_entry_decisions(
            project TEXT NOT NULL, topic TEXT NOT NULL, entry TEXT NOT NULL, version INTEGER NOT NULL,
            event INTEGER NOT NULL, result_version INTEGER NOT NULL, decision TEXT NOT NULL, explanation TEXT NOT NULL,
            PRIMARY KEY(project,topic,entry,version,event),
            FOREIGN KEY(project,topic,event) REFERENCES research_events(project,topic,id),
            FOREIGN KEY(project,topic,entry,version) REFERENCES research_versions(project,topic,entry,version),
            FOREIGN KEY(project,topic,entry,result_version) REFERENCES research_versions(project,topic,entry,version))""",
        """CREATE INDEX IF NOT EXISTS research_entry_decisions_result
           ON research_entry_decisions(project,topic,entry,result_version,event)""",
        """CREATE TABLE IF NOT EXISTS research_section_decisions(
            project TEXT NOT NULL, topic TEXT NOT NULL, variant TEXT NOT NULL, version INTEGER NOT NULL,
            section TEXT NOT NULL, event INTEGER NOT NULL, result_version INTEGER NOT NULL,
            decision TEXT NOT NULL, explanation TEXT NOT NULL,
            PRIMARY KEY(project,topic,variant,version,section,event),
            FOREIGN KEY(project,topic,event) REFERENCES research_events(project,topic,id),
            FOREIGN KEY(project,topic,variant,version,section) REFERENCES research_sections(project,topic,variant,version,section),
            FOREIGN KEY(project,topic,variant,result_version) REFERENCES research_syntheses(project,topic,variant,version))""",
    )
    for statement in statements:
        db.execute(statement)
    for table in ('research_entry_decisions', 'research_section_decisions'):
        if 'reviewed_version' not in {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}:
            db.execute(f'ALTER TABLE {table} ADD COLUMN reviewed_version INTEGER')


def source_target(topic, entry, version):
    return f'research:{quote(topic, safe="")}:{quote(entry, safe="")}:{version}'


def check_source_target(db, project, target):
    try:
        topic, entry, number = target.removeprefix('research:').split(':')
        version = int(number)
    except ValueError as exc:
        raise ValueError('Ожидается research:<тема>:<запись>:<версия>') from exc
    topic, entry = unquote(topic), unquote(entry)
    if source_target(topic, entry, version) != target:
        raise ValueError('Используйте source_target из ответа read_research_entry')
    return _entry_version(db, (project, topic), entry, version)


def _check_scope(db, scope):
    if not db.execute('SELECT 1 FROM research_topics WHERE project=? AND topic=?', scope).fetchone():
        raise ValueError('Исследовательская тема не найдена')


def _entry_version(db, scope, entry, version):
    row = db.execute('SELECT 1 FROM research_versions WHERE project=? AND topic=? AND entry=? AND version=?',
                     (*scope, entry, version)).fetchone()
    if row is None:
        raise ValueError(f'Запись {entry!r}, версия {version}, не найдена в теме')
    return row


def _required(*values):
    if not all(isinstance(value, str) and value.strip() for value in values):
        raise ValueError('Заполните обязательные текстовые поля')


def _expected(current, base_version):
    if current != base_version:
        raise ValueError(f'Конфликт версий: актуальная версия — {current or 0}')
    return (current or 0) + 1


def _bounds(cursor, limit, maximum=100):
    if cursor < 0 or not 1 <= limit <= maximum:
        raise ValueError(f'Курсор должен быть неотрицательным, размер страницы — от 1 до {maximum}')


def _page(items, cursor, limit, total=None):
    if total is None:
        total = len(items)
        items = items[cursor:cursor + limit]
    return {'items': items, 'total': total, 'next_cursor': cursor + limit if cursor + limit < total else None}


def _review_page(reviews, cursor, limit):
    results = []
    total = 0
    for row, parents, node in reviews:
        if cursor <= total < cursor + limit:
            results.append({**row, 'path': Research._path(parents, node)})
        total += 1
    return _page(results, cursor, limit, total)


def _sql_page(db, query, args, cursor, limit, order):
    _bounds(cursor, limit)
    total = db.execute(f'SELECT count(*) FROM ({query})', args).fetchone()[0]
    rows = db.execute(f'{query} ORDER BY {order} LIMIT ? OFFSET ?', (*args, limit, cursor))
    return _page([dict(row) for row in rows], cursor, limit, total)


def _ref(node):
    return {'entry': node[0], 'version': node[1]}


def _text_page(body, cursor, limit):
    _bounds(cursor, limit, 64000)
    end = cursor + limit
    return {'content': body[cursor:end], 'length': len(body), 'next_cursor': end if end < len(body) else None}


CURRENT = """v.version=(SELECT max(n.version) FROM research_versions n
                     WHERE (n.project,n.topic,n.entry)=(v.project,v.topic,v.entry))"""
LATEST_SYNTHESIS = """s.version=(SELECT max(n.version) FROM research_syntheses n
                              WHERE (n.project,n.topic,n.variant)=(s.project,s.topic,s.variant))"""
ACTIVE_LINK = 'NOT EXISTS (SELECT 1 FROM research_links n WHERE n.replaces=l.id)'
ENTRY_INDEX = """SELECT v.entry,v.version,e.kind,v.title,v.summary,v.conditions,v.question_state,v.assessment
                 FROM research_versions v JOIN research_entries e USING(project,topic,entry)
                 WHERE v.project=? AND v.topic=?"""


class Research:
    def __init__(self, ledger):
        self.ledger = ledger

    def _scope(self, project, topic):
        return self.ledger.resolve_project(project), topic

    def _write(self, project, topic, request_id, payload, operation):
        scope = self._scope(project, topic)

        def write(db):
            _check_scope(db, scope)
            return operation(db, scope)

        return self.ledger._write(scope[0], request_id, [payload[0], topic, *payload[1:]], write)

    def save_entry(self, project, topic, entry, kind, title, summary, body, request_id,
                   base_version=None, conditions=None, question_state=None, assessment=None, decisions=None,
                   foundations=None):
        _required(entry, title, summary, body)
        if kind not in ENTRY_KINDS:
            raise ValueError('Неизвестный тип записи')
        if question_state is not None and (kind != 'question' or question_state not in QUESTION_STATES):
            raise ValueError('Недопустимое состояние вопроса')
        if assessment is not None and assessment not in ASSESSMENTS:
            raise ValueError('Неизвестная оценка обоснованности')

        def write(db, scope):
            previous = db.execute(
                f'{ENTRY_INDEX} AND v.entry=? AND {CURRENT}', (*scope, entry)).fetchone()
            version = _expected(previous['version'] if previous else None, base_version)
            if previous and previous['kind'] != kind:
                raise ValueError('Тип существующей записи закреплён за её ID')
            valid = self._valid_decisions(db, scope, decisions, entry=entry, version=base_version)
            if previous is None:
                db.execute('INSERT INTO research_entries VALUES(?,?,?,?)', (*scope, entry, kind))
            state = question_state if question_state is not None else (
                previous['question_state'] if previous else 'open' if kind == 'question' else None)
            verdict = assessment if assessment is not None else (
                previous['assessment'] if previous else 'proposed')
            boundary = conditions if conditions is not None else (previous['conditions'] if previous else '')
            db.execute('INSERT INTO research_versions VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (*scope, entry, version, title, summary, body, boundary, state, verdict, time.time_ns()))
            if foundations is None and previous:
                db.execute(
                    f"""INSERT INTO research_links(project,topic,source,source_version,target,target_version,
                                                   relation,explanation,created)
                        SELECT project,topic,source,?,target,target_version,relation,explanation,?
                        FROM research_links l WHERE project=? AND topic=? AND source=? AND source_version=?
                          AND relation='depends_on' AND {ACTIVE_LINK}""",
                    (version, time.time_ns(), *scope, entry, base_version))
            seen = set()
            for item in foundations or ():
                ref = (item.get('entry'), item.get('version'))
                _entry_version(db, scope, *ref)
                if ref in seen:
                    raise ValueError('Укажите каждое основание один раз')
                seen.add(ref)
                db.execute("""INSERT INTO research_links(project,topic,source,source_version,target,target_version,
                                                         relation,explanation,created)
                              VALUES(?,?,?,?,?,?,'depends_on',?,?)""",
                           (*scope, entry, version, *ref, item.get('explanation', ''), time.time_ns()))
            if previous:
                self._event(db, scope, (entry, base_version), (entry, version), 'new_version')
                if (title, summary, boundary) == (previous['title'], previous['summary'], previous['conditions']):
                    self._carry_entry_decisions(db, scope, entry, base_version, version, body)
            db.executemany("""INSERT INTO research_entry_decisions
                              (project,topic,entry,version,event,result_version,decision,explanation)
                              VALUES(?,?,?,?,?,?,?,?)""",
                           [(*scope, entry, base_version, event, version, decision, explanation)
                            for _, event, decision, explanation in valid])
            return {'entry': entry, 'version': version, 'source_target': source_target(topic, entry, version)}

        payload = ['research_entry', entry, kind, title, summary, body, base_version, conditions,
                   question_state, assessment, decisions, foundations]
        return self._write(project, topic, request_id, payload, write)

    @staticmethod
    def _carry_entry_decisions(db, scope, entry, before, after, body):
        applicable = db.execute(
            """SELECT 1 FROM research_entry_decisions d JOIN research_versions v
                 ON (v.project,v.topic,v.entry,v.version)=(d.project,d.topic,d.entry,d.result_version)
               WHERE d.project=? AND d.topic=? AND d.entry=? AND d.result_version=? AND v.body=? LIMIT 1""",
            (*scope, entry, before, body)).fetchone()
        if applicable is None:
            return
        foundations = {before: set(), after: set()}
        for row in db.execute(
            f"""SELECT source_version,target,target_version FROM research_links l
                WHERE project=? AND topic=? AND source=? AND source_version IN (?,?)
                  AND relation='depends_on' AND {ACTIVE_LINK}""", (*scope, entry, before, after)):
            foundations[row['source_version']].add((row['target'], row['target_version']))
        if foundations[before] == foundations[after]:
            db.execute(
                """INSERT INTO research_entry_decisions
                   (project,topic,entry,version,event,result_version,decision,explanation,reviewed_version)
                   SELECT project,topic,entry,?,event,?,decision,explanation,COALESCE(reviewed_version,version)
                   FROM research_entry_decisions WHERE project=? AND topic=? AND entry=? AND result_version=?""",
                (after, after, *scope, entry, before))

    def read_entry(self, project, topic, entry, version=None, cursor=0, limit=12000,
                   history_cursor=0, history_limit=20):
        if cursor and version is None:
            raise ValueError('Для продолжения чтения укажите полученную версию')
        scope = self._scope(project, topic)
        with self.ledger.connect() as db:
            db.execute('BEGIN')
            _check_scope(db, scope)
            selector = CURRENT if version is None else 'v.version=?'
            args = (*scope, entry) if version is None else (*scope, entry, version)
            row = db.execute(f'{ENTRY_INDEX} AND v.entry=? AND {selector}', args).fetchone()
            if row is None:
                raise ValueError('Версия записи не найдена')
            version = row['version']
            body = db.execute('SELECT body FROM research_versions WHERE project=? AND topic=? AND entry=? AND version=?',
                              (*scope, entry, version)).fetchone()[0]
            history = _sql_page(db, ENTRY_INDEX + ' AND v.entry=?', (*scope, entry),
                                history_cursor, history_limit, 'version DESC')
            decisions = _sql_page(db, """SELECT d.event,d.version,d.result_version,d.decision,d.explanation,
                       COALESCE(d.reviewed_version,d.version) AS reviewed_version,
                       e.reason,e.target,e.target_version,e.cause,e.cause_version,e.link AS original_link
                FROM research_entry_decisions d JOIN research_events e ON (e.project,e.topic,e.id)=(d.project,d.topic,d.event)
                WHERE d.project=? AND d.topic=? AND d.entry=? AND (d.version=? OR d.result_version=?)""",
                (*scope, entry, version, version), history_cursor, history_limit, 'event')
            foundations = _sql_page(
                db, f"""SELECT l.target AS entry,l.target_version AS version,v.title,l.explanation,l.id AS link
                        FROM research_links l JOIN research_versions v ON
                        (v.project,v.topic,v.entry,v.version)=(l.project,l.topic,l.target,l.target_version)
                        WHERE l.project=? AND l.topic=? AND l.source=? AND l.source_version=?
                          AND l.relation='depends_on' AND {ACTIVE_LINK}""",
                (*scope, entry, version), history_cursor, history_limit, 'l.id')
            return {**dict(row), **_text_page(body, cursor, limit), 'history': history, 'decisions': decisions,
                    'foundations': foundations, 'source_target': source_target(topic, entry, version)}

    def entry_text(self, project, topic, entry, version):
        scope = self._scope(project, topic)
        with self.ledger.connect() as db:
            row = db.execute('SELECT body FROM research_versions WHERE project=? AND topic=? AND entry=? AND version=?',
                             (*scope, entry, version)).fetchone()
            if row is None:
                raise ValueError('Версия записи не найдена')
            return row['body']

    @staticmethod
    def _event(db, scope, target, cause, reason, link=None):
        db.execute("""INSERT INTO research_events(project,topic,target,target_version,cause,cause_version,reason,link)
                      VALUES(?,?,?,?,?,?,?,?)""", (*scope, *target, *cause, reason, link))

    def link_entries(self, project, topic, source, source_version, target, target_version, relation,
                     request_id, explanation='', replaces=None):
        if relation not in RELATIONS:
            raise ValueError('Неизвестный тип связи')

        def write(db, scope):
            _entry_version(db, scope, source, source_version)
            _entry_version(db, scope, target, target_version)
            previous = None
            if replaces is not None:
                previous = db.execute(
                    f'SELECT source,source_version,relation FROM research_links l WHERE project=? AND topic=? AND id=? AND {ACTIVE_LINK}',
                    (*scope, replaces)).fetchone()
                if previous is None:
                    raise ValueError('Исправляемая связь отсутствует или уже заменена')
                if previous['relation'] == 'depends_on':
                    raise ValueError('Для замены основания создайте новую версию записи с нужными основаниями')
            identical = db.execute(
                f"""SELECT id,origin FROM research_links l WHERE project=? AND topic=? AND source=? AND source_version=?
                    AND target=? AND target_version=? AND relation=? AND {ACTIVE_LINK}""",
                (*scope, source, source_version, target, target_version, relation)).fetchone()
            if identical and replaces is None:
                return {'link': identical['id']}
            if identical and identical['id'] != replaces:
                raise ValueError('Такая связь уже существует')
            if relation == 'depends_on':
                self._check_foundations_editable(db, scope, (source, source_version))
            origin = (identical['origin'] or identical['id']) if identical and relation in ('contradicts', 'supersedes') else None
            link = db.execute(
                """INSERT INTO research_links(project,topic,source,source_version,target,target_version,
                                              relation,explanation,replaces,created,origin)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (*scope, source, source_version, target, target_version, relation, explanation, replaces,
                 time.time_ns(), origin)).lastrowid
            if relation in ('contradicts', 'supersedes') and origin is None:
                self._event(db, scope, (target, target_version), (source, source_version), relation, link)
            return {'link': link}

        return self._write(project, topic, request_id,
                           ['research_link', source, source_version, target, target_version,
                            relation, explanation, replaces], write)

    @staticmethod
    def _links(db, scope, node, direction, relations, history=False):
        for side in direction:
            filters = '' if history else f' AND {ACTIVE_LINK}'
            if relations:
                filters += ' AND relation IN (' + ','.join('?' for _ in relations) + ')'
            yield from db.execute(
                f"""SELECT id,source,source_version,target,target_version,relation,explanation,replaces,
                           NOT ({ACTIVE_LINK}) AS replaced
                    FROM research_links l WHERE project=? AND topic=? AND {side}=? AND {side}_version=?
                    {filters} ORDER BY id""", (*scope, *node, *relations))

    def graph(self, project, topic, entry, version=None, direction='both', depth=1,
              relations=None, cursor=0, limit=20, history=False):
        _bounds(cursor, limit)
        if cursor and version is None:
            raise ValueError('Для продолжения карты укажите полученную версию')
        directions = {'both': ('source', 'target'), 'outgoing': ('source',), 'incoming': ('target',)}
        if direction not in directions or depth < 0 or any(r not in RELATIONS for r in relations or ()):
            raise ValueError('Проверьте направление, неотрицательную глубину и типы связей')
        scope = self._scope(project, topic)
        with self.ledger.connect() as db:
            db.execute('BEGIN')
            if version is None:
                version = db.execute(
                    'SELECT max(version) FROM research_versions WHERE project=? AND topic=? AND entry=?',
                    (*scope, entry)).fetchone()[0]
            start = (entry, version)
            _entry_version(db, scope, *start)
            queue, seen, links = deque([(start, 0)]), {start}, {}
            while queue:
                node, distance = queue.popleft()
                if distance == depth:
                    continue
                for row in self._links(db, scope, node, directions[direction], relations or (), history):
                    links[row['id']] = dict(row)
                    source = (row['source'], row['source_version'])
                    target = (row['target'], row['target_version'])
                    neighbor = target if node == source else source
                    if neighbor not in seen:
                        seen.add(neighbor)
                        queue.append((neighbor, distance + 1))
            return {'start': _ref(start), **_page(list(links.values()), cursor, limit)}

    def _walk_consumers(self, db, scope, parents: dict[tuple[str, int], tuple[str, int] | None]):
        queue = deque(parents)
        while queue:
            node = queue.popleft()
            yield node
            for row in self._links(db, scope, node, ('target',), ('depends_on',)):
                consumer = (row['source'], row['source_version'])
                if consumer not in parents:
                    parents[consumer] = node
                    queue.append(consumer)

    def _check_foundations_editable(self, db, scope, start):
        for node in self._walk_consumers(db, scope, {start: None}):
            pinned = db.execute(
                """SELECT 1 FROM research_versions WHERE project=? AND topic=? AND entry=? AND version>?
                   UNION ALL
                   SELECT 1 FROM research_foundations WHERE project=? AND topic=? AND entry=? AND entry_version=?
                   UNION ALL
                   SELECT 1 FROM research_entry_decisions WHERE project=? AND topic=? AND entry=? AND result_version=?
                   LIMIT 1""", (*scope, *node, *scope, *node, *scope, *node)).fetchone()
            if pinned:
                raise ValueError('Основание входит в сохранённую версию. Создайте новую версию записи с нужными основаниями')

    def _affected(self, db, scope, event):
        start = (event['target'], event['target_version'])
        parents: dict[tuple[str, int], tuple[str, int] | None] = {start: None}
        if event['link'] is not None:
            successors = db.execute(
                """SELECT v.version FROM research_versions v WHERE v.project=? AND v.topic=? AND v.entry=?
                     AND v.version>? AND NOT EXISTS (
                         SELECT 1 FROM research_entry_decisions d WHERE
                           (d.project,d.topic,d.entry,d.result_version,d.event)=(v.project,v.topic,v.entry,v.version,?))
                   ORDER BY v.version""", (*scope, *start, event['id']))
            for row in successors:
                parents[(start[0], row['version'])] = start
        for _ in self._walk_consumers(db, scope, parents):
            pass
        return parents

    @staticmethod
    def _events(db, scope):
        return db.execute(
            f"""SELECT e.*,l.id AS current_link FROM research_events e
                LEFT JOIN research_links l ON (l.id=e.link OR l.origin=e.link) AND {ACTIVE_LINK}
                WHERE e.project=? AND e.topic=? AND (e.link IS NULL OR l.id IS NOT NULL)
                ORDER BY e.id""", scope)

    @staticmethod
    def _path(parents, node):
        path = []
        while node is not None:
            path.append(_ref(node))
            node = parents[node]
        return path

    def _reviews(self, db, scope, entry=None, variant=None):
        for event in self._events(db, scope):
            parents = self._affected(db, scope, event)
            cause = _ref((event['cause'], event['cause_version']))
            common = {'event': event['id'], 'reason': event['reason'], 'cause': cause,
                      'link': event['current_link'], 'original_link': event['link']}
            sections = set()
            entries = set()
            for node in parents:
                if variant is None and (entry is None or entry == node[0]) and node[0] not in entries:
                    current = db.execute(
                        'SELECT max(version) FROM research_versions WHERE project=? AND topic=? AND entry=?',
                        (*scope, node[0])).fetchone()[0]
                    if current == node[1] and not db.execute(
                        """SELECT 1 FROM research_entry_decisions WHERE project=? AND topic=?
                           AND entry=? AND event=? AND (version=? OR result_version=?)""",
                        (*scope, node[0], event['id'], current, current)).fetchone():
                        entries.add(node[0])
                        yield {**common, 'kind': 'entry', **_ref((node[0], current))}, parents, node
                if entry is not None:
                    continue
                candidates = db.execute(
                    f"""SELECT f.variant,f.version,f.section FROM research_foundations f
                        JOIN research_syntheses s USING(project,topic,variant,version)
                        WHERE f.project=? AND f.topic=? AND f.entry=? AND f.entry_version=? AND {LATEST_SYNTHESIS}
                        AND (? IS NULL OR f.variant=?) AND NOT EXISTS (
                            SELECT 1 FROM research_section_decisions d
                            WHERE (d.project,d.topic,d.variant,d.section,d.event)=(f.project,f.topic,f.variant,f.section,?)
                              AND (d.version=f.version OR d.result_version=f.version))
                        ORDER BY f.variant,f.section""", (*scope, *node, variant, variant, event['id']))
                for candidate in candidates:
                    key = tuple(candidate)
                    if key not in sections:
                        sections.add(key)
                        yield {**common, 'kind': 'section', **dict(candidate)}, parents, node

    def _valid_decisions(self, db, scope, decisions, *, entry=None, variant=None, version=None):
        if not decisions:
            return []
        pending = {(row.get('section'), row['event']) for row, _, _ in self._reviews(db, scope, entry, variant)
                   if row['version'] == version}
        valid = []
        for item in decisions:
            key = (item.get('section'), item.get('event'))
            if key not in pending or item.get('decision') not in REVIEW_DECISIONS:
                raise ValueError('Укажите открытый пересмотр этой версии и допустимое решение')
            explanation = item.get('explanation')
            _required(explanation)
            pending.remove(key)
            valid.append((*key, item['decision'], explanation))
        return valid

    def save_synthesis(self, project, topic, variant, title, limitations, sections, request_id,
                       base_version=None, questions=None, decisions=None):
        _required(variant, title)
        if not sections:
            raise ValueError('Укажите хотя бы один раздел синтеза')

        def write(db, scope):
            current = db.execute(
                'SELECT max(version) FROM research_syntheses WHERE project=? AND topic=? AND variant=?',
                (*scope, variant)).fetchone()[0]
            version = _expected(current, base_version)
            valid = self._valid_decisions(db, scope, decisions, variant=variant, version=base_version)
            db.execute('INSERT INTO research_syntheses VALUES(?,?,?,?,?,?,?)',
                       (*scope, variant, version, title, limitations, time.time_ns()))
            seen = set()
            for position, section in enumerate(sections):
                key, heading, body = section.get('id'), section.get('title'), section.get('body')
                _required(key, heading, body)
                if key in seen:
                    raise ValueError('ID разделов синтеза должны быть уникальны')
                seen.add(key)
                db.execute('INSERT INTO research_sections VALUES(?,?,?,?,?,?,?,?)',
                           (*scope, variant, version, key, position, heading, body))
                for item in section.get('foundations', []):
                    ref = (item.get('entry'), item.get('version'))
                    _entry_version(db, scope, *ref)
                    db.execute('INSERT OR IGNORE INTO research_foundations VALUES(?,?,?,?,?,?,?)',
                               (*scope, variant, version, key, *ref))
                if base_version is not None:
                    self._carry_section_decisions(db, scope, variant, base_version, version, key, heading, body)
            for item in questions or ():
                ref = (item.get('entry'), item.get('version'))
                _entry_version(db, scope, *ref)
                if not db.execute("""SELECT 1 FROM research_versions WHERE project=? AND topic=?
                                     AND entry=? AND version=? AND question_state='open'""", (*scope, *ref)).fetchone():
                    raise ValueError('Синтез должен ссылаться на точную открытую версию вопроса')
                db.execute('INSERT OR IGNORE INTO research_synthesis_questions VALUES(?,?,?,?,?,?)',
                           (*scope, variant, version, *ref))
            db.executemany("""INSERT INTO research_section_decisions
                              (project,topic,variant,version,section,event,result_version,decision,explanation)
                              VALUES(?,?,?,?,?,?,?,?,?)""",
                           [(*scope, variant, base_version, section, event, version, decision, explanation)
                            for section, event, decision, explanation in valid])
            return {'variant': variant, 'version': version}

        return self._write(project, topic, request_id,
                           ['research_synthesis', variant, title, limitations, sections, base_version, questions, decisions],
                           write)

    @staticmethod
    def _carry_section_decisions(db, scope, variant, before, after, key, title, body):
        previous = db.execute(
            """SELECT 1 FROM research_sections WHERE project=? AND topic=? AND variant=? AND version=? AND section=?
                 AND title=? AND body=?""", (*scope, variant, before, key, title, body)).fetchone()
        if previous is None:
            return
        foundations = {before: set(), after: set()}
        for row in db.execute(
            """SELECT version,entry,entry_version FROM research_foundations WHERE project=? AND topic=?
                 AND variant=? AND section=? AND version IN (?,?)""", (*scope, variant, key, before, after)):
            foundations[row['version']].add((row['entry'], row['entry_version']))
        if foundations[before] == foundations[after]:
            db.execute(
                """INSERT INTO research_section_decisions
                   (project,topic,variant,version,section,event,result_version,decision,explanation,reviewed_version)
                   SELECT project,topic,variant,?,section,event,?,decision,explanation,
                          COALESCE(reviewed_version,version)
                   FROM research_section_decisions WHERE project=? AND topic=? AND variant=? AND section=?
                     AND result_version=?""", (after, after, *scope, variant, key, before))

    def read_synthesis(self, project, topic, variant, version=None, section=None, cursor=0, limit=12000,
                       list_cursor=0, list_limit=20):
        if cursor and (version is None or section is None):
            raise ValueError('Для продолжения укажите полученные версию и раздел')
        scope = self._scope(project, topic)
        with self.ledger.connect() as db:
            db.execute('BEGIN')
            history = ('SELECT version,title,created FROM research_syntheses '
                       'WHERE project=? AND topic=? AND variant=?')
            row = db.execute(
                'SELECT version,title,limitations FROM research_syntheses WHERE project=? AND topic=? AND variant=?'
                + (' ORDER BY version DESC LIMIT 1' if version is None else ' AND version=?'),
                (*scope, variant) if version is None else (*scope, variant, version)).fetchone()
            if row is None:
                raise ValueError('Версия синтеза не найдена')
            version = row['version']
            args = (*scope, variant, version)
            sections = _sql_page(db, 'SELECT section,title FROM research_sections WHERE project=? AND topic=? '
                                 'AND variant=? AND version=?', args, list_cursor, list_limit, 'position')
            result = {'variant': variant, **dict(row), 'sections': sections,
                      'history': _sql_page(db, history, (*scope, variant), list_cursor, list_limit, 'version DESC'),
                      'questions': _sql_page(db, 'SELECT entry,entry_version AS version FROM research_synthesis_questions '
                                             'WHERE project=? AND topic=? AND variant=? AND version=?',
                                             args, list_cursor, list_limit, 'entry,version')}
            if section is not None:
                selected = db.execute(
                    'SELECT title,body FROM research_sections WHERE project=? AND topic=? AND variant=? AND version=? AND section=?',
                    (*args, section)).fetchone()
                if selected is None:
                    raise ValueError('Раздел синтеза не найден')
                result.update(section=section, section_title=selected['title'], **_text_page(selected['body'], cursor, limit))
                result['foundations'] = _sql_page(
                    db, """SELECT f.entry,f.entry_version AS version,v.title FROM research_foundations f
                           JOIN research_versions v ON (v.project,v.topic,v.entry,v.version)=
                               (f.project,f.topic,f.entry,f.entry_version)
                           WHERE f.project=? AND f.topic=? AND f.variant=? AND f.version=? AND f.section=?""",
                    (*args, section), list_cursor, list_limit, 'f.entry,f.entry_version')
            reviews = ((item, parents, node) for item, parents, node in self._reviews(db, scope, variant=variant)
                       if item['version'] == version and (section is None or item['section'] == section))
            result['reviews'] = _review_page(reviews, list_cursor, list_limit)
            result['decisions'] = _sql_page(
                db, """SELECT d.section,d.event,d.version,d.result_version,d.decision,d.explanation,
                              COALESCE(d.reviewed_version,d.version) AS reviewed_version,
                              e.reason,e.target,e.target_version,e.cause,e.cause_version,e.link AS original_link
                       FROM research_section_decisions d JOIN research_events e
                         ON (e.project,e.topic,e.id)=(d.project,d.topic,d.event)
                       WHERE d.project=? AND d.topic=? AND d.variant=? AND (d.version=? OR d.result_version=?)
                         AND (? IS NULL OR d.section=?)""",
                (*scope, variant, version, version, section, section), list_cursor, list_limit, 'section,event,version')
            return result

    def search(self, project, topic, query='', kind=None, assessment=None, question_state=None,
               history=False, cursor=0, limit=20):
        scope = self._scope(project, topic)
        with self.ledger.connect() as db:
            db.execute('BEGIN')
            _check_scope(db, scope)
            db.create_function('research_casefold', 1, str.casefold, deterministic=True)
            sql = ENTRY_INDEX.replace('SELECT ', f'SELECT NOT ({CURRENT}) AS historical,', 1)
            params = list(scope)
            if not history:
                sql += f' AND {CURRENT}'
            for field, value in (('e.kind', kind), ('v.assessment', assessment), ('v.question_state', question_state)):
                if value is not None:
                    sql += f' AND {field}=?'
                    params.append(value)
            if query:
                sql += """ AND (instr(research_casefold(v.title),?) OR instr(research_casefold(v.summary),?)
                             OR instr(research_casefold(v.body),?))"""
                params.extend([query.casefold()] * 3)
            return _sql_page(db, sql, params, cursor, limit, 'v.entry,v.version DESC')

    def questions(self, project, topic, state: str | None = 'open', cursor=0, limit=20):
        return self.search(project, topic, kind='question', question_state=state, cursor=cursor, limit=limit)

    def context(self, project, topic, cursor=0, limit=10, variant=None):
        _bounds(cursor, limit)
        scope = self._scope(project, topic)
        with self.ledger.connect() as db:
            db.execute('BEGIN')
            _check_scope(db, scope)
            meta = db.execute('''SELECT t.title,t.description,r.limitations FROM topics t JOIN research_topics r
                                 ON (t.project,t.id)=(r.project,r.topic) WHERE t.project=? AND t.id=?''',
                              scope).fetchone()
            syntheses = _sql_page(db, f"""SELECT variant,version,title,limitations,created
                                          FROM research_syntheses s WHERE project=? AND topic=? AND {LATEST_SYNTHESIS}""",
                                   scope, cursor, limit, 'variant')
            if variant is None:
                baseline = db.execute('SELECT max(created) FROM research_syntheses WHERE project=? AND topic=?',
                                      scope).fetchone()[0]
            else:
                baseline = db.execute('SELECT max(created) FROM research_syntheses WHERE project=? AND topic=? AND variant=?',
                                      (*scope, variant)).fetchone()[0]
                if baseline is None:
                    raise ValueError('Вариант синтеза не найден')
            changes = _sql_page(
                db, """SELECT 'entry' AS kind,entry AS id,version,title,created FROM research_versions
                       WHERE project=? AND topic=? AND created>?
                       UNION ALL
                       SELECT 'link',CAST(id AS TEXT),NULL,relation,created FROM research_links
                       WHERE project=? AND topic=? AND created>?""",
                (*scope, baseline or 0, *scope, baseline or 0), cursor, limit, 'created DESC,kind,id,version')
            return {'topic': topic, 'title': meta['title'], 'goal': meta['description'], 'limitations': meta['limitations'],
                    'syntheses': syntheses, 'changes': changes, 'changes_since_variant': variant,
                    'questions': _sql_page(db, ENTRY_INDEX + f" AND {CURRENT} AND v.question_state='open'",
                                           scope, cursor, limit, 'v.entry'),
                    'reviews': _review_page(self._reviews(db, scope), cursor, limit),
                    'required_notes': _sql_page(
                        db, """SELECT n.id,n.title,n.status FROM required_notes r
                               JOIN notes n ON (n.project,n.id)=(r.project,r.note)
                               JOIN note_topics t ON (t.project,t.note)=(r.project,r.note)
                               WHERE t.project=? AND t.topic=?""", scope, cursor, limit, 'n.id'),
                    'topic_tasks': 'list_topic_tasks',
                    'topic_documents': {'plan': 'read_topic_plan', 'contract': 'read_topic_document'}}
