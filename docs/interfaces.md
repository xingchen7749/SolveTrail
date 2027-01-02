# SolveTrail 接口清单

后台任务请求各平台。网页通过 SolveTrail 的接口查看训练记录、触发同步、维护凭据和查看进度。以下路径和参数以当前代码为准。

账号填写、密钥配置和错误处理见[平台同步与凭据](platforms.md)。请求在 Web、Worker 和数据库之间的处理流程见[项目架构](architecture.md)。

## 客户端下载

以下地址均公开，支持 GET 和 HEAD，无需凭据。没有上传接口。页面依设备显示下载方式，识别应用只用于调整界面，不作为权限依据。

| 路径 | 返回内容 |
| --- | --- |
| `/download/` | HTML 下载页，含安装帮助或对应设备提示 |
| `/download/qr.png` | 本站 `/download/` 的 PNG 二维码，忽略请求参数 |
| `/downloads/latest.json` | UTF-8 JSON 对象。字符串 `version`、`date`、`android`、`sha256` 分别为版本名、发布日期、最低 Android 版本和 64 位十六进制文件摘要。`size` 为正整数字节数，`notes` 为可选纯文本说明 |
| `/downloads/SolveTrail.apk` | `application/vnd.android.package-archive` 附件，文件名 `SolveTrail.apk` |

Nginx 沿用现有网站反向代理。Django 只读访问宿主机控制目录，自动生成的清单另含整数 `version_code`。缺失文件返回 404。启用脚本的下载卡片读取清单并通过 HEAD 核对 APK 的 Content-Length。请求失败、必要信息缺失或大小不符时提示暂不可用。SHA-256 供下载后自行核对。无脚本时提供固定文件链接。

新版脚本生成的清单另含字符串 `label`（如 `2026.12.27-2`），缺省时页面展示 `version`。Android 构建号 4 起每日首次进入前台及手动检查时匿名 GET 本站 HTTPS 清单，按 `version_code` 比较版本。用户同意后从固定地址获取 APK。两次请求均不跟随重定向。

设置页识别 User-Agent 中的 `SolveTrailAndroid/数字构建号`，从 4 起显示检查入口。客户端只拦截用户在主框架直接点击的同站 `GET /download/?check=1`。普通浏览器访问仍返回下载页。

宿主机匿名请求 `GET https://api.github.com/repos/xingchen7749/SolveTrail/releases?per_page=100`，筛选最近发布的非草稿、非预发布 `android-年.月.日`，允许从 `-2` 起的同日序号。同步时从 `https://github.com/xingchen7749/SolveTrail/releases/download/android-{label}/` 获取 `SolveTrail-{label}.apk.sha256` 和同名 APK。`version` 仅含日期。要求 GitHub 提供 SHA-256，APK 上限 128 MiB。网络、限流、格式或校验错误均保留已发布版本。

## 外部平台请求

表中端点均使用 HTTPS。`{uid}` 是平台的数字用户 ID。适配器链接指向组装请求和解析响应的代码。

