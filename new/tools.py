"""
tools.py —— 工具定义（标准 JSON Schema 写法）+ 工具级报错机制

对应原项目里的：
1. function_tools/judge.py          —— judge 判题工具
2. function_tools/chapter.py        —— next_chapter 切章工具
3. function_tools/function_manager.py —— FunctionManager（注册 + 预设参数）

在 LangGraph 里，工具用 @tool 装饰器 + Pydantic args_schema 声明。
Pydantic 模型会自动生成标准 JSON Schema 交给 LLM。

参数设计原则（三档，判断"谁来填参数"）：
  1. 完全确定、后端已知 → 后端自动填（闭包注入 / state 注入）；
  2. 需要语义理解、但能映射成简单值 → LLM 填中间值（如题号），后端查表；
  3. 完全自由、无法预定义 → LLM 直接填。

================ 报错机制：只保留框架不覆盖的部分 ================
已移除（交给框架）：
  · 重试/退避    → ChatOpenAI(max_retries=3, timeout=30) / 节点级 RetryPolicy
  · 工具异常兜底 → ToolNode(handle_tool_errors=True)（create_react_agent 默认开启）
  · 熔断         → 下沉到网关层，不在业务进程里做

保留（判题场景独有，框架不可能有）。judge 工具里的完整闸门链：

  执行层（judge_cases 内部）
    第 1 层  单用例超时 case_timeout  → 该用例记 0 分，继续跑下一个（防单个死循环）
    第 2 层  总时长预算 total_budget  → 剩余用例直接放弃（防 N 个用例累加卡死）
    第 3 层  用例数上限 max_cases     → 防止目录里被塞 1000 个用例

  行为层（judge 工具入口）
    LoopGuard（source=agent 才计数）  → 防【模型自己】反复调 judge 空转；
                                       用户主动发起的调用不计入，不会被误杀

  资源层（judge 工具入口，防学生狂点）
    闸门 2  去重 JudgeCache     → 代码没变就复用上次结果（零成本，永不误伤）
    闸门 3  限流 RateLimiter    → 60 秒 10 次，防改一个字符就跑一次
    闸门 4  并发 SingleFlight   → 同一学生同时只允许一个评测在跑

执行方式用 subprocess（列表参数，不经 shell，天然免疫命令注入）。
生产环境（eventlet）里还要用 tpool 卸载，见 Html/apps/function_tools/judge.py。
"""
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, Field
from langchain_core.tools import tool
from langchain_core.messages import HumanMessage

# InjectedState 的导出位置随版本变化：新版本在 langchain_core.tools，
# 老版本在 langgraph.prebuilt.tool_node，这里做兼容。
try:
    from langchain_core.tools import InjectedState
except ImportError:                                     # pragma: no cover
    from langgraph.prebuilt.tool_node import InjectedState

from guard import (
    AgentError,
    JudgeCache,
    LoopGuard,
    RateLimiter,
    SingleFlight,
    budget_guard,
    run_code_with_timeout,
)


@dataclass
class JudgeResources:
    """判题用到的资源闸门，【必须按学生隔离】——一个学生一套实例。

    为什么要隔离：
        共用的话，A 狂点评测会把 B 一起限流掉（B 明明只跑了 1 次）。
        正确做法是按 thread_id / user_uuid 建实例，生命周期跟会话走。
    """
    cache: JudgeCache = field(default_factory=JudgeCache)
    limiter: RateLimiter = field(default_factory=RateLimiter)
    slot: SingleFlight = field(default_factory=SingleFlight)


# ============ 题目列表（后端权威数据） ============
PROBLEMS = [
    {"index": 1, "name": "binary_search", "title": "二分查找"},
    {"index": 2, "name": "quick_sort",    "title": "快速排序"},
]


# ============ 工具的 JSON Schema ============

class JudgeInput(BaseModel):
    """判题工具的参数（LLM 只需填"题号"）。"""
    problem_index: int = Field(
        description="要评测的题目编号（从 1 开始）。例如学生说'第二题'就填 2。"
    )


class NextChapterInput(BaseModel):
    """进入下一章节的工具参数（参数由后端预设，schema 为空对象）。"""
    pass


def _tool_error(tool_name: str, exc: BaseException) -> str:
    """把"被保护机制拦下"的原因翻译成模型能看懂、且知道下一步该怎么做的文本。

    注意返回字符串而不是抛异常：抛异常会中断 ReAct 循环，
    而返回文本能让 LLM 看到"你在空转"并主动换策略。
    """
    return f"[{tool_name} 被保护机制拦下] {type(exc).__name__}: {exc}；请换一种做法或直接回复学生。"


