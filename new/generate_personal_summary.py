# -*- coding: utf-8 -*-
"""生成两份个人总结（Word 文档）"""
from docx import Document
from docx.shared import Pt, RGBColor
from docx.oxml.ns import qn
from docx.enum.text import WD_ALIGN_PARAGRAPH

BASE = "E:\\agent\\huashi\\code-agent-new\\code-agent\\"


def set_run(run, cn_font="宋体", size=12, bold=False, color=None):
    run.font.name = "Times New Roman"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), cn_font)
    run.font.size = Pt(size)
    run.font.bold = bold
    if color:
        run.font.color.rgb = RGBColor(*color)


def add_title(doc, text):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run(p.add_run(text), cn_font="黑体", size=18, bold=True)


def add_subtitle(doc, text):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run(p.add_run(text), cn_font="楷体", size=12, color=(0x40, 0x40, 0x40))


def add_h(doc, text):
    p = doc.add_paragraph()
    set_run(p.add_run(text), cn_font="黑体", size=14, bold=True)


def add_body(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.first_line_indent = Pt(24)
    set_run(p.add_run(text), cn_font="宋体", size=12)


def add_bullet(doc, text):
    p = doc.add_paragraph(style="List Bullet")
    set_run(p.add_run(text), cn_font="宋体", size=12)


def build_summary(title, role, works, problems, gains, filename):
    doc = Document()
    add_title(doc, title)
    add_subtitle(doc, f"主要负责：{role}")
    doc.add_paragraph()

    add_h(doc, "一、承担的主要工作")
    for w in works:
        add_bullet(doc, w)

    add_h(doc, "二、遇到的主要问题与解决")
    for p_ in problems:
        add_body(doc, p_)

    add_h(doc, "三、收获与体会")
    add_body(doc, gains)

    path = BASE + filename
    doc.save(path)
    print("已生成：", path)


# ==================== 成员一 ====================
build_summary(
    title="个人总结（成员一）",
    role="后端核心业务 + AI 多智能体系统",
    works=[
        "基于 Flask + Flask-SocketIO 搭建后端服务架构，设计并实现视图层、服务层、Socket 命名空间的分层结构；",
        "设计并实现「黑板（Backboard）」机制，用于实时维护每个学生的工作区快照，使 AI 能够感知学生的编码过程；",
        "实现基于 Socket.IO 的三方实时通信，通过命名空间（/vscode、/agent）隔离 IDE 动作上报与 AI 交互，并通过房间机制实现按用户定向推送；",
        "对接远程 ASE 多智能体引擎，实现教学、判题、调度等智能体的注册与消息路由；",
        "设计工具系统（FunctionManager），实现判题、切换章节等工具的函数调用机制，并采用「三档参数设计」优化工具参数传递；",
        "实现三层记忆机制（短期/会话/长期），支持教学会话的断点续跑与个性化。",
    ],
    problems=[
        "多智能体协作的调度问题：最初单个智能体同时承担教学与判题职责，导致职责混乱。通过引入 Supervisor 调度模式，将教学与判题拆分为独立智能体，由调度智能体统一路由，显著提升了协作的清晰度。",
        "工具参数传递的安全性问题：早期让 LLM 直接填写文件路径等参数，存在填错或越权的风险。通过「后端自动填充 + 中间参数查表」的设计，既保证了准确性又兼顾了安全性。",
    ],
    gains="通过本项目，我深入理解了多智能体系统、ReAct 推理框架与函数调用机制的设计思想，"
          "掌握了实时通信与状态同步的工程实现方法，提升了大型系统的架构设计能力。",
    filename="个人总结-成员一（后端与AI多智能体）.docx",
)

# ==================== 成员二 ====================
build_summary(
    title="个人总结（成员二）",
    role="在线编程环境 + 代码评测 + 部署运维",
    works=[
        "基于 code-server 搭建浏览器内的在线 VSCode 编程环境，实现学生无需本地配置即可编写和运行代码；",
        "实现多用户隔离方案，通过独立系统用户、独立工作目录与权限控制，保证并发学习时的数据安全；",
        "开发 VSCode 插件（AgentHands），实现对文件编辑、代码粘贴、文件切换等操作行为的实时采集与上报；",
        "实现基于标准测试用例的代码评测系统，通过 subprocess 独立进程运行学生代码并设置超时保护；",
        "负责系统部署与运维，包括 gunicorn、caddy 反向代理、code-server 的配置。",
    ],
    problems=[
        "代码评测的安全性问题：学生代码可能存在死循环或恶意操作。通过独立进程运行 + 超时控制 + 系统用户权限隔离，有效规避了安全风险。",
        "多用户并发隔离问题：多个学生同时使用平台时可能相互干扰。通过为每个学生分配独立系统用户与工作目录，实现了文件系统与权限层面的隔离。",
    ],
    gains="通过本项目，我掌握了在线 IDE 的搭建与集成、代码评测系统的安全设计，"
          "以及多用户系统的隔离与部署运维方法，工程实践能力得到了显著提升。",
    filename="个人总结-成员二（在线编程与代码评测）.docx",
)
