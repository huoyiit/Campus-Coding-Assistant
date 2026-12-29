"""
judge —— 学生代码评测工具

=========================== 本次改造说明 ===========================
原实现的问题（三处，都是会直接影响线上稳定性的）：
    1. os.system("cat x.in | python 学生代码 > x.out")
       → 学生代码写了死循环就永远不返回，评测进程永久卡死；
         而且日志里完全看不出是哪个用例、卡了多久。
    2. 同步阻塞 eventlet
       → 服务是 eventlet 协程模型，一次阻塞会把【所有用户】的绿色线程一起卡住。
    3. shell 字符串拼接 filepath / root_path
       → 命令注入风险（活动文件路径来自 IDE，可被构造）。

现在的做法：
    1. subprocess + timeout          —— 单个用例超时即强杀（含进程组，孙进程一起死）
    2. 总时长预算                    —— 防止"每个用例都没超时但累加拖很久"
    3. tpool 卸载到真实线程          —— 阻塞期间不占用 eventlet hub，不影响其他用户
    4. 列表参数，不经 shell          —— 天然免疫命令注入
    5. 不再往工作区写 _{name}.out    —— 避免并发评测互相覆盖

对外接口（judge 函数签名与返回值）保持不变，调用方无需改动。
"""
import os
import signal
import subprocess
import sys
import time

from ..models.function import FunctionResponse


# ------------------------- 可调参数 -------------------------
# 单个用例的执行上限（秒）。算法题一般 1~2 秒足够，留 5 秒兜底。
DEFAULT_CASE_TIMEOUT = 5.0
# 一次评测的总时长预算（秒）。注意：单用例超时管不住"10 个用例 × 4.9 秒"这种情况。
DEFAULT_TOTAL_BUDGET = 20.0
# 最多跑多少个用例，防止有人往目录里塞一堆用例把评测拖死
MAX_CASES = 50


def _offload(fn, *args, **kwargs):
    """把阻塞型调用丢到真实线程执行（如果跑在 eventlet 里）。

    为什么需要它：
        eventlet 是协程模型，hub 只有一条 OS 线程。任何同步阻塞
        （os.system / subprocess.run / time.sleep）都会把整个 hub 卡住，
        表现就是"一个学生提交死循环，全班一起卡死"。
        tpool.execute 会把阻塞调用放到真实线程，当前 greenlet 等待期间
        hub 继续调度其他请求。

    没有 eventlet 时（单元测试直接调用）退化为同步执行，行为不变。
    """
    try:
        from eventlet import tpool
        return tpool.execute(fn, *args, **kwargs)
    except ImportError:
        return fn(*args, **kwargs)


def _force_kill(proc: subprocess.Popen) -> None:
    """尽可能彻底地杀掉进程。

    POSIX：Popen(start_new_session=True) 新建进程组，这里整组 SIGKILL，
           学生代码 fork 出的子进程也一起死（os.system 做不到）。
    Windows：没有进程组概念，只能 kill 本进程，孙进程可能残留，
           生产环境建议用容器 / cgroup 兜底。
    """
    try:
        if hasattr(os, "killpg") and hasattr(os, "getpgid"):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except Exception:
        pass


def _run_one_case(script: str, input_data: str, timeout: float, cwd: str = None):
    """运行单个测试用例，返回 (stdout, stderr, returncode, timed_out, elapsed)。"""
    start = time.monotonic()
    popen_kwargs = dict(
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
    )
    if hasattr(os, "setsid"):                      # POSIX：新建进程组便于整组 kill
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen([sys.executable, script], **popen_kwargs)
    try:
        out, err = proc.communicate(input=input_data, timeout=timeout)
        return out, err, proc.returncode, False, time.monotonic() - start
    except subprocess.TimeoutExpired:
        _force_kill(proc)
        try:
            out, err = proc.communicate(timeout=5)  # 收尸，避免僵尸进程
        except Exception:
            out, err = "", ""
        return out, err, proc.returncode or -9, True, time.monotonic() - start