| 平台 | 方法与端点 | 用途及关键参数 | 登录要求 | 适配器 |
| --- | --- | --- | --- | --- |
| Codeforces | `GET codeforces.com/api/user.status` | 读取提交。查询参数 `handle` 为用户名，`from` 和 `count` 控制分页。可选签名参数为 `apiKey`、`time`、`apiSig`。 | 默认匿名。保存 API Key 和 Secret 后由后台签名，Secret 用于本地计算签名。 | [Codeforces](../training/sync_adapters/codeforces.py) |
| AtCoder | `GET kenkoooo.com/atcoder/atcoder-api/v3/user/submissions` | 通过 AtCoder Problems 读取提交。查询参数 `user` 为用户名，`from_second` 为 Unix 秒时间游标。 | 匿名 | [AtCoder](../training/sync_adapters/atcoder.py) |
| 洛谷 | `GET www.luogu.com.cn/user/{uid}/practice` | 读取公开过题网页。使用路径中的 `uid`，发送 `x-lentille-request: content-only`，从 JSON 响应或网页内嵌数据中读取过题列表。 | 匿名 | [洛谷](../training/sync_adapters/luogu.py) |
| 洛谷 | `GET www.luogu.com.cn/record/list` | 读取逐条提交。查询参数为 `user`（数字 UID）和 `page`，发送 `x-lentille-request: content-only`。 | 使用 `_uid` 和 `__client_id` Cookie，`_uid` 须与绑定账号一致。 | [洛谷](../training/sync_adapters/luogu.py) |
| 牛客 | `GET ac.nowcoder.com/acm/contest/profile/{uid}/practice-coding` | 读取 ACM 练习网页中的提交表。使用路径中的 `uid` 和查询参数 `page`、`pageSize`、`orderType`。 | 匿名 | [牛客](../training/sync_adapters/nowcoder.py) |
| 牛客 | `GET ac.nowcoder.com/acm-heavy/acm/contest/profile/contest-joined-history` | 读取参赛历史，为后续提交查询取得比赛 ID。主要查询参数为 `uid`、`page`、`pageSize`，使用 `onlyJoinedFilter=true`。 | 匿名 | [牛客](../training/sync_adapters/nowcoder.py) |
| 牛客 | `GET ac.nowcoder.com/acm-heavy/acm/contest/status-list` | 读取单场竞赛提交。主要查询参数为 `id`（比赛 ID）、`searchUserName`（数字 UID）、`page` 和 `pageSize`，按 `submitTime` 倒序。 | 匿名 | [牛客](../training/sync_adapters/nowcoder.py) |
| 牛客 | `POST gw-c.nowcoder.com/api/sparta/user/question-training/submission-history` | 读取在线编程提交。JSON 请求体包含 `userId`（数字 UID）、`pageNo` 和 `pageSize`。 | 匿名 | [牛客](../training/sync_adapters/nowcoder.py) |
| 力扣中国站 | `POST leetcode.cn/graphql` | JSON 请求体包含 `query` 和 `variables`。先查询 `userStatus` 核对登录用户名，再查询 `submissionList` 分页读取提交，变量包括 `offset`、`limit`、`lastKey` 和 `questionSlug`，后两项在当前实现中为 `null`。 | 使用 `LEETCODE_SESSION` 和 `csrftoken` Cookie，并把 `csrftoken` 作为 `x-csrftoken` 请求头发送。 | [力扣中国站](../training/sync_adapters/leetcode.py) |
| LeetCode 国际站 | `POST leetcode.com/graphql/` | JSON 请求体包含 `query` 和 `variables`。公开模式用 `recentAcSubmissionList(username, limit: 20)` 读取最近 AC。登录模式用 `userStatus` 校验账号，再用 `submissionList(offset, limit)` 每页读取 20 条提交。题目标识取 `titleSlug`。 | 公开模式匿名。登录模式使用国际站的 `LEETCODE_SESSION` 和 `csrftoken` Cookie，并把 `csrftoken` 作为 `x-csrftoken` 请求头发送。 | [LeetCode 国际站](../training/sync_adapters/leetcode_global.py) |
| QOJ | `GET qoj.ac/submissions` | 读取满分提交网页。查询参数为 `submitter`（用户名）、`min_score=100`、`max_score=100` 和 `page`。从提交表核对提交者及结果，提交 ID 和时间按页面实际可用字段归档。 | 使用 `__Host-UOJSESSID` Cookie。 | [QOJ](../training/sync_adapters/qoj.py) |
| 代码源 | `GET bs.daimayuan.top/record` | Hydro JSON，按 `uidOrName` 和 `page` 读取练习提交。 | `sid` Cookie | [Hydro](../training/sync_adapters/hydro.py) |
| DashOJ | `GET dashoj.com/record` | Hydro JSON，按 `uidOrName` 和 `page` 读取公开练习提交。 | 匿名 | [Hydro](../training/sync_adapters/hydro.py) |
| 计蒜客 | `GET www.jisuanke.com/api/user/info`、`/api/contests`、`/api/contest/problems`、`/api/contest/submissions`、`/api/problems`、`/api/problem/submissions` | 核对会话 UUID，按参赛编号或练习题号读取提交。练习目录按 `status=passed` 和 `status=attempted` 查询。 | `s` 和 `JSKUSS` Cookie | [计蒜客](../training/sync_adapters/jisuanke.py) |
| PTA | `GET pintia.cn/api/problem-sets/always-available`、`/api/problem-sets`、`/api/problem-sets/{set}/users/{uid}/submissions`、`passport.pintia.cn/api/u/current` | 读取公开或已加入题集。按题集和数字 UID 查询提交，用 `before` 续页。 | 公开题集先匿名读取。提交接口返回 403 时，用已保存的 `PTASession` 核对 UID 后重读当前页，后续分页沿用该会话。没有会话时提示保存后继续同步。已加入题集使用会话并核对 UID。 | [PTA](../training/sync_adapters/pta.py) |
| VJudge | `GET vjudge.net/status/data` | 按 `un` 查询公开提交，使用 `draw`、`start` 和 `length` 分页。 | 匿名。站点拒绝读取时，同步任务显示平台错误。 | [VJudge](../training/sync_adapters/vjudge.py) |

LeetCode 国际站公开同步和登录同步分别保存进度。相同账号、题目、提交时间和结果的记录合并，保留公开与登录两种来源。

