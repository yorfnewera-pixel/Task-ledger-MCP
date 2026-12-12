"""Потоковый поиск и чтение зарегистрированных материалов проекта."""

import os
import re
from collections.abc import Generator, Iterator
from contextlib import closing
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import TextIO


PAGE_SIZE = 5
EXCERPT_SIZE = 240
PREVIEW_LINE_SIZE = 400
CHUNK_SIZE = 64 * 1024


def document_for_path(documents, path):
    key = path.replace('\\', '/').casefold()
    for document in documents:
        if key == document['path'].casefold() or any(key == alias.replace('\\', '/').casefold() for alias in document['aliases']):
            return document
    return None


def read_document(document, start_line, line_count, start_offset=None):
    if start_line < 1 or (line_count is not None and line_count < 1) or (start_offset is not None and start_offset < 0):
        raise ValueError('Укажите положительный диапазон строк и неотрицательное смещение')
    lines = document['content'].splitlines()
    selected = lines[start_line - 1:] if line_count is None else lines[start_line - 1:start_line - 1 + line_count]
    preview = start_offset is None and line_count is not None
    items = []
    for number, line in enumerate(selected, start_line):
        offset = (start_offset or 0) if number == start_line else 0
        fragment = line[offset:offset + PREVIEW_LINE_SIZE] if preview else line[offset:]
        truncated = offset + len(fragment) < len(line)
        item = {'line': number, 'text': fragment, 'truncated': truncated}
        if truncated:
            item['next_offset'] = offset + len(fragment)
        items.append(item)
    next_line = start_line + len(selected) if start_line + len(selected) <= len(lines) else None
    result = {'path': document['path'], 'items': items, 'next_line': next_line}
    if not preview:
        result['next_cursor'] = {'start_line': next_line, 'start_offset': 0} if next_line else None
    return result


def search_with_documents(root, locations, documents, query, cursor):
    query = query.strip()
    if not query or len(query) > EXCERPT_SIZE or '\n' in query or '\r' in query or cursor < 0:
        raise ValueError('Укажите одну строку запроса до 240 символов и неотрицательный курсор')
    aliases = {alias.replace('\\', '/').casefold() for doc in documents for alias in doc['aliases']}
    locations = [path for path in locations if path.replace('\\', '/').casefold() not in aliases]
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    document_items = []
    count = 0
    for document in documents:
        for number, line in enumerate(document['content'].splitlines(), 1):
            match = pattern.search(line)
            if match:
                if cursor <= count < cursor + PAGE_SIZE:
                    start = max(0, match.start() - min(80, EXCERPT_SIZE - len(match[0])))
                    document_items.append({'path': document['path'], 'line': number, 'excerpt': line[start:start + EXCERPT_SIZE]})
                count += 1
    file_cursor = max(0, cursor - count)
    files = search(root, locations, query, file_cursor)
    room = PAGE_SIZE - len(document_items)
    more = cursor + PAGE_SIZE < count or len(files['items']) > room or bool(files['next_cursor'])
    return {'items': document_items + files['items'][:room],
            'next_cursor': cursor + PAGE_SIZE if more else None,
            'unavailable': files['unavailable'], 'unavailable_count': files['unavailable_count']}


def _local_file(root: Path, location: str) -> Path:
    if '://' in location:
        raise ValueError('Внешняя ссылка')
    path = Path(os.path.abspath(root / location))
    if not path.is_relative_to(root):
        raise ValueError('За пределами каталога проекта')
    path = path.resolve()
    if not path.is_relative_to(root):
        raise ValueError('За пределами каталога проекта')
    if path.suffix.casefold() == '.pdf':
        raise ValueError('PDF недоступен для поиска по тексту')
    if not path.is_file():
        raise ValueError('Файл недоступен')
    return path


def _line_parts(stream: TextIO) -> Iterator[tuple[int, str]]:
    number = 1
    while part := stream.readline(CHUNK_SIZE):
        if '\x00' in part or (number == 1 and part.startswith('%PDF-')):
            raise UnicodeError('Файл не является текстовым материалом')
        yield number, part.removesuffix('\n')
        if part.endswith('\n'):
            number += 1


