"""
main.py —— 报错机制演示（不需要 LLM / API Key 就能跑）

运行：
    python main.py

这一版只演示"框架不做、必须自己写"的三件事，其余全部交给框架：

    DEMO 1  跑不可信代码的超时（子进程 + 进程组强杀）
    DEMO 2  判题的三层防护（单用例超时 + 总预算 + 用例数上限）
    DEMO 3  语义级循环检测（区分来源是用户还是模型）
    DEMO 4  资源层闸门：学生狂点「评测」怎么办（去重 / 限流 / 并发）
    DEMO 5  会话层保护：整体超时 / 无进展 / ping-pong / 成本预算
    DEMO 6  阻塞问题：为什么 eventlet 下还要 tpool 卸载（讲解 + 代码位置）
    DEMO 7  框架负责的部分：配置清单（不自己实现，列出来对照）
    DEMO 8  图级跑通（需要真实 LLM，有 Key 才跑）

记忆相关的演示在 demo_memory.py，两个脚本互不依赖。
"""
import os
import sys
import tempfile
import time
from pathlib import Path

from guard import (
    CostBudget,
    Deadline,
    DeadlineExceeded,
    JudgeCache,
    LoopGuard,
    PingPongDetected,
    ProgressGuard,
    RateLimiter,
    RepeatedToolCall,
    RouteGuard,
    SessionGuards,
    SingleFlight,
    StalledAgent,
    budget_guard,
    call_with_timeout,
    run_code_with_timeout,
)

# tools.py 依赖 langchain_core（只用到 @tool / InjectedState），
# 没装也能跑其余 DEMO，所以做保护性导入。
try:
    from tools import judge_cases
except ImportError as e:                                # pragma: no cover
    judge_cases = None
    print(f"[提示] 未导入 tools.py（{e}），DEMO 2 将跳过；"
          f"先 pip install -r requirements.txt 即可完整体验。\n")


def section(title: str) -> None:
    print("\n" + "=" * 68)
    print(f"  {title}")
    print("=" * 68)


# ------------------------------------------------------------------
# DEMO 1：跑不可信代码的超时
# ------------------------------------------------------------------
def demo1():
    section("DEMO 1  子进程超时：死循环代码 2 秒被强杀")

    print("运行：while True: pass（永不结束）")
    t0 = time.monotonic()
    res = run_code_with_timeout([sys.executable, "-c", "while True: pass"], timeout=2.0)
    print(f"  timeout={res.timeout}  耗时={res.elapsed:.2f}s  "
          f"（挂钟 {time.monotonic() - t0:.2f}s，确实被掐断而不是跑满）")

    print("\n对照：正常代码不会被误伤")
    ok = run_code_with_timeout([sys.executable, "-c", "print(42)"], timeout=2.0)
    print(f"  timeout={ok.timeout}  returncode={ok.returncode}  stdout={ok.stdout.strip()!r}")

    print("\n再对照：父进程起了孙进程（原版 os.system 连这种都杀不干净）")
    # 孙进程故意只活 6 秒：Windows 没有进程组概念，只能 kill 父进程，
    # 这样不会在本机留下一个永久烧 CPU 的孤儿进程。
    child = ("import subprocess,sys;"
             "subprocess.run([sys.executable,'-c','import time; time.sleep(6)'])")
    res2 = run_code_with_timeout([sys.executable, "-c", child], timeout=2.0)
    print(f"  timeout={res2.timeout}  耗时={res2.elapsed:.2f}s")
    print("    POSIX：整组 SIGKILL，2 秒结束；")
    print("    Windows：只能 kill 父进程，孙进程继承了 stdout 管道，"
          "communicate() 会一直等到孙进程退出，所以耗时会被拉长——"
          "这正是生产上要用容器/cgroup 兜底的原因。")

    print("\n【通用工具超时】—— HTTP / SDK / 第三方库这类【放不进子进程】的调用")
    def slow_http_call():
        time.sleep(3)                 # 模拟一个没有设 timeout 的外部调用
        return "ok"
    t1 = time.monotonic()
    out = call_with_timeout(slow_http_call, timeout=1.0,
                            default="[工具超时] 外部服务 1s 未响应，请稍后再试")
    print(f"  返回：{out}")
    print(f"  挂钟 {time.monotonic() - t1:.2f}s —— 只等了 1 秒就放弃，不用傻等 3 秒")
    print("  ⚠️ 但要记住：线程杀不掉，那个 3 秒的任务还在后台跑；")
    print("     这只是止血，根治还是得给客户端/SDK 自己配 timeout 参数。")


