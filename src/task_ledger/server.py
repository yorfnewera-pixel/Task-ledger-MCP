import json
import os
import logging
import sqlite3
from pathlib import Path
from typing import overload

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .ledger import Ledger
from .materials import read as read_project_material
from .materials import document_for_path, read_document, search_with_documents
from .storage import ProjectStore, registry_path


server = MCPServer(
    'task_ledger',
    instructions=(
        'Task Ledger хранит задачи, результаты и заметки зарегистрированных проектов. '
        'Найди проект по рабочему каталогу или названию через list_projects. '
        'Тему работы выбирает пользователь. Пока он не указал тему для чата или конкретной записи, '
        'используй Task Ledger только для поиска и чтения. Читать можно в любых подходящих темах. '
        'Тема поиска и тема отдельной записи не становятся темой чата. '
        'Если пользователь назвал тему своими словами, сопоставь её с list_topics и используй точный ID. '
        'Вноси изменения только по поручению пользователя или при сдаче порученной работы. '
        'Если для записи тема не указана или неоднозначна, уточни её перед записью. '
        'В теме с mode=research начни с get_research_context. Прочитай нужные обзоры, '
        'обязательные заметки, поручения и связанный контракт при наличии. '
        'Веди открытые вопросы и версии обоснований без обязательного текущего шага. '
        'Прослеживай пересмотры до точной причины и фиксируй объяснение решения. '
        'На чтении длинного текста передавай полученную версию вместе с next_cursor. '
        'Переход к разработке согласовывается с пользователем отдельно. '
        'Когда пользователь объявил обычную тему работы, прочитай read_topic_plan целиком и '
        'связанный технический контракт, если он есть. Проверь open_notes и required_notes в ответе плана; '
        'синхронизируй текущий пункт с изменившимся поручением и оставь ссылку на его ID. '
        'Полный текст других заметок доступен через get_note. Прочитай другие материалы из обязательного '
        'раздела плана; дополнительные отчёты открывай по необходимости. '
        'Документы темы можно импортировать через import_topic_document; при замене укажи '
        'текущую ревизию. Правки рабочего плана вноси через edit_topic_plan. '
        'При смене шага сохраняй цель, завершённые и будущие этапы, основания решений и проверки; '
        'оставляй одну отметку текущего шага. Не придумывай этапы без поручения. '
        'Сохраняй завершённые и будущие этапы; при переходе обновляй обязательное чтение. '
        'Общие устойчивые технические требования выноси в отдельный контракт. '
        'Указатель set_current_step относится к прежнему общему плану проекта. '
        'Для тематического проекта отмечай текущий пункт в рабочем плане темы. '
        'При создании задачи в теме через set_task можно опустить step; при передаче step укажи ID зарегистрированного шага. '
        'Для чтения начни с list_topic_tasks или get_task_card, если задача уже известна. '
        'Для создания темы используй save_topic, для источников и статей — link_source, '
        'для результатов прогонов — submit; браузер для этих действий не нужен. '
        'Если для поручения нужны соглашения конкретного проекта, ищи их через '
        "list_sources с target='project:<ID>' или через search_sources."
    ),
)


@overload
def ledger() -> Ledger | ProjectStore: ...


@overload
def ledger(project: str) -> Ledger: ...


def ledger(project: str | None = None) -> Ledger | ProjectStore:
    if path := os.environ.get('TASK_LEDGER_DB'):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return Ledger(path)
    store = ProjectStore(registry_path())
    return store if project is None else store.for_project(project)


def encode(value):
    return json.dumps(value, ensure_ascii=False)


@server.tool()
def list_projects() -> str:
    """Получить имена зарегистрированных проектов и их каталоги."""
    return encode(ledger().list_projects())


@server.tool()
def register_project(project: str, root: str, plan: str | None = None) -> str:
    """Зарегистрировать проект и путь к его плану."""
    ledger().register_project(project, root, plan)
    return 'Проект зарегистрирован'


@server.tool()
def register_step(project: str, step: str, title: str, anchor: str = '', parent_step: str | None = None, plan_path: str = '', item_text: str = '') -> str:
    """Зарегистрировать шаг: якорь раздела, родительский шаг, путь подплана и текст первой строки пункта."""
    ledger(project).register_step(project, step, title, anchor, parent_step, plan_path, item_text)
    return 'Шаг зарегистрирован'


