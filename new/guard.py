"""
guard.py —— 只保留「框架不做、必须自己写」的那部分报错机制

=========================== 为什么要删掉一半 ===========================
这个文件原来还写了 retry_call / CircuitBreaker / safe_tool / 线程超时，
现在全部移除，因为它们属于"框架已经解决得很好"的通用问题：

    已移除的组件              生产上应该用什么
    ─────────────────────────────────────────────────────────────
    retry_call（重试退避）  →  ChatOpenAI(max_retries=3, timeout=30)
                              节点级：graph.add_node(..., retry=RetryPolicy(...))
                              v1：ModelRetryMiddleware
    CircuitBreaker（熔断）  →  下沉到网关/服务网格（nginx / Envoy / Sentinel）
                              或 pybreaker；不要放在业务进程里
    safe_tool（异常兜底）   →  ToolNode(handle_tool_errors=True)（create_react_agent 默认开启）
    run_callable_with_timeout → 杀不掉线程，只能"放弃等待"；
                              真要硬杀就用下面的子进程方案
    LoopGuard.max_steps     →  config={"recursion_limit": N}
                              v1：ModelCallLimitMiddleware / ToolCallLimitMiddleware

=========================== 保留下来的四组 ===========================
    A. 执行层（防单次执行跑飞）
       1. run_code_with_timeout()  跑不可信代码（学生代码）的超时 + 强杀
       2. budget_guard()           局部总时长预算（防"每个都没超时但累加很久"）
       3. call_with_timeout()      通用工具超时（HTTP/SDK 类，只能放弃等待）

    B. 行为层（防空转）
       3. LoopGuard（语义级）      同参数反复调用的检测 —— 框架只限"次数"，
                                  看不出"原地打转"；并且它区分调用来源，
                                  用户主动发起的调用不计入空转判定

    C. 资源层（防滥用）—— 用户狂点"评测"靠这一组挡
       4. JudgeCache               去重：代码没变就复用上次结果（零成本）
       5. RateLimiter              限流：滑动窗口计数，允许突发、限制总量
       6. SingleFlight             并发：同一学生同时只允许一个评测在跑

    D. 会话层（防整次对话跑飞）—— A/B/C 都管不住的"累加效应"
       7. Deadline                 整体 wallclock 超时（20 次 × 4 秒 = 80 秒）
       8. ProgressGuard            状态无进展检测（比"工具调用次数"更本质）
       9. RouteGuard               多智能体 ping-pong（A→B→A→B）
      10. CostBudget               token / 成本预算（防烧钱）

这三项（A/B/C）是判题/教学这类业务独有的，任何框架都不会替你做，所以必须自己写。

注意 C 组和 B 组的分工：
    B 组防的是"模型自己在绕圈子"，判定依据是行为模式；
    C 组防的是"重复执行造成的资源浪费"，判定依据是输入有没有变。
    两组的发起方都可能是人或模型，但 C 组对两者一视同仁——
    因为"同样的输入再跑一遍"不管是谁发起的，都是浪费。
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Optional


# ==================================================================
# 异常体系（精简版）
#   只保留"跑代码"这条链路上会用到的两个，其余交给框架。
# ==================================================================
class AgentError(Exception):
    """保护性异常基类。允许上层用 except AgentError 一次性兜住。"""


class ToolTimeout(AgentError):
    """工具执行超时。"""


class ToolError(AgentError):
    """工具内部报错。"""


class RepeatedToolCall(AgentError):
    """同一个工具被反复调用且没有进展（框架只限次数，看不出这个）。"""


class DeadlineExceeded(AgentError):
    """整体 wallclock 超时：一次会话跑太久了（单步都有超时，但累加起来还是会超）。"""


class StalledAgent(AgentError):
    """多轮调度后状态没有任何进展 —— 比"工具调用了几次"更本质的死循环判据。"""


class PingPongDetected(AgentError):
    """多智能体之间来回横跳（A→B→A→B），recursion_limit 管得住但说不清原因。"""


class BudgetExceeded(AgentError):
    """token / 成本预算耗尽（防跑飞一次烧掉几百个学生的额度）。"""


# ==================================================================
# 1. 跑不可信代码的超时（核心，框架不提供）
# ==================================================================
@dataclass
class CodeResult:
    """一次子进程运行的完整结果。"""
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0
    timeout: bool = False          # 是否因超时被强杀
    elapsed: float = 0.0

    @property
    def ok(self) -> bool:
        return (not self.timeout) and self.returncode == 0


def _force_kill(proc: subprocess.Popen) -> None:
    """尽可能彻底地杀掉进程。

    POSIX：配合 start_new_session=True 新建进程组，整组 SIGKILL，
           学生代码 fork 出的子进程也一起死（os.system 做不到这点）。
    Windows：没有进程组概念，只能 kill 本进程；孙进程可能残留，
           生产环境请配合容器 / cgroup / Job Object。
    """
    try:
        if hasattr(os, "killpg") and hasattr(os, "getpgid"):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except Exception:
        pass


def run_code_with_timeout(
    cmd: list,
    input_data: str = "",
    timeout: float = 5.0,
    cwd: Optional[str] = None,
) -> CodeResult:
    """带超时地运行一条命令（如 ["python", "main.py"]）。

    与 subprocess.run(timeout=...) 的区别：
      - 超时后整组 kill，而不是只 kill 主进程，避免"主进程死了、死循环子进程还在烧 CPU"；
      - 返回 CodeResult 而不是抛异常，让调用方决定"记 0 分还是重试"。

    ⚠️ 这个函数仍然会【同步阻塞】当前线程。
       如果你跑在 eventlet / asyncio 里，必须把阻塞调用卸载出去：
         · eventlet：eventlet.tpool.execute(run_code_with_timeout, ...)
         · asyncio ：asyncio.to_thread / run_in_executor
       否则一个学生提交死循环，会把所有用户一起卡住（原项目就是这个坑）。
       见 Html/apps/function_tools/judge.py 里的 _offload()。
    """
    start = time.monotonic()
    popen_kwargs: dict = dict(
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
    )
    if hasattr(os, "setsid"):                 # POSIX：新建进程组，便于整组 kill
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
    except FileNotFoundError as e:
        raise ToolError(f"无法启动进程 {cmd}：{e}") from e

    try:
        out, err = proc.communicate(input=input_data, timeout=timeout)
        return CodeResult(out, err, proc.returncode, False, time.monotonic() - start)
    except subprocess.TimeoutExpired:
        _force_kill(proc)
        try:
            out, err = proc.communicate(timeout=5)      # 收尸，防僵尸进程
        except Exception:
            out, err = "", ""
        return CodeResult(out, err, proc.returncode or -9, True, time.monotonic() - start)


# ==================================================================
# 2. 总时长预算（框架只有"次数"概念，没有"墙钟时长"概念）
# ==================================================================
def budget_guard(start_ts: float, budget: float) -> bool:
    """判断"从 start_ts 到现在是否已超过 budget 秒"，用于循环里每轮检查。

    为什么单用例超时还不够？
        10 个用例 × 每个 4.9 秒（都没超 5 秒上限）= 49 秒，照样拖死服务。
        所以必须再有一层总量限制。

    :param start_ts: time.monotonic() 记的起点（不要用 time.time()，会被系统改表影响）
    :return: True 表示预算耗尽，该停了
    """
    return (time.monotonic() - start_ts) >= budget


# ------------------------------------------------------------------
# 1.5 通用工具超时（给"跑代码之外"的工具兜底）
# ------------------------------------------------------------------
# 共享线程池：不要每次调用都新建，否则高频调用会起一大堆线程。
# 容量给小一点，它只用来跑"可能卡住的工具"。
_FALLBACK_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="tool_timeout")


def call_with_timeout(fn, timeout: float, *args, default=None, **kwargs):
    """给任意工具函数加超时。

    适用范围与边界（很重要）：
        ✔ 网络请求、第三方 SDK、卡住的库函数 —— 兜底止血
        ✘ 跑学生代码 —— 那种必须用子进程 + 进程组 kill（见 run_code_with_timeout）

    ⚠️ Python 杀不掉正在运行的线程，超时只是【放弃等待】：
       函数会在后台继续跑完，资源也不会立刻释放。所以它只是"不让你等"，
       不是"把任务停掉"。真正的解法永远是【让被调方自己支持 timeout】
       （requests timeout=、SDK timeout=、subprocess timeout=）。

    ⚠️ eventlet 环境（本项目 Html/ 就是）注意：
       monkey_patch 之后 ThreadPoolExecutor 里的"线程"其实是绿色线程，
       照样会卡住 hub。那里要用 eventlet.tpool.execute（真实线程），
       或者对 socket/time 类阻塞用 eventlet.Timeout。

    :param default: 超时后的返回值。一定要给一个有意义的降级文案，
                    让 Agent 知道这条路走不通、会去换策略；
                    直接抛异常会中断 ReAct 循环。
    """
    fut = _FALLBACK_POOL.submit(fn, *args, **kwargs)
    try:
        return fut.result(timeout=timeout)
    except FuturesTimeout:
        fut.cancel()                       # 只对"还没开始跑"的任务有效
        if default is not None:
            return default
        name = getattr(fn, "__name__", str(fn))
        return f"[工具超时] {name} 超过 {timeout}s 未返回，请换一种做法或稍后再试。"


# ==================================================================
# 3. 语义级循环检测（框架只数次数，看不出"原地打转"）
# ==================================================================
def _stable_key(args: Any) -> str:
    """把参数序列化成稳定的短 key，用于判断"是不是同样的参数在反复调用"。"""
    try:
        raw = json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:
        raw = str(args)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:8]


@dataclass
class LoopGuard:
    """只做一件事：识别"工具被反复调用但没有进展"。

    步数上限不要在这里做，用框架的 config={"recursion_limit": N}；
    调用次数上限也不要在这里做，用 v1 的 ToolCallLimitMiddleware。

    ⚠️ 生产环境必须按 thread_id / user_uuid 每个学生一个实例，
       否则 A 跑飞会把 B 一起掐掉。
    """
    max_consecutive_same: int = 3   # 完全相同的（工具名 + 参数）最多连续几次
    max_same_tool: int = 4          # 滑动窗口内同一工具最多调用几次
    window: int = 8                 # 滑动窗口大小

    _history: list = field(default_factory=list)

    def record(self, tool_name: str, args: Any = None, source: str = "agent") -> None:
        """记录一次工具调用；发现空转就抛 RepeatedToolCall。

        :param source: "agent" = 模型自主调用，参与空转判定（默认）
                       "user"  = 用户主动发起，只记流水、不参与判定

        为什么要区分来源：
            学生连说 5 次"帮我跑一下"是【正常使用】，不是空转。
            空转指的是【模型自己】在没人要求的情况下反复调同一个工具。
            把用户行为算进去，会把正常学生误杀成"疑似死循环"。
        """
        key = (tool_name, _stable_key(args), source)
        self._history.append(key)

        # 只有模型自主发起的调用才参与空转判定
        agent_hist = [k for k in self._history if k[2] == "agent"]
        if source == "user":
            return                       # 用户发起：记完流水就返回，不做判定

        # 1) 连续"同名 + 同参数" —— 最典型的空转（比如反复 judge 同一题号）
        streak = 0
        for k in reversed(agent_hist):
            if k[:2] == key[:2]:
                streak += 1
            else:
                break
        if streak >= self.max_consecutive_same:
            raise RepeatedToolCall(
                f"工具 {tool_name} 已连续 {streak} 次用相同参数调用"
                f"（上限 {self.max_consecutive_same}），疑似死循环"
            )

        # 2) 窗口内同名工具调用过多 —— 参数在变但一直绕圈子
        recent = agent_hist[-self.window:]
        same = sum(1 for k in recent if k[0] == tool_name)
        if same >= self.max_same_tool:
            raise RepeatedToolCall(
                f"最近 {len(recent)} 次（模型自主）调用中 {tool_name} 出现 {same} 次"
                f"（上限 {self.max_same_tool}），疑似空转"
            )

    def reset(self) -> None:
        self._history.clear()


# ==================================================================
# C 组：资源层 —— 用户狂点「评测」靠这一组挡
#
#   和 B 组（空转检测）的分工：
#     B 组防的是「模型自己在绕圈子」，看的是行为模式；
#     C 组防的是「重复执行造成的资源浪费」，看的是输入有没有变。
#   学生连点 5 次，B 组放行（用户行为是正常的），由 C 组来处理。
# ==================================================================

@dataclass
class JudgeCache:
    """判题去重：输入（代码内容 + 题号）没变，就复用上次结果。

    判题是纯函数：同样的代码 + 同样的题号 → 结果必然一样。
    重复跑既浪费 CPU，又不会带来任何新信息。

    为什么不干脆"禁止重复调用"？
        因为学生可能是想确认结果。正确做法是【给他上次的结果】并说明
        「代码没有变化，结果与上次一致」，而不是拒绝他。
        这样既零成本，又不打断学习节奏。

    :param ttl: 缓存有效期（秒）。更严谨的做法是监听文件修改事件，
                文件一改就失效，而不是靠时间过期。
    """
    ttl: float = 300.0
    _entry: dict = field(default_factory=dict)      # key -> (时间戳, 结果)

    @staticmethod
    def make_key(code_text: str, problem_index: int, course_id: str = "") -> str:
        """用【代码内容】而不是文件路径做 key —— 内容变了才算新输入。"""
        raw = f"{course_id}|{problem_index}|{code_text}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    def get(self, key: str):
        """命中且未过期返回上次结果，否则返回 None。"""
        hit = self._entry.get(key)
        if hit and (time.monotonic() - hit[0]) < self.ttl:
            return hit[1]
        return None

    def put(self, key: str, result: str) -> None:
        self._entry[key] = (time.monotonic(), result)


@dataclass
class RateLimiter:
    """滑动窗口限流：period 秒内最多 max_calls 次。

    为什么用"滑动窗口计数"而不是"两次之间至少隔 N 秒"：
        最小间隔会误伤正常行为 —— 学生手滑多点一次就被拦，体验很差。
        滑动窗口允许突发（连点 3 次没问题），只限制总量（1 分钟 10 次）。
        这才是"防滥用"而不是"防手滑"。
    """
    max_calls: int = 10
    period: float = 60.0
    _hits: list = field(default_factory=list)

    def allow(self) -> bool:
        """通过返回 True 并记一笔；超限返回 False（不记）。"""
        now = time.monotonic()
        # 先丢掉窗口外的旧记录
        self._hits = [t for t in self._hits if now - t < self.period]
        if len(self._hits) >= self.max_calls:
            return False
        self._hits.append(now)
        return True

    def retry_after(self) -> float:
        """还要等多久才能再来一次（用于给用户提示）。"""
        if not self._hits:
            return 0.0
        return max(0.0, self.period - (time.monotonic() - self._hits[0]))


class SingleFlight:
    """并发闸门：同一个 key 同时只允许一个任务在跑。

    防的是"学生开两个页面同时点评测"——频率限制挡不住这种，
    因为两个请求都是"第 1 次"。

    用法：
        with slot.guard_slot(user_id) as got:
            if not got:
                return "上一个评测还没跑完，请稍等。"
            ... 真正执行 ...
    """
    def __init__(self):
        self._busy = set()

    def acquire(self, key: str = "default") -> bool:
        if key in self._busy:
            return False
        self._busy.add(key)
        return True

    def release(self, key: str = "default") -> None:
        self._busy.discard(key)

    @contextmanager
    def guard_slot(self, key: str = "default"):
        """上下文管理器，退出时自动释放，避免异常时锁死。"""
        got = self.acquire(key)
        try:
            yield got
        finally:
            if got:
                self.release(key)


# ==================================================================
# D 组：会话层 —— 管"整次对话"跑飞，而不是某一步跑飞
#
#   为什么 A/B/C 三组还不够：
#     A 组管住了单次执行（跑代码 5 秒必停）
#     B 组管住了模型空转（工具调太多次会拦）
#     C 组管住了资源滥用（去重/限流/并发）
#     但 —— 20 次工具调用 × 每次 4 秒 = 80 秒，用户早就跑了；
#          而且模型可能每次都调【不同】的工具，B 组的"次数"根本数不出来。
#
#   所以还需要从"整次会话"的维度再兜一层。
# ==================================================================

@dataclass
class Deadline:
    """整体 wallclock 截止时间：一次会话最多跑 budget 秒。

    和 budget_guard 的区别：
        budget_guard 管的是"一次判题"的预算（局部）；
        Deadline   管的是"一次对话"的总时长（全局）。

    用法：在 invoke 之前 reset()，在每个节点（至少在 supervisor）里 check()。
    """
    budget: float = 60.0
    deadline_ts: float = 0.0

    def __post_init__(self):
        if not self.deadline_ts:
            self.deadline_ts = time.monotonic() + self.budget

    def reset(self, budget: float = None) -> None:
        """每次新会话 / 新一轮对话都要重置，否则第一轮的 deadline 会一直生效。"""
        if budget is not None:
            self.budget = budget
        self.deadline_ts = time.monotonic() + self.budget

    def left(self) -> float:
        return max(0.0, self.deadline_ts - time.monotonic())

    def exceeded(self) -> bool:
        return time.monotonic() >= self.deadline_ts

    def check(self, raise_error: bool = True) -> bool:
        if not self.exceeded():
            return False
        if raise_error:
            raise DeadlineExceeded(f"本次会话已超过总时长预算 {self.budget}s")
        return True


@dataclass
class ProgressGuard:
    """状态无进展检测：连续 N 轮调度后 state 指纹没变 → 判定卡住。

    这是比"工具调用了几次"更本质的死循环判据：
        模型可能每轮调【不同】的工具、说【不同】的话（次数检测抓不到），
        但学生的代码没变、进度没变、分数没变 —— 那就是在空转。

    判据是"状态有没有变化"，所以也不会误伤确实在推进的长流程。
    """
    max_stalled_rounds: int = 3     # 连续几轮状态不变就判定卡住
    _last_fp: str = ""
    _stalled: int = 0

    @staticmethod
    def fingerprint(state: dict) -> str:
        """从 state 里挑几个"能代表进展"的字段算指纹。

        只挑真正表示进展的字段，不要挑时间戳、步数这种每轮都变的。
        """
        msgs = state.get("messages") or []
        tail = ""
        if msgs:
            last = msgs[-1]
            # 兼容 BaseMessage 对象 和 ("user", "...") 元组两种写法
            tail = getattr(last, "content", None)
            if tail is None and isinstance(last, (tuple, list)) and len(last) >= 2:
                tail = last[1]
            tail = str(tail or "")
        parts = [
            tail,
            str(state.get("active_file_content", "")),
            str(state.get("scores", "")),
            str(state.get("chapter_chain_now", "")),
        ]
        return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()

    def check(self, state: dict) -> bool:
        """有进展返回 True；连续无进展超过上限抛 StalledAgent。"""
        fp = self.fingerprint(state)
        if fp != self._last_fp:
            self._last_fp, self._stalled = fp, 0
            return True
        self._stalled += 1
        if self._stalled >= self.max_stalled_rounds:
            raise StalledAgent(
                f"连续 {self._stalled + 1} 轮调度状态没有任何变化"
                f"（上限 {self.max_stalled_rounds} 轮），判定为卡住"
            )
        return False

    def reset(self) -> None:
        self._last_fp, self._stalled = "", 0


@dataclass
class RouteGuard:
    """多智能体 ping-pong 检测：supervisor 在两个 worker 之间来回横跳。

    recursion_limit 也能兜住（步数到了就抛 GraphRecursionError），
    但它只会说"步数超了"，说不出"为什么"。
    这里识别出【周期性路由】，能给出有意义的诊断。

    判据：窗口填满后，最近的路由序列是某个短片段的整数次重复
          （周期 2 → A,B,A,B,A,B；周期 3 → A,B,C,A,B,C）。

    ⚠️ 两条重要的工程约束：

    1. 必须等【窗口填满】才判定。
       否则 [T,J,T,J]（才 2 个周期）就会被判 ping-pong ——
       而"讲 → 评 → 讲 → 评"在教学里是完全正常的节奏，会被误杀。
       守卫比敌人更烦人，是这类检测最常见的翻车方式。

    2. 建议把它当【软信号】而不是硬终止。
       A→B→A→B 本身可能合法，真正说明"卡住了"的是【状态没变化】。
       最稳的组合是双条件：
           路由有周期 AND 状态无进展 → 判定真的在甩锅
       参考 callers：graph.py 里把 PingPongDetected 转成给 supervisor 的提示，
       硬终止交给 ProgressGuard（判据是状态，比路由更本质）。
    """
    window: int = 6
    _route: list = field(default_factory=list)
    _warn: str = ""            # 最近一次检测到的周期信号（软信号载体）

    def _match_period(self, seq: list) -> int:
        """返回让 seq 成为整数次重复的最小周期；没有则返回 0。

        周期 2 → A,B,A,B,A,B
        周期 3 → A,B,C,A,B,C
        """
        for period in range(2, len(seq) // 2 + 1):
            if len(seq) % period:
                continue
            if all(seq[i] == seq[i + period] for i in range(len(seq) - period)):
                return period
        return 0

    def record(self, target: str, strict: bool = True) -> None:
        """记录一次路由；命中周期时，strict=True 抛异常、False 只登记软信号。

        :param strict: True  = 硬终止（简单场景 / DEMO，见 main.py DEMO 5）
                       False = 软信号，只写 self._warn，由 callers 注入 prompt
                               让模型自己收敛；硬终止交给 ProgressGuard
        """
        self._route.append(target)
        self._warn = ""

        # ① 窗口没填满就别急着判 —— 宁可漏，不可误杀
        if len(self._route) < self.window:
            return

        recent = self._route[-self.window:]
        period = self._match_period(recent)
        if not period:
            return

        self._warn = (f"最近 {self.window} 次调度呈周期 {period} 重复："
                      f"{' → '.join(recent)}")
        if strict:
            raise PingPongDetected(f"{self._warn}，疑似两个智能体互相甩锅")

    def warning(self) -> str:
        """取出软信号（没有则空串）。supervisor 用它拼提示词。"""
        return self._warn

    def reset(self) -> None:
        self._route.clear()
        self._warn = ""


@dataclass
class CostBudget:
    """token / 成本预算：防止跑飞一次烧掉几百个学生的额度。

    框架只管"调用次数"，不管"花了多少钱"。而模型调用是按 token 计费的，
    一次长对话可能就是几十万 token，所以必须自己累加。

    接入点：LangChain 的 AIMessage.usage_metadata，或者用
    get_usage_metadata_callback() 上下文管理器统一统计。
    """
    max_tokens: int = 50_000
    price_per_1k: float = 0.0        # 填单价可以顺便算钱，不填就只管 token
    _used: int = 0

    def add(self, tokens: int) -> None:
        self._used += max(0, int(tokens or 0))

    def used(self) -> int:
        return self._used

    def left(self) -> int:
        return max(0, self.max_tokens - self._used)

    def spend(self) -> float:
        return self._used / 1000 * self.price_per_1k

    def exceeded(self) -> bool:
        return self._used >= self.max_tokens

    def check(self, raise_error: bool = True) -> bool:
        if not self.exceeded():
            return False
        if raise_error:
            raise BudgetExceeded(
                f"token 预算 {self.max_tokens} 已耗尽（已用 {self._used}）"
            )
        return True

    def reset(self) -> None:
        self._used = 0


@dataclass
class SessionGuards:
    """会话层保护的四件套，打包成一组。

    ⚠️ 和 JudgeResources 一样，必须【按会话隔离】：
       每次新会话（或每轮对话）调用一次 reset()，
       否则上一轮的 deadline / 指纹 / 路由历史会带到下一轮。
    """
    deadline: Deadline = field(default_factory=Deadline)
    progress: ProgressGuard = field(default_factory=ProgressGuard)
    route: RouteGuard = field(default_factory=RouteGuard)
    cost: CostBudget = field(default_factory=CostBudget)

    def reset(self, wallclock_budget: float = None) -> None:
        self.deadline.reset(wallclock_budget)
        self.progress.reset()
        self.route.reset()
        self.cost.reset()
