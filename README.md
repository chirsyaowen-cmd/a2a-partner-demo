# A2A 找合伙人 Demo

同一套 Web 应用运行两份。每封邀约都是一段群聊。双方的发言标为「真人」，收件方模型的回复标为「AI 代理人」。两人均可发起邀约，接受和拒绝由收件人决定。

## 打开两个工作台

使用 Python 3.12，先运行 `python3.12 -m venv .venv` 和 `.venv/bin/python -m pip install -r requirements.txt`。分别启动两个进程：

```sh
# 阿远
.venv/bin/python partner_web.py --port 8766 --name 阿远 --peer-name 小林 --peer-url http://127.0.0.1:8765

# 小林
.venv/bin/python partner_web.py --port 8765 --name 小林 --peer-name 阿远 --peer-url http://127.0.0.1:8766
```

打开 [阿远的工作台](http://127.0.0.1:8766) 和 [小林的工作台](http://127.0.0.1:8765)。点「新邀约」，在底部输入第一条消息。左侧列表可以切换不同邀约，右侧显示该会话的参与者、聊天记录和输入框。当前会话约每 5 秒同步一次，也可点「刷新」。收件人可以直接以本人身份发言，或点「接受邀约」「拒绝邀约」。

每个端口默认使用各自的 `.data/instances/端口号`。发件方在投递前保存正文和邀约编号，离线时可以在发件箱重试。收件方保存最终答复。若要在页面里引用记忆，把下面记忆命令的 `--data .data/instances/8766` 放在 `remember` 前，即可为阿远的工作台保存条件。手写邀约无需模型密钥。

发送第一条邀约时，收件方 Agent 会调用 DeepSeek 接话。比如“想和你一起玩”，它可以先问想玩什么。回复显示在原邀约下，直接在底部输入框发送即可继续。每封邀约最多主动追问两次，由本人决定是否接受。模型不可用时，送达的邀约会显示「重试代理人回复」；旧版尚待决定的邀约也可以点「获取代理人回复」。模型凭据沿用下文的 `.env` 配置。

## 追问本人，选择是否记住答复

在「发出的」打开一条待决定的邀约，输入问题；如代理人正在等你回答，可点「另问一件事」，例如“你每周能投入几天？”对方的 Agent 先查本人已允许转述的记忆。没有合适答案时，问题写进对方的收件箱；收到回执后，发件方看到“这个我得问问小林，已经转给本人了”。

小林打开对应群聊，输入框上方会显示待答问题，输入“未来两个月，我每周只能投入一天”。直接发送只回复这次。勾选「记住这条答复」会生成一份可修改的草稿，小林确认要记住的事实、仅本项目或通用，以及失效日期，再发送。阿远的会话同步后会显示带「真人」标记的小林原话。这个操作不会改变邀约的接受或拒绝状态。

例如在北京时间 2026-12-02 确认“这两个月”，失效日为 2027-02-02，当天零点起停止引用。日期使用收件方服务器时钟和北京时间。检索前与生成新答复落库前各检查一次。原对话的历史答复保留，历史本身不会授权跨邀约引用。

授权事实与问答记录保存在各实例自己的 `inbox.sqlite`，单独管理，和找人的条件分开。这里的「本项目」对应一条邀约。DeepSeek 为勾选的答复拟记忆草稿，也从通过范围和期限检查的事实中挑选可转述原文；无法确认或模型不可用时，问题交给本人。只有勾选并确认才新增可复用的记忆。

## 分开部署

在两台主机或两个服务上运行同一份代码，启动命令都是 `.venv/bin/python partner_web.py`。分别为进程设置以下环境变量：

| 变量 | 阿远实例示例 | 小林实例示例 |
| --- | --- | --- |
| `PARTNER_NAME` / `PARTNER_PEER_NAME` | 阿远 / 小林 | 小林 / 阿远 |
| `PARTNER_PUBLIC_URL` | `https://yuan.example.com` | `https://lin.example.com` |
| `PARTNER_PEER_URL` | `https://lin.example.com` | `https://yuan.example.com` |
| `PARTNER_HOST` / `PORT` | `0.0.0.0` / `8766` | `0.0.0.0` / `8765` |
| `PARTNER_DATA` | 阿远的持久化目录 | 小林的独立持久化目录 |
| `PARTNER_OWNER_PASSWORD` | 阿远自己的工作台密码 | 小林自己的工作台密码 |
| `PARTNER_LINK_TOKEN` | 两端约定的随机密钥 | 同一把密钥 |

把示例域名换成实际域名，并在各自的域名根路径配置 HTTPS 反向代理，将请求转发到对应进程，保留 Authorization 头。浏览器用账号 `owner` 和该实例的工作台密码登录。两个后端先读取对方的公开能力卡，再用约定的密钥投递和查回执。每个实例运行一个进程，重启时挂回原数据目录。该方案用于两位固定参与者的演示，OAuth 代发授权留待后续接入。

## 选择工作台身份

点工作台右上角的「选择身份」，选「投资人」或「创业者」，再点「保存」。首次打开时两个选项都留空。要修改时，点右上角的当前身份重新选择。取消后会保留上次保存的选择。

每个工作台保存一种当前身份。投资人用 `investor`，创业者用 `founder`。`GET /workspace` 返回 `participant_role`，首次选择前为 `null`。

表单提交时，向 `POST /workspace/role` 发送 `participant_role`。例如，可以用以下命令把阿远设为创业者。

```sh
curl -X POST http://127.0.0.1:8766/workspace/role \
  -H 'Content-Type: application/json' \
  -H 'X-Workspace-Action: 1' \
  -d '{"participant_role":"founder"}'
```

启用了工作台密码时，命令需加 `-u owner`，再按提示输入密码。身份保存在该工作台的数据目录中，可以重新选择。

## 创业者上传商业计划书

将身份设为「创业者」，点击右上角「上传 BP」。选择带文字层的 PDF，点击「上传并允许引用」。服务端使用 Poppler 的 `pdftotext`，macOS 可运行 `brew install poppler`，Debian 或 Ubuntu 可运行 `apt install poppler-utils`。

支持 10 MB、100 页、32000 字以内的文件。扫描件请先做 OCR。工作台在本机保存提取的文字及页码；再次上传成功后，新版取代旧版。Agent 使用 DeepSeek 从获准资料中选择能直接回答邀约或追问的片段，对方看到的引用带有 BP 页码。切换为投资人后暂停引用，已有对话保留历史回复。

## 试一次改口

在本目录的 `.env` 填写 `DEEPSEEK_API_KEY=你的密钥`。首次保存或检索会下载约 90 MB 的中文向量模型，之后复用本地缓存。

```sh
.venv/bin/python memory_demo.py remember '只找杭州的技术合伙人'
.venv/bin/python memory_demo.py remember '城市不限，但要懂硬件'
.venv/bin/python memory_demo.py show
.venv/bin/python memory_demo.py search '需要会什么？'
```

前两条会先显示提取到的修改，输入 `y` 保存。第三条直接读出最新条件，第四条按问题的含义检索。每条命令都会启动一个新进程，可以观察记忆是否在重启后保留。

默认使用演示用户 `demo`，加 `--user 小林` 可切换本地档案，例如 `.venv/bin/python memory_demo.py --user 小林 show`。档案选择用于演示，身份授权会在后续步骤接入。

## 使用命令行体验 A2A

用两个终端模拟发起方和候选方。小林是预置的演示候选人。先在第一个终端启动小林的 Agent：

```sh
.venv/bin/python invitation_demo.py serve
```

在第二个终端发出邀约，随后查看小林的待答复收件箱：

```sh
.venv/bin/python invitation_demo.py send '我在找懂硬件的技术合伙人，愿意聊聊吗？'
.venv/bin/python invitation_demo.py inbox
```

如果已经用第一步保存了条件，直接运行 `send` 就会根据当前档案生成邀约正文。发起方先读取候选方的能力卡，再通过 A2A 投递。收件方写入本地 SQLite 后，返回任务编号和“等待本人答复”。若要重试，在同一条发送命令后加 `--invite-id 原邀约编号`。候选方服务只监听本机回环地址。

## 答复并查看结果

![小林在本机答复，发起方凭回执上的任务编号查询结果](docs/adr/images/invitation-reply.png)

从回执或收件箱复制**任务编号**。小林在自己的终端运行第一条命令，发起方在自己的终端运行第二条，把占位文字换成同一个任务编号。

```sh
.venv/bin/python invitation_demo.py reply 任务编号 接受
.venv/bin/python invitation_demo.py status 任务编号
```

小林也可以选择「拒绝」。答复写进候选方本机的收件箱后，发起方可以通过 A2A 查到「小林已接受」或「小林已拒绝」。重复提交相同答复会返回原结果；如果两个选择同时提交，以先保存的答复为准。这里用能操作候选方本机收件箱来模拟本人，跨应用身份授权留到后续步骤。

## 回归测试

`.venv/bin/python -m unittest discover -s tests -v` 会验证邀约重发去重，也会在临时档案中重演改口，重启后核对三个条件，并检查“对方需要会什么？”的首条搜索结果是硬件。默认固定 DeepSeek 的提取结果，实际运行本地存储和检索。首次运行需要下载上文的向量模型。

在同一条命令前加 `RUN_LIVE_DEEPSEEK=1`，即可用自己的密钥向 DeepSeek 发送两句测试输入，连同提取过程一起验证。