### 平台账号比赛资料

Worker 在提交归档结束、无需等待自动重试时，使用同一个平台限流器匿名读取以下资料。资料按账号保存。资料更新失败时保留已有统计及成功时间，单独记录错误。下次发起同步时再次读取。

| 平台 | 方法与端点 | 参数与统计来源 |
| --- | --- | --- |
| Codeforces | `GET codeforces.com/api/user.info`、`/api/user.rating` | 分别传 `handles` 和 `handle`。读取当前及历史最高分、称号，以及每场的赛后分数。 |
| AtCoder | `GET atcoder.jp/users/{handle}/history/json` | 按结束时间统计 `IsRated=true` 的比赛。空列表时通过 `GET /users/{handle}` 核实账号。 |
| 牛客 | `GET ac.nowcoder.com/acm/contest/rating-history` | 传 `uid`，按比赛去重，读取评分变化历史。 |
| 洛谷 | `GET www.luogu.com.cn/user/{uid}` | 使用 `x-lentille-request: content-only`，核对 UID 后读取 `elo` 历史。 |
| 力扣两站 | `POST leetcode.cn/graphql/noj-go/`、`POST leetcode.com/graphql/` | 同时查询 `userContestRanking` 和 `userContestRankingHistory`。中国站使用 `userSlug`，国际站使用 `username`。历史显式为 `null` 且排名为 `null` 或参赛计数为 0 时按空历史处理。有参赛计数但缺少历史明细时报告比赛资料不完整。 |

Worker 在账号评分资料中保存完整的比赛历史，包含来源时间、名称、赛后分以及可取得的比赛标识和赛前分。Codeforces 使用评分更新时间，AtCoder 使用比赛结束时间，力扣两站使用开赛时间。AtCoder 明确未计分的参赛场次单独保存。总览结合当前训练成员按账号核验的参赛记录绘图，账号卡片截取最近 20 场。旧资料在下次成功同步后补全。

## 比赛目录与补题元数据

| 来源 | 方法与端点 |
| --- | --- |
| Codeforces | `GET codeforces.com/api/problemset.problems` 和 `/api/contest.list`，获取补题矩阵的比赛题目与比赛索引。 |
| AtCoder Problems | `GET kenkoooo.com/atcoder/resources/problems.json`、`contests.json`、`contest-problem.json`、`problem-models.json`，获取比赛、题目关联与难度。 |
| 洛谷 | `GET www.luogu.com.cn/contest/list`、`/contest/{id}`，获取比赛和题目。可选择本人会话读取单场比赛。 |
| 牛客 | `GET ac.nowcoder.com/acm/contest/contest-info`、`/acm/contest/problem-list`、`www.nowcoder.com/problem/tracker/list`，获取比赛和题目。 |
| 力扣中国站 | 补题 Tracker 通过 `GET /contest/api/list/` 读取比赛目录，通过 `GET /contest/api/info/{slug}/` 读取题单。 |
| LeetCode 国际站 | 补题 Tracker 通过匿名 `POST /graphql/` 查询 `allContests` 读取目录，再查询 `contest(titleSlug: $slug)` 读取题单。 |
| QOJ | `GET qoj.ac/category/{id}` 获取比赛索引、公开题号和可用原题链接，`GET /contest/{id}` 获取比赛详情。登录后取得的详情发布到所选账号的私有比赛记录。 |
| xcpcrating | `GET cdn.jsdelivr.net/gh/Hei-MaoM/xcpcrating@main/data/problem-catalog.json` 和 `problem-types/2023-present-all-qoj-v2.json`，读取题号映射和题型标签。 |
| XCPCIO、RankLand | XCPCIO 使用 `GET api.github.com/repos/xcpcio/board-data/git/trees/main` 以及公开仓库中的 `config.json`、`team.json`、`run.json`。RankLand 使用 `GET rl.algoux.cn/api/v2/public/contests`、`/api/v2/public/files/{id}` 和受来源限制的榜单文件链接。 |

- `GET /api/catalog/jobs/{pk}/` 返回本人任务的 `status`、`label`、`fetched`、`error` 和 `finished_at`。

## 训练总览

`GET /` 要求登录。可选的 `date` 为 `YYYY-MM-DD`，缺省、无效或超出近一年热力图范围时使用上海时区的今天。`range` 可为 `3`、`6` 或 `12`，缺省或无效时使用 `12`。`page` 翻页，每页 6 条。

可用 `fragment=day-records` 仅取得当日记录卡片内容，响应为 HTML。普通页面和片段都只显示当前用户在所选上海日期内有提交时间的归档，按提交时间倒序。空日期返回空状态，分页链接指向总览的 `#day-records`。

