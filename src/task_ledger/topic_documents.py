"""Хранение документов темы и проверка их ревизий."""

import hashlib
import uuid


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS topic_documents (
        id TEXT PRIMARY KEY, project TEXT NOT NULL, topic TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('plan', 'contract')),
        content TEXT NOT NULL, revision TEXT NOT NULL,
        UNIQUE(project, topic, kind),
        FOREIGN KEY(project, topic) REFERENCES topics(project, id)
    )''')


def revision(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def read(db, project, topic, kind):
    if kind not in ('plan', 'contract'):
        raise ValueError('Неизвестный вид документа темы')
    row = db.execute('SELECT id, kind, content, revision FROM topic_documents '
                     'WHERE project=? AND topic=? AND kind=?', (project, topic, kind)).fetchone()
    return dict(row) if row else None


def contract_paths(db, project, topic):
    paths = {row['location'] for row in db.execute(
        'SELECT s.location FROM sources s JOIN links l ON l.project=s.project AND l.source=s.id '
        'WHERE l.project=? AND l.target=?', (project, 'topic:' + topic))
        if row['location'].replace('\\', '/').rsplit('/', 1)[-1].casefold() == 'technical_contract.md'}
    if len(paths) > 1:
        raise ValueError('Найдено несколько контрактов: сначала разрешите неоднозначность')
    return sorted(paths)


def write(db, project, topic, kind, content, expected_revision=None):
    if not isinstance(content, str) or not content.lstrip('\ufeff').strip():
        raise ValueError('Документ не может быть пустым')
    current = read(db, project, topic, kind)
    new_revision = revision(content)
    if current:
        if current['content'] == content:
            return current
        if not expected_revision or expected_revision != current['revision']:
            raise ValueError('Документ изменился: перечитайте его и укажите текущую ревизию')
        db.execute('UPDATE topic_documents SET content=?, revision=? WHERE id=?',
                   (content, new_revision, current['id']))
        document_id = current['id']
    else:
        if expected_revision:
            raise ValueError('Документ отсутствует: обновите сведения перед импортом')
        document_id = uuid.uuid4().hex
        db.execute('INSERT INTO topic_documents VALUES(?,?,?,?,?,?)',
                   (document_id, project, topic, kind, content, new_revision))
    return {'id': document_id, 'kind': kind, 'content': content, 'revision': new_revision}
