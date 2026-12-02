# SolveTrail

SolveTrail 是本机运行的个人算法训练网站。可同步多个在线判题站的提交，查看赛事日程，跟踪补题进度，并整理个人训练记录。

## 本地启动

需要 Docker Desktop（Linux 容器）和 Docker Compose。已有部署请按[升级步骤](#已有部署升级)操作。首次使用时复制环境变量模板，为两个密钥变量分别设置随机值。

```powershell
Copy-Item .env.example .env
```

可用 `python -c "import secrets; print(secrets.token_urlsafe(48))"` 生成随机值。编辑 `.env` 后运行：

```powershell
docker compose up --build -d
```

首次使用时打开[登录页](http://127.0.0.1:8000/login/)，点击「立即注册」，填写用户名和两次密码。注册成功后会自动登录并进入训练总览。已有账号可直接登录。

站点默认只监听本机端口。数据保存在 Compose 的 `training_data` 卷里。普通停机执行 `docker compose down`。

## 训练总览

刷题热力图默认显示近 1 年，可切换到近 3 月或近半年。每天的颜色按上海时区的 AC 题数加深，同一题在当天只计一次。悬停或用键盘聚焦日期时，格子旁的小弹窗会显示日期、星期、AC 题数和归档条数。键盘可用方向键移动、按 Esc 关闭弹窗。窄屏可在图内横向滑动。

总览默认列出今天的归档。点击、点按或用 Enter、空格激活热力图日期，会跳到所选日期的记录。记录按提交时间倒序，每页 6 条，包含当天所有判题结果。切换热力图范围时保留该日期的记录。没有提交时间的记录可在「全部记录」查看。

当日记录里，点题名可查看 SolveTrail 的题目详情。有原题地址时，点平台和题号旁的「原题 ↗」可在新标签页打开题目。

所选范围的 AC 题数按题目去重。归档条数包括范围内所有带提交时间的记录，包括失败提交。无提交时间的 AC 记录仍计入累计过题数。

## 赛事中心

赛事中心分为两个页面：侧栏「赛事日程」对应 `/contest-center/`，「补题 Tracker」对应 `/tracker/`。旧地址 `/contest-center/?tab=tracker` 会重定向到补题页。

- 「赛事日程」按北京时间显示 Codeforces、AtCoder、牛客、洛谷、力扣中国站和国际站的比赛。可查看未来 90 天、正在进行和最近结束 7 天的比赛，并按名称和平台筛选，每页 12 场。同日同刻开赛共用时间标签，重叠时段在宽屏并列、窄屏纵排；进行中优先展示最早结束的比赛。
- 取得首条参赛记录后，日程显示「已参加」。展开比赛卡片可查看该账号的逐题进度和已知提交时间。点击「同步比赛进度」回查各平台仍提供的记录，或用「核验比赛链接」检查一场比赛。赛内 AC、赛后 AC 和待核验分别显示。洛谷逐条核验需要本人会话。平台只提供部分历史、隐藏榜单或缺少提交时间时，已保存的进度仍可查看。
- 「补题 Tracker」提供 ICPC/CCPC（含省赛）、Codeforces、AtCoder 和牛客的比赛题目矩阵。可切换赛事系列、账号或输入关键词即时筛选，每页 20 场。网址可保存当前筛选，关闭 JavaScript 时可用「筛选」按钮提交。进度读取平台账号同步归档的 AC。矩阵按平台标度或 XCPC 榜单分档着色，保留难度来源，并用 AC 标记已通过题位。点击比赛名或已识别的题号可打开原站。
- ICPC/CCPC 从 QOJ 公开目录读取题号。仅有题号的题格显示「需登录查看详情」，计入题位总数。保存本人 QOJ 会话后，可通过「刷新目录」查找该账号有权限访问的题名和原题链接。
- 牛客题单缺少题号时，矩阵按原顺序显示数字编号。题格保留原题链接，可按牛客数字题目 ID 或练习链接中的 UUID 匹配过题记录。
- 保持后台 Worker 运行。公开日程和 Tracker 每天北京时间 06:00、18:00 更新，可手动刷新。后台每天 04:00 检查参赛进度，停机后补跑当天任务。长历史分批同步，已完成的结果会陆续显示。更新失败可在后台状态中查看原因并重试。

### 已有部署升级

迁移 `0009_remove_personal_lists` 会永久删除旧个人题单、收藏关系、批量收藏预览及洛谷收藏解析任务。

迁移 `0011_remove_manual_and_file_imports` 会删除所有用户仅有手动补录或文件导入来源的提交，以及全部导入批次。混合来源的提交保留同步来源，移除 `manual`、`csv` 标签。过题数、热力图和补题进度按剩余提交计算。被删除的数据只能从升级前的数据库备份恢复。

迁移 `0012_retire_problem_bank` 会将排队、等待重试或运行中的旧题库刷新和元数据任务标记为失败，原因为「题库功能已移除」。已有题目、提交和比赛目录继续保留。

已有部署请在首次启动新版前执行以下 PowerShell 命令。备份保存在当前用户目录。

```powershell
$backupDir = Join-Path $env:USERPROFILE 'SolveTrail-Backups'
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
$dump = "solvetrail-$(Get-Date -Format yyyyMMdd-HHmmss).dump"
docker compose stop web worker
if ($LASTEXITCODE) { throw '停止旧服务失败' }
docker compose exec -T db pg_dump -U solvetrail -d solvetrail -Fc -f "/tmp/$dump"
if ($LASTEXITCODE) { throw '数据库备份失败' }
docker compose cp "db:/tmp/$dump" (Join-Path $backupDir $dump)
if ($LASTEXITCODE) { throw '复制备份失败' }
docker compose exec -T db rm "/tmp/$dump"
docker compose up --build -d
```

Compose 在数据库迁移成功后启动新版网页和 Worker。

## 过题记录

在侧栏打开「过题记录」，可依次按题目平台、账号（含「未关联」）和判题结果筛选，再在搜索框中输入题名、题号、平台名或本人平台账号名。四项可任意组合。标签位于控件上方，三个下拉框等宽，末尾的搜索框占用本行剩余空间。空间不足时，各项按顺序换行。输入后自动更新，关闭 JavaScript 时可点击「筛选」。

「历史提交记录」显示符合条件的提交总数，并按北京时间从新到旧列出每天的记录和条数。同一题的多次提交逐条显示。在过题记录或训练总览中点题名，可查看本人各账号的提交来源。任一账号通过即显示「已通过」，只有失败提交时显示「未通过」。有有效原题网址时，点「查看原题 ↗」可在新标签页打开原题。已关联原平台的 VJudge 题目优先打开原平台。每页最多 7 个日期组，同一天完整展示，缺少提交时间的记录归入最后的「日期未知」组。

## 平台同步

个人提交记录通过平台账号同步新增。

后台请求地址、所需凭据和站内同步接口见[接口清单](docs/interfaces.md)。

在「平台账号」页，点击「＋ 添加账号」右侧的「填写指南」可查看该平台的账号格式和同步条件。添加弹窗中也有相同说明。可以只登记账号，也可以同时填齐该平台的 Cookie 或 Codeforces API 凭据。站点配置有效的凭据加密密钥后即可保存凭据。校验失败时按提示修正，并重新输入凭据。

同一平台的多个账号分别显示。点击账号旁的「修改」可管理凭据、发起同步并查看归档通过数和比赛资料。使用 Cookie 的平台会在弹窗中直接显示填写说明和输入框。填齐后点击「保存会话」即可新增或更新会话。再次打开时输入框为空，已保存的会话可通过「清除会话」移除。已归档通过题数按该账号的 AC 和统一题目标识去重；不同账号通过同一题时，个人总览只计一题。

在「修改」弹窗底部点击「删除账号」，核对平台、账号名及提交条数后点击「确认删除」。也可点击「取消」返回编辑。删除会永久移除 SolveTrail 中该账号的所有提交、凭据、私人比赛资料和关联任务。过题统计按剩余记录计算，其他账号通过的同一道题仍计入统计。运行中的任务须先结束，排队或等待重试的任务随账号删除。

点击「同步」或「完整重扫」后，Worker 同时负责更新 Codeforces、AtCoder、牛客、洛谷和力扣两站的比赛资料。卡片显示当前及最高 Rating、Rated 总场数，可展开查看最近 20 场的赛后 Rating。Codeforces 还显示平台称号。首次取得资料前显示「—」，成功读取空历史后显示「0 场」。资料更新失败时可查看失败原因、上次成功时间和已保存的统计，下次同步时重新获取。

Codeforces、AtCoder、力扣中国站、LeetCode 国际站和 QOJ 填对应站点的用户名。牛客和洛谷填数字 UID。牛客可同步公开的 ACM 练习、在线编程和竞赛提交。

洛谷只填 UID 即可同步公开过题，公开结果计入累计过题，真实提交时间用于每日统计。保存 `_uid` 和 `__client_id` 后，洛谷还会同步逐条提交。

需要登录会话时，先登录对应平台官网，再从浏览器开发者工具的 Cookie 列表分别复制所需值到账号卡片。

- **力扣中国站**。保存中国站的 `LEETCODE_SESSION` 和 `csrftoken` 后可同步提交历史。
- **LeetCode 国际站**。只填用户名可同步最近最多 20 条公开 AC。保存国际站的 `LEETCODE_SESSION` 和 `csrftoken` 后可同步提交历史，包括失败提交。清除会话后恢复公开同步。中国站与国际站各自配置会话。
- **QOJ**。保存 `__Host-UOJSESSID` 后可同步该用户名的满分提交。提交页受访问验证或会话失效影响时，任务显示失败，已归档记录保留。
- **代码源与 DashOJ**。填用户名或 UID。代码源需要登录会话 `sid`，DashOJ 可匿名读取公开练习提交。
- **计蒜客**。账号名作为本地备注，保存 `s` 和 `JSKUSS` 后同步比赛和自由练习。首次同步绑定站点用户 UUID，更换站点账号需新建绑定。
- **PTA**。填数字用户 ID 同步公开题集，保存 `PTASession` 后可同步该用户加入的题集。
- **VJudge**。按用户名同步公开记录。

Codeforces 默认按用户名同步公开提交。点击账号旁的「修改」即可填写 API Key 和 API Secret。点击「保存凭据」后，后台会用它们签名查询提交记录。再次打开时两个输入框均为空，可填入新凭据，也可点击「清除凭据」恢复匿名同步。 [Codeforces API 说明](https://codeforces.com/apiHelp#authorization)

登录会话和 API 凭据用 `.env` 中的独立密钥 `SOLVETRAIL_CREDENTIAL_KEY` 加密。其值为 URL 安全 Base64 编码的 32 字节随机密钥。可用 `python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"` 生成。改动后通过 `docker compose up --build -d` 更新容器。更换密钥后需要重新保存凭据。公开同步无需配置此密钥。

支持分页的来源首次同步读取可用历史。之后普通同步从该来源上次成功任务的开始时间往前回看 7 天。「完整重扫」可重新读取历史。LeetCode 国际站公开同步始终读取最近最多 20 条 AC，保存会话后的首次历史同步从头开始。同一账号已有任务时复用任务。限流、超时和平台服务器故障会在 15、30、60 秒后从断点重试，等待期间可同步其他账号。账号卡片显示各来源的结果。失败后可点「继续同步」，已归档记录会保留。若任务一直排队，可用 `docker compose logs worker` 检查后台进程。建议单个 Compose 安装运行一个 `worker`。 [AtCoder Problems API](https://github.com/kenkoooo/AtCoderProblems/blob/main/doc/api.md#user-submissions)

## 运行测试

服务运行后执行以下命令。Django 会创建独立的 PostgreSQL 测试数据库。

```powershell
docker compose exec web python manage.py test
```