## 过题记录

个人提交由平台账号同步归档。原补录地址 `/records/new/` 及原文件导入地址 `/imports/`、`/imports/template.csv`、`/imports/{pk}/`、`/imports/{pk}/confirm/` 均返回 404。

登录后通过 `GET /records/` 查看本人的提交。可选参数 `q` 去除首尾空白后取前 1000 个字符，按子串匹配题名、题号、平台标识、平台显示名或账号名，忽略大小写。可与 `platform`（平台标识）、`account`（本人账号 ID 或 `unassigned`）、`verdict`（判题结果）组合使用。匹配的提交按北京时间归日，每个日期组用独立卡片展示条数和明细，每页最多 7 组，`page` 选择页码。无提交时间的记录单列于末尾。访问他人账号返回 404。

过题记录列表中，题名链接到 `GET /catalog/{pk}/`。末列的「查看原题 ↗」在能解析出原题网址时显示，点击后在新标签页打开。列表沿用训练总览的解析规则，保留已归档的比赛题目地址，已关联原平台的 VJudge 题目优先链接到原平台。

题目详情要求登录，只展示当前训练成员归档的提交来源。题目别名归入统一题目，该成员没有该题记录时返回 404。详情页顶部的「打开原题 ↗」使用 `problem.url`，字段为空时隐藏。来源表按账号名、时间、结果、查看原题展示当前页的提交，时间使用北京时间并包含日期。末列沿用过题记录列表的原题链接解析规则，缺少可用链接时显示「—」。原列表 `/catalog/`、刷新接口 `/catalog/refresh/` 和 `/catalog/metadata/` 均返回 404。

## 管理员自动更新

`GET /admin-console/automatic-updates/` 显示两组定时设置、北京时间、最近派发摘要和日程来源状态。同路径 POST 要求管理员登录和 CSRF 令牌。`kind` 取 `accounts` 或 `calendar`。`action=save` 保存该组设置，`enabled=on` 为启用（省略即暂停），同名字段 `times` 可重复提交，如 `times=06:00&times=18:00`，也兼容逗号分隔的旧格式。`action=add` 和 `action=remove:N`（N 为从 0 开始的行号）返回增删行后的草稿，供无 JavaScript 时编辑。保存时忽略空行，时间去重排序，启用须至少指定一个。时间无效时返回 200 并显示表单错误。无效组或操作返回 400。

`action=run` 立即派发该组任务，保留原定时设置。账号批次覆盖启用用户的所有绑定账号，按平台可用范围增量更新；赛事日程覆盖各公开来源。成功后重定向回本页。普通用户返回 403，匿名请求转到登录页。

## 登记平台账号

登录后向 `POST /accounts/` 提交 CSRF 令牌、`platform`（平台标识）和 `handle`（用户名、UID 或账号备注）。可以同时提交下文「保存或清除凭据」表中对应平台的字段。凭据整组可留空；填写任一项时须填齐整组并通过现有凭据校验，站点须配置有效加密密钥。洛谷的 `_uid` 须与登记的 UID 一致。

新账号可同步时，在绑定事务内排队完整重扫。力扣国际站无会话时排队读取最近最多 20 条公开 AC。必须登录的平台可先登记，待保存会话后启动。成功后重定向到账号页。重复登记本人已有账号时，保留原凭据并提示通过「修改」更新。账号或凭据校验失败时返回 HTTP 200 和表单错误，账号与凭据均不写入。平台有效时重新打开该平台的添加弹窗，保留账号输入，清空敏感字段。

## 删除平台账号

`POST /accounts/{pk}/delete/` 要求登录和有效的 CSRF 令牌。`record_count` 填写确认弹窗显示的提交总条数，包含所有判题结果。服务端锁定本人账号及可执行的关联任务，再核对条数。确认条数缺失或已变化、账号有运行中任务时，保留全部数据并重定向到账号页显示提示。访问他人或不存在的账号返回 404，已登录用户使用 GET 返回 405。

成功后重定向到账号页。账号与其提交、凭据、私人比赛资料及关联任务在同一事务内删除，过题统计按剩余记录计算。

## 站内用户管理后台

`GET /admin-console/` 为站内只读管理员控制台，接受 GET 和 HEAD。匿名请求重定向至网站登录页并保留 `next`。普通用户访问返回 403。可选参数 `section` 取 `users`（默认）或 `activity`，分别显示账号总数与入口、本人最近 10 条管理操作。旧书签 `?section=groups` 显示站内账号，原权限组管理路径均返回 404。

「网站升级」使用独立入口 `/admin-console/site-updates/`，所有管理请求均校验登录管理员；管理员关联成员时仍以登录身份操作。写操作要求 CSRF，通过后写入宿主机请求队列并重定向至升级页。宿主机离线或无法提交时返回 503，请求方法错误返回 405。

