# A2A 找合伙人 Demo

把“我想找什么样的合伙人”变成能修改、关掉程序还能找回的记忆。第一步支持城市、角色和技能。每次提取会把原话和当前条件发往 DeepSeek，确认后的条件和检索索引保存在本机。

## 试一次改口

使用 Python 3.12。首次安装运行 `python3.12 -m venv .venv` 和 `.venv/bin/python -m pip install -r requirements.txt`。在本目录的 `.env` 填写 `DEEPSEEK_API_KEY=你的密钥`。首次保存或检索会下载约 90 MB 的中文向量模型，之后复用本地缓存。

```sh
.venv/bin/python memory_demo.py remember '只找杭州的技术合伙人'
.venv/bin/python memory_demo.py remember '城市不限，但要懂硬件'
.venv/bin/python memory_demo.py show
.venv/bin/python memory_demo.py search '需要会什么？'
```

前两条会先显示提取到的修改，输入 `y` 保存。第三条直接读出最新条件，第四条按问题的含义检索。每条命令都会启动一个新进程，可以观察记忆是否在重启后保留。

默认使用演示用户 `demo`，加 `--user 小林` 可切换本地档案，例如 `.venv/bin/python memory_demo.py --user 小林 show`。档案选择用于演示，身份授权会在后续步骤接入。

## 发送第一条合作邀约

用两个终端模拟发起方和候选方。小林是预置的演示候选人。先在第一个终端启动小林的 Agent：

```sh
.venv/bin/python invitation_demo.py serve
```

在第二个终端发出邀约，随后查看小林的待答复收件箱：

```sh
.venv/bin/python invitation_demo.py send '我在找懂硬件的技术合伙人，愿意聊聊吗？'
.venv/bin/python invitation_demo.py inbox
```

如果已经用第一步保存了条件，直接运行 `send` 就会根据当前档案生成邀约正文。发起方先读取候选方的能力卡，再通过 A2A 投递。收件方写入本地 SQLite 后，返回任务编号和“等待本人答复”。若要重试，在同一条发送命令后加 `--invite-id 原邀约编号`。这个单机练习只监听回环地址，收件与回执已接通，真人答复和 OAuth 授权留待后续步骤。

## 回归测试

`.venv/bin/python -m unittest discover -s tests -v` 会验证邀约重发去重，也会在临时档案中重演改口，重启后核对三个条件，并检查“对方需要会什么？”的首条搜索结果是硬件。默认固定 DeepSeek 的提取结果，实际运行本地存储和检索。首次运行需要下载上文的向量模型。

在同一条命令前加 `RUN_LIVE_DEEPSEEK=1`，即可用自己的密钥向 DeepSeek 发送两句测试输入，连同提取过程一起验证。
