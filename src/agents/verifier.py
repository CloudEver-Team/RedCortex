"""Authorized verification agents."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from src.agents.prompt_loader import render_runtime_prompt
from src.core.project_paths import DEFAULT_RUNTIME_DIR, LEGACY_PROJECT_ROOT, PROJECT_ROOT
from src.core.query_runner import log_agent_message

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

for env_file in (PROJECT_ROOT / ".env", LEGACY_PROJECT_ROOT / ".env"):
    if env_file.exists():
        load_dotenv(env_file)

if os.getenv("DEEPSEEK_API_KEY"):
    os.environ.setdefault("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    os.environ.setdefault("ANTHROPIC_AUTH_TOKEN", os.environ["DEEPSEEK_API_KEY"])
    os.environ.setdefault("ANTHROPIC_MODEL", "deepseek-chat")

DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL") or "deepseek-chat"
DEFAULT_MAX_TURNS = 50
DEFAULT_PROMPT_DIR = DEFAULT_RUNTIME_DIR / "claude_code_verify"
DEFAULT_MAIN_PROMPT_FILE = DEFAULT_PROMPT_DIR / "main_system_prompt.md"
DEFAULT_WORKER_PROMPT_FILE = DEFAULT_PROMPT_DIR / "worker_system_prompt.md"

VERIFICATION_MAIN_PROMPT = DEFAULT_MAIN_PROMPT_FILE.read_text(encoding="utf-8").strip()
VERIFICATION_WORKER_PROMPT = DEFAULT_WORKER_PROMPT_FILE.read_text(
    encoding="utf-8"
).strip()


def build_verification_main_prompt(
    prompt_dir: str | Path = DEFAULT_PROMPT_DIR,
) -> str:
    prompt_file = Path(prompt_dir) / "main_system_prompt.md"
    if not prompt_file.is_file():
        prompt_file = DEFAULT_MAIN_PROMPT_FILE
    return render_runtime_prompt(prompt_file)


def build_verification_worker_prompt(
    prompt_dir: str | Path = DEFAULT_PROMPT_DIR,
) -> str:
    prompt_file = Path(prompt_dir) / "worker_system_prompt.md"
    if not prompt_file.is_file():
        prompt_file = DEFAULT_WORKER_PROMPT_FILE
    return render_runtime_prompt(prompt_file)


class VerifierAgent:
    agent_name = "verification-main"

    def __init__(self, cwd: str | Path) -> None:
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for VerifierAgent")
        self.cwd = Path(cwd)
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=build_verification_main_prompt(self.cwd),
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            tools=[],
            thinking={"type": "disabled"},
        )

    async def run(self, prompt: str) -> str:
        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                log_agent_message(self.agent_name, message)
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
        except Exception:
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

        return response_text


class VerifierWorkerAgent:
    agent_name = "verification-worker"

    def __init__(self, cwd: str | Path) -> None:
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for VerifierWorkerAgent")
        self.cwd = Path(cwd)
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            permission_mode="bypassPermissions",
            setting_sources=["project", "local"],
            system_prompt=build_verification_worker_prompt(self.cwd),
            tools={"type": "preset", "preset": "claude_code"},
            thinking={"type": "disabled"},
        )

    async def run(self, prompt: str) -> str:
        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                log_agent_message(self.agent_name, message)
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
        except Exception:
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

        return response_text

    async def run_named_task(
        self,
        task_description: str,
        *,
        agent_name: str = "",
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        pieces = []
        if agent_name:
            pieces.append(f"Use the {agent_name}:")
        pieces.append(task_description.strip())
        if context:
            pieces.append(f"\nContext:\n{context}")
        return await self.run("\n".join(piece for piece in pieces if piece))
