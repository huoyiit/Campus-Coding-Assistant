"""
state.py —— 教学会话的共享状态定义

对应原项目里的两个对象：
1. Backboard（黑板）：学生工作区的实时快照
2. ChatManager（会话管家）：学习流程状态

在 LangGraph 里，这些统一收敛成一个 State（TypedDict）：
- 所有节点共享这一份状态；
- 节点只返回它改动的那部分字段，其余字段自动保留；
- 图的边负责把状态在各个节点之间传递。
"""
from typing import Annotated, TypedDict

from langgraph.graph.message import add_messages


class TeachingState(TypedDict, total=False):
    """整个教学会话的共享状态。

    total=False 表示所有字段都是可选的（Optional），
    这样某个节点可以只返回它改动的那一部分字段，其余字段自动保留。
    """

    # ---------- 学生身份 / 课程上下文（原 ChatManager 字段） ----------
    user_uuid: str          # 学生唯一标识
    course_id: str          # 课程 ID
    root_path: str          # 学生工作区根目录（判题时跑代码的目录）

    # ---------- 黑板快照（原 Backboard 字段） ----------
    active_file_path: str       # 当前活动文件相对路径，如 "main.py"
    active_file_content: str    # 当前活动文件的完整内容
    pasted_content: str         # 最近一次粘贴的内容
    file_tree: str              # 工作区文件树（JSON 字符串）
    history: list               # 学生最近的操作历史（原 Backboard.history）

    # ---------- 学习流程（原 ChatManager 字段） ----------
    chapter_chain: list         # 章节教案列表，如 ["引入", "练习", "进阶"]
    chapter_chain_now: int      # 当前章节下标（从 0 开始）
    scores: list                # 各章节得分

    # ---------- 语音输入（学生通过语音提问） ----------
    audio_data: str             # 学生语音数据（base64 或文件路径），由入口节点转成文字

    # ---------- 报错保护（只留"结果"，计数交给框架） ----------
    # 步数上限用 config={"recursion_limit": N}，工具调用次数上限用 v1 middleware，
    # 所以 State 里不再放计数器，只保留"本轮是否被中止 + 原因"，供记忆节点落盘。
    error: str                  # 最近一次被保护机制捕获的错误（结构化文本）
    aborted: bool               # 本轮是否被强制中止（异常结束也要保存进度）

    # ---------- 对话历史（LangGraph 约定字段） ----------
    # add_messages 是 LangGraph 内置的 reducer：新消息会"追加"到列表末尾，
    # 而不是整体覆盖。这是实现多轮对话的关键。
    messages: Annotated[list, add_messages]