# ------------------------------------------------------------------
# DEMO 2：判题三层防护
# ------------------------------------------------------------------
def demo2():
    section("DEMO 2  判题三层防护：单用例超时 + 总预算 + 用例数上限")
    if judge_cases is None:
        print("  跳过（tools.py 未导入）")
        return

    ws = Path(tempfile.mkdtemp(prefix="agent_guard_demo_"))
    (ws / "ok.py").write_text("n = int(input())\nprint(n * 2)\n", encoding="utf-8")
    (ws / "loop.py").write_text("while True:\n    pass\n", encoding="utf-8")
    (ws / "slow.py").write_text(
        "import time\nn = int(input())\ntime.sleep(1.5)\nprint(n * 2)\n", encoding="utf-8"
    )

    cases = ws / "cases"
    cases.mkdir()
    for i, (stdin, expect) in enumerate([("21", "42"), ("5", "10"), ("7", "14")], start=1):
        (cases / f"{i}.in").write_text(stdin + "\n", encoding="utf-8")
        (cases / f"{i}.out").write_text(expect + "\n", encoding="utf-8")

    print("【正常代码】")
    print("  " + judge_cases(str(cases), "ok.py", str(ws), case_timeout=3.0, total_budget=10.0))

    print("\n【死循环代码】—— 每个用例 1 秒内被掐断，而不是整个服务卡死")
    print("  " + judge_cases(str(cases), "loop.py", str(ws), case_timeout=1.0, total_budget=10.0))

    print("\n【慢代码 + 2 秒预算】—— 单用例都没超时，但总预算耗尽后剩余用例被放弃")
    print("  " + judge_cases(str(cases), "slow.py", str(ws), case_timeout=10.0, total_budget=2.0))

    print(f"\n临时工作区：{ws}")


# ------------------------------------------------------------------
# DEMO 3：语义级循环检测
# ------------------------------------------------------------------
def demo3():
    section("DEMO 3  语义级循环检测：框架只数次数，这个看得出「原地打转」")

    print("  场景 A：Agent 反复用【同一个题号】调 judge")
    g = LoopGuard(max_consecutive_same=3)
    for i in range(1, 5):
        try:
            g.record("judge", {"problem_index": 1})
            print(f"    第 {i} 次：允许")
        except RepeatedToolCall as e:
            print(f"    第 {i} 次：[拦截] {e}")
            break

    print("\n  场景 B：参数在变、但一直在同一类工具上绕圈（滑动窗口检测）")
    g2 = LoopGuard(max_same_tool=4, window=6, max_consecutive_same=10)
    try:
        for i in range(6):
            g2.record("next_chapter", {"i": i})
            print(f"    第 {i + 1} 次 next_chapter：允许")
    except RepeatedToolCall as e:
        print(f"    [拦截] {e}")

    print("\n  总预算闸门（防 10 个用例 × 4.9 秒 = 49 秒的「合法但很慢」）")
    t0 = time.monotonic()
    time.sleep(0.2)
    print(f"    budget_guard(t0, 0.1) = {budget_guard(t0, 0.1)}（True = 该停了）")

    print("\n  场景 C：区分来源 —— 学生连点 5 次不会被误杀")
    g3 = LoopGuard()
    for _ in range(5):
        g3.record("judge", {"problem_index": 1}, source="user")
    print("    学生连说 5 次「跑一下」：全部放行（用户行为不是空转）")
    try:
        for i in range(1, 4):
            g3.record("judge", {"problem_index": 1}, source="agent")
            print(f"    模型自己第 {i} 次调 judge：放行")
    except RepeatedToolCall as e:
        print(f"    模型自己第 {i} 次调 judge：[拦截] {e}")

    print("\n  ⚠️ 步数上限不在这里做：用 config={'recursion_limit': N}（见 graph.py invoke_safe）")


