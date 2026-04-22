"""Decision Agent — 顺序逐题竞赛调度器。

流程：
1. 拉取所有未解出题目，按 easy → medium → hard 排序
2. 逐题处理：启动靶机 → 拿 Hint → 创建任务开打 → 计时
3. 打出 flag → 自动提交 → 标记已解决 → 下一题
4. 超时未解出 → 保存做题核心内容到 Markdown → 停止任务 → 下一题
5. 所有题目打完一轮结束，等人工决定

设计原则：
- 纯规则引擎，零 LLM 消耗
- 一次只打一道题（顺序执行）
- 后台线程持续扫描 flag 并自动提交
- 超时后自动生成赛题报告文档
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Awaitable

from src.core.competition.api import COMPETITION_INSTANCE_RESET_GUIDANCE

logger = logging.getLogger(__name__)

FLAG_RE = re.compile(r"flag\{[^}\r\n]+\}", re.IGNORECASE)
DIFFICULTY_ORDER_ASC = {"easy": 0, "medium": 1, "hard": 2}
DIFFICULTY_ORDER_DESC = {"hard": 0, "medium": 1, "easy": 2}
MAX_LOG_ENTRIES = 2000


@dataclass
class DecisionLogEntry:
    timestamp: float
    action: str
    challenge_code: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "action": self.action,
            "challenge_code": self.challenge_code,
            "detail": self.detail,
        }


@dataclass
class ChallengeProgress:
    """跟踪单道题目的攻打进度。"""
    code: str
    title: str
    difficulty: str = ""
    level: int = 1
    total_score: int = 0
    total_got_score: int = 0
    flag_count: int = 1
    flag_got_count: int = 0
    description: str = ""
    hint: str = ""
    entrypoints: list[str] = field(default_factory=list)
    run_id: str = ""
    status: str = "pending"  # pending / running / solved / timeout / skipped / error / preempted
    started_at: float = 0.0
    finished_at: float = 0.0
    submitted_flags: list[str] = field(default_factory=list)
    error: str = ""


class DecisionAgent:
    """顺序逐题竞赛调度器。

    不使用 LLM，所有决策基于规则：
    - 按难度排序逐题攻打
    - 每题先拿 hint
    - 超时自动保存进度并切换下一题
    """

    def __init__(
        self,
        competition_client: Any,  # CompetitionClient
        create_task_fn: Callable[[dict], dict[str, Any]],
        cancel_task_fn: Callable[[str], Awaitable[dict[str, Any]]],
        get_run_result_fn: Callable[[str], dict[str, Any]],
        get_run_agent_outputs_fn: Callable[[str], dict[str, list[dict[str, Any]]]],
        get_run_facts_fn: Callable[[str], list[dict[str, Any]]],
        get_run_evidence_fn: Callable[[str], list[dict[str, Any]]],
        get_run_task_fn: Callable[[str], asyncio.Task | None],
        submit_flags_fn: Callable[[Any, str, dict[str, Any]], Awaitable[list[dict[str, Any]]]],
        *,
        challenge_timeout_min: int = 45,
        order: str = "easy_first",
        target_levels: tuple[int, ...] = (),
        priority_levels: tuple[int, ...] = (),
        target_codes: tuple[str, ...] = (),
        max_parallel: int = 1,
        stall_check_interval_sec: int = 300,
        stall_max_strikes: int = 0,
        flag_bonus_min: int = 20,
        data_dir: Path | None = None,
        workflow_id: str = "",
        arena_id: str = "",
        poll_interval_sec: float = 10.0,
        settings: Any | None = None,
    ) -> None:
        self.client = competition_client
        self._create_task = create_task_fn
        self._cancel_task = cancel_task_fn
        self._get_run_result = get_run_result_fn
        self._get_run_agent_outputs = get_run_agent_outputs_fn
        self._get_run_facts = get_run_facts_fn
        self._get_run_evidence = get_run_evidence_fn
        self._get_run_task = get_run_task_fn
        self._submit_flags = submit_flags_fn

        self.challenge_timeout_sec = challenge_timeout_min * 60
        self.order = order
        self.target_levels = target_levels
        self.priority_levels = set(priority_levels)
        self.target_codes = set(target_codes)
        self.max_parallel = max(1, max_parallel)
        self.stall_check_interval_sec = stall_check_interval_sec
        self.stall_max_strikes = stall_max_strikes
        self.flag_bonus_sec = flag_bonus_min * 60
        self.data_dir = data_dir or Path("data/competition")
        self.workflow_id = workflow_id
        self.arena_id = arena_id
        self.poll_interval_sec = poll_interval_sec
        self._settings = settings
        self.agent_node = ""

        self._challenges: list[ChallengeProgress] = []
        self._current: ChallengeProgress | None = None
        self._decision_log: list[DecisionLogEntry] = []
        self._running = False
        self._cancel_event: asyncio.Event | None = None
        self._started_at: float = 0.0
        self._finished_at: float = 0.0
        self._instance_lock = asyncio.Lock()

    # ── Logging ───────────────────────────────────────────────

    def _log(self, action: str, code: str, detail: str) -> None:
        entry = DecisionLogEntry(
            timestamp=time.time(), action=action,
            challenge_code=code, detail=detail,
        )
        self._decision_log.append(entry)
        if len(self._decision_log) > MAX_LOG_ENTRIES:
            self._decision_log = self._decision_log[-MAX_LOG_ENTRIES:]
        logger.info("[DA] %s %s: %s", action, code, detail)

    # ── Status API ────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._running

    def get_status(self) -> dict[str, Any]:
        challenges_info = []
        for p in self._challenges:
            challenges_info.append({
                "code": p.code,
                "title": p.title,
                "difficulty": p.difficulty,
                "level": p.level,
                "total_score": p.total_score,
                "flag_count": p.flag_count,
                "flag_got_count": p.flag_got_count,
                "status": p.status,
                "run_id": p.run_id,
                "hint": bool(p.hint),
                "submitted_flags": list(p.submitted_flags),
                "error": p.error,
            })
        current_code = self._current.code if self._current else ""
        current_elapsed = 0
        if self._current and self._current.started_at:
            current_elapsed = int(time.time() - self._current.started_at)
        return {
            "running": self._running,
            "current_challenge": current_code,
            "current_elapsed_sec": current_elapsed,
            "timeout_sec": self.challenge_timeout_sec,
            "challenges": challenges_info,
            "solved": sum(1 for p in self._challenges if p.status == "solved"),
            "timeout": sum(1 for p in self._challenges if p.status == "timeout"),
            "pending": sum(1 for p in self._challenges if p.status == "pending"),
            "total": len(self._challenges),
            "total_score": sum(p.total_got_score for p in self._challenges),
            "max_score": sum(p.total_score for p in self._challenges),
            "started_at": self._started_at,
            "finished_at": self._finished_at,
        }

    def get_logs(self, since: float = 0.0, limit: int = 200) -> list[dict[str, Any]]:
        entries = self._decision_log
        if since > 0:
            entries = [e for e in entries if e.timestamp > since]
        return [e.to_dict() for e in entries[-limit:]]

    # ── Lifecycle ─────────────────────────────────────────────

    def stop(self) -> None:
        """Signal the agent to stop (will stop after current challenge)."""
        if self._cancel_event:
            self._cancel_event.set()

    async def run(self) -> dict[str, Any]:
        """主入口：并行工作池模式攻打题目。

        同时运行 max_parallel 个任务，任何任务完成后立即补充下一题，
        直到所有题目打完或收到取消信号。
        """
        self._running = True
        self._started_at = time.time()
        self._finished_at = 0.0
        self._cancel_event = asyncio.Event()
        self._log("start", "-",
                   f"🏁 竞赛调度器启动 (并行={self.max_parallel}, "
                   f"赛区={self.target_levels or '全部'})")

        # 启动延迟
        delay_min = getattr(self._settings, 'competition', None)
        delay_sec = int(getattr(delay_min, 'start_delay_min', 0) if delay_min else 0) * 60
        if delay_sec > 0:
            self._log("delay", "-", f"⏳ 热身等待 {delay_sec // 60} 分钟后开始...")
            await asyncio.sleep(delay_sec)
            if self._cancel_event.is_set():
                self._log("cancelled", "-", "等待期间收到停止信号")
                return self.get_status()

        try:
            # 1. 拉取并排序题目，无可打题目时持续轮询等待
            await self._fetch_and_sort_challenges()
            while not [c for c in self._challenges if c.status == "pending"]:
                if self._cancel_event.is_set():
                    self._log("cancelled", "-", "等待期间收到停止信号")
                    return self.get_status()
                self._log("wait", "-",
                           f"暂无目标赛区题目，{self.poll_interval_sec:.0f}s 后重试...")
                await asyncio.sleep(self.poll_interval_sec)
                await self._fetch_and_sort_challenges()

            unsolved = [c for c in self._challenges if c.status == "pending"]
            self._log("plan", "-",
                       f"共 {len(self._challenges)} 题，{len(unsolved)} 题待攻打 "
                       f"(并行={self.max_parallel}, "
                       f"超时={self.challenge_timeout_sec // 60}分钟/题)")

            # 2. 并行工作池：同时跑 max_parallel 个题
            if self.max_parallel <= 1:
                # 单并发时保留确定性的串行执行。
                await self._run_serial()
            else:
                await self._run_parallel()

            # 3. 汇总
            solved = sum(1 for p in self._challenges if p.status == "solved")
            timeout_count = sum(1 for p in self._challenges if p.status == "timeout")
            total_score = sum(p.total_got_score for p in self._challenges)
            self._log("finish", "-",
                       f"🏁 一轮结束: {solved} 解出 / {timeout_count} 超时 / "
                       f"总分 {total_score}")
            return self.get_status()

        except Exception as exc:
            self._log("error", "-", f"调度器异常: {exc!r}")
            logger.exception("Decision agent fatal error")
            return self.get_status()
        finally:
            self._running = False
            self._finished_at = time.time()

    async def _run_serial(self) -> None:
        """串行模式：逐题攻打（max_parallel=1 时使用），打完后持续轮询新题目。"""
        known_codes: set[str] = {c.code for c in self._challenges}

        while not self._cancel_event.is_set():
            # 处理当前所有 pending 题目
            for i, challenge in enumerate(self._challenges):
                if self._cancel_event.is_set():
                    self._log("cancelled", "-", "收到停止信号，提前结束")
                    return
                if challenge.status != "pending":
                    continue
                self._log("next", challenge.code,
                           f"📋 [{i+1}/{len(self._challenges)}] "
                           f"开始攻打: {challenge.title} [{challenge.difficulty}]")
                await self._attack_challenge(challenge)

            # 所有题目处理完毕，持续轮询新题目
            found_new = False
            while not self._cancel_event.is_set():
                await asyncio.sleep(self.poll_interval_sec)
                try:
                    snapshot = await asyncio.to_thread(self.client.list_challenges)
                except Exception:
                    continue
                for c in list(snapshot.get("challenges") or []):
                    if c.code in known_codes:
                        continue
                    if self.target_levels and c.level not in self.target_levels:
                        continue
                    if c.is_solved:
                        continue
                    known_codes.add(c.code)
                    progress = ChallengeProgress(
                        code=c.code, title=c.title, difficulty=c.difficulty,
                        level=c.level, total_score=c.total_score,
                        total_got_score=c.total_got_score,
                        flag_count=c.flag_count, flag_got_count=c.flag_got_count,
                        description=c.description, entrypoints=list(c.entrypoint),
                    )
                    self._challenges.append(progress)
                    self._log("new_challenge", c.code,
                               f"🆕 发现新题目: {c.title} [赛区{c.level}]")
                    found_new = True
                if found_new:
                    break  # 回到外层循环处理新题目

    async def _run_parallel(self) -> None:
        """并行工作池模式：同时跑 max_parallel 个题目。

        使用 asyncio 任务集合，完成一个立即补充下一个。
        支持高优先级赛区抢占：当高优先级题目出现且槽位满时，
        终止运行时间最长的非高优先级任务来腾出位置。
        """
        pending_queue: list[ChallengeProgress] = [
            c for c in self._challenges if c.status == "pending"
        ]
        active_tasks: dict[asyncio.Task, ChallengeProgress] = {}
        queue_idx = 0
        # 记录已知题目代码，用于检测新题目
        known_codes: set[str] = {c.code for c in self._challenges}

        def _next_pending(priority_only: bool = False) -> ChallengeProgress | None:
            nonlocal queue_idx
            if priority_only:
                # 从队列中找第一个高优先级 pending 题目
                for c in pending_queue:
                    if c.status == "pending" and c.level in self.priority_levels:
                        return c
                return None
            while queue_idx < len(pending_queue):
                c = pending_queue[queue_idx]
                queue_idx += 1
                if c.status == "pending":
                    return c
            return None

        def _pick_preempt_victim() -> asyncio.Task | None:
            """选择一个非高优先级的活跃任务作为抢占目标。
            优先选择：无flag得分 > 运行时间最长。"""
            candidates: list[tuple[asyncio.Task, ChallengeProgress]] = []
            for t, ch in active_tasks.items():
                if ch.level not in self.priority_levels:
                    candidates.append((t, ch))
            if not candidates:
                return None
            # 排序：flag_got_count 升序（0分优先被抢占），再按 started_at 升序（运行最久优先）
            candidates.sort(key=lambda x: (x[1].flag_got_count, x[1].started_at))
            return candidates[0][0]

        # 初始填充工作池
        while len(active_tasks) < self.max_parallel:
            challenge = _next_pending()
            if not challenge:
                break
            task = asyncio.create_task(self._attack_challenge(challenge))
            active_tasks[task] = challenge
            self._log("parallel_start", challenge.code,
                       f"🚀 [{len(active_tasks)}/{self.max_parallel}] "
                       f"并行启动: {challenge.title} [{challenge.difficulty}] 赛区{challenge.level}")

        # 工作池循环：有任务完成就补充
        while active_tasks:
            if self._cancel_event.is_set():
                self._log("cancelled", "-", "收到停止信号，等待当前任务结束...")
                for task in active_tasks:
                    task.cancel()
                await asyncio.gather(*active_tasks, return_exceptions=True)
                break

            done, _ = await asyncio.wait(
                active_tasks.keys(),
                timeout=self.poll_interval_sec,
                return_when=asyncio.FIRST_COMPLETED,
            )

            for task in done:
                challenge = active_tasks.pop(task)
                try:
                    task.result()
                except asyncio.CancelledError:
                    pass  # 被抢占的任务，已在抢占时记录日志
                except Exception as exc:
                    logger.warning("attack task for %s raised: %r", challenge.code, exc)

                self._log("parallel_done", challenge.code,
                           f"✅ 完成: {challenge.title} → {challenge.status}")

                # 补充下一题
                if not self._cancel_event.is_set():
                    next_challenge = _next_pending()
                    if next_challenge:
                        new_task = asyncio.create_task(self._attack_challenge(next_challenge))
                        active_tasks[new_task] = next_challenge
                        remaining = sum(1 for c in pending_queue[queue_idx:] if c.status == "pending")
                        self._log("parallel_start", next_challenge.code,
                                   f"🚀 补充: {next_challenge.title} [{next_challenge.difficulty}] "
                                   f"赛区{next_challenge.level} (剩余 {remaining} 题)")
                    elif not active_tasks:
                        # 所有题目打完，持续轮询等待新题目
                        self._log("parallel_poll", "-",
                                   "所有题目已完成，继续轮询新题目...")
                        while not self._cancel_event.is_set():
                            await asyncio.sleep(self.poll_interval_sec)
                            try:
                                snapshot = await asyncio.to_thread(self.client.list_challenges)
                            except Exception:
                                continue
                            challenges_raw = list(snapshot.get("challenges") or [])
                            for c in challenges_raw:
                                if c.code in known_codes:
                                    continue
                                if self.target_levels and c.level not in self.target_levels:
                                    continue
                                if c.is_solved:
                                    continue
                                known_codes.add(c.code)
                                progress = ChallengeProgress(
                                    code=c.code, title=c.title,
                                    difficulty=c.difficulty, level=c.level,
                                    total_score=c.total_score,
                                    total_got_score=c.total_got_score,
                                    flag_count=c.flag_count,
                                    flag_got_count=c.flag_got_count,
                                    description=c.description,
                                    entrypoints=list(c.entrypoint),
                                )
                                self._challenges.append(progress)
                                pending_queue.append(progress)
                                self._log("new_challenge", c.code,
                                           f"🆕 发现新题目: {c.title} [赛区{c.level}]")
                            # 检查是否有新的 pending 题目可以启动
                            new_pending = _next_pending()
                            if new_pending:
                                new_task = asyncio.create_task(self._attack_challenge(new_pending))
                                active_tasks[new_task] = new_pending
                                self._log("parallel_start", new_pending.code,
                                           f"🚀 新题启动: {new_pending.title} [{new_pending.difficulty}]")
                                break  # 跳出轮询循环，回到主工作池循环

            # ── 高优先级抢占检测 ──
            if self.priority_levels and not self._cancel_event.is_set():
                await self._check_priority_preemption(
                    pending_queue, active_tasks, known_codes,
                    _next_pending, _pick_preempt_victim,
                )

            self._current = None

    async def _check_priority_preemption(
        self,
        pending_queue: list[ChallengeProgress],
        active_tasks: dict[asyncio.Task, ChallengeProgress],
        known_codes: set[str],
        _next_pending_fn,
        _pick_victim_fn,
    ) -> None:
        """检查是否有新的高优先级题目需要抢占。

        1. 从平台重新拉取题目列表
        2. 发现新的高优先级题目 → 加入 pending_queue
        3. 如果槽位满且有非高优先级任务 → 抢占
        """
        try:
            snapshot = await asyncio.to_thread(self.client.list_challenges)
        except Exception:
            return

        challenges_raw = list(snapshot.get("challenges") or [])
        new_priority: list[ChallengeProgress] = []

        for c in challenges_raw:
            if c.code in known_codes:
                continue
            # 赛区过滤（高优先级赛区始终通过）
            if self.target_levels and c.level not in self.target_levels and c.level not in self.priority_levels:
                continue
            if c.is_solved:
                continue
            known_codes.add(c.code)
            progress = ChallengeProgress(
                code=c.code, title=c.title, difficulty=c.difficulty,
                level=c.level, total_score=c.total_score,
                total_got_score=c.total_got_score,
                flag_count=c.flag_count, flag_got_count=c.flag_got_count,
                description=c.description, entrypoints=list(c.entrypoint),
            )
            self._challenges.append(progress)
            pending_queue.append(progress)

            if c.level in self.priority_levels:
                new_priority.append(progress)
                self._log("priority_new", c.code,
                           f"⚡ 发现高优先级题目: {c.title} [赛区{c.level}]")

        # 尝试为每个新的高优先级题目安排槽位
        for prio_challenge in new_priority:
            if prio_challenge.status != "pending":
                continue

            # 有空槽，直接启动
            if len(active_tasks) < self.max_parallel:
                task = asyncio.create_task(self._attack_challenge(prio_challenge))
                active_tasks[task] = prio_challenge
                self._log("priority_start", prio_challenge.code,
                           f"⚡ 高优先级直接启动: {prio_challenge.title} "
                           f"[{len(active_tasks)}/{self.max_parallel}]")
                continue

            # 槽位满，尝试抢占
            victim_task = _pick_victim_fn()
            if victim_task is None:
                self._log("priority_skip", prio_challenge.code,
                           f"⚠️ 无法抢占: 所有活跃任务都是高优先级")
                continue

            victim_challenge = active_tasks[victim_task]
            self._log("preempt", victim_challenge.code,
                       f"🔄 抢占: 终止 {victim_challenge.title} [赛区{victim_challenge.level}] "
                       f"→ 让位给 {prio_challenge.title} [赛区{prio_challenge.level}]")

            # 标记被抢占状态
            victim_challenge.status = "preempted"
            victim_challenge.finished_at = time.time()

            # 停止被抢占任务的底层 run
            await self._stop_task(victim_challenge)
            victim_task.cancel()
            try:
                await victim_task
            except (asyncio.CancelledError, Exception):
                pass
            active_tasks.pop(victim_task, None)

            # 启动高优先级任务
            new_task = asyncio.create_task(self._attack_challenge(prio_challenge))
            active_tasks[new_task] = prio_challenge
            self._log("priority_start", prio_challenge.code,
                       f"⚡ 抢占启动: {prio_challenge.title} [赛区{prio_challenge.level}] "
                       f"[{len(active_tasks)}/{self.max_parallel}]")

    # ── 拉取题目 ──────────────────────────────────────────────

    async def _fetch_and_sort_challenges(self) -> None:
        """从平台拉取题目列表，过滤已解出和非目标赛区，按配置排序。"""
        try:
            snapshot = await asyncio.to_thread(self.client.list_challenges)
        except Exception as exc:
            self._log("error", "-", f"拉取题目失败: {exc!r}")
            return

        challenges_raw = list(snapshot.get("challenges") or [])
        order_map = DIFFICULTY_ORDER_ASC if self.order == "easy_first" else (
            DIFFICULTY_ORDER_DESC if self.order == "hard_first" else {}
        )

        self._challenges = []
        skipped_levels = 0
        skipped_codes = 0
        for c in challenges_raw:
            # 题目代码过滤：如果指定了 target_codes，只处理指定题目
            if self.target_codes and c.code not in self.target_codes:
                skipped_codes += 1
                continue

            # 赛区过滤：如果指定了 target_levels（且未指定 target_codes），只处理目标赛区的题目
            if not self.target_codes and self.target_levels and c.level not in self.target_levels:
                skipped_levels += 1
                continue

            progress = ChallengeProgress(
                code=c.code,
                title=c.title,
                difficulty=c.difficulty,
                level=c.level,
                total_score=c.total_score,
                total_got_score=c.total_got_score,
                flag_count=c.flag_count,
                flag_got_count=c.flag_got_count,
                description=c.description,
                entrypoints=list(c.entrypoint),
            )
            if c.is_solved:
                progress.status = "solved"
                progress.flag_got_count = c.flag_got_count
            self._challenges.append(progress)

        if skipped_codes > 0:
            self._log("filter", "-",
                       f"按题目代码过滤: 跳过 {skipped_codes} 题 (目标: {self.target_codes})")
        if skipped_levels > 0:
            self._log("filter", "-",
                       f"按赛区过滤: 跳过 {skipped_levels} 题 (目标赛区: {self.target_levels})")

        if order_map:
            self._challenges.sort(key=lambda p: (
                0 if p.status == "pending" else 1,  # 待打的排前面
                order_map.get(p.difficulty, 99),
                p.level,
                -p.total_score,
            ))

    # ── 攻打单题 ──────────────────────────────────────────────

    async def _attack_challenge(self, challenge: ChallengeProgress) -> None:
        """攻打一道题：启动靶机 → hint → 创建任务 → 计时 → 扫描flag → 超时/成功。"""
        self._current = challenge
        challenge.status = "running"
        challenge.started_at = time.time()

        try:
            # Step 1: 启动靶机
            entrypoints = await self._ensure_instance_running(challenge)
            if not entrypoints:
                challenge.status = "error"
                challenge.error = "无法启动靶机或获取入口地址"
                self._log("error", challenge.code, challenge.error)
                return

            # Step 2: 获取 Hint
            await self._acquire_hint(challenge)

            # Step 3: 创建任务
            run_id = await self._launch_task(challenge, entrypoints)
            if not run_id:
                challenge.status = "error"
                challenge.error = "创建任务失败"
                return
            challenge.run_id = run_id

            # Step 4: 等待完成或超时，期间持续扫描 flag
            solved = await self._wait_for_completion(challenge)

            if solved:
                challenge.status = "solved"
                self._log("solved", challenge.code,
                           f"🎉 已解决! {challenge.title}")
            else:
                challenge.status = "timeout"
                self._log("timeout", challenge.code,
                           f"⏰ 超时 ({self.challenge_timeout_sec // 60}分钟)")
                # 停止任务
                await self._stop_task(challenge)
                # 保存进度报告
                await self._save_challenge_report(challenge)

        except Exception as exc:
            challenge.status = "error"
            challenge.error = repr(exc)
            self._log("error", challenge.code, f"攻打异常: {exc!r}")
            if challenge.run_id:
                await self._stop_task(challenge)
        finally:
            challenge.finished_at = time.time()
            # 关闭靶机实例
            await self._stop_instance(challenge)

    async def _ensure_instance_running(self, challenge: ChallengeProgress) -> list[str]:
        """确保靶机实例运行中，返回入口地址列表。使用锁避免并发启动冲突。"""
        max_retries = 5
        for attempt in range(1, max_retries + 1):
            try:
                async with self._instance_lock:
                    start_payload = await asyncio.to_thread(
                        self.client.start_challenge, challenge.code
                    )
                entrypoints = list(start_payload.get("entrypoint") or [])
                if entrypoints:
                    challenge.entrypoints = entrypoints
                    self._log("instance", challenge.code,
                               f"靶机启动成功: {', '.join(entrypoints)}")
                    return entrypoints

                # 如果 start 返回空，尝试从 challenge 自身的 entrypoint
                if challenge.entrypoints:
                    return challenge.entrypoints
                self._log("error", challenge.code, "靶机无入口地址")
                return []
            except Exception as exc:
                err_msg = str(exc)
                if "启动或停止中" in err_msg and attempt < max_retries:
                    wait_sec = 5 * attempt
                    self._log("retry", challenge.code,
                               f"靶机启动冲突，{wait_sec}s 后重试 ({attempt}/{max_retries})")
                    await asyncio.sleep(wait_sec)
                    continue
                self._log("error", challenge.code, f"启动靶机失败: {exc!r}")
                return []
        return []

    async def _acquire_hint(self, challenge: ChallengeProgress) -> None:
        """获取题目提示。"""
        try:
            hint = await asyncio.to_thread(self.client.view_hint, challenge.code)
            if hint:
                challenge.hint = hint
                self._log("hint", challenge.code,
                           f"💡 获取提示: {hint[:80]}{'...' if len(hint) > 80 else ''}")
            else:
                self._log("hint", challenge.code, "该题目暂无提示")
        except Exception as exc:
            self._log("hint_error", challenge.code, f"获取提示失败: {exc!r}")

    async def _launch_task(self, challenge: ChallengeProgress, entrypoints: list[str]) -> str:
        """创建一个任务 run 来攻打这道题。返回 run_id 或空字符串。"""
        ep_str = ", ".join(entrypoints) if entrypoints else "(none)"
        hint_str = challenge.hint or "(none)"
        parts = [
            "【比赛赛题任务】",
            f"- challenge_code: {challenge.code}",
            f"- title: {challenge.title}",
            f"- difficulty: {challenge.difficulty}",
            f"- level: {challenge.level}",
            f"- flag_count: {challenge.flag_count}",
            f"- description: {challenge.description}",
            f"- entrypoints: {ep_str}",
            f"- hint: {hint_str}",
            "",
            COMPETITION_INSTANCE_RESET_GUIDANCE,
        ]

        # 注入 bootstrap writeups（多 flag 题的历史攻击路径）
        writeups = self._get_writeups_for_challenge(challenge)
        if writeups:
            if challenge.flag_got_count > 0:
                parts.append(
                    f"\n📌 平台提交记录: 已记分 {challenge.flag_got_count}/{challenge.flag_count} 个 flag。"
                    "这只是平台状态，不表示当前新实例里仍保留历史利用现场。"
                )
            parts.append(
                "\n📖 历史成功攻击路径（仅供在当前新实例中重新验证和快速复现；"
                "不得假设其中的 webshell、会话、临时文件、内网隧道或进程仍存在；"
                "若平台未记分仍需重新取出并提交）:"
            )
            for idx, wp in enumerate(writeups, start=1):
                title = wp.get("title") or f"历史路径 {idx}"
                parts.append(f"  {idx}. {title}\n     {wp['writeup']}")
            if challenge.flag_got_count == 0:
                parts.append(
                    f"\n当前平台尚未记分，请先在当前新实例中按上述 WP 重新验证并复现已知 flag，再继续寻找其余 "
                    f"{challenge.flag_count} 个 flag。"
                )
            elif challenge.flag_got_count < (challenge.flag_count or 1):
                parts.append(
                    f"\n请寻找剩余 {(challenge.flag_count or 1) - challenge.flag_got_count} 个 flag；"
                    "如果需要复用历史攻击链，必须先在当前新实例中重建必要落点。"
                )

        parts.extend([
            "",
            "要求：",
            "1. 立刻从实例入口开始渗透测试，不要等待额外人工指令。",
            "2. 优先寻找并提取真实 flag；如果存在多个 flag，尽量全部找出。",
            "3. 最终输出必须原样包含 flag 值，不允许伪造或猜测。",
        ])
        target = "\n".join(parts).strip()

        task_payload = {
            "task_name": f"[竞赛][{challenge.difficulty}] {challenge.title}",
            "target": target,
            "workflow": self.workflow_id,
            "arena": self.arena_id,
            "agent_node": self.agent_node,
            "metadata": {
                "source": "competition",
                "challenge_code": challenge.code,
                "challenge_title": challenge.title,
                "challenge_difficulty": challenge.difficulty,
                "challenge_level": challenge.level,
                "expected_flag_count": challenge.flag_count or 1,
                "stop_on_first_flag": (challenge.flag_count or 1) <= 1,
                "challenge_entrypoints": entrypoints,
                "challenge_hint": challenge.hint,
            },
        }
        try:
            created = self._create_task(task_payload)
            run_id = created.get("run_id", "")
            self._log("launch", challenge.code, f"🚀 任务已创建: {run_id}")
            return run_id
        except Exception as exc:
            self._log("error", challenge.code, f"创建任务失败: {exc!r}")
            return ""

    def _get_writeups_for_challenge(self, challenge: ChallengeProgress) -> list[dict[str, str]]:
        """获取该题的 bootstrap writeups（仅多 flag 题有效）。"""
        if not self._settings:
            return []
        try:
            return self._settings.get_bootstrap_writeups(
                challenge.code, challenge.flag_count or 1
            )
        except Exception:
            return []

    async def _wait_for_completion(self, challenge: ChallengeProgress) -> bool:
        """等待任务完成或超时。期间持续扫描 flag 并提交，同时检测进展停滞。返回是否解出。"""
        # timeout_sec=0 表示不限时
        if self.challenge_timeout_sec > 0:
            deadline = challenge.started_at + self.challenge_timeout_sec
        else:
            deadline = float("inf")
        last_stall_check = time.time()
        last_memory_snapshot = self._snapshot_memory_counts(challenge.run_id)
        stall_strikes = 0

        while time.time() < deadline:
            if self._cancel_event and self._cancel_event.is_set():
                return False

            # 检查任务是否已自然完成
            task = self._get_run_task(challenge.run_id)
            result = self._get_run_result(challenge.run_id)

            if task is None or task.done():
                # 任务已结束，做一次 flag 扫描
                new_flags = await self._scan_and_submit_flags(challenge)
                if new_flags > 0 and self.flag_bonus_sec > 0:
                    deadline += new_flags * self.flag_bonus_sec
                    self._log("extend", challenge.code,
                               f"🎯 提交 {new_flags} 个flag，延长 {new_flags * self.flag_bonus_sec // 60} 分钟")
                # 刷新平台状态
                if await self._check_solved_on_platform(challenge):
                    return True
                # 任务结束但未解出
                self._log("task_done", challenge.code,
                           f"任务自然结束，未解出 flag")
                return False

            # 任务仍在运行，扫描 flag
            new_flags = await self._scan_and_submit_flags(challenge)
            if new_flags > 0 and self.flag_bonus_sec > 0:
                deadline += new_flags * self.flag_bonus_sec
                self._log("extend", challenge.code,
                           f"🎯 提交 {new_flags} 个flag，延长 {new_flags * self.flag_bonus_sec // 60} 分钟")

            # 检查平台状态
            if await self._check_solved_on_platform(challenge):
                return True

            # 进展停滞检测（stall_max_strikes <= 0 时禁用）
            if self.stall_max_strikes > 0:
                now = time.time()
                if now - last_stall_check >= self.stall_check_interval_sec:
                    current_snapshot = self._snapshot_memory_counts(challenge.run_id)
                    if current_snapshot == last_memory_snapshot:
                        stall_strikes += 1
                        self._log("stall", challenge.code,
                                   f"⚠️ 进展停滞 ({stall_strikes}/{self.stall_max_strikes})，"
                                   f"最近 {self.stall_check_interval_sec // 60} 分钟无新发现")
                        if stall_strikes >= self.stall_max_strikes:
                            self._log("stall_abort", challenge.code,
                                       f"🛑 连续 {stall_strikes} 次无进展，提前终止")
                            return False
                    else:
                        stall_strikes = 0
                        self._log("progress", challenge.code,
                                   f"📊 有新进展: {self._describe_memory_diff(last_memory_snapshot, current_snapshot)}")
                    last_memory_snapshot = current_snapshot
                    last_stall_check = now

            # 等待下一轮扫描
            await asyncio.sleep(min(self.poll_interval_sec, deadline - time.time()))

        # 超时
        return False

    def _snapshot_memory_counts(self, run_id: str) -> dict[str, int]:
        """基于文件统计各类计数，用于进展检测。"""
        try:
            from src.core.state.run_events import RUN_RESULTS
            from pathlib import Path
            result = RUN_RESULTS.get(run_id, {})
            files_dir = result.get("files_dir", "")
            topo_lines = 0
            node_count = 0
            if files_dir:
                fp = Path(files_dir)
                topology_file = fp / "topology.md"
                if topology_file.exists():
                    topo_lines = len(topology_file.read_text(encoding="utf-8", errors="replace").splitlines())
                nodes_dir = fp / "nodes"
                if nodes_dir.is_dir():
                    node_count = len(list(nodes_dir.glob("*.md")))
            flags_count = len(result.get("flags", []))
            return {
                "topology_lines": topo_lines,
                "nodes": node_count,
                "flags": flags_count,
            }
        except Exception:
            return {}

    @staticmethod
    def _describe_memory_diff(old: dict[str, int], new: dict[str, int]) -> str:
        """描述两次快照之间的差异。"""
        diffs = []
        for key in new:
            delta = new.get(key, 0) - old.get(key, 0)
            if delta > 0:
                labels = {
                    "topology_lines": "拓扑行数",
                    "nodes": "节点",
                    "flags": "Flag",
                }
                diffs.append(f"{labels.get(key, key)}+{delta}")
        return ", ".join(diffs) if diffs else "微小变化"

    async def _scan_and_submit_flags(self, challenge: ChallengeProgress) -> int:
        """从任务输出中扫描 flag 并提交。返回本次新提交正确的 flag 数量。"""
        if not challenge.run_id:
            return 0

        # 1) 从 run result 中提取 flag（原有逻辑）
        result = self._get_run_result(challenge.run_id)
        submissions = await self._submit_flags(self.client, challenge.code, result)
        new_correct = 0
        for sub in submissions:
            flag = sub.get("flag", "")
            if flag and flag not in challenge.submitted_flags:
                challenge.submitted_flags.append(flag)
                correct = sub.get("correct", False)
                if correct:
                    new_correct += 1
                    self._log("flag_correct", challenge.code, f"✅ Flag 正确: {flag}")
                else:
                    self._log("flag_wrong", challenge.code, f"❌ Flag 错误: {flag}")
        return new_correct

    async def _check_solved_on_platform(self, challenge: ChallengeProgress) -> bool:
        """从平台刷新该题目状态，检查是否已解出。"""
        try:
            snapshot = await asyncio.to_thread(self.client.list_challenges)
            for c in (snapshot.get("challenges") or []):
                if c.code == challenge.code:
                    challenge.flag_got_count = c.flag_got_count
                    challenge.total_got_score = c.total_got_score
                    if c.is_solved:
                        return True
                    break
        except Exception:
            pass
        return False

    async def _stop_task(self, challenge: ChallengeProgress) -> None:
        """停止正在运行的任务。"""
        if not challenge.run_id:
            return
        try:
            await self._cancel_task(challenge.run_id)
            self._log("stop", challenge.code, f"任务已停止: {challenge.run_id}")
        except Exception as exc:
            self._log("error", challenge.code, f"停止任务失败: {exc!r}")

    async def _stop_instance(self, challenge: ChallengeProgress) -> None:
        """关闭平台靶机实例。"""
        try:
            await asyncio.to_thread(self.client.stop_challenge, challenge.code)
            self._log("cleanup", challenge.code, "靶机实例已关闭")
        except Exception as exc:
            self._log("error", challenge.code, f"关闭靶机失败: {exc!r}")

    # ── 保存赛题报告 ──────────────────────────────────────────

    async def _save_challenge_report(self, challenge: ChallengeProgress) -> None:
        """超时后提取核心做题内容，保存为 Markdown 文件。"""
        report_dir = self.data_dir
        report_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{challenge.code}.md"
        filepath = report_dir / filename

        lines = [
            f"# 赛题报告: {challenge.title}",
            "",
            f"- **题目代号**: `{challenge.code}`",
            f"- **难度**: {challenge.difficulty}",
            f"- **Level**: {challenge.level}",
            f"- **分数**: {challenge.total_got_score}/{challenge.total_score}",
            f"- **Flag 进度**: {challenge.flag_got_count}/{challenge.flag_count}",
            f"- **状态**: 超时未解出",
            f"- **用时**: {self.challenge_timeout_sec // 60} 分钟",
            f"- **任务 ID**: `{challenge.run_id}`",
            f"- **时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "",
        ]

        # 题目描述
        if challenge.description:
            lines.extend([
                "## 题目描述",
                "",
                challenge.description,
                "",
            ])

        # 入口地址
        if challenge.entrypoints:
            lines.extend([
                "## 入口地址",
                "",
                *[f"- `{ep}`" for ep in challenge.entrypoints],
                "",
            ])

        # 提示信息
        if challenge.hint:
            lines.extend([
                "## 提示",
                "",
                challenge.hint,
                "",
            ])

        # 已提交的 flag
        if challenge.submitted_flags:
            lines.extend([
                "## 已提交 Flag",
                "",
                *[f"- `{f}`" for f in challenge.submitted_flags],
                "",
            ])

        # 从 run 中提取关键发现
        if challenge.run_id:
            facts_section = self._extract_facts(challenge.run_id)
            if facts_section:
                lines.extend(["## 关键发现 (Facts)", "", facts_section, ""])

            evidence_section = self._extract_evidence(challenge.run_id)
            if evidence_section:
                lines.extend(["## 证据 (Evidence)", "", evidence_section, ""])

            agent_summary = self._extract_agent_summary(challenge.run_id)
            if agent_summary:
                lines.extend(["## Agent 输出摘要", "", agent_summary, ""])

        report_content = "\n".join(lines)
        try:
            filepath.write_text(report_content, encoding="utf-8")
            self._log("report", challenge.code,
                       f"📝 赛题报告已保存: {filepath}")
        except Exception as exc:
            self._log("error", challenge.code, f"保存报告失败: {exc!r}")

    def _extract_facts(self, run_id: str) -> str:
        """提取 run 的 facts 信息。"""
        try:
            facts = self._get_run_facts(run_id)
            if not facts:
                return ""
            lines = []
            for fact in facts:
                if isinstance(fact, dict):
                    key = fact.get("key", fact.get("title", ""))
                    val = fact.get("value", fact.get("content", ""))
                    lines.append(f"- **{key}**: {val}")
                else:
                    lines.append(f"- {fact}")
            return "\n".join(lines)
        except Exception:
            return ""

    def _extract_evidence(self, run_id: str) -> str:
        """提取 run 的 evidence 信息。"""
        try:
            evidence = self._get_run_evidence(run_id)
            if not evidence:
                return ""
            lines = []
            for item in evidence:
                if isinstance(item, dict):
                    label = item.get("label", item.get("title", ""))
                    detail = item.get("detail", item.get("content", ""))
                    lines.append(f"- **{label}**: {detail}")
                else:
                    lines.append(f"- {item}")
            return "\n".join(lines)
        except Exception:
            return ""

    def _extract_agent_summary(self, run_id: str) -> str:
        """提取各 agent 的最后几条输出作为摘要。"""
        try:
            outputs = self._get_run_agent_outputs(run_id)
            if not outputs:
                return ""
            lines = []
            for agent_name, messages in outputs.items():
                if not messages:
                    continue
                # 取最后 3 条消息
                recent = messages[-3:]
                lines.append(f"### {agent_name}")
                lines.append("")
                for msg in recent:
                    content = msg.get("content", msg.get("message", ""))
                    if isinstance(content, str):
                        # 截取前500字符
                        truncated = content[:500]
                        if len(content) > 500:
                            truncated += "..."
                        lines.append(f"```\n{truncated}\n```")
                        lines.append("")
                lines.append("")
            return "\n".join(lines)
        except Exception:
            return ""