| 方法 | 路径（相对网站升级入口） | 输入和结果 |
| --- | --- | --- |
| GET | 空路径 | 升级控制台 |
| GET | `status/` | JSON。含 `connected`、`schedule`、`routes`（旧状态或尚未检测时为空数组；每项包含线路名称 `name`、布尔值 `ok`，成功时包含耗时秒数 `seconds`）；已安装时返回 `current`、`latest` 和 `message`，有记录时包含 `checked`、`last_result`、`phase` 和 `recovery` |
| POST | `check/` | 检查 Android 正式版和网站主分支，重定向至带 `?check=<32 位小写十六进制请求编号>` 的升级页 |
| POST | `android/` | 无参数，提交固定来源的安装包同步请求，宿主机不支持或恢复锁定时返回 409 |
| POST | `upgrade/` | `revision` 为最近检查的完整小写 SHA；过期版本、已部署版本或恢复锁定返回 409，执行前再次核对远端 |
| POST | `settings/` | `mode` 取 `auto`、`notify`、`off`；`time` 为北京时间 `HH:MM`，无效返回 400 |

新版宿主机返回 `android_protocol=1`。状态中的 `android` 包含当前安装包版本 `current`、GitHub 版本 `latest`、北京时间 `checked` 和结果 `message`。使用与网站相同的 `mode` 和 `time`，只有定时自动升级或手动同步才会发布 APK。

升级页和 `status/` 接受同一 `check` 参数。指定编号时，状态接口返回 `check_id` 和 `check_phase`（`queued`、`running`、`done` 或 `unknown`），网站版本结论、远端版本、检查时间和线路均对应本次请求。宿主机保留最近一次手动检查；旧编号或旧程序无法关联时显示提示。若检查结果与当前可升级版本不一致，`stale_check` 为真，页面隐藏升级按钮。

升级页支持查询参数 `page`（每页 20 条）。宿主机 `control/status.json` 和管理员状态接口的 `history` 数组按安装顺序倒排。每项包含完整 SHA `revision` 和北京时间字符串 `installed_at`（YYYY-MM-DD HH:mm:ss）。首次基线验证成功或正式切换成功时，历史与当前版本一起写入。旧状态缺少历史时，读取接口返回已知当前版本，时间为 null。检查、演练及失败回退均保留已有历史。

宿主机经 HTTPS Git fetch 读取 `https://github.com/xingchen7749/SolveTrail.git` 的 `refs/heads/main`，公开仓库无需平台账号凭据。每次版本检查还匿名请求 `GET https://api.github.com/repos/xingchen7749/SolveTrail/commits/main`，网络超时 25 秒。HTTP 200 且 JSON 顶层 `sha` 为 40 位小写十六进制值时记为 API 可用。API 仅供诊断，升级仍以 Git 拉取和后继校验为准。Git 远端不可用、提交分叉或演练失败时保留当前版本。容器内控制目录由部署覆盖文件设置 `SOLVETRAIL_UPDATE_DIR`。宿主机向本机映射端口发起 `GET /site-health/`，成功返回文本 `ready`，表示应用可查询已迁移的数据库与启用管理员。切换期间应用对其他路径返回 503，容器重建时可能暂时无法连接。[部署与恢复](site-updates.md)

所有管理路径使用网站登录页 `/login/`，沿用控制台首页的权限校验。旧 `/admin/`、`/admin/login/` 和 `/admin/auth/…` 路由返回 404。写操作通过 POST 提交并校验 CSRF 令牌。管理操作及其日志在同一事务中保存。

`POST /admin-console/member-link/` 接受表单字段 `member`，值为已启用普通成员的用户主键，空字符串表示解除。成功返回 302 并回到控制台。缺少字段或格式无效返回 400，目标不存在或不符合条件返回 404。此接口沿用管理员和 CSRF 校验，实际变更记入管理员本人的操作记录。

关联期间，训练页及其分页、片段、账号同步状态、目录任务状态和赛事状态 JSON 按关联成员读取。其他成员的私有详情或任务按归属返回 404。公开日程和目录仍可浏览。平台账号、凭据、同步及赛事操作的 POST 返回 403。页面和状态 JSON 均不返回平台凭据值。成员本人仍按原有权限操作。

下表路径均以 `/admin-console/` 开头。编辑、改密和删除页面接受 GET 展示表单及 POST 提交，列表只读。弹窗请求附带 `X-SolveTrail-Dialog: 1`，复用同一路由并返回 HTML 片段。弹窗中新建或编辑成功后重定向到对象详情，删除成功后重定向到列表；校验错误和删除冲突保留表单。独立管理页继续返回完整 HTML。列表参数 `page` 从 1 开始，每页 30 条。