# ------------------------------------------------------------------
# DEMO 4：资源层闸门（学生狂点「评测」）
# ------------------------------------------------------------------
def demo4():
    section("DEMO 4  资源层闸门：去重 / 限流 / 并发")

    print("  场景：学生连说 5 次「跑一下」，代码一直没改\n")

    cache = JudgeCache(ttl=300)
    code_v1 = "def f(x):\n    return x * 2\n"
    key_v1 = JudgeCache.make_key(code_v1, 1, "algorithm")
    report = "评测得分 60，共 5 个用例通过 3 个。"

    print("  第 1 次（真跑）:")
    cache.put(key_v1, report)
    print(f"    → {report}")

    for i in (2, 3, 4):
        hit = cache.get(key_v1)
        print(f"  第 {i} 次（代码没变）: 命中去重 → 直接返回上次结果，【零成本，不真跑】")

    key_v2 = JudgeCache.make_key(code_v1 + "# 学生改了一行\n", 1, "algorithm")
    print(f"  第 5 次（代码改了）: key 变了 → 放行，真跑")
    print(f"    v1 key = {key_v1}")
    print(f"    v2 key = {key_v2}   ← 内容一变，去重自动失效，永远不会误伤")

    print("\n  限流（这里调成 60 秒 5 次演示）:")
    lim = RateLimiter(max_calls=5, period=60)
    for i in range(1, 8):
        if lim.allow():
            print(f"    第 {i} 次：放行")
        else:
            wait = lim.retry_after()
            print(f"    第 {i} 次：拦截 —— 请 {wait:.0f} 秒后再试")

    print("\n  并发（同一学生同时只允许一个评测在跑）:")
    slot = SingleFlight()
    with slot.guard_slot("u_001") as got1:
        with slot.guard_slot("u_001") as got2:
            print(f"    u_001 第 1 个请求：{'抢到，开始跑' if got1 else '被拒'}")
            print(f"    u_001 第 2 个请求：{'抢到' if got2 else '被拒 —— 上一个还没跑完'}")
        with slot.guard_slot("u_002") as got3:
            print(f"    u_002 的请求：{'抢到（不同学生互不影响）' if got3 else '被拒'}")

    print("\n  四道闸门在 judge 工具里的顺序：")
    print("    ① 空转检测（只算模型自主调用） → ② 去重 → ③ 限流 → ④ 并发 → 真跑")


