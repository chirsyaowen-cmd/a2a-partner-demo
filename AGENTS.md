# 项目上下文

本仓库开发创业者与投资人之间的融资撮合工作台。创业者用 BP 和融资顾问（FA）的追问准备项目介绍，投资人记录投资偏好。两种身份都可以发出或收到邀约；发件人、收件人只描述一次通信的方向。

以 [README 的七项演示目标](README.md#融资对接演示能力) 理解产品需求，并结合当前实现判断进度。例如第二项「主动找人」指从候选库发现投资人或项目。创业者可通过 `investor_search.py` 筛选三位模拟投资人，再由 `partner_web.py` 按所选候选 ID 读取对端能力卡并投递。固定对端邀约也可继续使用。

创业者材料与项目介绍见 [business_plan.py](business_plan.py) 和 [project_introduction.py](project_introduction.py)，投资人偏好见 [partner_web.py](partner_web.py)，邀约中的授权问答见 [clarifications.py](clarifications.py)。`docs/adr/` 和 `memory_demo.py` 保留早期技术合伙人原型的设计和示例。

## 界面设计上下文

改样式或做界面前，先读 [docs/design.decisions.md](docs/design.decisions.md) 的当前生效摘要。用户给出新的设计选择时先更新这份记录，再改实现；局部决策不要扩成全局规则。
