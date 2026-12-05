"""Потоковый поиск и чтение зарегистрированных материалов проекта."""

import os
import re
from collections.abc import Generator, Iterator
from contextlib import closing
from pathlib import Path
from typing import TextIO


PAGE_SIZE = 5
EXCERPT_SIZE = 240
PREVIEW_LINE_SIZE = 400
MAX_READ_LINES = 50
CHUNK_SIZE = 64 * 1024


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


def read(root: Path, locations: list[str], path: str, start_line: int, line_count: int) -> dict:
    if start_line < 1 or not 1 <= line_count <= MAX_READ_LINES:
        raise ValueError('Укажите строку от 1 и количество строк от 1 до 50')
    if Path(path).is_absolute():
        raise ValueError('Укажите относительный путь из результата поиска')
    try:
        file = _local_file(root, path)
        registered = any(_same_file(root, location, file) for location in locations)
        if not registered:
            raise ValueError('Файл не зарегистрирован как материал проекта')
        items = []
        next_line = None
        previous = 0
        with file.open(encoding='utf-8-sig') as stream:
            for number, part in _line_parts(stream):
                if number == previous or number < start_line:
                    continue
                if len(items) == line_count:
                    next_line = number
                    break
                previous = number
                items.append({'line': number, 'text': part[:PREVIEW_LINE_SIZE], 'truncated': len(part) > PREVIEW_LINE_SIZE})
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise ValueError('Файл недоступен для чтения как текст UTF-8') from exc
    return {'path': file.relative_to(root).as_posix(), 'items': items, 'next_line': next_line}


def _same_file(root: Path, location: str, file: Path) -> bool:
    try:
        return _local_file(root, location) == file
    except (OSError, RuntimeError, ValueError):
        return False
