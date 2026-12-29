# -*- coding: utf-8 -*-
"""生成大创项目技术报告（Word 文档）"""
from docx import Document
from docx.shared import Pt, RGBColor
from docx.oxml.ns import qn
from docx.enum.text import WD_ALIGN_PARAGRAPH

OUTPUT = r"E:\agent\huashi\code-agent-new\code-agent\基于多智能体的在线算法教学平台-技术报告.docx"


def set_run(run, cn_font="宋体", size=12, bold=False, color=None):
    """设置 run 的字体（中文字体需设置 eastAsia）"""
    run.font.name = "Times New Roman"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), cn_font)
    run.font.size = Pt(size)
    run.font.bold = bold
    if color:
        run.font.color.rgb = RGBColor(*color)


def add_title(doc, text):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(text)
    set_run(r, cn_font="黑体", size=22, bold=True)
    return p


def add_subtitle(doc, text):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(text)
    set_run(r, cn_font="黑体", size=14, bold=False, color=(0x40, 0x40, 0x40))
    return p


def add_h1(doc, text):
    p = doc.add_paragraph()
    r = p.add_run(text)
    set_run(r, cn_font="黑体", size=16, bold=True)
    return p


def add_h2(doc, text):
    p = doc.add_paragraph()
    r = p.add_run(text)
    set_run(r, cn_font="黑体", size=14, bold=True)
    return p


def add_body(doc, text, indent=True):
    p = doc.add_paragraph()
    if indent:
        p.paragraph_format.first_line_indent = Pt(24)
    r = p.add_run(text)
    set_run(r, cn_font="宋体", size=12)
    return p


def add_bullet(doc, text):
    p = doc.add_paragraph(style="List Bullet")
    r = p.add_run(text)
    set_run(r, cn_font="宋体", size=12)
    return p