@server.tool(structured_output=False)
def get_context(project: str, topic: str | None = None) -> str:
    """Получить полное состояние для сверки, открытых вопросов и противоречий.

    Для обычного вопроса начните с get_task_card, list_topic_tasks или list_topics.
    Тема передаётся каждым чатом явно.

    При выполнении или проверке задачи, для которой нужен код, возьми абсолютный путь из строки
    «Каталог проекта:» в начале ответа. Перед поиском вызови Serena activate_project один раз на
    задачу с этим путём: имена проектов в Serena могут совпадать. Используй find_symbol для поиска
    определений и find_referencing_symbols для поиска вызовов и других ссылок.
    Если Serena недоступна, активация не удалась или язык файла не поддерживается, используй rg
    в этом же каталоге и сообщи об ограничении. Если путь отсутствует, не является абсолютным
    или каталог недоступен, сообщи об этом и не подставляй текущую папку.
    Если для задачи нужны материалы, ищи по содержимому через search_materials и читай нужные
    строки через read_material. Эти инструменты охватывают главный план, подпланы и все
    зарегистрированные источники проекта независимо от текущей темы. Для адресного поиска через
    Serena передавай найденный относительный путь в активном проекте. Обычный просмотр или
    сохранение плана не запускает поиск.
    """
    return ledger(project).get_context(project, topic=topic, include_root=True)


@server.tool()
def list_topics(project: str) -> str:
    """Получить карту тем проекта; начните с неё, если известен только проект."""
    return encode(ledger(project).list_topics(project))


@server.tool()
def save_topic(project: str, topic: str, title: str, description: str, plan: str | None = None,
               mode: str | None = None, research_limitations: str | None = None) -> str:
    """Создать или обновить тему. mode=research явно включает исследование; без mode режим сохраняется."""
    ledger(project).save_topic(project, topic, title, description, plan, mode, research_limitations)
    return 'Тема сохранена'


@server.tool()
def get_research_context(project: str, topic: str, cursor: int = 0, limit: int = 10,
                         variant: str | None = None) -> str:
    """Возобновить исследование. Укажите variant для изменений с последней версии этого синтеза."""
    return encode(ledger(project).research.context(project, topic, cursor, limit, variant))


@server.tool()
def save_research_entry(project: str, topic: str, entry: str, kind: str, title: str, summary: str,
                        body: str, request_id: str, base_version: int | None = None,
                        conditions: str | None = None, question_state: str | None = None,
                        assessment: str | None = None, decisions: list[dict] | None = None,
                        foundations: list[dict] | None = None) -> str:
    """Записать Markdown с LaTeX. Для правки передайте base_version.

    kind: question, hypothesis, conclusion, proof, counterexample, idea.
    question_state: open, resolved, withdrawn. assessment: proposed, supported, disputed, withdrawn.
    decisions: открытые причины {event, decision, explanation}. Решения: retain, clarify, withdraw.
    foundations: {entry, version, explanation}. Если поле опущено, прежние зависимости переносятся.
    """
    return encode(ledger(project).research.save_entry(
        project, topic, entry, kind, title, summary, body, request_id, base_version,
        conditions, question_state, assessment, decisions, foundations))


@server.tool()
def read_research_entry(project: str, topic: str, entry: str, version: int | None = None,
                        cursor: int = 0, limit: int = 12000, history_cursor: int = 0,
                        history_limit: int = 20) -> str:
    """Открыть текст и историю записи. Продолжайте с version и next_cursor.

    source_target передаётся существующим link_source и list_sources, связи читаются через get_research_graph.
    """
    return encode(ledger(project).research.read_entry(
        project, topic, entry, version, cursor, limit, history_cursor, history_limit))


@server.tool()
def link_research_entries(project: str, topic: str, source: str, source_version: int, target: str,
                          target_version: int, relation: str, request_id: str, explanation: str = '',
                          replaces: int | None = None) -> str:
    """Связать версии. depends_on: source использует target.

    Типы: depends_on, supports, contradicts, refines, supersedes, raises.
    Для исправления связи укажите ID в replaces. Если меняется основание depends_on,
    сохраните новую версию записи через save_research_entry с полным набором foundations.
    Добавление основания доступно для актуальной записи до фиксации её в синтезе или исторической цепочке.
    """
    return encode(ledger(project).research.link_entries(
        project, topic, source, source_version, target, target_version, relation, request_id, explanation, replaces))


@server.tool()
def get_research_graph(project: str, topic: str, entry: str, version: int | None = None,
                       direction: str = 'both', depth: int = 1, relations: list[str] | None = None,
                       cursor: int = 0, limit: int = 20, history: bool = False) -> str:
    """Обойти связи от записи. Направления both, incoming и outgoing. history включает заменённые связи."""
    return encode(ledger(project).research.graph(
        project, topic, entry, version, direction, depth, relations, cursor, limit, history))