def judge(filepath: str, name: str, course_id: str, root_path: str,
          case_timeout: float = DEFAULT_CASE_TIMEOUT,
          total_budget: float = DEFAULT_TOTAL_BUDGET):
    """Call this method to judge the student's solution after they have completed the problem.

    Args:
        filepath (`str`): The path from root_path to the file containing the student's solution.
        name (`str`): The name of the problem.
        course_id (`str`): The id of the course.
        root_path (`str`): The root path of the user's workspace project.

    Returns:
        Report `tuple(int,str)`: The report of the student's solution.
    """
    directory = 'books/code_tests/' + course_id + '/' + name

    # 目录不存在：直接返回失败，不要把异常抛给 Agent
    if not os.path.exists(directory):
        return FunctionResponse("judge", False, f"The name {name} is not found.")

    script = os.path.join(root_path, filepath) if filepath else ""
    if not script or not os.path.isfile(script):
        return FunctionResponse("judge", False, f"要评测的文件不存在：{script}")

    try:
        in_files = sorted(f for f in os.listdir(directory) if f.endswith('.in'))
    except OSError as e:
        return FunctionResponse("judge", False, f"读取测试用例失败：{e}")

    if not in_files:
        return FunctionResponse("judge", False, "该题目下没有测试用例（.in 文件），无法评测。")

    truncated = False
    if len(in_files) > MAX_CASES:
        in_files = in_files[:MAX_CASES]
        truncated = True

    passed_num = 0
    failed_num = 0
    timeout_num = 0
    erroroutput = ""
    exceptoutput = ""
    Report = ""
    start = time.monotonic()

    for file in in_files:
        # 总预算检查：每跑一个用例前查一次，超了就放弃剩余用例
        if (time.monotonic() - start) >= total_budget:
            Report += f"Budget exceeded after {passed_num + failed_num} cases\n"
            break

        try:
            with open(os.path.join(directory, file), 'r', encoding='utf-8', errors='replace') as f:
                input_data = f.read()
            with open(os.path.join(directory, file.replace(".in", ".out")),
                      'r', encoding='utf-8', errors='replace') as f:
                expected = f.read()
        except OSError as e:
            Report += f"Skip {file} (读取失败: {e})\n"
            continue

        # 阻塞调用卸载到真实线程：不占用 eventlet hub，不影响其他用户
        out, err, rc, timed_out, elapsed = _offload(
            _run_one_case, script, input_data, case_timeout, root_path
        )

        if timed_out:
            timeout_num += 1
            failed_num += 1
            erroroutput = f"运行超时（>{case_timeout}s，疑似死循环或复杂度过高）"
            exceptoutput = expected
            Report += f"Timeout {file} ({elapsed:.2f}s)\n"
            continue

        if rc != 0:
            failed_num += 1
            erroroutput = (err or f"进程异常退出，returncode={rc}").strip()
            exceptoutput = expected
            Report += f"Error {file} (rc={rc})\n"
            continue

        # 按空白分词比较，忽略末尾换行 / 多余空格差异
        if out.strip().split() == expected.strip().split():
            Report += f"Passed {file}\n"
            passed_num += 1
        else:
            Report += f"Failed {file}\n"
            failed_num += 1
            exceptoutput = expected
            erroroutput = out

    total = passed_num + failed_num
    if total == 0:
        return FunctionResponse("judge", False, f"没有可评测的用例。{Report}")

    score = int(100 * passed_num / total)
    extra = ""
    if timeout_num:
        extra = f"（其中 {timeout_num} 个用例超时，请检查是否存在死循环）"
    if truncated:
        extra += f"（用例数超过上限，只评测了前 {MAX_CASES} 个）"

    message = (
        f"评测得分为 {score}, 在 {total} 个测试用例中通过了 {passed_num}个。{extra}"
        f"最后一个错误样例期望输出：'{exceptoutput}'，但你的输出：'{erroroutput}"
    )
    return FunctionResponse("judge", True, message)


judge_tools = [judge]
