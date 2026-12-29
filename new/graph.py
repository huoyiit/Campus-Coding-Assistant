"""
graph.py —— 多智能体版本（Supervisor 模式：教学 Agent + 判题 Agent + 语音入口 + 记忆）

记忆分三层：
  1. 短期记忆（对话上下文）  → state["messages"]
  2. 会话记忆（断点续跑）    → checkpointer（按 thread_id 区分学生）
  3. 长期记忆（学习进度）    → store（跨会话持久化 key-value）

=========================== 报错机制：全部交给框架 ===========================
这一版把上一版手写的 tick 计数节点、abort 节点、breaker、retry_call 全删了，
换成框架自带的能力：

    能力              用法                                         位置
    ─────────────────────────────────────────────────────────────────────
    节点失败重试      RetryPolicy(max_attempts=3, backoff_factor=2) 本文件 add_node
    步数/递归上限     config={"recursion_limit": N}                 invoke_safe
    工具异常兜底      ToolNode(handle_tool_errors=True)             create_react_agent 默认
    模型调用重试/超时 ChatOpenAI(max_retries=3, timeout=30)         main.py 建 llm 时
    模型降级          v1: ModelFallbackMiddleware                   （本版留了手写 fallback 兜底）
    调用次数上限      v1: ModelCallLimit / ToolCallLimitMiddleware

自己只写框架没有的两件事（都在 tools.py / guard.py 里）：
    · 跑学生代码的超时 + 总预算（judge）
    · 语义级循环检测（同参数反复调用，LoopGuard）

图的结构：

    START → update_backboard → speech_to_text → supervisor
                                                    │
                    ┌───────────────────────────────┼───────────────────────────┐
                    ▼                               ▼                           ▼
                teacher                          judge                       FINISH
                    │                               │                           │
                    └──────────► supervisor ◄───────┘                           ▼
                                                                          save_memory → END
"""
from typing import Literal

from pydantic import BaseModel, Field

from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import create_react_agent
from langgraph.errors import GraphRecursionError
from langchain_core.messages import SystemMessage, HumanMessage

# RetryPolicy 在不同版本里位置不一样，做一次兼容导入
try:                                                        # langgraph >= 0.2
    from langgraph.types import RetryPolicy
except ImportError:                                         # pragma: no cover
    try:
        from langgraph.pregel import RetryPolicy
    except ImportError:
        RetryPolicy = None

from state import TeachingState
from tools import build_tools, speech_to_text
from guard import AgentError, SessionGuards


# ============ 1. 共享状态 ============

class MultiAgentState(TeachingState):
    """在教学状态基础上，增加 supervisor 的路由字段 next。"""
    next: str   # supervisor 的决策："teacher" / "judge" / "FINISH"


# ============ 2. Supervisor 的结构化决策 ============

class RouteDecision(BaseModel):
    """用 Literal 约束只能取三个值，LLM 不会输出非法路由。"""
    next: Literal["teacher", "judge", "FINISH"] = Field(
        description="下一步交给哪个智能体：teacher(教学) / judge(判题) / FINISH(结束)"
    )