@server.tool()
def search_research(project: str, topic: str, query: str = '', kind: str | None = None,
                    assessment: str | None = None, question_state: str | None = None,
                    history: bool = False, cursor: int = 0, limit: int = 20) -> str:
    """Искать по заголовку, аннотации и Markdown. history включает прежние версии."""
    return encode(ledger(project).research.search(
        project, topic, query, kind, assessment, question_state, history, cursor, limit))


@server.tool()
def list_research_questions(project: str, topic: str, state: str | None = 'open',
                            cursor: int = 0, limit: int = 20) -> str:
    """Перечислить вопросы. state: open, resolved, withdrawn; null включает все."""
    return encode(ledger(project).research.questions(project, topic, state, cursor, limit))


@server.tool()
def save_research_synthesis(project: str, topic: str, variant: str, title: str, limitations: str,
                            sections: list[dict], request_id: str, base_version: int | None = None,
                            questions: list[dict] | None = None, decisions: list[dict] | None = None) -> str:
    """Сохранить полную версию варианта с разделами {id, title, body, foundations}.

    foundations и questions содержат точные ссылки {entry, version}. decisions содержит
    {section, event, decision, explanation}. Решения: retain, clarify, withdraw.
    """
    return encode(ledger(project).research.save_synthesis(
        project, topic, variant, title, limitations, sections, request_id, base_version, questions, decisions))


@server.tool()
def read_research_synthesis(project: str, topic: str, variant: str, version: int | None = None,
                            section: str | None = None, cursor: int = 0, limit: int = 12000,
                            list_cursor: int = 0, list_limit: int = 20) -> str:
    """Открыть оглавление варианта или раздел. Для продолжения текста сохраните section и version."""
    return encode(ledger(project).research.read_synthesis(
        project, topic, variant, version, section, cursor, limit, list_cursor, list_limit))


@server.tool()
def get_topic_plan(project: str, topic: str) -> str:
    """Узнать путь рабочего плана темы без изменений. У старой темы без плана возможен null."""
    return encode(ledger(project).get_topic_plan(project, topic))


@server.tool()
def set_topic_plan(project: str, topic: str, path: str = '') -> str:
    """Привязать файл .md или .txt. Без пути сохранить имеющийся план или создать начальный."""
    return ledger(project).set_topic_plan(project, topic, path)


@server.tool()
def read_topic_plan(project: str, topic: str, cursor: int = 0, limit: int | None = None) -> str:
    """Прочитать рабочий план, путь и версию. Продолжение по next_cursor. Чтение не назначает тему."""
    return encode(ledger(project).read_topic_plan(project, topic, cursor, limit))


@server.tool()
def read_topic_document(project: str, topic: str, kind: str) -> str:
    """Прочитать встроенный документ темы: kind — plan или contract."""
    return encode(ledger(project).read_topic_document(project, topic, kind))


@server.tool()
def import_topic_document(project: str, topic: str, kind: str, content: str, revision: str | None = None) -> str:
    """Импортировать текст документа; для замены укажите текущую ревизию."""
    return encode(ledger(project).import_topic_document(project, topic, kind, content, revision))


@server.tool()
def edit_topic_plan(project: str, topic: str, path: str, revision: str, before: str, after: str) -> str:
    """Обновить единственный точный фрагмент рабочего плана. Возьми path, revision и исходный текст
    из read_topic_plan. Для добавления сохрани исходный фрагмент в after.
    При несовпадении перечитай раздел и сверь правку с текущим текстом.
    """
    ledger(project).edit_topic_plan(project, topic, path, revision, before, after)
    return 'Рабочий план обновлён'


@server.tool()
def set_material_topic(project: str, topic: str) -> str:
    """Назначить тему для материалов проекта, отображаемых на панели."""
    ledger(project).set_material_topic(project, topic)
    return 'Тема материалов назначена'


@server.tool()
def link_topic(project: str, topic: str, kind: str, record: str, version: int | None = None, explanation: str = '') -> str:
    """Связать заметку или версию результата с темой; для дополнительной темы результата требуется пояснение."""
    ledger(project).link_topic(project, topic, kind, record, version, explanation)
    return 'Связь с темой сохранена'


@server.tool()
def set_project_plan(project: str, plan: str) -> str:
    """Изменить путь к плану проекта с теми же проверками, что и в панели."""
    from .dashboard import submit_form
    submit_form(ledger(project), '/plan', {'project': project, 'plan': plan})
    return 'Путь к плану изменён'


