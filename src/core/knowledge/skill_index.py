"""Skill library index loader shared by local knowledge search."""

from __future__ import annotations

import csv
import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from src.core.project_paths import PROJECT_ROOT

logger = logging.getLogger(__name__)

DEFAULT_SKILL_LIBRARY_DIR = PROJECT_ROOT / 'agent-skills' / 'skill_library'
DEFAULT_SKILL_INDEX_PATH = PROJECT_ROOT / 'agent-skills' / 'index.json'
DEFAULT_SKILL_TRANSLATION_CSV = PROJECT_ROOT / 'agent-skills' / 'included_skills_zh.csv'


@dataclass(frozen=True)
class DiscoveredSkillDoc:
    path: Path
    content: str
    frontmatter: dict[str, Any]


@dataclass(frozen=True)
class SkillLibraryEntry:
    display_path: str
    content: str
    metadata: dict[str, Any]
    extra_search_parts: tuple[str, ...]
    extra_headings: tuple[str, ...]


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        return path.read_text(encoding='utf-8', errors='ignore')


def _parse_scalar(raw_value: str) -> Any:
    value = raw_value.strip()
    if not value:
        return ''
    if value.startswith('[') and value.endswith(']'):
        items = [item.strip().strip('"\'') for item in value[1:-1].split(',')]
        return [item for item in items if item]
    return value.strip('"\'')


def _parse_frontmatter(text: str) -> dict[str, Any]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return {}

    payload: dict[str, Any] = {}
    index = 1
    while index < len(lines):
        line = lines[index]
        if line.strip() == '---':
            break
        if not line.strip() or line.startswith(' ') or line.startswith('\t') or ':' not in line:
            index += 1
            continue

        key, raw_value = line.split(':', 1)
        key = key.strip()
        value = raw_value.strip()
        if value == '>':
            chunks: list[str] = []
            index += 1
            while index < len(lines):
                next_line = lines[index]
                if next_line.strip() == '---':
                    index -= 1
                    break
                if next_line.startswith(' ') or next_line.startswith('\t'):
                    stripped = next_line.strip()
                    if stripped:
                        chunks.append(stripped)
                    index += 1
                    continue
                index -= 1
                break
            payload[key] = ' '.join(chunks).strip()
        else:
            payload[key] = _parse_scalar(value)
        index += 1
    return payload


def _clean_text(value: Any) -> str:
    text = str(value or '').strip()
    if text == '>':
        return ''
    return text


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    if value is None:
        return []
    text = str(value).strip()
    return [text] if text else []


def _load_skill_index() -> list[dict[str, Any]]:
    path = DEFAULT_SKILL_INDEX_PATH
    if not path.is_file():
        logger.warning('skill index file is missing: %s', path)
        return []
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except json.JSONDecodeError as exc:
        logger.warning('failed to parse skill index file %s: %s', path, exc)
        return []
    skills = payload.get('skills')
    if not isinstance(skills, list):
        return []
    return [item for item in skills if isinstance(item, dict)]