def make_supervisor(llm, guards=None):
    """supervisor 节点函数。

    重试交给节点级 RetryPolicy（见 build_graph），这里只做"彻底失败后的降级"：
    调度不出来就结束，而不是把异常抛出去让整张图崩掉。
    （LangChain v1 里这一步用 ModelFallbackMiddleware 更合适。）

    supervisor 每轮都会被调用，是挂"会话层保护"的最佳位置。
    注意这里【硬 / 软】是分开的：

        · Deadline      整体超时              → 硬终止（FINISH）
        · ProgressGuard 连续几轮状态没变化    → 硬终止（这是"卡住了"的本质判据）
        · RouteGuard    路由出现周期          → 软信号：只把提示拼进 prompt，
                                                让模型自己收敛，不强行 FINISH。

    为什么 RouteGuard 不能硬杀：
        A→B→A→B 本身可能合法 —— "讲 → 评 → 讲 → 评" 是正常的教学节奏。
        真正说明"卡住了"的是【State 没变】，所以硬判据交给 ProgressGuard，
        路由周期只作为给模型的提醒（同时也方便事后定位"谁在跟谁甩锅"）。
    """
    guards = guards or SessionGuards()
    supervisor_llm = llm.with_structured_output(RouteDecision)

    def supervisor(state: MultiAgentState) -> dict:
        # ---- 会话层保护（硬）：每轮调度前先查这两个 ----
        try:
            guards.deadline.check()          # 整体 wallclock 超时
            guards.progress.check(state)     # 状态无进展 → "卡住了"的本质判据
        except AgentError as e:
            return {"next": "FINISH", "aborted": True, "error": f"[会话保护] {e}"}

        # ---- 会话层保护（软）：上一轮若检出路由周期，拼成提示词让模型自己收敛 ----
        # 注意这里只是"提醒"，不是"掐断"；真停不下来时由上面的 ProgressGuard 兜住。
        warn = guards.route.warning()
        hint = ""
        if warn:
            hint = (
                f"\n\n【重要提示】{warn}。\n"
                "这通常是两个智能体在互相甩锅。请先判断是否还能取得进展：\n"
                "  · 无法再推进 → 输出 FINISH，并把已经讲清楚的内容总结给学生；\n"
                "  · 还能推进   → 必须换一种做法（换另一个智能体、或直接给出结论），"
                "不要重复刚才已经做过的动作。"
            )

        system = SystemMessage(content=(
            "你是总调度员，负责协调两个专业智能体：\n"
            "1. teacher（教学智能体）：讲解知识、引导学生、推进章节；\n"
            "2. judge（判题智能体）：评测学生写的代码。\n\n"
            f"【学生工作区】活动文件：{state.get('active_file_path', '')}，"
            f"文件内容：{state.get('active_file_content', '')}\n\n"
            "根据对话历史和学生学习状态，决定下一步交给谁，"
            "或当教学任务完成时输出 FINISH 结束。"
            + hint                                   # ← 软信号拼在提示词最后
        ))
        try:
            decision = supervisor_llm.invoke([system] + state["messages"])
        except Exception as e:                              # noqa: BLE001 - 降级：调度失败也要收尾
            return {"next": "FINISH", "aborted": True, "error": f"[调度失败] {type(e).__name__}: {e}"}

        # 路由记录下来。strict=False → 只登记软信号，不会抛，供【下一轮】拼提示词用。
        guards.route.record(decision.next, strict=False)

        return {"next": decision.next}

    return supervisor


# ============ 3. 入口节点（预处理，不用 LLM） ============

def update_backboard(state: MultiAgentState) -> dict:
    """把学生工作区状态落到 state（对应原版 realtime_response）。"""
    return {
        "active_file_path": state.get("active_file_path", "main.py"),
        "active_file_content": state.get("active_file_content", "def binary_search(arr, target): ..."),
        "pasted_content": state.get("pasted_content", ""),
    }


def make_speech_to_text_node(asr=None):
    """语音转文字节点（感知任务，不用 LLM）。

    ASR 的重试/超时由客户端或节点级 RetryPolicy 负责，这里不手写。
    """
    asr = asr or speech_to_text

    def speech_to_text_node(state: MultiAgentState) -> dict:
        audio = state.get("audio_data", "")
        if not audio:
            return {}
        return {"messages": [HumanMessage(content=asr(audio))]}

    return speech_to_text_node


# ============ 4. 长期记忆节点 ============

def save_memory(state: MultiAgentState, *, store) -> dict:
    """把学习进度存入长期记忆 Store（对应原版 save_chapter_memory）。

    即使本轮是异常结束（aborted=True），进度也照常落盘，下次进来能接着学。
    """
    store.put(
        ("student", state.get("user_uuid", ""), "progress"),
        "current",
        {
            "chapter_chain_now": state.get("chapter_chain_now", 0),
            "scores": state.get("scores", []),
            "aborted": state.get("aborted", False),
            "last_error": state.get("error", ""),
        },
    )
    return {}


# ============ 5. 组装多智能体图 ============

