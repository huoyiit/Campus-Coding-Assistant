# 华实伴学君 —— 教学评训一体化的虚拟编程助教

面向编程教学的 AI 助教系统，通过多智能体协同完成学习行为感知、代码分析、教学、反作弊检测与主动干预，已在真实教学场景中通过 200 余名同学使用。

## 技术栈

- 后端：Python、Flask、Flask-SocketIO、eventlet、LangGraph、MongoDB
- 前端：Jinja2、Bootstrap、jQuery、xterm.js
- 执行环境：code-server、子进程沙箱

## 项目结构

```
code-agent/
├── Html/                    # 主后端服务（Flask + SocketIO + 多智能体）
│   ├── apps/                # 应用层：视图、服务、Socket 命名空间
│   ├── db/                  # 数据访问层
│   └── config.example.ini   # 配置模板（复制为 config.ini 后填写）
├── code-server-like/        # 在线 IDE（code-server）相关
├── new/                     # 错误处理与多智能体编排（学习/重构版）
├── plugin/                  # VSCode 插件源码
└── example_folder/          # 示例代码
```

## 快速开始

1. 安装依赖：

   ```bash
   pip install -r requirements.txt
   ```

2. 配置：

   ```bash
   cp Html/config.example.ini Html/config.ini
   # 编辑 Html/config.ini，填入你自己的 LLM API key、MongoDB 连接串、对象存储密钥等
   ```

3. 启动：

   ```bash
   cd Html
   python app.py
   ```

## 关键设计

- **多用户隔离**：按用户唯一标识划分独立 Socket.IO 房间实现消息定向路由，为每个用户维护独立的会话上下文与 Agent 连接。
- **资源隔离**：判题代码在独立子进程中执行，配合超时、进程组强杀与预算三重兜底，隔离不可信代码；阻塞调用经线程池卸载，避免拖垮 eventlet 调度。
- **多智能体编排**：基于 LangGraph 的 Supervisor 条件路由 + 共享状态驱动教学、判题、反作弊三类智能体。

## 说明

`config.ini`、SSL 私钥、用户数据等敏感文件已在 `.gitignore` 中排除，请勿提交。请使用 `config.example.ini` 作为配置模板。