| 路径 | 用途与字段 |
| --- | --- |
| `users/` | 按 `q` 搜索用户名、姓、名或邮箱，翻页保留条件。 |
| `users/new/` | 使用 `username`、`password1`、`password2` 创建普通用户。 |
| `users/{pk}/` | 编辑 `username`、`first_name`、`last_name`、`email`、`user_permissions`；普通用户还可设置 `is_active`。直接权限字段可提交多个主键。 |
| `users/{pk}/password/` | 使用 `new_password1`、`new_password2` 设置新密码。修改自己的密码会更新当前登录会话。 |
| `users/{pk}/delete/` | GET 预览影响范围；POST 携带页面返回的 `confirmation` 确认。确认值缺失、范围变化或用户有运行中任务时返回 409。删除唯一管理员返回 403。 |

## 站内同步接口

`{pk}` 是 SolveTrail 的平台账号主键。各接口都要求用户登录，并校验账号归属。提交类 POST 接收 Django 表单字段并要求有效的 CSRF 令牌。路由和处理逻辑见 [路由定义](../solvetrail/urls.py)与[账号视图](../training/views/accounts.py)。

### 提交同步任务

`POST /accounts/{pk}/sync/`

支持分页的来源首次同步读取可用历史，后续默认增量同步，失败的任务可以从已保存的断点继续。提交 `mode=full` 可发起完整重扫。LeetCode 国际站无会话时始终读取最近最多 20 条公开 AC。同一账号已有排队中或运行中的任务时复用该任务。提交处理完成后重定向到账号页并带 `manage={pk}`，由页面展开该账号的「修改」弹窗显示结果。带 `X-Requested-With: fetch` 请求头时返回 JSON：加入队列或复用任务返回 `202 {"message": "...", "created": true|false}`，缺少会话、UID 格式等校验失败返回 `400 {"error": "..."}`，不重定向。

### 批量提交同步任务

`POST /accounts/sync/`

无表单参数。为当前训练成员全部已绑定且支持账号同步的平台账号各提交一次增量同步，已有排队中或运行中任务的账号复用原任务。单个账号校验失败不影响其他账号入队。带 `X-Requested-With: fetch` 请求头时返回 `202 {"message": "...", "started": 1, "reused": 1, "errors": [{"account": "...", "error": "..."}]}`：`started` 为新入队账号数，`reused` 为复用任务数，`errors` 为各账号的失败原因。普通表单提交后重定向回训练总览并显示结果消息；管理员关联成员期间返回 403。

### 保存或清除凭据

`POST /accounts/{pk}/session/`

提交 `action=save` 时附上对应平台的全部字段。必须登录的平台首次补齐会话且账号没有同步任务记录时，同一事务内排队完整重扫。提交 `action=clear` 时只需操作字段和 CSRF 令牌。成功后重定向到账号页并带 `manage={pk}` 以展开该账号的「修改」弹窗，无效的 `action` 返回 HTTP 400。

| 平台 | 保存时使用的表单字段 |
| --- | --- |
| Codeforces | `api_key`、`api_secret` |
| 洛谷 | `_uid`、`__client_id` |
| 力扣中国站 | `LEETCODE_SESSION`、`csrftoken` |
| LeetCode 国际站 | `LEETCODE_SESSION`、`csrftoken` |
| QOJ | `__Host-UOJSESSID` |
| 代码源 | `sid` |
| 计蒜客 | `s`、`JSKUSS` |
| PTA | `PTASession` |

### 读取同步进度

`GET /api/accounts/{pk}/sync/`

账号页和训练总览用此接口轮询排队中或运行中的任务。`status` 可为 `idle`（未同步）、`queued`（排队中）、`running`（运行中）、`success`（已完成）或 `failed`（失败）。`active` 在排队中或运行中为 `true`，`available` 表示账号当前是否具备发起同步所需的配置。

账号页可附加 `stats=1`。任务结束后，响应增加 `stats_html`，包含该账号最新的归档通过题数、比赛资料及资料错误提示。

无任务时的响应示例

```json
{
  "status": "idle",
  "label": "未同步",
  "active": false,
  "available": true
}
```

任务运行中的响应示例

```json
{
  "status": "running",
  "label": "同步中",
  "active": true,
  "next_attempt_at": null,
  "sources": [
    {
      "label": "Codeforces 提交",
      "status": "待处理",
      "imported": 12,
      "error": ""
    }
  ],
  "available": true,
  "fetched": 500,
  "imported": 12,
  "skipped": 2,
  "error": "",
  "finished_at": null
}
```

