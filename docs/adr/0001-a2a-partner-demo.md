# ADR-0001 · A2A 找合伙人 Demo 技术选型

> 本文记录早期「找合伙人」原型的设计。当前产品定位、七项融资撮合演示目标及已实现流程见[仓库首页](../../README.md)。

2026-12-01 ｜ 已采纳，待本机联调

两个参与者运行同一套 Web 与 Python Agent，各自持有独立的收件箱、发件箱和条件记录。图中的发起方与候选方只对应当前这一条邀约；下一条可以反向发送。发起方记住找人条件，候选方接收邀约、等待本人答复。选型优先考虑四项学习目标能否实际观察、国内可用性，以及一台电脑上的部署成本。

## Demo 架构图

发起人把“只限杭州”改成“城市不限，但要懂硬件”。发起方更新记忆和当前硬条件，从预置候选资料中筛选，再读取候选方的 A2A 能力卡，确认对方能处理邀约。

```mermaid
flowchart LR
    subgraph gateway ["本机 · 用户入口"]
        senderUi["发起人 · 找合伙人"]
        recipientUi["候选人 · 邀约收件箱"]
    end
    subgraph service ["本机 · 两个独立的 Python 服务"]
        sender["发起方 Agent · LangGraph 编排与 Mem0 记忆"]
        recipient["候选方 Agent · 验证权限与处理答复"]
    end
    subgraph datastore ["本机 · 各自持久化"]
        senderDb["发起方 SQLite · 当前硬条件、流程进度、远端任务号"]
        memoryDb["发起方 Qdrant · 用户偏好向量"]
        recipientDb["候选方 SQLite · 邀约归属、去重记录、最终结果"]
    end
    subgraph external ["身份服务与模型"]
        identity["本机 Keycloak · 登录与代发授权"]
        models["云端 DeepSeek · 中文条件提取"]
    end
    senderUi -->|"改条件、发邀约、刷新"| sender
    recipientUi -->|"本人接受或拒绝"| recipient
    sender -->|"A2A · 发现能力，持令牌发送、查询、取消"| recipient
    sender -->|"保存与恢复"| senderDb
    sender -->|"本机向量化、写入与检索"| memoryDb
    recipient -->|"同一邀约只记录一个终态"| recipientDb
    sender -.->|"OAuth 2.0 + PKCE 代发授权"| identity
    recipient -.->|"获取验签公钥"| identity
    sender -.->|"提交本轮原话和当前条件"| models
```

发起人授权应用代发，候选人用自己的账号登录收件箱，决定是否合作。首版在发起人打开或刷新邀约时查询结果，省去回调地址和通知重试。两个页面分别由各自的 Agent 提供。

邀约发出前，发起方先保存邀约编号。若程序在收到远端任务号前退出，就用原邀约编号重发，候选方按发起人和邀约编号返回同一任务。此后重启可直接用远端任务号查询。接受与取消同时到达时，由候选方先写入的最终结果决定，发起方刷新后展示该结果。

## 采用方案

