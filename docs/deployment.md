# 网站部署与升级

以下命令在包含 `compose.yaml` 的网站根目录执行。新部署请先阅读[本地启动](../README.md#本地启动)，旧部署先备份数据库和原有 `.env`。

## HTTPS 域名

通过本机反向代理提供 HTTPS 时，在部署机器的 `.env` 中设置 `SOLVETRAIL_HTTPS_HOST=train.example.com`（换成实际域名），然后重新创建应用容器。宝塔或 Nginx 在宿主机终止 TLS，默认监听 443 端口，反向代理目标为 `http://127.0.0.1:8000`（调整过 Web 端口时使用实际端口）。保留 Web 端口的回环监听，代理应传递请求域名并用实际协议覆盖 `X-Forwarded-Proto`。该设置让 Django 接受这个域名并为会话和 CSRF Cookie 启用 Secure 属性。本机 HTTP 部署保留空值。

## 发布 Android 安装包

网站和安装包共用[宿主机升级程序](site-updates.md)。首次部署时完成以下配置。已有受管部署保留原安装目录、配置、备份和数据库，无需重新执行 `install`。

1. 在宿主机为运行升级服务的用户配置 Android Build Tools 中的 `apksigner`、`aapt` 以及 Java 运行环境。确保服务进程的 PATH 能找到这两个命令。可用 `apksigner version` 和 `aapt version` 检查。无需在 Web 或 Worker 镜像安装这些工具。
2. 部署新版网站。确认宿主机空闲并备份原脚本，按[升级指南](site-updates.md#接管现有-compose-部署)停止升级服务，将本次的 `deploy/site_updater.py` 复制到原状态目录并重启服务。更新网站镜像不会自动替换宿主机脚本。
3. 让 Nginx 将 `/download/` 和 `/downloads/` 沿用现有网站反向代理，不要给 `.apk` 或 `.json` 设置额外静态目录或强制缓存。不要公开整个控制目录。无需修改 Compose、开放新端口或配置新的定时任务。
4. 在「管理员控制台 → 网站升级」点「同步 Android 安装包」，确认状态为「安装包已发布」或「安装包已是最新版」。选择「自动升级」并保存每日时间。以后只需在 GitHub 创建正式 Release，服务器会在下一次定时检查时同步，即使网站主分支没有变化。

正式版标签格式为 `android-年.月.日`，同日再次发布从 `-2` 开始追加序号。例如 `android-2026.12.27-2` 的 Release 需包含 `SolveTrail-2026.12.27-2.apk` 和 `SolveTrail-2026.12.27-2.apk.sha256`。校验文件为 SHA-256 小写摘要、两个空格、APK 文件名。使用包名 `xyz.xingchen7749.solvetrail` 和现有正式签名，versionName 只含日期（如 `2026.12.27`），每次发布均须递增 versionCode。首次使用带序号的标签前，按步骤 2 备份并更新宿主机脚本。部署其他域名时先核对客户端构建配置。

在浏览器访问本站 `/download/`，核对版本、大小和最低系统要求。下载后用 PowerShell 的 `Get-FileHash .\SolveTrail.apk -Algorithm SHA256` 或 Linux 的 `sha256sum SolveTrail.apk` 与 `/downloads/latest.json` 核对。出现「暂不可用」时先查升级面板中的安装包状态，以及服务的 PATH、GitHub 连接和控制目录权限。

直接运行 Django 做本地预览时，未配置控制目录可在项目根目录的 `downloads/` 放入 `SolveTrail.apk` 和相应的 `latest.json`。该目录不进 Git 和镜像，清单格式见[接口清单](interfaces.md#客户端下载)。

## 已有部署升级

管理员控制台的「网站升级」支持 Windows Docker Desktop 和 Linux Docker Compose。按[宿主机升级程序安装与恢复指南](site-updates.md)接入后，默认每天北京时间 04:00 检查官方仓库的 main 分支。也可在控制台手动检查、仅提醒或关闭定时升级。页面展示最近一次检查的 GitHub Git 和 API 直连状态及成功耗时，每 5 秒刷新；关闭 JavaScript 时可手动刷新。设置下方的「本站升级记录」按最近安装顺序显示完整版本号和北京时间，每页 20 条。首次确认部署基线和每次成功切换版本时各记录一次。旧部署仅能显示已知的当前版本，原安装时间显示「未记录」。安装前请先完成下文的基线备份与升级。

点击「立即检查」后，页面按本次请求显示等待、检查中和完成状态。Git 拉取失败时显示「无法判断是否可更新」；API 单独不可用时仍显示 Git 检查得出的版本结论。手动检查只报告结果，需要安装时再点「升级到此版本」。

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

Compose 完成数据库迁移和本机管理员初始化后，启动新版网页和 Worker。