`fetched`、`imported` 和 `skipped` 分别是已读取、新增和跳过的条数。`sources` 展示各来源的状态、新增条数和错误。`next_attempt_at` 和 `finished_at` 有值时为 ISO 8601 时间字符串，其余情况为 `null`。

## 公开比赛日程订阅

`GET /api/v1/contests/` 允许匿名访问，不需要 Token 或 Cookie。只读赛事中心的公开日程快照，不访问第三方、不派发任务。可选参数为上海自然日 `start` 和 `end`（YYYY-MM-DD，默认今天至起日后 30 天，含首尾最多 180 天）、分别以英文逗号分隔的 `platform`、`category` 和单个 `status=upcoming|running|finished`。

成功返回 JSON，包含 `version`、`timezone`、`generated_at`、`start`、`end`、`count`、`sources` 和 `results`。每场比赛的 `results[].category` 为补题 Tracker 分类规则识别的赛事系列字符串，未识别时为“其他”。`category` 精确匹配任一所选系列，与平台、状态和日期条件取交集。空项或未知系列返回 400 `invalid_category`。按时间交集一次返回所有匹配场次，来源失败时沿用历史快照。缺失不代表取消。参数错误返回 400，非 GET 返回 405，站点升级维护时返回 503。详见 [Solve 接口字段、错误码及同步建议](solve-contests-api.md)。

## 赛事中心

- 站内旧比赛题单路径 `/contests/`、`/contests/{pk}/`、`/contests/refresh/` 和 `/contests/{pk}/save/` 返回 404。已入队的旧读取任务由 Worker 继续处理。
- `GET /contest-center/` 读取赛事日程存储快照，支持 `phase=upcoming|running|finished|attended`、`platform`、`q`、`page`。旧地址 `/contest-center/?tab=tracker` 重定向到补题页。可用 `fragment=results` 只读取概览和结果区域的 HTML。日程每页 12 场，筛选切换时从第一页读取。
- `GET /tracker/` 读取补题矩阵存储快照，支持 `kind=icpc|codeforces|atcoder|nowcoder|luogu|leetcode-cn|leetcode`、`category`、`account`、`q`、`page`，每页 20 场，筛选切换时从第一页读取。请求他人的账号返回 404。
- `POST /contest-center/actions/` 接收表单参数 `action`。取值 `calendar` 刷新日程，`progress` 同步本人参赛历史，`verify` 接收 `url` 并按比赛域名与绑定账号匹配。`tracker` 刷新矩阵，`sync` 同步过题归档，两者均接收 `kind` 和可选的本人 `account`。POST 启用 CSRF 防护，提交完成后重定向回对应页面（日程或补题）。操作地址的查询参数可保留当前的 phase、platform、q、category 和 page。
- `GET /api/contest-center/status/` 返回 `sources`、`checks` 和 `active`。可加 `kind` 查询对应的矩阵目录和账号同步，否则返回日程及本人参赛核验。列表项提供状态、处理数量、相关时间和错误，账号任务含本人账号 ID（account），自动检查还附带日期和状态。
- Worker 以每个平台的快照为单位更新。失败时保留最近成功的赛程和已经取得的题单或核验结果。自动检查按北京时间归日，同一账号一天最多两次自动重试，退避 5 分钟和 10 分钟。