| 能力 | 选择与理由 |
| --- | --- |
| 用户记忆 | **Mem0 2.2.1 + 本地 Qdrant**。从中文对话提取偏好，按用户保存、检索和更新。城市等已确认的硬条件另存为当前字段，候选人筛选直接读该值，避免历史记忆重新施加旧限制。[记忆数据流图](0002-memory.md) · [Python 发布版](https://pypi.org/project/mem0ai/2.2.1/) · [Qdrant 配置](https://docs.mem0.ai/components/vectordbs/dbs/qdrant) |
| 编排和调度 | **LangGraph 1.2.24 + SQLite**。用条件分支安排发送、等待、答复和结束。把流程进度存进本地文件，重启后用原流程编号恢复。恢复时节点可能重跑，接收端用同一邀约编号去重。[发布版](https://pypi.org/project/langgraph/1.2.24/) · [暂停与恢复](https://docs.langchain.com/oss/python/langgraph/interrupts) |
| 跨 Agent 通信 | **A2A 1.0.1 + 官方 Python SDK 1.4.0**。能力发现、消息、任务查询和取消均走 SDK。候选方用 SDK 的 SQLite 任务存储，发起方保存远端任务编号。取消与接受同时到达时，以候选方先落库的终态为准。[协议发布](https://github.com/a2aproject/A2A/releases/tag/v1.0.1) · [SDK 发布](https://github.com/a2aproject/a2a-python/releases/tag/v1.4.0) · [SDK 存储选项](https://github.com/a2aproject/a2a-python) |
| 跨应用授权 | **Keycloak 26.8.2**。OIDC 确认登录身份，OAuth 授权码加 PKCE 让用户授权应用代发邀约。候选方服务校验访问令牌、目标服务、权限范围和任务归属。是否接受合作由候选人决定。[发布版](https://github.com/keycloak/keycloak/releases/tag/26.8.2) · [权限配置](https://www.keycloak.org/docs/latest/server_admin/) |
| 国内模型 | **DeepSeek 官方 API + 本地中文 BGE**。DeepSeek 读取本轮原话和当前条件，提取城市、角色和技能的变更。用户确认后，Mem0 用 FastEmbed 在本机把各字段转成向量，存入 Qdrant。检索只读本机。[DeepSeek JSON 输出](https://api-docs.deepseek.com/zh-cn/guides/json_mode/) · [FastEmbed 中文模型](https://qdrant.github.io/fastembed/examples/Supported_Models/) |

## 比较过的替代路线

| 决策点 | 哪些条件下值得换 |
| --- | --- |
| 记忆框架 | 想直接阅读和修改记忆文件，选 **ReMe**。希望复用 LangGraph 的存储与提取工具，评估 **LangMem**。希望免运维且接受记忆上云，选**百炼记忆库**。只用 SQLite 偏好表能保证字段更新，但会跳过自然语言记忆提取。[ReMe](https://github.com/agentscope-ai/ReMe) · [LangMem](https://github.com/langchain-ai/langmem) · [百炼记忆库](https://help.aliyun.com/zh/model-studio/memory/overview) |
| 数据库 | 已有 **PostgreSQL + pgvector** 时，可让记忆、流程检查点和 A2A 任务共用数据库服务，分别管理各自的数据。当前两端都在同一台电脑，SQLite 文件即可保存进度，每个使用记忆的 Agent 可用独立目录持久化嵌入式 Qdrant。[Mem0 的 pgvector 适配](https://github.com/mem0ai/mem0/blob/main/docs/components/vectordbs/dbs/pgvector.mdx) · [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence) |
| Agent 框架 | **AgentScope** 是国内框架的首选备选，已有 A2A 1.0 双端示例。切换前验证等待人工答复时双端重启。**Google ADK** 可直接把已有 Agent 暴露为 A2A 服务。已有 Go 或 Java 项目时，再选 **Eino** 或 **Spring AI Alibaba**。[AgentScope 示例](https://github.com/agentscope-ai/agentscope/blob/main/examples/a2a/README.md) · [ADK](https://adk.dev/a2a/quickstart-exposing/) · [Eino](https://www.cloudwego.io/docs/eino/overview/eino_open_source/) · [Spring AI Alibaba](https://github.com/alibaba/spring-ai-alibaba) |
| 工作流与协议 | 需要跨多天重试、定时调度时评估 **Temporal**，代价是多部署工作流服务。优先做可视化产品原型可选 **Dify**。固定两端也能自定义 HTTP，但须自己实现任务状态和取消。**MCP** 可用于调用工具，跨 Agent 邀约仍走 A2A。[Temporal](https://docs.temporal.io/durable-execution) · [Dify](https://github.com/langgenius/dify) · [MCP](https://modelcontextprotocol.io/docs/learn/architecture) |
| 授权服务 | 自托管备选 **Casdoor**，其 Agent 类应用支持自定义权限。国内托管可评估**阿里云 IDaaS**，须先核对产品支持的 scope 能否表达“代发邀约”。目前没有同配置实测能证明换掉 Keycloak 会更省事。[Casdoor 自定义权限](https://casdoor.ai/docs/application/scopes/) · [IDaaS 协议支持范围](https://help.aliyun.com/en/idaas/eiam/user-guide/oidc-sso/) |
| 推理服务 | 已有火山账号可评估**火山方舟**，需重验向量接口。若对话必须全程留在本机，可用 **Ollama + 本地千问及嵌入模型**，代价是模型下载、内存占用和中文提取效果验收。[火山方舟](https://docs.volcengine.com/docs/ark/vectorization?lang=zh) · [Ollama 向量模型](https://ollama.com/library/qwen3-embedding) |

## 互审结论与验收

四份方案两两双向互审，独立评审推荐保留原框架组合。纯 SQLite 方案贡献了硬条件的更新办法，PostgreSQL 方案明确了合库条件，Casdoor 方案补齐了两端分别持久化和重发去重。数据库替换仍有分歧，首版按单机部署取舍。

尚未完成端到端联调。首轮用同一次邀约验证以下行为。

1. 用户说“只限杭州”，随后改为“城市不限，但要懂硬件”。重启后能检索到新偏好，外地硬件候选人能进入结果，旧城市限制失效。
2. 邀约送达后重启两端，仍能查到原任务，重发只产生一条邀约。接受和取消同时发生时，双方最终看到同一个结果。
3. 获授权的应用可以代用户发邀约。缺少代发权限时拒绝发送，另一用户也不能凭任务编号查询或取消这条邀约。