@server.tool()
def use_folder_name(project: str) -> str:
    """Использовать имя каталога как отображаемое название проекта."""
    ledger(project).use_folder_name(project)
    return 'Название проекта обновлено'


@server.tool(structured_output=False)
def list_topic_tasks(project: str, topic: str, cursor: int = 0, limit: int = 60) -> str:
    """Оглавление задач темы: выберите задачу и откройте get_task_card с той же темой."""
    return encode(ledger(project).list_topic_tasks(project, topic, cursor, limit))


@server.tool()
def get_task_card(project: str, task: str, topic: str | None = None, version: int | None = None, cursor: int = 0, limit: int | None = None) -> str:
    """Прочитать сохранённый результат задачи и последнюю проверку выбранной версии.

    Для тематического запроса передайте topic; продолжайте длинную карточку через next_cursor.
    Связанную карточку открывайте по точным task и version; для перехода между темами не передавайте topic.
    Для истории используйте get_detail(project, 'task:ID'). Каталог проекта подходит для активации Serena.
    """
    return encode(ledger(project).get_task_card(project, task, topic, version, cursor, limit))


@server.tool()
def set_task(project: str, brief: str, criterion: str, request_id: str, step: str | None = None, task: str | None = None, topic: str | None = None) -> str:
    """Записать задачу. Для задачи в теме step можно опустить; иначе укажите ID зарегистрированного шага."""
    try:
        return encode(ledger(project).assign(project, '', step, brief, criterion, request_id, task, topic=topic))
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


@server.tool()
def submit(project: str, task: str, summary: str, limitations: str, evidence: list[str], request_id: str, topic: str | None = None, affected_topics: dict[str, str] | None = None) -> str:
    """Сохранить версию результата. Основная topic наследуется от задачи; affected_topics содержит ID и пояснения дополнительных тем. Если известен существенно уточняемый результат, отдельно вызовите link_results с точными версиями и пояснением."""
    return encode(ledger(project).submit(project, task, summary, limitations, evidence, request_id, topic, affected_topics))


@server.tool()
def link_results(project: str, earlier_task: str, earlier_version: int, later_task: str, later_version: int, explanation: str, request_id: str) -> str:
    """Связать точные версии результатов, если поздняя работа существенно уточняет, ограничивает или пересматривает прежний вывод."""
    return encode(ledger(project).link_results(project, earlier_task, earlier_version, later_task, later_version, explanation, request_id))


@server.tool()
def configure_markdown(project: str, summary: str) -> str:
    """Включить обновление плана и новой генерируемой сводки внутри каталога проекта."""
    from .projection import configure_projection, reconcile
    instance = ledger(project)
    project = instance.resolve_project(project)
    configure_projection(instance, project, summary)
    reconcile(instance, project)
    return 'Отображения настроены'


@server.tool()
def restore_markdown(project: str) -> str:
    """Восстановить настроенные отображения по данным журнала."""
    from .projection import reconcile
    instance = ledger(project)
    reconcile(instance, instance.resolve_project(project))
    return 'Отображения восстановлены'


@server.tool()
def disable_markdown(project: str) -> str:
    """Отключить обновление отображений, не удаляя существующие файлы."""
    from .projection import disable_projection
    instance = ledger(project)
    disable_projection(instance, instance.resolve_project(project))
    return 'Обновление отображений отключено'


@server.tool()
def set_note(project: str, note: str, title: str, body: str, status: str, request_id: str, topic: str | None = None, required: bool | None = None) -> str:
    """Зафиксировать открытую или закрытую ветку проекта."""
    return encode(ledger(project).set_note(project, note, title, body, status, request_id, topic, required))


@server.tool()
def list_notes(project: str, topic: str, status: str | None = None) -> str:
    """Оглавление заметок темы без полного текста; status ограничивает статус."""
    return encode(ledger(project).list_notes(project, topic, status))


@server.tool()
def get_note(project: str, note: str) -> str:
    """Полный текст заметки по ID, включая статус и привязку к теме."""
    return encode(ledger(project).get_note(project, note))


@server.tool()
def set_current_step(project: str, step: str, reason: str, request_id: str) -> str:
    """Изменить текущий шаг по согласованной причине."""
    return encode(ledger(project).set_current_step(project, step, reason, request_id))