def add_code(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Pt(24)
    r = p.add_run(text)
    set_run(r, cn_font="等线", size=10.5)
    return p


doc = Document()

# ==================== 封面 ====================
add_title(doc, "基于多智能体的在线算法教学平台")
add_subtitle(doc, "技 术 报 告")
doc.add_paragraph()

# ==================== 一、项目概述 ====================
add_h1(doc, "一、项目概述")

add_h2(doc, "1.1 项目背景")
add_body(doc, "算法与数据结构是计算机科学教育的核心内容，也是学生普遍反映难度较高的部分。"
              "传统的算法学习平台（如 LeetCode、洛谷等）主要提供“题目 + 在线评测”的功能，"
              "学生在做题过程中遇到困难时，只能依赖参考答案或人工答疑，缺乏及时、个性化的教学引导。")
add_body(doc, "随着大语言模型（LLM）与多智能体（Multi-Agent）技术的快速发展，"
              "构建能够“理解学生学习状态、实时感知编码过程、提供个性化辅导”的智能化教学系统成为可能。"
              "本项目将多智能体 AI 技术与在线编程环境相结合，打造一个智能化的算法教学平台。")

add_h2(doc, "1.2 项目目标")
add_body(doc, "本项目的主要目标包括：", indent=False)
add_bullet(doc, "构建浏览器内的在线编程环境，学生无需本地配置即可编写和运行代码；")
add_bullet(doc, "实现对学习过程的实时感知，包括文件编辑、代码粘贴等行为的采集；")
add_bullet(doc, "引入多智能体 AI 教学系统，实现教学、判题、讲解等职责的智能分工；")
add_bullet(doc, "支持代码自动评测、语音交互、章节化教学等核心功能。")

# ==================== 二、系统总体架构 ====================
add_h1(doc, "二、系统总体架构")

add_h2(doc, "2.1 架构分层")
add_body(doc, "系统采用分层架构设计，自上而下分为五个层次：", indent=False)
add_body(doc, "（1）前端层：由浏览器内的在线 VSCode（code-server）与教学交互界面组成，"
              "负责提供代码编辑环境和学习交互入口。")
add_body(doc, "（2）通信层：基于 Socket.IO 实现实时双向通信，通过命名空间（namespace）隔离不同业务通道"
              "——/vscode 通道负责 IDE 动作上报，/agent 通道负责前端与 AI 的交互。")
add_body(doc, "（3）业务层：以 Flask 为 Web 框架的后端应用，包含视图层（views）、服务层（services）、"
              "Socket 命名空间（sockets）、功能工具（function_tools）等模块。")
add_body(doc, "（4）数据层：采用 JSON 文件、MongoDB 与腾讯云 COS 混合存储，"
              "分别承载用户进度、课程数据与教案资源的持久化。")
add_body(doc, "（5）AI 层：远程 ASE 引擎（基于 AgentScope 的多智能体框架），"
              "通过 Socket.IO 客户端与后端交互，承载多智能体的推理与调度。")

add_h2(doc, "2.2 技术栈")
add_code(doc, "后端：Python、Flask、Flask-SocketIO、eventlet")
add_code(doc, "前端：HTML / CSS / JavaScript、code-server")
add_code(doc, "AI ：AgentScope、ReAct 框架、Function Calling")
add_code(doc, "数据：JSON、MongoDB、腾讯云 COS")
add_code(doc, "部署：gunicorn、caddy 反向代理、code-server")

# ==================== 三、核心功能模块 ====================
add_h1(doc, "三、核心功能模块")

add_h2(doc, "3.1 在线编程环境")
add_body(doc, "系统通过 code-server 为学生提供浏览器内的完整 VSCode 环境。学生进入课程章节时，"
              "后端自动创建独立的工作目录（/home/{用户}/{课程}/{章节}/{课时}），"
              "并启动 code-server 打开该目录。教案中的代码块会被自动提取并在编辑器中创建初始代码文件，"
              "学生在此基础上编写代码。")
add_body(doc, "每个学生拥有独立的系统用户与工作目录，通过 Linux 用户权限实现隔离，"
              "保证多用户并发学习时的数据安全。")

add_h2(doc, "3.2 实时状态感知（黑板机制）")
add_body(doc, "黑板（Backboard）是本项目的核心设计，用于实时维护每个学生的工作区快照。"
              "黑板中记录了当前活动文件路径、文件内容、文件树、粘贴记录、操作历史等信息。")
add_body(doc, "通过安装在 VSCode 中的插件（AgentHands），学生的每一次文件编辑、代码粘贴、文件切换等操作"
              "都会被实时上报到后端，更新黑板状态。黑板随后被打包成结构化提示词，同步给 AI 智能体，"
              "使 AI 能够“感知”学生的编码过程。")

add_h2(doc, "3.3 多智能体 AI 教学")
add_body(doc, "系统的 AI 教学能力由远程 ASE 引擎（多智能体框架）提供。围绕“章节”这一教学单元，"
              "多个智能体分工协作：", indent=False)
add_bullet(doc, "教学智能体：负责讲解知识点、引导学生思考、推进章节；")
add_bullet(doc, "判题智能体：负责评测学生代码、讲解题目；")
add_bullet(doc, "调度智能体（Supervisor）：根据学生学习状态，决定下一步交给哪个智能体。")
add_body(doc, "智能体之间通过共享对话上下文实现协作，形成一个“感知 → 推理 → 行动 → 观察”的 ReAct 循环。")

add_h2(doc, "3.4 代码评测系统")
add_body(doc, "系统实现了基于标准测试用例的代码评测功能。判题工具（judge）从题库目录读取 .in 输入样例，"
              "运行学生代码，并将输出与 .out 标准答案逐行比对，计算得分。")
add_body(doc, "评测采用 subprocess 以独立进程运行学生代码，并设置超时保护，避免死循环影响服务器。"
              "评测结果以结构化对象返回，供 AI 智能体讲解使用。")

add_h2(doc, "3.5 实时通信")
add_body(doc, "系统基于 Socket.IO 实现三方实时通信：VSCode 插件（/vscode 命名空间）、"
              "前端页面（/agent 命名空间）与 AI 引擎。通过房间（room）机制实现按用户定向推送，"
              "保证不同学生之间的消息互不干扰。")

add_h2(doc, "3.6 语音交互")
add_body(doc, "系统支持语音输入与输出。学生的语音数据经后端转发至 AI 引擎进行识别与理解，"
              "AI 的回复可以以语音形式返回前端播放，实现了语音问答的教学交互。")

# ==================== 四、关键技术 ====================
add_h1(doc, "四、关键技术")

add_h2(doc, "4.1 ReAct 框架")
add_body(doc, "ReAct（Reasoning + Acting）是本项目 AI 智能体的核心推理范式。智能体在"
              "“思考 → 行动 → 观察”的循环中，交替进行推理（决定下一步做什么）与行动（调用工具或输出对话），"
              "并根据行动结果继续推理，直至完成任务。")

add_h2(doc, "4.2 函数调用（Function Calling）")
add_body(doc, "系统通过函数调用机制，让 AI 智能体能够调用后端工具（如判题、切换章节）。"
              "工具以 JSON Schema 声明参数，LLM 根据对话内容决定调用哪个工具及参数。"
              "系统采用“三档参数设计”：后端已知的确定性参数由后端自动填充；"
              "需要语义理解的参数由 LLM 解析为简单值后由后端查表；完全自由的参数才由 LLM 直接填写。")

add_h2(doc, "4.3 多智能体调度")
add_body(doc, "采用 Supervisor 模式进行多智能体调度：一个调度智能体根据学生学习状态，"
              "将任务路由给教学智能体或判题智能体。各智能体拥有独立的系统提示词与工具集，"
              "职责清晰，协作完成教学任务。")

add_h2(doc, "4.4 记忆机制")
add_body(doc, "系统实现了三层记忆：短期记忆（当前对话上下文）、"
              "会话记忆（基于检查点实现断点续跑与线程隔离）、长期记忆（学生学习进度与画像的持久化）。"
              "三层记忆各司其职，保证 AI 教学的连续性与个性化。")

# ==================== 五、核心数据流 ====================
add_h1(doc, "五、核心数据流")
add_body(doc, "学生在编辑器中的每一次操作（编辑、粘贴、切换文件）经插件上报后端，更新黑板状态；"
              "黑板状态同步至 AI 智能体；智能体推理后决定讲解或调用工具；工具执行结果回传智能体；"
              "智能体的回复推送到前端展示。整个过程形成“感知 → 推理 → 行动 → 反馈”的闭环。")

# ==================== 六、创新点 ====================
add_h1(doc, "六、创新点")
add_bullet(doc, "将多智能体 AI 技术与在线编程环境深度融合，实现学习过程的实时感知与个性化教学；")
add_bullet(doc, "提出黑板（Backboard）机制，作为 AI 感知学生编码状态的统一抽象；")
add_bullet(doc, "采用 Supervisor 模式实现教学、判题等智能体的职责分工与协作；")
add_bullet(doc, "实现三层记忆机制，保证教学的连续性与个性化。")

# ==================== 七、总结与展望 ====================
add_h1(doc, "七、总结与展望")
add_body(doc, "本项目构建了一个基于多智能体的在线算法教学平台，实现了在线编程、实时感知、"
              "智能教学、代码评测、语音交互等核心功能。")
add_body(doc, "未来可进一步优化多智能体协作策略、引入更细粒度的学习行为分析、"
              "扩展更多课程与题目类型，提升平台的智能化水平与教学效果。")

doc.save(OUTPUT)
print("已生成：", OUTPUT)
