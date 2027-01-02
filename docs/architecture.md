# SolveTrail 项目架构

网站由 Django 处理请求，PostgreSQL 保存账号、训练归档、比赛目录和后台任务。Web 和 Worker 使用同一个镜像，分别运行 Gunicorn 和 `sync_worker`。Android 客户端用系统 WebView 打开网站，有自己的构建入口。

## 一次同步如何完成

1. [账号视图](../training/views/accounts.py) 校验登录身份、训练资料归属和写权限。手动同步通过带 CSRF 保护的 POST 发起。
2. [同步服务](../training/services/sync.py) 创建或复用任务。[Worker](../training/management/commands/sync_worker.py) 在账号同步和比赛目录任务之间轮换。
3. [平台适配器](../training/sync_adapters/) 请求并解析各平台的分页结果。[归档服务](../training/services/archive.py) 按账号和提交来源写入记录，保留同一题的多条来源。任务按页保存进度。
4. [训练视图](../training/views/records.py) 按当前训练成员查询过题和 Rating。总览分别统计全部归档和各已绑定平台的记录，按统一题目标识对 AC 去重。总览、平台账号页和补题 Tracker 批量读取各账号的最新同步任务。管理员关联成员后只能查看，个人设置仍按登录身份读取。

## 比赛和补题

[公开日程 API](solve-contests-api.md) 与赛事网页共用 `snapshot_events` 解析比赛时间和状态。API 一次查询选定平台的 `ContestCenterSource` 日程快照，按请求日期取交集，复用 `tracker_sources.category` 从公开快照计算赛事系列，仅输出公开字段。网页仍按当前时间筛选前 7 天至后 90 天，单独处理个人参赛记录。

| 入口 | 职责 |
| --- | --- |
| [赛事视图](../training/views/contest_center.py) | 日程、参赛核验、Tracker 和目录任务状态的权限校验与展示 |
| [目录队列](../training/contests/catalog.py) | 领取任务、校验执行批次、写入比赛目录和题单 |
| [赛事调度](../training/contests/contest_center.py) | 选择来源，按断点分步读取，在有效执行批次内发布结果，处理重试 |
| [日程](../training/contests/calendar_sources.py) · [题单](../training/contests/tracker_sources.py) · [参赛证据](../training/contests/contest_progress.py) | 解析各平台的原始数据，区分公开内容和账号私有资料 |

补题状态使用个人过题归档。赛内 AC 还要匹配比赛、参赛账号和提交时间。题目标识的归一化集中在 [platforms.py](../training/platforms.py)。

## 站点维护

[自动更新](../training/services/update_schedules.py) 把定时同步和日程刷新派发到已有队列。[访问统计](../training/services/analytics.py) 按登录身份和上海日期归集。

[网站升级](../training/services/site_updates.py) 通过受限的文件协议提交请求。[宿主机程序](../deploy/site_updater.py) 执行构建、备份、切换和恢复。Web 和 Worker 不需要 Docker 权限。操作步骤见[升级与恢复指南](site-updates.md)。

## 客户端下载

[下载视图](../training/views/downloads.py) 单独处理公开下载页、设备提示、按站点地址生成二维码和本地文件响应。二维码只包含当前站点的 `/download/`。网页复用同一张[下载卡片](../training/templates/training/download_card.html)，桌面弹窗在打开时才创建并请求版本信息。脚本只读取同站清单和固定 APK 地址，不从清单解析跳转链接。

[宿主机程序](../deploy/site_updater.py) 通过网站升级的队列、定时设置和状态文件管理 APK。正式包验证通过后，按文件摘要保存到 `control/android/`，再原子替换 `latest.json`。Django 通过现有控制目录只读挂载解析当前摘要，Nginx 沿用网站反向代理。未接管的本地开发可使用根目录 `downloads/`。Compose 不增加挂载，网站镜像和训练数据库均不包含发布文件。详见[安装包发布](deployment.md#发布-android-安装包)。

## 网页资源

公共入口是 [base.html](../training/templates/training/base.html)。`base.css` 定义主题和基础排版，`navigation.css` 与 `navigation.js` 只在登录后加载。分区样式通过 `section_styles` 在公共组件之前引入，页面专用资源通过 `page_assets` 引入。记录表格拖动由 `submissions.js` 处理，总览和平台账号页共享 `sync.js`。

Android 读取 `signed-out` 清理失效会话，按 `dialog[open]`、`drawer-open` 和 `menu-close` 处理系统返回。修改这些标记时同时检查[客户端交互](../SolveTrail-Android/README.md#代码与站点交互)。

构建号 4 起，Android 原生更新模块独立于 WebView 会话，负责按日检查和响应设置页的检查入口。只读取本站固定清单和 APK，按构建号判断新旧，校验文件、包信息及签名后交给系统安装器。网页没有直接调用安装的权限。