@server.tool()
def link_source(project: str, target: str, source: str, locator: str, purpose: str, request_id: str, title: str = '', kind: str = '', location: str = '', revision: str = '', description: str = '', is_report: bool | None = None) -> str:
    """Зарегистрировать источник и связать его раздел с объектом. Для всей темы используй target=topic:<ID>."""
    return encode(ledger(project).link_source(project, target, source, title, kind, location, locator, purpose, request_id, revision, description, is_report))


@server.tool()
def update_source(project: str, source: str, title: str, description: str, request_id: str, is_report: bool | None = None) -> str:
    """Обновить название и описание источника с переиндексацией."""
    return encode(ledger(project).update_source(project, source, title, description, request_id, is_report))


@server.tool()
def update_link(project: str, link: int, locator: str, purpose: str, request_id: str) -> str:
    """Обновить место и назначение связи с синхронной переиндексацией."""
    return encode(ledger(project).update_link(project, link, locator, purpose, request_id))


@server.tool()
def list_sources(project: str, target: str, cursor: int = 0) -> str:
    """Получить до пяти прямых связей объекта с источниками."""
    return encode(ledger(project).list_sources(project, target, cursor))


@server.tool()
def search_sources(project: str, query: str, cursor: int = 0) -> str:
    """Найти до пяти мест в каталоге источников по их описаниям. Для содержимого используй search_materials."""
    return encode(ledger(project).search_sources(project, query, cursor))


@server.tool()
def search_materials(project: str, query: str, cursor: int = 0) -> str:
    """Найти до пяти строк по фразе без учёта регистра в планах и зарегистрированных текстовых материалах всех тем.

    Возвращает относительный путь, строку и короткий фрагмент. Для продолжения передай next_cursor
    с тем же запросом. Для чтения диапазона используй read_material.
    """
    instance = ledger(project)
    root, locations = instance.material_paths(project)
    documents = instance.document_materials(project)
    result = search_with_documents(root, locations, documents, query, cursor)
    if result['items']:
        from .archive_project_plan import archived_plan_paths
        archived = archived_plan_paths(instance, instance.resolve_project(project))
        for item in result['items']:
            if item['path'].casefold() in archived:
                item['archived'] = True
    return encode(result)


@server.tool()
def read_material(project: str, path: str, start_line: int = 1, line_count: int | None = None,
                  start_offset: int | None = None) -> str:
    """Прочитать строки зарегистрированного материала по относительному пути. Нумерация с 1.

    line_count=null возвращает полные строки до конца файла. Для диапазона полных строк
    укажи положительный line_count и start_offset=0. Смещение первой строки считается в символах.
    При числовом line_count без смещения возвращается обзор по 400 символов на строку.
    next_line листает обзор, next_offset позволяет дочитать строку, next_cursor продолжает полный режим.
    """
    instance = ledger(project)
    document = document_for_path(instance.document_materials(project), path)
    if document:
        return encode(read_document(document, start_line, line_count, start_offset))
    root, locations = instance.material_paths(project)
    return encode(read_project_material(root, locations, path, start_line, line_count, start_offset))


@server.tool(structured_output=False)
def get_detail(project: str, ref: str, cursor: int = 0, section_cursor: int = 0, limit: int | None = None) -> str:
    """Прочитать запись целиком. Для больших данных limit задаёт размер части в символах,
    cursor листает запись, section_cursor — раздел Markdown. next_cursor указывает продолжение.
    """
    if cursor < 0 or section_cursor < 0:
        raise ValueError('Курсор не может быть отрицательным')
    if limit is not None and limit <= 0:
        raise ValueError('Размер части должен быть положительным')
    record = encode(ledger(project).get_detail(project, ref, section_cursor, limit))
    if cursor > len(record):
        raise ValueError('Курсор находится за пределами записи')
    end = len(record) if limit is None else min(cursor + limit, len(record))
    return encode({'fragment': record[cursor:end], 'next_cursor': end if end < len(record) else None})


def main():
    from .projection import recover
    from .migration_apply import recover_migrations
    store = ledger()
    names = [row['name'] for row in store.list_projects()] if isinstance(store, ProjectStore) else [None]
    for name in names:
        try:
            instance = store.for_project(name) if isinstance(store, ProjectStore) and name is not None else store
            for operation in (recover_migrations, recover):
                for project, error in operation(instance).items():
                    logging.error('Ошибка восстановления проекта %s: %s', project, error)
        except (ValueError, OSError, sqlite3.Error):
            logging.exception('Не удалось открыть журнал проекта %s', name)
    server.run(transport='stdio')


if __name__ == '__main__':
    main()
