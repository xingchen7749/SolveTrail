# SolveTrail 项目协作约定

## 项目定位

SolveTrail 是独立开发的个人算法训练网站，帮助使用者同步多平台过题记录、浏览比赛题目，并跟踪比赛补题进度。产品范围限于个人训练。

同目录下的 [Android 工程](SolveTrail-Android/AGENTS.md) 单独构建，通过系统 WebView 使用网站。网站镜像排除 `SolveTrail-Android/`。调整登录状态标记、菜单或弹窗时，核对客户端的会话清理和系统返回操作。

采用 Django、PostgreSQL、Django 模板和少量 JavaScript。参考 icpc-workbench 的个人训练流程，以及 AriaFALLA 的网页过题总览和补题展示。赛事中心的布局与交互对齐 AriaFALLA 的个人看赛、参赛核验和补题流程，沿用 SolveTrail 的字体、配色和全站导航。积分、领奖、团队身份及排行榜不属于产品范围。

## 现有功能

- **平台账号与过题归档**。个人提交仅通过平台账号同步新增。同一平台可登记多个账号。同一个人通过不同账号通过同一题时，个人统计只计一题，同时保留各条来源记录。
- **统一题目标识**。以平台和站内题目标识识别题目，由平台适配器解析链接并归一化题目标识。力扣中国站和国际站作为独立来源，保留原始链接。
- **后台同步与比赛目录**。用户可触发账号同步和补题 Tracker 目录刷新。公开目录可供所有已登录用户浏览。需要会话读取的比赛题目按账号保存。提交归档和补题进度使用统一题目标识。
- **赛事中心**。提供公开日程、私人参赛历史、单场核验和补题 Tracker。日程、目录及参赛证据由 Worker 更新。Tracker 读取个人过题归档，赛内 AC 使用平台比赛证据。
- **个人网页**。提供过题总览与刷题热力图、可按平台和账号筛选和搜索的过题记录。按 AC 记录计算过题数。每道题可查看记录来源。

## 后续路线

逐步完善题目来源，再扩展个人训练计划、复习提醒和算法模板管理。

## 接口约定

- [公开比赛日程订阅](docs/solve-contests-api.md) 由 `training.views.contest_center.public_contests` 提供。匿名 GET 只读公开日程快照，保持 v1 字段和平台比赛 ID 稳定，不混入私人参赛信息或派发任务。

