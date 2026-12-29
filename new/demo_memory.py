"""
demo_memory.py —— 最小可运行示例：直观演示 checkpointer 和 store 怎么工作。

不依赖 LLM，直接跑 LangGraph 的核心记忆 API，帮你理解：
  1. checkpointer（会话记忆）：按 thread_id 隔离，同一线程的消息会累积（断点续跑）。
  2. store（长期记忆）：跨会话持久化，按命名空间存取。

运行：python demo_memory.py
"""
from typing import Annotated, TypedDict

from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langgraph.checkpoint.memory import InMemorySaver   # 会话记忆
from langgraph.store.memory import InMemoryStore       # 长期记忆


# 1. 状态：messages（对话历史）+ user_id（用于 store 的 key）
class State(TypedDict):
    messages: Annotated[list, add_messages]   # add_messages：新消息追加，不覆盖
    user_id: str


# 2. 节点：模拟"AI 回复"，并把当前话题写入长期记忆 store
def chat(state: State, *, store):
    last_user = state["messages"][-1].content            # 学生最后说的话
    reply = f"（AI）收到：{last_user}"                    # 假装是 AI 回复
    # 写长期记忆：记住这个学生最近在聊什么话题
    store.put(("student", state["user_id"]), "last_topic", {"topic": last_user})
    return {"messages": [("assistant", reply)]}


# 3. 组装图 + 注入记忆组件
builder = StateGraph(State)
builder.add_node("chat", chat)
builder.add_edge(START, "chat")
builder.add_edge("chat", END)

checkpointer = InMemorySaver()   # 会话记忆
store = InMemoryStore()          # 长期记忆
app = builder.compile(checkpointer=checkpointer, store=store)


def show(name, config):
    """打印某个线程的完整对话历史"""
    state = app.get_state(config)
    msgs = state.values["messages"]
    print(f"  [{name}] 当前对话：{ [m.content for m in msgs] }")


# ============ 演示 1：checkpointer 的线程隔离 + 累积 ============
print("=" * 60)
print("学生 A 第一次提问")
config_a = {"configurable": {"thread_id": "u_001"}}
app.invoke({"messages": [("user", "什么是二分？")], "user_id": "u_001"}, config_a)
show("学生A(thread=u_001)", config_a)

print("\n学生 A 断线重连，接着问（同一个 thread_id）")
app.invoke({"messages": [("user", "那复杂度呢？")], "user_id": "u_001"}, config_a)
show("学生A(thread=u_001)", config_a)

print("\n学生 B 提问（不同 thread_id，隔离）")
config_b = {"configurable": {"thread_id": "u_002"}}
app.invoke({"messages": [("user", "你好呀")], "user_id": "u_002"}, config_b)
show("学生B(thread=u_002)", config_b)

print("\n再确认学生 A 的历史还在（互不干扰）")
show("学生A(thread=u_001)", config_a)

# ============ 演示 2：store 的长期记忆 ============
print("\n" + "=" * 60)
print("读取长期记忆 store（跨会话都能读到）：")
item_a = store.get(("student", "u_001"), "last_topic")
item_b = store.get(("student", "u_002"), "last_topic")
print(f"  学生 A 最近话题：{item_a.value}")
print(f"  学生 B 最近话题：{item_b.value}")