def build_graph(course_id: str, root_path: str, chapter_chain: list, llm,
                checkpointer=None, store=None,
                guard=None,
                resources=None,
                guards=None,
                case_timeout: float = 5.0,
                total_budget: float = 20.0,
                retry_policy=None):
    """组装 Supervisor 多智能体工作流。

    :param guard:        语义级循环检测器（防模型空转），按学生隔离
    :param resources:    判题资源闸门（去重/限流/并发），按学生隔离
    :param guards:       会话层保护（Deadline/Progress/Route/Cost），按会话隔离
    :param case_timeout / total_budget: 传给 judge 工具的超时与预算
    :param retry_policy: 节点级重试策略；None 时用默认的 3 次指数退避

    三组"隔离"的粒度不一样，别搞混：
        guard / resources → 按【学生】隔离（一个学生一套）
        guards            → 按【会话】隔离（一轮对话一套，每轮 reset）
    """
    if retry_policy is None and RetryPolicy is not None:
        # 框架自带的节点重试：3 次尝试、指数退避、带抖动（防重试风暴）
        retry_policy = RetryPolicy(
            max_attempts=3, initial_interval=0.5, backoff_factor=2.0, jitter=True,
        )

    judge_tool, next_chapter_tool = build_tools(
        course_id, root_path, guard=guard, resources=resources,
        case_timeout=case_timeout, total_budget=total_budget,
    )

    teacher_agent = create_react_agent(
        llm,
        [next_chapter_tool],
        state_modifier=(
            "你是教学智能体，负责讲解算法知识、引导学生一步步思考，"
            "不要直接给完整代码。当学生完成当前章节并理解后，"
            "调用 next_chapter 工具进入下一章。"
        ),
    )

    judge_agent = create_react_agent(
        llm,
        [judge_tool],
        state_modifier=(
            "你是判题智能体，负责评测学生的代码。"
            "当需要评测时，调用 judge 工具，并把评测结果反馈给学生。"
            "若工具返回'执行失败'、'超时'或'被保护机制拦下'，如实转告学生并给出排查建议，"
            "不要反复重试同一个题号。"
        ),
    )

    graph = StateGraph(MultiAgentState)
    graph.add_node("update_backboard", update_backboard)
    graph.add_node("speech_to_text", make_speech_to_text_node())
    graph.add_node("supervisor", make_supervisor(llm, guards=guards), retry=retry_policy)  # ← 框架重试
    graph.add_node("teacher", teacher_agent, retry=retry_policy)
    graph.add_node("judge", judge_agent, retry=retry_policy)
    graph.add_node("save_memory", save_memory)

    graph.add_edge(START, "update_backboard")
    graph.add_edge("update_backboard", "speech_to_text")
    graph.add_edge("speech_to_text", "supervisor")

    graph.add_conditional_edges(
        "supervisor",
        lambda s: s["next"],
        {"teacher": "teacher", "judge": "judge", "FINISH": "save_memory"},
    )
    # worker 干完活回到 supervisor 重新调度（步数上限由 recursion_limit 兜住）
    graph.add_edge("teacher", "supervisor")
    graph.add_edge("judge", "supervisor")
    graph.add_edge("save_memory", END)

    return graph.compile(checkpointer=checkpointer, store=store)


# ============ 6. 安全调用入口 ============

def invoke_safe(app, payload: dict, config: dict | None = None,
                recursion_limit: int = 40, guards=None):
    """统一入口：注入 recursion_limit，并兜住所有保护性异常。

    recursion_limit 是框架的步数上限，触顶抛 GraphRecursionError。
    这是个"预期内"的异常，不应该让接口 500，
    而应该转成"给学生的提示 + 已保存的进度"。

    取值经验：每个 worker 内部 ReAct 大约消耗 2~3 个 superstep，
    所以 recursion_limit ≈ 允许的调度轮数 × 3~4，太小会误伤正常流程。

    :param guards: 传进来的话会在 invoke 前 reset()，保证每轮对话的
                   deadline / 指纹 / 路由历史都从零开始，不串味。
    """
    if guards is not None:
        guards.reset()
    cfg = {"recursion_limit": recursion_limit, **(config or {})}
    try:
        return app.invoke(payload, cfg)
    except GraphRecursionError:
        return {
            "aborted": True,
            "error": f"触发 recursion_limit={recursion_limit}，已强制结束本轮辅导。",
        }
    except Exception as e:                                  # noqa: BLE001
        return {"aborted": True, "error": f"[未预期的异常] {type(e).__name__}: {e}"}