# ============ 判题的底层实现（不依赖 LLM，可单独调用/单独测试） ============

def judge_cases(
    directory: str,
    filepath: str,
    root_path: str,
    case_timeout: float = 5.0,
    total_budget: float = 20.0,
    max_cases: int = 50,
    python_bin=None,
) -> str:
    """跑完一个题目目录下的所有 .in 用例，返回"给 LLM 看"的评测报告。

    对照原版 judge.py 一起看：
        原版：os.system("cat x.in | python 学生代码 > x.out") → 死循环 = 永久卡死 + 全站阻塞
        本版：run_code_with_timeout()                        → 死循环 = 该用例记 0 分，N 秒后继续

    :param case_timeout:  单个用例执行上限（秒）
    :param total_budget:  一次评测总时长预算（秒）
    :param max_cases:     最多跑多少个用例
    :return:              报告字符串（永远返回 str，不让异常冒到图外）
    """
    if not os.path.exists(directory):
        return f"题目目录不存在：{directory}"
    if not filepath:
        return "当前没有活动的代码文件，无法评测。"

    script = os.path.join(root_path, filepath)
    if not os.path.isfile(script):
        return f"要评测的文件不存在：{script}"

    python_bin = python_bin or sys.executable
    start = time.monotonic()

    try:
        in_files = sorted(f for f in os.listdir(directory) if f.endswith(".in"))
    except OSError as e:
        return f"读取用例目录失败：{e}"

    if not in_files:
        return "该题目下没有测试用例（.in 文件），无法评测。"

    truncated = False
    if len(in_files) > max_cases:                    # 第 3 层：用例数上限
        in_files = in_files[:max_cases]
        truncated = True

    passed = failed = timeout_cases = 0
    last_expect = last_actual = ""
    details: list[str] = []

    for infile in in_files:
        # 第 2 层：总预算（每轮检查一次，防止"都没超时但累加很久"）
        if budget_guard(start, total_budget):
            details.append(f"{infile}: 跳过（总时长已超过 {total_budget}s 预算）")
            break

        with open(os.path.join(directory, infile), "r", encoding="utf-8", errors="replace") as f:
            input_data = f.read()
        expect_path = os.path.join(directory, infile.replace(".in", ".out"))
        try:
            with open(expect_path, "r", encoding="utf-8", errors="replace") as f:
                expect = f.read()
        except OSError:
            details.append(f"{infile}: 缺少标准答案文件，跳过")
            continue

        # 第 1 层：单用例超时（内部整组 kill，孙进程一起死）
        result = run_code_with_timeout(
            [python_bin, script],
            input_data=input_data,
            timeout=case_timeout,
            cwd=root_path,
        )

        if result.timeout:
            timeout_cases += 1
            failed += 1
            last_actual = f"运行超时（>{case_timeout}s，疑似死循环）"
            last_expect = expect
            details.append(f"{infile}: 超时 {result.elapsed:.2f}s")
            continue

        if result.returncode != 0:
            failed += 1
            last_actual = (result.stderr or f"进程异常退出 rc={result.returncode}").strip()
            last_expect = expect
            details.append(f"{infile}: 运行错误 rc={result.returncode}")
            continue

        # 按空白分词比较，忽略末尾换行 / 多余空格差异
        if result.stdout.strip().split() == expect.strip().split():
            passed += 1
            details.append(f"{infile}: 通过 {result.elapsed:.2f}s")
        else:
            failed += 1
            last_expect, last_actual = expect, result.stdout
            details.append(f"{infile}: 答案错误")

    total = passed + failed
    score = int(100 * passed / total) if total else 0
    tail = ""
    if timeout_cases:
        tail = f"（其中 {timeout_cases} 个用例超时，请检查死循环或复杂度过高的写法）"
    if truncated:
        tail += f"（用例数超限，只评测了前 {max_cases} 个）"

    return (
        f"评测得分 {score}，共 {total} 个用例通过 {passed} 个。{tail}"
        f"最后一个错误样例：期望 '{last_expect.strip()}'，实际 '{str(last_actual).strip()}'。"
        f"明细：{'；'.join(details)}"
    )


# ============ 工具实现（工厂函数：闭包注入预设参数） ============