| 来源 | 赛程、目录及参赛请求 | 凭据 |
|---|---|---|
| Codeforces | `GET /api/contest.list?gym=false`、`/api/user.rating?handle=…`、`/api/user.status`、`/api/contest.standings?contestId=…`、`/api/contest.status`。提交按 `from`、`count` 分页，单场提交带 `contestId` 和 `handle`。 | 公开 |
| AtCoder | `GET atcoder.jp/contests/`、`/contests/archive`、`/users/{handle}/history/json`、`/contests/{key}/tasks`。提交镜像按用户名和时间游标读取。 | 公开 |
| 牛客 | `GET ac.nowcoder.com/acm/contest/vip-index`、`/acm/contest/contest-info?id=…`。参赛历史和提交复用上文的 `contest-joined-history`、`status-list`。官方比赛链接为 `/acm/contest/{id}`。 | 公开 |
| 洛谷 | `GET /contest/list?_contentOnly=1&page={page}`、`/user/{uid}`、`/contest/{id}`、`/record/list?user={uid}&page=…`。日程读取第一页，Tracker 逐页读取；公开目录与公开详情可接受同地址的匿名会话响应。 | 提交及私有详情使用本人会话 |
| 力扣两站 | 日程均读 `GET /contest/api/list/`。补题 Tracker 分站读取目录和题单，见[比赛目录与补题元数据](#比赛目录与补题元数据)。参赛历史查询 `userContestRankingHistory`，中国站向 `/graphql/noj-go/` 提交 `userSlug`，国际站向 `/graphql/` 提交 `username`，均为 POST。单场核验读取 `GET /contest/api/info/{slug}/` 及分页榜单 `GET /contest/api/ranking/{slug}/?pagination=…&region=global`。 | 公开，按榜单账号及地区核对 |
| QOJ | 使用 `/category/{id}` 读取 ICPC、CCPC 和省赛的公开题号。公共目录仅对缺少题号与链接的比赛请求 `/contest/{id}`，同站跳转 `/login` 时保留比赛并继续刷新。可核实题目的难度分档复用 XCPCIO 和 RankLand。 | 公共目录匿名读取，手动刷新可同时更新绑定账号可访问的详情 |

洛谷及力扣两站的 Tracker 分批保存已结束的公开场次和题单。力扣中国站使用公开列表及详情接口，跳过虚拟和私有比赛。LeetCode 国际站通过匿名 `POST /graphql/` 的 `allContests` 读取公开目录，使用 `contest(titleSlug: $slug)` 获取题单，两步均排除虚拟场次。洛谷仅在手动刷新且账号有已保存会话时为该账号补取非公开详情。账号任务读取比赛列表时仍使用匿名请求。公开场次题单受限或不完整时保留比赛与已有题目；网络限流按任务断点退避重试。增量刷新保留此前收录的历史场次。

牛客 Tracker 目录按原列表顺序展示题目，缺失题号时用数字展示顺序。归档匹配优先使用数字题目 ID，同条目录数据的练习链接 UUID 也可用于矩阵 AC 匹配。只有上游提供的比赛题号或对应比赛题目链接可以登记题位映射。已有映射冲突时，目录继续发布，并使用独立题目 ID。

## 个人账号

`GET /settings/profile/` 显示本人用户名、当前头像和三个修改入口。

`GET /settings/profile/avatar/change/` 显示上传与裁剪表单。同路径 POST 使用 multipart/form-data 的 `avatar` 字段上传 JPEG、PNG 或 WebP，最大 5 MiB、1600 万像素。可选字段 `crop_zoom` 为整数百分比（100–400，默认 100），`crop_x`、`crop_y` 为水平、垂直可移动距离的百分比（0–100，默认各 50）。校正方向后，100% 缩放取照片短边为正方形边长；放大时边长按比例缩短，至少取一个像素。按所选区域生成 256 × 256 PNG。参数无效时返回表单错误并保留原头像。成功后重定向回个人账号页。旧入口 `POST /settings/profile/` 仍接受 `action=avatar` 和相同上传字段。该入口的 `action=username` 或 `action=password` 重定向到对应的验证页，未知操作返回 400。

| 修改页 | 验证通过后提交的字段 |
| --- | --- |
| `/settings/profile/username/` | `username`，按注册规则校验 |
| `/settings/profile/password/` | `new_password1`、`new_password2`，应用站点密码规则 |

两个页面的 GET 均显示当前密码表单。向同一路径 POST `step=verify` 和 `old_password`，成功后返回包含隐藏字段 `verification` 的修改表单。再 POST `step=save`、`verification` 及上表的新值。验证绑定登录用户、会话和操作，有效期为 5 分钟。同一会话完成新的验证会替换上一次验证。无效或过期时返回当前密码表单，字段错误可在有效期内修正。保存成功后消耗验证并重定向回个人账号页。改密后保留当前登录会话。

所有写请求需 CSRF 令牌。匿名访问会转到登录页。`GET /settings/profile/avatar/` 返回本人头像，无头像时返回 404。响应按 Cookie 区分，私有缓存使用 ETag 重新验证。

## 个人外观

`GET /settings/appearance/` 返回登录用户的外观表单。`POST` 需要登录会话与 CSRF 令牌。字段 `mode` 取 `system/light/dark`。旧表单提交的 `preset` 字段会被忽略。八个可选颜色字段由 `light_` 或 `dark_` 加 `accent`、`paper`、`ink`、`heatmap` 组成，值为 `#RRGGBB`，空值或省略表示使用对应模式的默认颜色。成功后重定向回设置页，输入无效时显示错误并保留已保存设置。

## 管理员访问统计

`GET /admin-console/analytics/` 返回只读 HTML 工作台，`page` 切换账号列表（每页 30 个）。匿名访问跳转登录，普通用户返回 403。页面展示按上海日期汇总的 DAU、PV、近 5 分钟活跃人数、功能使用量和最近登录来源。训练页内部 fetch 仅替换局部内容时使用 `X-SolveTrail-Fragment: 1` 或现有片段请求参数，后台状态接口不计访问。统计不增加对外网络请求。
