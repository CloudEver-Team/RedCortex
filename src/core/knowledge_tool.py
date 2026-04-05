"""本地知识库检索工具：从 knowledge 目录或 zip 包中召回 Markdown，再用小 reranker 选出最有用的全文。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    create_sdk_mcp_server,
    query,
    tool,
)

from src.core.config import DEFAULT_MODEL
from src.core.project_paths import PROJECT_ROOT

logger = logging.getLogger(__name__)

KNOWLEDGE_TOOL_NAME = "retrieve_knowledge"
DEFAULT_KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge"
MAX_CANDIDATES = 12
MAX_DOCS = 3
MAX_RETURN_CHARS = 100_000
PREVIEW_CHARS = 1_200
SEARCH_BLOB_CHARS = 4_000
RERANK_PREVIEW_CHARS = 1_000
RERANK_MAX_TURNS = 2
TERM_PATTERN = re.compile(r"[a-zA-Z0-9_./:-]{2,}|[\u4e00-\u9fff]{2,}")
HEADING_PATTERN = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$")
STOP_WORDS = {
    "about",
    "after",
    "agent",
    "allow",
    "also",
    "been",
    "before",
    "being",
    "between",
    "current",
    "exploit",
    "finding",
    "from",
    "have",
    "http",
    "https",
    "into",
    "known",
    "need",
    "only",
    "that",
    "their",
    "there",
    "these",
    "this",
    "with",
}
RERANK_SYSTEM_PROMPT = """你是本地知识库重排序器。

你的任务不是回答漏洞问题，而是从候选 Markdown 文档中挑出最值得返回给调用 agent 的少量文档。

规则：
- 只根据当前 task_context、query 和候选文档元信息做选择
- 优先选择能直接帮助当前任务推进的方法文档、payload 文档、漏洞利用文档、协议细节文档
- 忽略仅弱相关、泛泛而谈或与当前任务阶段不匹配的文档
- 返回尽可能少的文档；如果 1 篇足够，就不要返回 2-3 篇
- 最多选择 max_docs 篇
- 不要改写文档内容，不要臆造文档，不要输出候选列表之外的 doc_id