def _read_text(path: str, limit: int = 200_000) -> str:
    """读文件内容，用于计算去重 key。读不到返回空串。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _user_just_asked(state: dict) -> bool:
    """判断这次工具调用是不是【用户主动发起】的。

    判据：对话里最后一条消息是 HumanMessage（学生刚说的话）。
    这种情况下模型是在【响应学生的要求】，不是自己在绕圈子。
    """
    msgs = state.get("messages") or []
    return bool(msgs) and isinstance(msgs[-1], HumanMessage)


def build_tools(course_id: str, root_path: str, guard: "LoopGuard | None" = None,
                case_timeout: float = 5.0, total_budget: float = 20.0,
                resources: "JudgeResources | None" = None):
    """构建工具列表，并把 course_id / root_path 闭包进去。

    :param guard:     语义级循环检测器（只防模型空转；步数上限交给 recursion_limit）
    :param resources: 资源闸门（去重 + 限流 + 并发），必须按学生隔离
    """
    guard = guard or LoopGuard()
    resources = resources or JudgeResources()

    @tool("judge", args_schema=JudgeInput)
    def judge(problem_index: int, state: Annotated[dict, InjectedState]) -> str:
        """评测学生代码：用标准测试用例(.in/.out)判分。学生完成题目后调用。

        LLM 只需提供 problem_index（题号）；
        filepath 从 state 自动注入（当前活动文件）；
        name 由后端根据题号查权威表得到。
        """
        # ---------- 闸门 1：空转检测（只统计模型自主发起的调用） ----------
        source = "user" if _user_just_asked(state) else "agent"
        try:
            guard.record("judge", {"problem_index": problem_index}, source=source)
        except AgentError as e:
            return _tool_error("judge", e)

        # 参数校验：越界要明确告诉 LLM 可选范围，它才知道怎么纠正
        if problem_index < 1 or problem_index > len(PROBLEMS):
            return f"题目编号 {problem_index} 不存在（可选范围 1~{len(PROBLEMS)}）"
        name = PROBLEMS[problem_index - 1]["name"]

        directory = os.path.join("books", "code_tests", course_id, name)
        if not os.path.exists(directory):
            return f"题目 {name} 不存在。"

        filepath = state.get("active_file_path", "")
        script = os.path.join(root_path, filepath)
        if not filepath or not os.path.isfile(script):
            return f"要评测的文件不存在：{script}"

        # ---------- 闸门 2：去重（代码没变就复用上次结果） ----------
        # 放在最前面：它拦下的请求【零成本】，而且永远不会误伤
        # （学生改了代码 → 内容变了 → key 变了 → 正常跑）
        code_text = _read_text(script)
        ck = JudgeCache.make_key(code_text, problem_index, course_id)
        cached = resources.cache.get(ck)
        if cached is not None:
            return f"（代码没有变化，评测结果与上次一致）{cached}"

        # ---------- 闸门 3：限流（防改一个字符就跑一次） ----------
        if not resources.limiter.allow():
            wait = resources.limiter.retry_after()
            return f"评测太频繁了，请 {wait:.0f} 秒后再试（每分钟最多 " \
                   f"{resources.limiter.max_calls} 次）。"

        # ---------- 闸门 4：并发（防开两个页面同时点） ----------
        user_id = state.get("user_uuid", "default")
        with resources.slot.guard_slot(user_id) as got:
            if not got:
                return "上一个评测还没跑完，请稍等一下。"
            try:
                report = judge_cases(
                    directory, filepath, root_path,
                    case_timeout=case_timeout, total_budget=total_budget,
                )
            except Exception as e:                    # noqa: BLE001 - 兜底，不让异常冒到图外
                return f"[judge 执行失败] {type(e).__name__}: {e}"

        resources.cache.put(ck, report)
        return report

    @tool("next_chapter", args_schema=NextChapterInput)
    def next_chapter() -> str:
        """进入下一个章节。学生完成当前章节并确认后调用。

        工具保持"纯函数"——不直接改状态，只返回信号，
        章节下标的推进由 graph.py 里的节点完成。
        """
        try:
            guard.record("next_chapter")
        except AgentError as e:
            return _tool_error("next_chapter", e)
        return "NEXT_CHAPTER"

    return [judge, next_chapter]


# ============ 感知函数（不是 @tool，由节点直接调用） ============

def speech_to_text(audio_data: str) -> str:
    """把语音转成文字（ASR 感知任务）。

    真实实现调 Whisper / FunASR / 云 API。
    这类外部调用的重试不要自己写：
      · 用 SDK/HTTP 客户端自带的 timeout + max_retries；
      · 或在包一层节点后给节点挂 RetryPolicy（见 graph.py）。
    """
    return "老师，二分查找的边界我搞不懂"