- 网页优先使用 Django 模板和表单。触发同步通过启用 CSRF 保护的 POST。服务端校验当前用户对数据的访问权限。
- 同步进度通过登录后可访问的只读 JSON 接口返回。Codeforces 的公开请求由后台执行并遵守官方限流。参考 [Codeforces user.status](https://codeforces.com/apiHelp/methods#user.status) 和 [API 调用说明](https://codeforces.com/apiHelp)。
- 平台请求和站内同步路由的路径、参数与凭据要求见[接口清单](docs/interfaces.md)。
- 平台配置和同步错误处理见[平台同步与凭据](docs/platforms.md)。

## 开发约定

- 使用 Django 迁移管理数据库结构，各平台适配器共用归档逻辑。
- 重复同步同一批数据时，避免生成重复记录。同步失败时保留历史记录，并在网页显示失败状态。
- 开发和测试使用 SolveTrail 自己的数据库与样例数据。参考项目目录仅供查阅。平台凭据和真实训练数据不得提交到 Git。

## 模块边界

- 开发前先检查现有模块、函数和模板。相同功能直接复用已有实现，职责相符的变体在原模块内扩展。只有现有模块无法承载新的独立职责时才新增模块，并在交付时说明原因。
- 新增平台同步时，将请求参数、平台分页和响应解析放入对应适配器。同步任务调度、重试、断点和归档事务由后台同步模块统一管理。
- Django 视图按功能组织，保留登录、请求方法和数据归属校验。移动模块时，保持现有网页接口和已持久化任务的兼容性。
- 比赛目录和补题元数据由后台目录任务读取。公开题目和私有比赛各自维护可见范围。评级与标签保留来源和标度，仅能明确确认同题时合并统计。

### 模块导航

- **网站代码升级**。管理员控制台复用登录管理员校验，`training.services.site_updates` 负责提交受限请求及维护状态。独立宿主机程序 `deploy/site_updater.py` 负责版本获取、Compose 构建、演练、备份、切换和恢复。Web 和 Worker 不获取 Docker 权限。Worker 在任务之间确认排空。

- **自动更新**。`training.services.update_schedules` 管理两组全站时段与派发摘要，账号复用同步队列，赛事日程复用赛事中心的来源队列。

- **访问统计**。`training.services.analytics` 负责登录来源、访问及功能使用计数。按登录身份和上海日期归集，整页浏览计 PV，片段、轮询及 Worker 重试不计。管理员只读查看汇总及最近登录来源。

- **站内用户管理**。`training.views.admin_console` 提供控制台和用户管理页面。所有请求校验唯一管理员身份，写操作与管理日志在同一事务中提交。训练视图使用 `training.views.common.training_view` 解析资料归属。默认读取登录用户，存在管理员关联时只读查看该成员；管理权限和日志始终按登录身份校验。

- **平台同步**。从 `training.views.accounts.start_sync` 发起任务，由 `sync_worker` 调用 `training.services.sync`，再通过 `training.sync_adapters` 中对应的平台适配器读取提交，逐页交给 `training.services.archive` 归档。
- **过题记录**。独立入口 `training.views.records.records` 在本人全部提交中搜索题名、题号、平台和账号，可组合平台、账号及判题结果筛选。历史提交列表按北京时间每天展示一张独立卡片，列出当天的提交条数和明细，分页保留完整日期，缺少提交时间的记录单独列在最后。
- **题目详情**。`training.views.records.problem_detail` 通过 `training.views.common.owned_problem` 校验本人归档记录，按统一题目标识展示各账号的提交来源。

- **赛事中心**。`training.views.contest_center` 提供页面和操作入口，`training.contests.contest_center` 负责后台调度、断点与重试，`training.contests.catalog` 管理目录队列并发布比赛题单。日程、矩阵目录和参赛证据分别由 `calendar_sources`、`tracker_sources` 和 `contest_progress` 读取。比赛题目继续使用已有适配器、目录和题目标识。

- **页面资源**。全站布局和登录后导航由 `base.html` 引入。模板用 `section_styles` 和 `page_assets` 加载分区样式和页面资源。保留未启用 JavaScript 时的表单和链接。
- **客户端下载**。`training.views.downloads` 提供公开下载页、同站二维码和只读文件响应。宿主机 `deploy/site_updater.py` 按网站升级时段检查 GitHub Android 正式版，核对摘要、签名和包信息后发布。生产环境由宿主机 Nginx 反向代理固定的 APK 和版本清单地址。发布文件不进 Git、网站镜像或训练数据库。
- **客户端更新**。设置页依据客户端构建号展示检查入口。Android 原生端负责每日检查、下载校验及调用系统安装器。保持清单和文件地址兼容，版本比较使用 `version_code`，同日发布序号只用于展示和定位文件。
- **测试**。`training/tests/` 按业务分组，公共样例放在 `helpers.py`、`sync_fixtures.py` 和 `contest_fixtures.py`。测试模块之间不相互导入。

## 文档同步

每次修改都要检查现有说明是否受影响，并在同一次交付中更新所有受影响的文档。

- 用户可见功能、操作流程、启动部署、配置变更时，更新 [README.md](README.md) 和对应专题文档。
- 外部请求、站内接口、参数、凭据要求、响应或错误行为变更时，更新[接口清单](docs/interfaces.md)。
- 项目范围、模块职责、长期开发约定变更时，更新本文件及[项目架构](docs/architecture.md)。验收标准变更时同步更新[验收清单](docs/testing.md)。
- 配置示例及其他说明文档随对应内容更新。新增或调整环境变量时，同步更新 [.env.example](.env.example) 和相关使用说明。

交付前对照实现核对文档中的命令、路径、字段、示例和链接。交付时简要列明更新了哪些文档，或说明本次修改为何不影响现有说明。

## 验收

交付前按[测试与验收清单](docs/testing.md)核对受影响的功能，并说明自动测试、浏览器与真机验证分别覆盖了哪些场景。