只返回 JSON：
{
  "selected": [
    {"doc_id": "候选文档doc_id", "reason": "简短理由"}
  ]
}
"""
_INDEX_LOCK = threading.Lock()


@dataclass(frozen=True)
class KnowledgeDoc:
    """知识文档索引条目。"""

    doc_id: str
    display_path: str
    title: str
    headings: tuple[str, ...]
    preview: str
    content: str
    search_blob: str
    size_chars: int


def _normalize_text(text: str) -> str:
    """统一换行并裁掉两端空白。"""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _safe_decode(payload: bytes) -> str:
    """优先 utf-8，失败时忽略非法字节。"""
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload.decode("utf-8", errors="ignore")


def _make_preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    """把多行正文压成短预览，供召回和 rerank 使用。"""
    squashed = re.sub(r"\s+", " ", text)
    return squashed[:limit].strip()


def _extract_headings(text: str) -> tuple[str, ...]:
    """抓取前几个 Markdown 标题。"""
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
    """优先首个标题，否则退回文件名。"""
    if headings:
        return headings[0]
    leaf = display_path.split("!/", 1)[-1]
    return Path(leaf).stem


def _build_doc(display_path: str, content: str) -> KnowledgeDoc:
    """从原始 Markdown 文本构造索引对象。"""
    normalized = _normalize_text(content)
    headings = _extract_headings(normalized)
    title = _select_title(display_path, headings)
    preview = _make_preview(normalized)
    search_blob = "\n".join(
        [
            display_path,
            title,
            *headings,
            normalized[:SEARCH_BLOB_CHARS],
        ]
    ).lower()
    return KnowledgeDoc(
        doc_id=display_path,
        display_path=display_path,
        title=title,
        headings=headings,
        preview=preview,
        content=normalized,
        search_blob=search_blob,
        size_chars=len(normalized),
    )


def _iter_fs_markdown(root: Path) -> list[KnowledgeDoc]:
    """从普通目录读取 Markdown。"""
    docs: list[KnowledgeDoc] = []
    for md_path in sorted(root.rglob("*.md")):
        try:
            content = md_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            content = md_path.read_text(encoding="utf-8", errors="ignore")
        display_path = md_path.relative_to(root).as_posix()
        docs.append(_build_doc(display_path, content))
    return docs


def _iter_zip_markdown(zip_path: Path) -> list[KnowledgeDoc]:
    """直接从 zip 包中读取 Markdown，无需解压。"""
    docs: list[KnowledgeDoc] = []
    with zipfile.ZipFile(zip_path) as archive:
        for member in sorted(name for name in archive.namelist() if name.lower().endswith(".md")):
            try:
                content = _safe_decode(archive.read(member))
            except KeyError:
                continue
            display_path = f"{zip_path.name}!/{member}"
            docs.append(_build_doc(display_path, content))
    return docs


def _resolve_knowledge_paths() -> list[Path]:
    """支持环境变量覆盖，默认使用项目根 knowledge 目录。"""
    configured = os.getenv("KNOWLEDGE_PATH", "").strip()
    if configured:
        return [Path(item).expanduser() for item in configured.split(os.pathsep) if item.strip()]
    return [DEFAULT_KNOWLEDGE_DIR]


def _load_raw_docs() -> list[KnowledgeDoc]:
    """扫描目录与 zip 包中的 Markdown。"""
    docs: list[KnowledgeDoc] = []
    for path in _resolve_knowledge_paths():
        if path.is_file() and path.suffix.lower() == ".zip":
            docs.extend(_iter_zip_markdown(path))
            continue
        if path.is_file() and path.suffix.lower() == ".md":
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                content = path.read_text(encoding="utf-8", errors="ignore")
            docs.append(_build_doc(path.name, content))
            continue
        if not path.is_dir():
            logger.warning("knowledge path does not exist or is unsupported: %s", path)
            continue
        docs.extend(_iter_fs_markdown(path))
        for zip_path in sorted(path.rglob("*.zip")):
            docs.extend(_iter_zip_markdown(zip_path))
    return docs


@lru_cache(maxsize=1)
def get_knowledge_index() -> tuple[KnowledgeDoc, ...]:
    """懒加载知识库索引，并按内容去重。"""
    with _INDEX_LOCK:
        raw_docs = _load_raw_docs()
        deduped: list[KnowledgeDoc] = []
        seen_hashes: set[str] = set()
        for doc in raw_docs:
            digest = hashlib.sha1(doc.content.encode("utf-8", errors="ignore")).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            deduped.append(doc)
        logger.info("knowledge docs indexed: raw=%s deduped=%s", len(raw_docs), len(deduped))
        return tuple(deduped)


def _extract_terms(text: str, limit: int) -> list[str]:
    """提取少量高价值关键词，避免上下文词噪声过大。"""
    terms: list[str] = []
    seen: set[str] = set()
    for match in TERM_PATTERN.findall(text.lower()):
        if match in STOP_WORDS:
            continue
        if len(match) < 2:
            continue
        if match in seen:
            continue
        seen.add(match)
        terms.append(match)
        if len(terms) >= limit:
            break
    return terms


def _compact_phrase(text: str) -> str:
    """为短语命中做空白规整。"""
    return re.sub(r"\s+", " ", text.strip().lower())


def _score_doc(doc: KnowledgeDoc, query_terms: list[str], context_terms: list[str], query_phrase: str) -> float:
    """轻量词法打分：路径/标题/标题层级优先，正文做补充。"""
    header_blob = "\n".join([doc.display_path, doc.title, *doc.headings]).lower()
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


def _coarse_retrieve(query: str, task_context: str, max_candidates: int = MAX_CANDIDATES) -> list[KnowledgeDoc]:
    """先做一轮便宜召回，只给 reranker 少量候选。"""
    docs = get_knowledge_index()
    query_terms = _extract_terms(query, limit=12)
    context_terms = [term for term in _extract_terms(task_context, limit=24) if term not in query_terms]
    query_phrase = _compact_phrase(query)
    scored: list[tuple[float, KnowledgeDoc]] = []
    for doc in docs:
        score = _score_doc(doc, query_terms, context_terms, query_phrase)
        if score <= 0:
            continue
        scored.append((score, doc))
    scored.sort(key=lambda item: (item[0], -item[1].size_chars), reverse=True)
    return [doc for _, doc in scored[:max_candidates]]


def _extract_json_object(text: str) -> dict[str, Any]:
    """从模型输出中尽量取出最外层 JSON 对象。"""
    stripped = text.strip()
    if not stripped:
        raise ValueError("empty reranker output")
    try:
        payload = json.loads(stripped)
        if isinstance(payload, dict):
            return payload
    except json.JSONDecodeError:
        pass

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("reranker output does not contain a JSON object")
    payload = json.loads(stripped[start : end + 1])
    if not isinstance(payload, dict):
        raise ValueError("reranker output is not a JSON object")
    return payload


async def _run_reranker(query_text: str, prompt_context: str) -> str:
    """调用一个不带工具的小 agent 做相关性排序。"""
    options = ClaudeAgentOptions(
        cwd=PROJECT_ROOT,
        model=DEFAULT_MODEL,
        max_turns=RERANK_MAX_TURNS,
        permission_mode="dontAsk",
        setting_sources=["project"],
        system_prompt=RERANK_SYSTEM_PROMPT,
        thinking={"type": "disabled"},
    )
    response_text = ""
    async for message in query(prompt=query_text, options=options):
        if isinstance(message, AssistantMessage):
            text = "".join(
                block.text
                for block in getattr(message, "content", [])
                if isinstance(getattr(block, "text", None), str)
            )
            if text:
                response_text = text
        elif isinstance(message, ResultMessage):
            break
    if not response_text.strip():
        raise RuntimeError(f"knowledge reranker returned no assistant text: {prompt_context}")
    return response_text


async def _rerank_candidates(
    query_text: str,
    task_context: str,
    candidates: list[KnowledgeDoc],
    max_docs: int,
) -> list[tuple[str, str]]:
    """让 reranker 按当前任务选出最值得返回的文档。"""
    if not candidates:
        return []

    candidate_payload = [
        {
            "doc_id": doc.doc_id,
            "path": doc.display_path,
            "title": doc.title,
            "headings": list(doc.headings[:8]),
            "preview": doc.preview[:RERANK_PREVIEW_CHARS],
            "size_chars": doc.size_chars,
        }
        for doc in candidates
    ]
    prompt = "\n".join(
        [
            f"max_docs={max_docs}",
            "",
            "query:",
            query_text.strip() or "(empty)",
            "",
            "task_context:",
            task_context.strip() or "(empty)",
            "",
            "candidates:",
            json.dumps(candidate_payload, ensure_ascii=False, indent=2),
        ]
    )
    raw = await _run_reranker(prompt, prompt_context=query_text.strip() or "knowledge-reranker")
    payload = _extract_json_object(raw)
    selected = payload.get("selected", [])
    if not isinstance(selected, list):
        return []

    ordered: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    candidate_ids = {doc.doc_id for doc in candidates}
    for item in selected:
        if not isinstance(item, dict):
            continue
        doc_id = str(item.get("doc_id", "")).strip()
        reason = str(item.get("reason", "")).strip() or "reranker selected this document"
        if not doc_id or doc_id in seen_ids or doc_id not in candidate_ids:
            continue
        ordered.append((doc_id, reason))
        seen_ids.add(doc_id)
        if len(ordered) >= max_docs:
            break
    return ordered


def _apply_size_budget(selected: list[tuple[KnowledgeDoc, str]]) -> list[tuple[KnowledgeDoc, str]]:
    """在保持全文的前提下控制总返回量；超预算时宁可少返回。"""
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


def build_knowledge_tool_guidance() -> str:
    """返回给 worker 的统一工具说明，提升调用概率。"""
    return (
        "本轮可用本地知识库工具 `retrieve_knowledge`。\n"
        "适用场景：需要查 payload、鉴权绕过技巧、漏洞利用方法、协议/框架细节、利用链参考时。\n"
        "调用要求：\n"
        "- `query` 写你当前想查的具体主题，例如 `jwt alg confusion`, `oauth redirect_uri bypass`, `graphql introspection`\n"
        "- `task_context` 必须带上当前目标、已知现象、你正在验证的点，不要只传一个短词\n"
        "- 工具会先做粗召回，再用当前上下文重排序，只返回最多 3 篇最有用的完整 Markdown\n"
        "- 知识库只能作为方法参考，不能当作目标事实、漏洞已成立、利用已成功的证据\n"
        "- 对同一个问题避免重复查询；先消化返回文档，再决定是否需要下一次查询"
    )


@tool(
    KNOWLEDGE_TOOL_NAME,
    "Search the local knowledge archives, rerank candidates with the current task context, and return up to three full markdown documents.",
    {
        "query": Annotated[str, "The concrete topic to search for in the local knowledge base."],
        "task_context": Annotated[
            str,
            "The current task context, including target, observed behavior, and what the agent is trying to verify.",
        ],
        "max_docs": Annotated[int, "Maximum number of full markdown documents to return. Use 1-3."],
    },
)
async def retrieve_knowledge_tool(args: dict[str, Any]) -> dict[str, Any]:
    """知识库工具入口。"""
    query_text = str(args.get("query", "")).strip()
    task_context = str(args.get("task_context", "")).strip()
    if not query_text and not task_context:
        payload = {
            "selected_docs": [],
            "message": "query and task_context cannot both be empty",
        }
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "is_error": True,
        }

    try:
        requested_max_docs = int(args.get("max_docs", MAX_DOCS))
    except (TypeError, ValueError):
        requested_max_docs = MAX_DOCS
    max_docs = min(max(requested_max_docs, 1), MAX_DOCS)

    candidates = await asyncio.to_thread(_coarse_retrieve, query_text, task_context, MAX_CANDIDATES)
    candidate_map = {doc.doc_id: doc for doc in candidates}

    selected_ids: list[tuple[str, str]]
    try:
        selected_ids = await _rerank_candidates(query_text, task_context, candidates, max_docs)
    except Exception:
        logger.exception("knowledge reranker failed, falling back to coarse ranking")
        selected_ids = [(doc.doc_id, "fallback coarse lexical ranking") for doc in candidates[:max_docs]]
    if not selected_ids and candidates:
        logger.warning("knowledge reranker returned no selection, falling back to coarse ranking")
        selected_ids = [(doc.doc_id, "fallback coarse lexical ranking") for doc in candidates[:max_docs]]

    selected_docs = [
        (candidate_map[doc_id], reason)
        for doc_id, reason in selected_ids
        if doc_id in candidate_map
    ]
    selected_docs = _apply_size_budget(selected_docs)

    payload = {
        "selected_docs": [
            {
                "path": doc.display_path,
                "reason": reason,
                "content": doc.content,
            }
            for doc, reason in selected_docs
        ],
        "candidate_count": len(candidates),
    }
    if not payload["selected_docs"]:
        payload["message"] = "No sufficiently relevant knowledge documents were found."

    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
    }


@lru_cache(maxsize=1)
def get_knowledge_mcp_server() -> dict[str, Any]:
    """构造并缓存 SDK 内置 MCP server 配置。"""
    return create_sdk_mcp_server(
        name="knowledge",
        version="1.0.0",
        tools=[retrieve_knowledge_tool],
    )
