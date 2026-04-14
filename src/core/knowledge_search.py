"""Local knowledge search core shared by the sandbox toolset and optional MCP wrappers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from src.core.project_paths import PROJECT_ROOT
from src.core.skill_library_index import load_skill_library_entries

logger = logging.getLogger(__name__)

DEFAULT_KNOWLEDGE_DIR = PROJECT_ROOT / 'knowledge'
MAX_CANDIDATES = 12
MAX_DOCS = 3
MAX_RETURN_CHARS = 100_000
PREVIEW_CHARS = 1_200
SEARCH_BLOB_CHARS = 4_000
TERM_PATTERN = re.compile(r"[a-zA-Z0-9_./:-]{2,}|[\u4e00-\u9fff]{2,}")
HEADING_PATTERN = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$")
STOP_WORDS = {
    'about', 'after', 'agent', 'allow', 'also', 'been', 'before', 'being', 'between',
    'current', 'exploit', 'finding', 'from', 'have', 'http', 'https', 'into', 'known',
    'need', 'only', 'that', 'their', 'there', 'these', 'this', 'with',
}
_INDEX_LOCK = threading.Lock()


@dataclass(frozen=True)
class KnowledgeSource:
    source_id: str
    label: str
    description: str
    archive_stems: tuple[str, ...]
    aliases: tuple[str, ...]
    routing_terms: tuple[str, ...]


@dataclass(frozen=True)
class KnowledgeDoc:
    doc_id: str
    source_id: str
    source_label: str
    display_path: str
    title: str
    headings: tuple[str, ...]
    preview: str
    content: str
    search_blob: str
    size_chars: int
    metadata: dict[str, Any] = field(default_factory=dict)


SOURCE_REGISTRY: dict[str, KnowledgeSource] = {
    'ht': KnowledgeSource(
        source_id='ht',
        label='HackTricks',
        description='General offensive methodology, infra, network, cloud, containers, AD, privesc, and protocol details.',
        archive_stems=('ht', 'hacktricks'),
        aliases=('hacktricks', 'ht'),
        routing_terms=(
            'ad', 'active directory', 'kerberos', 'ldap', 'smb', 'windows', 'linux', 'pivot', 'lateral',
            'privilege escalation', 'docker', 'kubernetes', 'k8s', 'aws', 'azure', 'gcp', 'ssh', 'rdp',
            'network', 'port', 'service', 'banner', 'tunnel', 'impacket', 'bloodhound', 'certipy',
        ),
    ),
    'hth': KnowledgeSource(
        source_id='hth',
        label='HowToHunt',
        description='Web/SRC hunting methodology, bug bounty patterns, auth and business logic testing ideas.',
        archive_stems=('hth', 'how_to_hack'),
        aliases=('howtohunt', 'hth', 'bug bounty', 'src', 'how_to_hack'),
        routing_terms=(
            'src', 'bug bounty', 'hunting', 'hunt', 'business logic', 'cors', 'idor', 'auth bypass',
            '2fa', 'otp', 'account takeover', 'session', 'hidden api', 'graphql', 'oauth',
            'register', 'login', 'forgot password', 'password reset', 'web', 'api',
        ),
    ),
    'patt': KnowledgeSource(
        source_id='patt',
        label='PayloadsAllTheThings',
        description='Payload-oriented exploitation references and cheat sheets for common web and infra attack classes.',
        archive_stems=('patt', 'payloadsallthethings'),
        aliases=('payloadsallthethings', 'payloads', 'patt'),
        routing_terms=(
            'payload', 'cheatsheet', 'cheat sheet', 'jwt', 'xss', 'sqli', 'sql injection', 'ssrf', 'ssti',
            'xxe', 'deserialization', 'lfi', 'rfi', 'path traversal', 'template injection', 'header smuggling',
            'request smuggling', 'graphql introspection', 'redirect_uri', 'open redirect', 'cmdi',
        ),
    ),
    'skill': KnowledgeSource(
        source_id='skill',
        label='Skill Library',
        description='Structured offensive security playbooks and agent-oriented skill guides from the local skill library.',
        archive_stems=('skill_library',),
        aliases=('skill', 'skills', 'skill-library', 'skill_library', 'agent-skills'),
        routing_terms=(
            'skill', 'skills', 'playbook', 'workflow', 'methodology', 'checklist', 'template',
            'agent', 'subagent', 'osint', 'bloodhound', 'kerberoast',
            'jwt', 'xss', 'idor', 'oauth2', 's3', 'kubernetes',
        ),
    ),
}
ARCHIVE_TO_SOURCE = {
    archive: source.source_id
    for source in SOURCE_REGISTRY.values()
    for archive in source.archive_stems
}


def _normalize_text(text: str) -> str:
    return text.replace('\r\n', '\n').replace('\r', '\n').strip()


def _safe_decode(payload: bytes) -> str:
    try:
        return payload.decode('utf-8')
    except UnicodeDecodeError:
        return payload.decode('utf-8', errors='ignore')


def _make_preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    squashed = re.sub(r'\s+', ' ', text)
    return squashed[:limit].strip()


def _extract_headings(text: str) -> tuple[str, ...]:
    headings: list[str] = []
    for line in text.splitlines():
        match = HEADING_PATTERN.match(line)
        if not match:
            continue
        heading = match.group(1).strip()
        if heading:
            headings.append(heading)
        if len(headings) >= 12:
            break
    return tuple(headings)


def _select_title(display_path: str, headings: tuple[str, ...]) -> str:
    if headings:
        return headings[0]
    leaf = display_path.split('!/', 1)[-1]
    return Path(leaf).stem


def _detect_source_id(display_path: str, archive_stem: str = '') -> str:
    archive_key = archive_stem.strip().lower()
    if archive_key in ARCHIVE_TO_SOURCE:
        return ARCHIVE_TO_SOURCE[archive_key]
    lower = display_path.lower()
    for source in SOURCE_REGISTRY.values():
        if any(alias in lower for alias in source.aliases):
            return source.source_id
    return 'ht'


def _build_doc(
    display_path: str,
    content: str,
    *,
    source_id: str,
    metadata: dict[str, Any] | None = None,
    extra_search_parts: tuple[str, ...] = (),
    extra_headings: tuple[str, ...] = (),
) -> KnowledgeDoc:
    normalized = _normalize_text(content)
    headings = _extract_headings(normalized)
    merged_headings = tuple(
        dict.fromkeys(
            [
                *headings,
                *(str(item).strip() for item in extra_headings if str(item).strip()),
            ]
        )
    )[:12]
    title = _select_title(display_path, merged_headings)
    preview = _make_preview(normalized)
    search_blob = '\n'.join([
        display_path,
        title,
        *merged_headings,
        *(str(item).strip() for item in extra_search_parts if str(item).strip()),
        normalized[:SEARCH_BLOB_CHARS],
    ]).lower()
    source = SOURCE_REGISTRY.get(source_id, SOURCE_REGISTRY['ht'])
    return KnowledgeDoc(
        doc_id=display_path,
        source_id=source.source_id,
        source_label=source.label,
        display_path=display_path,
        title=title,
        headings=merged_headings,
        preview=preview,
        content=normalized,
        search_blob=search_blob,
        size_chars=len(normalized),
        metadata=dict(metadata or {}),
    )


def _iter_fs_markdown(root: Path) -> list[KnowledgeDoc]:
    docs: list[KnowledgeDoc] = []
    for md_path in sorted(root.rglob('*.md')):
        try:
            content = md_path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            content = md_path.read_text(encoding='utf-8', errors='ignore')
        display_path = md_path.relative_to(root).as_posix()
        source_id = _detect_source_id(display_path, archive_stem=md_path.parts[0] if md_path.parts else '')
        docs.append(_build_doc(display_path, content, source_id=source_id))
    return docs


def _iter_zip_markdown(zip_path: Path) -> list[KnowledgeDoc]:
    docs: list[KnowledgeDoc] = []
    archive_stem = zip_path.stem.lower()
    source_id = _detect_source_id(zip_path.name, archive_stem=archive_stem)
    with zipfile.ZipFile(zip_path) as archive:
        for member in sorted(name for name in archive.namelist() if name.lower().endswith('.md')):
            try:
                content = _safe_decode(archive.read(member))
            except KeyError:
                continue
            display_path = f'{zip_path.name}!/{member}'
            docs.append(_build_doc(display_path, content, source_id=source_id))
    return docs


def _resolve_knowledge_paths() -> list[Path]:
    configured = os.getenv('KNOWLEDGE_PATH', '').strip()
    if configured:
        return [Path(item).expanduser() for item in configured.split(os.pathsep) if item.strip()]
    return [DEFAULT_KNOWLEDGE_DIR]


def _load_raw_docs() -> list[KnowledgeDoc]:
    docs: list[KnowledgeDoc] = []
    for path in _resolve_knowledge_paths():
        if path.is_file() and path.suffix.lower() == '.zip':
            docs.extend(_iter_zip_markdown(path))
            continue
        if path.is_file() and path.suffix.lower() == '.md':
            try:
                content = path.read_text(encoding='utf-8')
            except UnicodeDecodeError:
                content = path.read_text(encoding='utf-8', errors='ignore')
            docs.append(_build_doc(path.name, content, source_id=_detect_source_id(path.name, archive_stem=path.stem.lower())))
            continue
        if not path.is_dir():
            logger.warning('knowledge path does not exist or is unsupported: %s', path)
            continue
        docs.extend(_iter_fs_markdown(path))
        for zip_path in sorted(path.rglob('*.zip')):
            docs.extend(_iter_zip_markdown(zip_path))
    for entry in load_skill_library_entries():
        docs.append(
            _build_doc(
                entry.display_path,
                entry.content,
                source_id='skill',
                metadata=entry.metadata,
                extra_search_parts=entry.extra_search_parts,
                extra_headings=entry.extra_headings,
            )
        )
    return docs


@lru_cache(maxsize=1)
def get_knowledge_index() -> tuple[KnowledgeDoc, ...]:
    with _INDEX_LOCK:
        raw_docs = _load_raw_docs()
        deduped: list[KnowledgeDoc] = []
        seen_hashes: set[str] = set()
        for doc in raw_docs:
            digest = hashlib.sha1(doc.content.encode('utf-8', errors='ignore')).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            deduped.append(doc)
        logger.info('knowledge docs indexed: raw=%s deduped=%s', len(raw_docs), len(deduped))
        return tuple(deduped)


def list_knowledge_sources() -> list[dict[str, Any]]:
    docs = get_knowledge_index()
    counts = {source_id: 0 for source_id in SOURCE_REGISTRY}
    for doc in docs:
        counts[doc.source_id] = counts.get(doc.source_id, 0) + 1
    return [
        {
            'source_id': source.source_id,
            'label': source.label,
            'description': source.description,
            'aliases': list(source.aliases),
            'archive_stems': list(source.archive_stems),
            'doc_count': counts.get(source.source_id, 0),
        }
        for source in SOURCE_REGISTRY.values()
    ]


def _extract_terms(text: str, limit: int) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for match in TERM_PATTERN.findall(text.lower()):
        if match in STOP_WORDS or len(match) < 2 or match in seen:
            continue
        seen.add(match)
        terms.append(match)
        if len(terms) >= limit:
            break
    return terms


def _compact_phrase(text: str) -> str:
    return re.sub(r'\s+', ' ', text.strip().lower())


def _score_doc(doc: KnowledgeDoc, query_terms: list[str], context_terms: list[str], query_phrase: str) -> float:
    header_blob = '\n'.join([doc.display_path, doc.title, *doc.headings]).lower()
    score = 0.0
    if query_phrase:
        if query_phrase in header_blob:
            score += 40.0
        elif query_phrase in doc.search_blob:
            score += 18.0
    for term in query_terms:
        header_hits = header_blob.count(term)
        body_hits = doc.search_blob.count(term)
        score += header_hits * 10.0
        score += min(body_hits, 8) * 2.5
    for term in context_terms:
        header_hits = header_blob.count(term)
        body_hits = doc.search_blob.count(term)
        score += header_hits * 4.0
        score += min(body_hits, 6) * 0.8
    return score


def _normalize_requested_sources(sources: Any) -> list[str]:
    if sources in (None, '', 'auto'):
        return []
    if isinstance(sources, str):
        raw_items = [item.strip().lower() for item in re.split(r'[,\s]+', sources) if item.strip()]
    elif isinstance(sources, (list, tuple, set)):
        raw_items = [str(item).strip().lower() for item in sources if str(item).strip()]
    else:
        raw_items = [str(sources).strip().lower()]
    normalized: list[str] = []
    for item in raw_items:
        for source in SOURCE_REGISTRY.values():
            if item == source.source_id or item in source.aliases or item == source.label.lower():
                if source.source_id not in normalized:
                    normalized.append(source.source_id)
                break
    return normalized


def _has_explicit_source_request(sources: Any) -> bool:
    if sources is None:
        return False
    if isinstance(sources, str):
        return bool(sources.strip()) and sources.strip().lower() != 'auto'
    if isinstance(sources, (list, tuple, set)):
        return any(str(item).strip() for item in sources)
    return bool(str(sources).strip())


def _route_sources(query: str, task_context: str) -> list[str]:
    docs = get_knowledge_index()
    query_terms = _extract_terms(query, limit=12)
    context_terms = [term for term in _extract_terms(task_context, limit=24) if term not in query_terms]
    query_phrase = _compact_phrase(query)
    routing_text = f'{query} {task_context}'.lower()
    source_scores = {source_id: 0.0 for source_id in SOURCE_REGISTRY}
    top_doc_scores: dict[str, list[float]] = {source_id: [] for source_id in SOURCE_REGISTRY}

    for source in SOURCE_REGISTRY.values():
        for term in source.routing_terms:
            if term in routing_text:
                source_scores[source.source_id] += 8.0 if ' ' in term else 4.0
        for alias in source.aliases:
            if alias in routing_text:
                source_scores[source.source_id] += 3.0

    for doc in docs:
        doc_score = _score_doc(doc, query_terms, context_terms, query_phrase)
        if doc_score <= 0:
            continue
        top_doc_scores.setdefault(doc.source_id, []).append(doc_score)

    for source_id, values in top_doc_scores.items():
        values.sort(reverse=True)
        source_scores[source_id] += sum(values[:3])

    ranked = sorted(source_scores.items(), key=lambda item: item[1], reverse=True)
    top_score = ranked[0][1] if ranked else 0.0
    if top_score <= 0:
        return list(SOURCE_REGISTRY)

    selected: list[str] = []
    threshold = max(8.0, top_score * 0.45)
    for source_id, score in ranked:
        if score < threshold and selected:
            continue
        selected.append(source_id)
        if len(selected) >= 2 and score < top_score * 0.85:
            break
    return selected or [ranked[0][0]]


def _apply_size_budget(selected: list[tuple[KnowledgeDoc, str]]) -> list[tuple[KnowledgeDoc, str]]:
    if not selected:
        return []
    kept: list[tuple[KnowledgeDoc, str]] = []
    total_chars = 0
    for index, item in enumerate(selected):
        doc, reason = item
        if index == 0:
            kept.append((doc, reason))
            total_chars += doc.size_chars
            continue
        if total_chars + doc.size_chars > MAX_RETURN_CHARS:
            break
        kept.append((doc, reason))
        total_chars += doc.size_chars
    return kept


def search_knowledge(
    query: str,
    task_context: str = '',
    max_docs: int = MAX_DOCS,
    sources: Any = None,
    max_candidates: int = MAX_CANDIDATES,
) -> dict[str, Any]:
    query_text = str(query or '').strip()
    context_text = str(task_context or '').strip()
    if not query_text and not context_text:
        return {
            'selected_sources': [],
            'selected_docs': [],
            'candidate_count': 0,
            'message': 'query and task_context cannot both be empty',
        }
    if sources in (None, '', [], (), set()):
        return {
            'selected_sources': [],
            'selected_docs': [],
            'candidate_count': 0,
            'message': 'sources is required; explicitly specify one or more of: ht, hth, patt, skill.',
            'available_sources': list_knowledge_sources(),
        }

    try:
        requested_max_docs = int(max_docs)
    except (TypeError, ValueError):
        requested_max_docs = MAX_DOCS
    max_docs = min(max(requested_max_docs, 1), MAX_DOCS)

    requested_sources = _normalize_requested_sources(sources)
    if _has_explicit_source_request(sources) and not requested_sources:
        return {
            'selected_sources': [],
            'selected_docs': [],
            'candidate_count': 0,
            'message': 'Only the ht, hth, patt, and skill knowledge sources are supported.',
            'available_sources': list_knowledge_sources(),
        }
    routed_sources = requested_sources
    docs = get_knowledge_index()
    query_terms = _extract_terms(query_text, limit=12)
    context_terms = [term for term in _extract_terms(context_text, limit=24) if term not in query_terms]
    query_phrase = _compact_phrase(query_text)

    scored: list[tuple[float, KnowledgeDoc]] = []
    for doc in docs:
        if routed_sources and doc.source_id not in routed_sources:
            continue
        score = _score_doc(doc, query_terms, context_terms, query_phrase)
        if score <= 0:
            continue
        scored.append((score, doc))
    scored.sort(key=lambda item: (item[0], -item[1].size_chars), reverse=True)
    candidates = [doc for _, doc in scored[:max_candidates]]

    selected: list[tuple[KnowledgeDoc, str]] = []
    seen_doc_ids: set[str] = set()
    for score, doc in scored:
        if doc.doc_id in seen_doc_ids:
            continue
        selected.append((doc, f'searched in {doc.source_label}; lexical relevance score={score:.1f}'))
        seen_doc_ids.add(doc.doc_id)
        if len(selected) >= max_docs:
            break
    selected = _apply_size_budget(selected)

    selected_docs_payload: list[dict[str, Any]] = []
    for doc, reason in selected:
        item = {
            'source_id': doc.source_id,
            'source_label': doc.source_label,
            'path': doc.display_path,
            'reason': reason,
            'content': doc.content,
        }
        if doc.metadata:
            item['metadata'] = doc.metadata
        selected_docs_payload.append(item)

    payload = {
        'selected_sources': [
            {
                'source_id': source_id,
                'label': SOURCE_REGISTRY[source_id].label,
                'description': SOURCE_REGISTRY[source_id].description,
            }
            for source_id in routed_sources
            if source_id in SOURCE_REGISTRY
        ],
        'selected_docs': selected_docs_payload,
        'candidate_count': len(candidates),
        'available_sources': list_knowledge_sources(),
    }
    if not payload['selected_docs']:
        payload['message'] = 'No sufficiently relevant knowledge documents were found.'
    return payload


def search_knowledge_json(
    query: str,
    task_context: str = '',
    max_docs: int = MAX_DOCS,
    sources: Any = None,
    max_candidates: int = MAX_CANDIDATES,
) -> str:
    return json.dumps(
        search_knowledge(
            query=query,
            task_context=task_context,
            max_docs=max_docs,
            sources=sources,
            max_candidates=max_candidates,
        ),
        ensure_ascii=False,
        indent=2,
    )