# ------------------------------------------------------------------
# DEMO 5：会话层保护
# ------------------------------------------------------------------
def demo5():
    section("DEMO 5  会话层：整体超时 / 无进展 / ping-pong / 成本")

    print("  ① 整体 wallclock 超时（单个工具都有超时，但累加起来还是会超）")
    dl = Deadline(budget=0.5)
    print(f"    还剩 {dl.left():.2f}s，超时？{dl.exceeded()}")
    time.sleep(0.6)
    try:
        dl.check()
    except DeadlineExceeded as e:
        print(f"    [拦截] {e}")
    dl.reset()
    print(f"    重置后再查：超时？{dl.exceeded()}（False = 又能跑了）")

    print("\n  ② 状态无进展检测（比「工具调了几次」更本质）")
    pg = ProgressGuard(max_stalled_rounds=3)
    state_a = {"messages": [("user", "帮我看看这道题")],
               "active_file_content": "def f(): pass", "scores": []}
    state_b = dict(state_a, active_file_content="def f(): return 1")   # 学生改了代码
    try:
        for i in range(1, 7):
            # 前 2 轮状态不变；第 3 轮学生改了代码（有进展，计数清零）；
            # 第 4~6 轮又不变 → 连续 3 轮无进展，判定卡住
            s = state_a if i <= 2 else state_b
            ok = pg.check(s)
            print(f"    第 {i} 轮：{'有进展' if ok else '无进展，计数 +1'}")
    except StalledAgent as e:
        print(f"    第 {i} 轮：[拦截] {e}")

    print("\n  ③ 多智能体 ping-pong（A→B→A→B，recursion_limit 说不出原因）")
    rg = RouteGuard(window=6)
    try:
        for i, target in enumerate(["teacher", "judge"] * 4, start=1):
            rg.record(target)
            print(f"    第 {i} 次调度 → {target}：放行")
    except PingPongDetected as e:
        print(f"    第 {i} 次调度：[拦截] {e}")
    print("    ↑ 注意是【第 6 次】才拦：窗口填满(6)且呈周期 2 重复(3 轮)才判定。")
    print("      旧实现在第 4 次就拦，会把\"讲 → 评 → 讲 → 评\"这种正常教学节奏误杀。")

    print("\n    同一个序列，换成【软信号】模式 —— graph.py 的 supervisor 用的就是这种：")
    rg2 = RouteGuard(window=6)
    for _ in range(6):
        rg2.record("teacher", strict=False)
        rg2.record("judge", strict=False)
    print(f"    登记 6 次后取到软信号：\n      {rg2.warning() or '(无）'}")
    print("    → 全程【没有异常、没有打断流程】；")
    print("      只把这句话拼进 supervisor 的 prompt，让模型自己决定收敛还是换策略；")
    print("      真停不下来时由 ProgressGuard（状态无进展）硬终止。")

    print("\n  ④ token / 成本预算（防跑飞一次烧掉几百个学生的额度）")
    cb = CostBudget(max_tokens=5000, price_per_1k=0.002)
    for t in (1200, 1500, 1800, 900):
        cb.add(t)
        print(f"    +{t} tokens → 已用 {cb.used()}，剩余 {cb.left()}，"
              f"花费 {cb.spend():.4f} 元")
    print(f"    超预算？{cb.exceeded()}")

    print("\n  这四项打包成 SessionGuards，按【会话】隔离，每轮 invoke 前 reset()。")


# ------------------------------------------------------------------
# DEMO 6：阻塞问题（讲解）
# ------------------------------------------------------------------
def demo6():
    section("DEMO 6  为什么还要 tpool 卸载：超时了也可能卡住全站")

    print("  这一条比超时更容易被忽略，也更容易出事故：\n")
    print("  · 你的服务是 eventlet 协程模型（app.py 里 monkey_patch 了）")
    print("  · hub 只有一条 OS 线程，任何同步阻塞都会卡住【所有】绿色线程")
    print("  · 所以哪怕给 subprocess 加了 timeout，这 5 秒里全班同学都在等")
    print("  · 表现：一个学生提交死循环 → 其他人打字、保存、评测全部无响应\n")
    print("  正确做法：把阻塞调用丢到真实线程，等待期间让出 hub")
    print("    · eventlet：eventlet.tpool.execute(fn, *args)")
    print("    · asyncio ：await asyncio.to_thread(fn, *args)")
    print("    · 生产    ：独立 worker 进程 / 任务队列（Celery 的 time_limit）\n")
    print("  已经改好的实现见：Html/apps/function_tools/judge.py 里的 _offload()")