def _matches(path: Path, pattern: re.Pattern[str], overlap: int) -> Generator[tuple[int, str], None, None]:
    with path.open(encoding='utf-8-sig') as stream:
        previous = 0
        tail = ''
        matched = False
        for number, part in _line_parts(stream):
            if number != previous:
                previous, tail, matched = number, '', False
            if matched:
                continue
            window = tail + part
            match = pattern.search(window)
            if match is None:
                tail = window[-overlap:] if overlap else ''
                continue
            start = max(0, match.start() - min(80, EXCERPT_SIZE - len(match[0])))
            matched = True
            yield number, window[start:start + EXCERPT_SIZE]


def search(root: Path, locations: list[str], query: str, cursor: int) -> dict:
    query = query.strip()
    if not query or len(query) > EXCERPT_SIZE or '\n' in query or '\r' in query or cursor < 0:
        raise ValueError('Укажите одну строку запроса до 240 символов и неотрицательный курсор')
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    unavailable = []
    unavailable_count = 0

    def skip(location: str, reason: str) -> None:
        nonlocal unavailable_count
        unavailable_count += 1
        if len(unavailable) < PAGE_SIZE:
            unavailable.append({'path': location[:512], 'reason': reason})

    files = set()
    for location in locations:
        try:
            files.add(_local_file(root, location))
        except ValueError as exc:
            skip(location, str(exc))
        except (OSError, RuntimeError):
            skip(location, 'Файл недоступен')

    items = []
    seen = 0
    for file in sorted(files, key=lambda path: path.relative_to(root).as_posix()):
        path = file.relative_to(root).as_posix()
        try:
            with closing(_matches(file, pattern, len(query) - 1)) as matches:
                for number, excerpt in matches:
                    if seen >= cursor:
                        items.append({'path': path, 'line': number, 'excerpt': excerpt})
                        if len(items) > PAGE_SIZE:
                            break
                    seen += 1
        except (OSError, UnicodeError):
            skip(path, 'Файл недоступен для чтения как текст UTF-8')
        if len(items) > PAGE_SIZE:
            break
    return {
        'items': items[:PAGE_SIZE],
        'next_cursor': cursor + PAGE_SIZE if len(items) > PAGE_SIZE else None,
        'unavailable': unavailable,
        'unavailable_count': unavailable_count,
    }


def _line_fragment(parts, offset: int, limit: int | None) -> tuple[str, bool]:
    pieces = []
    for _, part in parts:
        skip = min(offset, len(part))
        offset -= skip
        if skip == len(part):
            continue
        fragment = part[skip:]
        if limit is None:
            pieces.append(fragment)
            continue
        pieces.append(fragment[:limit])
        if len(fragment) > limit:
            return ''.join(pieces), True
        limit -= len(fragment)
    if offset:
        raise ValueError('Смещение выходит за конец строки')
    return ''.join(pieces), False


def read(root: Path, locations: list[str], path: str, start_line: int, line_count: int | None,
         start_offset: int | None = None) -> dict:
    if start_line < 1 or (line_count is not None and line_count < 1):
        raise ValueError('Начальная строка и количество строк должны быть положительными')
    if Path(path).is_absolute():
        raise ValueError('Укажите относительный путь из результата поиска')
    if start_offset is not None and start_offset < 0:
        raise ValueError('Смещение в строке должно быть неотрицательным')
    try:
        file = _local_file(root, path)
        registered = any(_same_file(root, location, file) for location in locations)
        if not registered:
            raise ValueError('Файл не зарегистрирован как материал проекта')
        items = []
        next_line = None
        next_cursor = None
        preview = start_offset is None and line_count is not None
        with file.open(encoding='utf-8-sig') as stream:
            for number, parts in groupby(_line_parts(stream), key=itemgetter(0)):
                if number < start_line:
                    continue
                if len(items) == line_count:
                    next_line = number
                    next_cursor = {'start_line': number, 'start_offset': 0}
                    break
                offset = (start_offset or 0) if number == start_line else 0
                text, truncated = _line_fragment(parts, offset, PREVIEW_LINE_SIZE if preview else None)
                item = {'line': number, 'text': text, 'truncated': truncated}
                items.append(item)
                if truncated:
                    item['next_offset'] = offset + len(text)
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise ValueError('Файл недоступен для чтения как текст UTF-8') from exc
    result = {'path': file.relative_to(root).as_posix(), 'items': items, 'next_line': next_line}
    if not preview:
        result['next_cursor'] = next_cursor
    return result


def _same_file(root: Path, location: str, file: Path) -> bool:
    try:
        return _local_file(root, location) == file
    except (OSError, RuntimeError, ValueError):
        return False