def _load_translation_rows() -> dict[str, dict[str, str]]:
    path = DEFAULT_SKILL_TRANSLATION_CSV
    if not path.is_file():
        logger.warning('skill translation csv is missing: %s', path)
        return {}
    with path.open('r', encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        rows: dict[str, dict[str, str]] = {}
        for row in reader:
            skill_name = str(row.get('技能名', '')).strip()
            if skill_name:
                rows[skill_name] = {str(key): str(value or '').strip() for key, value in row.items()}
        return rows


def _discover_skill_docs(skill_root: Path) -> tuple[dict[str, DiscoveredSkillDoc], list[DiscoveredSkillDoc]]:
    docs_by_name: dict[str, DiscoveredSkillDoc] = {}
    top_level_docs: list[DiscoveredSkillDoc] = []

    for md_path in sorted(skill_root.glob('*.md')):
        content = _read_text(md_path)
        top_level_docs.append(
            DiscoveredSkillDoc(path=md_path, content=content, frontmatter=_parse_frontmatter(content))
        )

    for skill_doc in sorted(skill_root.rglob('SKILL.md')):
        content = _read_text(skill_doc)
        frontmatter = _parse_frontmatter(content)
        discovered = DiscoveredSkillDoc(path=skill_doc, content=content, frontmatter=frontmatter)
        candidates = {
            skill_doc.parent.name.strip(),
            _clean_text(frontmatter.get('name')),
        }
        for candidate in candidates:
            if candidate and candidate not in docs_by_name:
                docs_by_name[candidate] = discovered
    return docs_by_name, top_level_docs


def _build_skill_metadata(
    discovered: DiscoveredSkillDoc,
    skill_record: dict[str, Any],
    translation: dict[str, str],
    skill_root: Path,
) -> dict[str, Any]:
    relative_to_library = discovered.path.relative_to(skill_root)
    parts = relative_to_library.parts
    description = (
        _clean_text(skill_record.get('description'))
        or _clean_text(discovered.frontmatter.get('description'))
    )
    tags = _as_str_list(skill_record.get('tags') or discovered.frontmatter.get('tags'))

    return {
        'kind': 'skill',
        'skill_name': _clean_text(skill_record.get('name')) or _clean_text(discovered.frontmatter.get('name')) or discovered.path.parent.name,
        'skill_title_zh': translation.get('中文标题', ''),
        'agent_group': translation.get('所属Agent', ''),
        'summary_zh': translation.get('作用概述', ''),
        'competition_area': translation.get('对应赛区', ''),
        'description': description,
        'domain': _clean_text(skill_record.get('domain') or discovered.frontmatter.get('domain')),
        'subdomain': _clean_text(skill_record.get('subdomain') or discovered.frontmatter.get('subdomain')),
        'tags': tags,
        'version': _clean_text(skill_record.get('version') or discovered.frontmatter.get('version')),
        'author': _clean_text(skill_record.get('author') or discovered.frontmatter.get('author')),
        'license': _clean_text(skill_record.get('license') or discovered.frontmatter.get('license')),
        'catalog_path': _clean_text(skill_record.get('path')),
        'library_path': relative_to_library.as_posix(),
        'top_category': parts[0] if len(parts) >= 1 else '',
        'category_group': parts[1] if len(parts) >= 2 else '',
    }


def _build_skill_entry(
    discovered: DiscoveredSkillDoc,
    skill_record: dict[str, Any],
    translation: dict[str, str],
    skill_root: Path,
) -> SkillLibraryEntry:
    metadata = _build_skill_metadata(discovered, skill_record, translation, skill_root)
    search_parts = tuple(
        item
        for item in [
            metadata.get('skill_name', ''),
            metadata.get('skill_title_zh', ''),
            metadata.get('agent_group', ''),
            metadata.get('summary_zh', ''),
            metadata.get('competition_area', ''),
            metadata.get('description', ''),
            metadata.get('domain', ''),
            metadata.get('subdomain', ''),
            metadata.get('catalog_path', ''),
            metadata.get('library_path', ''),
            metadata.get('top_category', ''),
            metadata.get('category_group', ''),
            *_as_str_list(metadata.get('tags')),
        ]
        if item
    )
    extra_headings = tuple(
        item
        for item in [
            metadata.get('skill_name', ''),
            metadata.get('skill_title_zh', ''),
            metadata.get('agent_group', ''),
            metadata.get('subdomain', ''),
        ]
        if item
    )
    return SkillLibraryEntry(
        display_path=discovered.path.relative_to(PROJECT_ROOT).as_posix(),
        content=discovered.content,
        metadata=metadata,
        extra_search_parts=search_parts,
        extra_headings=extra_headings,
    )


def _build_supporting_doc_entry(discovered: DiscoveredSkillDoc) -> SkillLibraryEntry:
    return SkillLibraryEntry(
        display_path=discovered.path.relative_to(PROJECT_ROOT).as_posix(),
        content=discovered.content,
        metadata={
            'kind': 'skill_library_note',
            'library_path': discovered.path.relative_to(DEFAULT_SKILL_LIBRARY_DIR).as_posix(),
        },
        extra_search_parts=(discovered.path.name, discovered.path.stem),
        extra_headings=(discovered.path.stem,),
    )


@lru_cache(maxsize=1)
def load_skill_library_entries() -> tuple[SkillLibraryEntry, ...]:
    skill_root = DEFAULT_SKILL_LIBRARY_DIR
    if not skill_root.is_dir():
        logger.warning('skill library directory is missing: %s', skill_root)
        return ()

    skill_records = _load_skill_index()
    translations = _load_translation_rows()
    docs_by_name, top_level_docs = _discover_skill_docs(skill_root)

    entries: list[SkillLibraryEntry] = []
    used_paths: set[Path] = set()

    for record in skill_records:
        skill_name = _clean_text(record.get('name'))
        lookup_name = skill_name or Path(str(record.get('path', ''))).name
        discovered = docs_by_name.get(lookup_name)
        if discovered is None:
            logger.warning('skill library doc not found for skill: %s', lookup_name)
            continue
        entries.append(
            _build_skill_entry(
                discovered=discovered,
                skill_record=record,
                translation=translations.get(skill_name, {}),
                skill_root=skill_root,
            )
        )
        used_paths.add(discovered.path)

    fallback_docs = {discovered.path: discovered for discovered in docs_by_name.values()}
    for discovered in fallback_docs.values():
        if discovered.path in used_paths:
            continue
        entries.append(
            _build_skill_entry(
                discovered=discovered,
                skill_record={
                    'name': _clean_text(discovered.frontmatter.get('name')) or discovered.path.parent.name,
                    'description': _clean_text(discovered.frontmatter.get('description')),
                    'domain': _clean_text(discovered.frontmatter.get('domain')),
                    'subdomain': _clean_text(discovered.frontmatter.get('subdomain')),
                    'tags': _as_str_list(discovered.frontmatter.get('tags')),
                    'version': _clean_text(discovered.frontmatter.get('version')),
                    'author': _clean_text(discovered.frontmatter.get('author')),
                    'license': _clean_text(discovered.frontmatter.get('license')),
                    'path': '',
                },
                translation=translations.get(discovered.path.parent.name, {}),
                skill_root=skill_root,
            )
        )

    for discovered in top_level_docs:
        entries.append(_build_supporting_doc_entry(discovered))

    return tuple(entries)