# ------------------------------------------------------------------
# DEMO 7：框架负责的部分（配置清单）
# ------------------------------------------------------------------
def demo7():
    section("DEMO 7  这些不要自己写，配一下就行")

    print("""  # 1) LLM 调用的重试 + 超时（SDK 自带）
  from langchain_openai import ChatOpenAI
  llm = ChatOpenAI(model="gpt-4.1-nano", timeout=30, max_retries=3)

  # 2) 节点级重试（LangGraph 自带）
  from langgraph.types import RetryPolicy
  graph.add_node("supervisor", fn,
                 retry=RetryPolicy(max_attempts=3, initial_interval=0.5,
                                   backoff_factor=2.0, jitter=True))

  # 3) 步数上限（LangGraph 自带）
  app.invoke(payload, config={"recursion_limit": 40})

  # 4) 工具异常兜底（create_react_agent 默认开启，不用写）
  #    ToolNode(handle_tool_errors=True)

  # 5) 调用次数上限（LangChain v1）
  #    create_agent(..., middleware=[ToolCallLimitMiddleware(...),
  #                                 ModelCallLimitMiddleware(...)])

  # 6) 熔断/限流 —— 不要写在业务进程里，交给网关
  #    nginx / Envoy / Sentinel；进程内可用 pybreaker
""")
    print("  对应的手写实现（retry_call / CircuitBreaker / safe_tool / tick 节点）"
          "已经从 guard.py 里删掉了。")


# ------------------------------------------------------------------
# DEMO 8：图级跑通（需要真实 LLM）
# ------------------------------------------------------------------
def demo8():
    section("DEMO 8  图级跑通（需要真实 LLM，没有 Key 自动跳过）")
    if not (os.getenv("OPENAI_API_KEY") or os.getenv("DMXAPI_KEY")):
        print("  未检测到 OPENAI_API_KEY / DMXAPI_KEY，跳过。")
        print("  想跑：export OPENAI_API_KEY=sk-xxx 后再执行 python main.py")
        return

    from langchain_openai import ChatOpenAI
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore
    from guard import LoopGuard
    from graph import build_graph, invoke_safe

    # 会话层保护：一轮对话一套，invoke 前自动 reset
    session = SessionGuards(
        deadline=Deadline(budget=60.0),                 # 整次对话最多 60 秒
        cost=CostBudget(max_tokens=50_000, price_per_1k=0.002),
    )

    llm = ChatOpenAI(
        model=os.getenv("MODEL", "gpt-4.1-nano"),
        base_url=os.getenv("BASE_CHAT_URL", "https://your-llm-api.example.com/v1"),
        api_key=os.getenv("OPENAI_API_KEY") or os.getenv("DMXAPI_KEY"),
        timeout=30,             # ← 超时：SDK 自带
        max_retries=3,          # ← 重试：SDK 自带
        temperature=0,
    )
    app = build_graph(
        course_id="algorithm",
        root_path=os.getcwd(),
        chapter_chain=["二分查找引入", "二分查找练习", "二分答案"],
        llm=llm,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
        guard=LoopGuard(),      # 只做语义级循环检测（按学生隔离）
        guards=session,         # 会话层四件套（按会话隔离，invoke 前会 reset）
        case_timeout=5.0,
        total_budget=15.0,
    )
    result = invoke_safe(
        app,
        {"user_uuid": "u_001", "messages": [("user", "帮我看看二分查找写得对不对")]},
        config={"configurable": {"thread_id": "u_001"}},
        recursion_limit=40,     # ← 步数上限：框架自带
        guards=session,         # ← 每轮重新计时
    )
    print(f"  aborted={result.get('aborted')}  error={result.get('error')}")
    if result.get("messages"):
        print(f"  最后一条回复：{result['messages'][-1].content[:200]}")


if __name__ == "__main__":
    demo1()
    demo2()
    demo3()
    demo4()
    demo5()
    demo6()
    demo7()
    demo8()
    print("\n结束。核心就一句：通用的交给框架，业务独有的（跑代码超时/预算/空转）自己写。")
