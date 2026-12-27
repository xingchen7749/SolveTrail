# 网站代码升级

管理员从「管理员控制台 → 网站升级」查看当前提交、远端提交、宿主机连接、上次检查和升级结果。点击「立即检查」可查看宿主机实际拉取 Git 和查询 GitHub API 的结果与成功耗时。页面每 5 秒读取最近结果，关闭 JavaScript 时手动刷新。宿主机离线时仍显示上次检查时间和结果。「升级到此版本」提交页面上看到的完整 SHA；远端再次变化时需要重新检查。启用后默认每天北京时间 04:00 自动检查并升级，可改为仅提醒、关闭或调整时间。安装当天保留给手动验收，从次日起自动运行。错过时刻会在当天恢复运行后补查一次。失败原因在页面显示，详细命令错误在宿主机的 `updater.log`。

旧版曾启用内置域名管理的部署，请在更新前暂停自动升级，用原版本恢复普通 Compose 基线，并确认外部代理通过原 Web 端口访问正常。宿主机程序检测到仍启用旧域名模式会停止。保留原配置及证书备份。

## 接管现有 Compose 部署

需要 Python 3.10+、Git、Docker Compose v2，以及宿主机访问 GitHub 和构建依赖的网络。使用运行当前 Compose 项目的同一账户、Docker 上下文、项目名和 `.env`。宿主机独占管理这个项目的容器和数据库。升级期间暂停其他部署脚本、定时写库程序和直接数据库写操作。

先将含本功能的基线提交合入官方 `main`，在干净的部署目录按[已有部署升级](deployment.md#已有部署升级)停止旧服务并完成独立备份。确认该提交、已有 Compose 项目名、`training_data` 实际卷名及管理员凭据。以下命令均从此部署目录运行。安装命令从固定的官方仓库检出同一 SHA，构建带版本标记的镜像，创建受管 `compose.override.yaml`，保留现有数据库卷。已有自定义覆盖文件、数据库主版本或服务结构需人工适配。保留部署目录，单独使用另一个工作区开发。

对于 ZIP 部署，先备份数据库、原 `.env` 和手改配置，再准备同名 Compose 项目的干净 Git 检出。原来在 `settings.py` 中添加的单一 HTTPS 域名可迁入 `.env` 的 `SOLVETRAIL_HTTPS_HOST`。接管前核对其他本地差异；接管后以原域名测试登录，并确认控制台连接。

**Windows Docker Desktop** 使用 Linux 容器并启动 Docker Desktop。以下操作在同一个 PowerShell 会话执行，状态目录应位于本机 NTFS 用户目录。

```powershell
$updateRoot = Join-Path $env:LOCALAPPDATA 'SolveTrail-Updater'
New-Item -ItemType Directory -Force $updateRoot | Out-Null
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
icacls $updateRoot /inheritance:r /grant:r ("*{0}:(OI)(CI)F" -f $sid) '*S-1-5-18:(OI)(CI)F'
if ($LASTEXITCODE) { throw '无法设置备份目录权限' }
Copy-Item deploy/site_updater.py,deploy/audit.py -Destination $updateRoot
python "$updateRoot/site_updater.py" install --home "$updateRoot" --project "$PWD"
if ($LASTEXITCODE) { throw '基线构建失败，请检查 updater.log' }
docker compose up -d --no-build
if ($LASTEXITCODE) { throw '基线启动失败，请检查 migrate 日志' }
.\deploy\register-updater.ps1 -StateDirectory $updateRoot
```

计划任务随当前用户登录启动，Docker Desktop 和该用户会话需要保持运行。可用 `Get-ScheduledTaskInfo -TaskName 'SolveTrail Site Updater'` 检查任务。

**Linux Docker Compose** 使用有权访问 Docker 的部署用户运行以下命令。用户服务使用 `/usr/bin/python3`。

```sh
set -eu
update_root="$HOME/.local/share/solvetrail-updater"
install -d -m 700 "$update_root"
install -m 600 deploy/site_updater.py deploy/audit.py "$update_root/"
python3 "$update_root/site_updater.py" install --home "$update_root" --project "$PWD"
docker compose up -d --no-build
install -d "$HOME/.config/systemd/user"
install -m 644 deploy/solvetrail-updater.service "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now solvetrail-updater.service
```

需开机无人登录运行时，由系统管理员为该部署用户启用 `loginctl enable-linger 用户名`。可用 `journalctl --user -u solvetrail-updater` 查看服务启动错误。

两个平台均应先核对控制台已连接、当前 SHA 与数据库中的账号和记录，再点击「立即检查」。日常重启继续在原部署目录使用 `docker compose up -d --no-build`。生成的覆盖文件指向当前发布目录与固定 SHA 镜像。维护者变更 `.env`、Compose、挂载、项目名或升级程序时，应停用协调器并重新核对基线。

若页面提示宿主机未回报请求编号或线路结果，请先核对正在执行的脚本。Windows 用 `(Get-ScheduledTask -TaskName 'SolveTrail Site Updater').Actions` 查看启动参数，Linux 用 `systemctl --user cat solvetrail-updater` 查看 ExecStart。将启动路径下的 `site_updater.py` 与已部署版本的 `deploy/site_updater.py` 比较。确认当前没有升级或恢复操作后，停止对应任务或用户服务，把已核对版本的脚本复制到原状态目录，保留配置、备份和数据库。重新启动任务或服务，再点「立即检查」，核对本次检查时间与两条线路的结果。

已有部署要启用 GitHub 线路检测或开始记录每次升级的完成时间，请在宿主机协调器空闲时停止它，将新版 `deploy/site_updater.py` 替换到原安装目录并重新启动协调器，保留原状态目录。网页代码和宿主机程序都更新后，控制台即可显示新记录。

## Android 安装包同步

面板按完整发布标识展示版本，例如当天第二次发布显示 `2026.12.27-2`。手机通过清单中的构建号判断更新。服务器同步时间与手机检查时间相互独立，手机只会看到本站已验证并发布的版本。

[首次配置](deployment.md#发布-android-安装包)后，宿主机在网站检查时单独获取 GitHub Releases 中的 Android 正式版。「自动升级」定时检查并同步，「仅提醒」只查看远端版本，「关闭定时检查」停用两者的每日检查。手动「立即检查」始终只查询版本。「同步 Android 安装包」只同步客户端，无需等待网站代码更新或重新启动容器。恢复锁定期间暂停同步。

安装包状态与网站升级结果分别显示。同步失败不阻止网站检查，网站没有新提交也不影响安装包发布。验证文件大小、摘要文件、GitHub 摘要、正式签名、包名、版本和调试标记后才切换。正式证书 SHA-256 固定为 `aab1c0fe1b1343890f511a1f2ac3ebb42930f94d4caa7a5e8874e8f9b288034e`。失败时保留原版，可在下一次检查或手动同步时重试。

状态目录的 `control/android/latest.json` 指向同目录下以 SHA-256 命名的 APK。旧版本文件保留在宿主机，只有当前版本能通过公开地址下载。升级脚本或备份时保留该目录。

## 升级和备份

宿主机只从 `https://github.com/xingchen7749/SolveTrail.git` 获取 `main`，核对当前提交是远端提交的祖先，按 SHA 在私有发布目录构建。Compose 文件变动转人工处理。Web 只可写控制目录的请求子目录，Worker 只读控制信号。Docker 由宿主机操作。

1. 在线复制数据库，在独立网络和 PostgreSQL 副本运行候选版本的迁移、管理员初始化，核对原有字段及业务行摘要。删除字段、改写既有记录、管理员身份冲突均会停止；新增表、字段和 Django 权限等元数据可以通过。
2. Worker 在任务之间确认排空，最多等 180 秒。超时释放排空信号，保留运行中的任务。切换阶段网页进入维护状态，然后停止 `web` 和 `worker`。最终数据库备份在另一临时实例中恢复并核对后，才迁移正式库。
3. 新版通过本机 HTTP 和数据库检查后，启动 Worker，确认进入循环后开放写入。失败则停写、验证最终备份、恢复旧版和数据库，再核对服务和本机入口。开发工作区独立于发布目录。排队任务、账号主键和凭据加密密钥沿用原部署。

最终备份在宿主机状态目录的 `backups/<编号>/`，包括 `database.dump`、`audit.json`、`backup.json`、`.env`、两份 Compose 源配置及解析后的 `compose.effective.json`。只有已完成最终备份验证的目录才有 `backup.json`。备份包含凭据，限制读取权限，定期离机保存；历史备份、日志和发布目录由维护者管理。在线演练与停写校验都需要额外磁盘空间。

## 停用与中断恢复

仅暂停定时触发可在网页选「关闭定时检查」。停用宿主机协调器前先确认升级已结束。Windows 停止并禁用 `SolveTrail Site Updater` 计划任务，Linux 执行 `systemctl --user disable --now solvetrail-updater.service`。保留当前覆盖文件，已部署网站可以独立运行。

如显示需要人工恢复，或维护中网页无法打开，先停止协调器，在宿主机查看 `control/status.json` 的 `phase`、`current`、`backup` 和私有日志。保留现场、旧镜像和原卷。在部署目录执行 `docker compose stop web worker` 停写，确认两个服务已停止且没有运行中的迁移容器。

若中断发生在排空或演练阶段，核对数据库尚未执行正式迁移后，可用原覆盖配置恢复应用。若状态记录显示升级已提交成功、仅在开放写入时中断，则核对并恢复已成功的版本。这两种情况直接执行下文第 3、4 步。若正式迁移已经开始且升级尚未提交成功，从第 1 步恢复。

1. 找到对应编号的最终备份，核对 `backup.json` 中的 SHA-256（PowerShell 使用 `Get-FileHash`，Linux 使用 `sha256sum`）、旧提交和镜像。在隔离 PostgreSQL 17 副本试恢复。保留当前库的额外快照。
2. 恢复同批次的 `.env`、`compose.yaml` 和 `compose.override.yaml`。确认 Compose 项目和数据库卷正确。恢复数据库期间，`web` 和 `worker` 须保持停止。将验证过的 dump 完整恢复到空的 `solvetrail` 数据库，使用 PostgreSQL 的 `pg_restore --exit-on-error --single-transaction`。回退迁移时需完整替换数据库，保留原数据库卷。
3. 执行 `docker compose up -d --no-build --no-deps web worker` 恢复应用。访问本机 Web 端口的 `/site-health/`，确认返回 `ready`。使用外部反向代理时，从配置的 HTTPS 域名验证登录。核对数据库、管理员身份、归档数、账号凭据和排队任务。
4. 完成核对后，若状态为待人工恢复，或中断留下了升级阶段、维护或排空标记，执行 `python <状态目录>/site_updater.py resume --home <状态目录>`。它会再次核对版本、卷、本机 HTTP、数据库和 Worker，解除维护并清除过期远端版本。仅在构建或演练时中断、状态正常且没有上述标记时，可直接重新启用协调器。重新启动计划任务或 systemd 服务后，手动检查一次。若核对失败，应保留维护状态和备份继续排查。

## 回归验证

`python -m unittest deploy.test_site_updater -v` 检查调度。设置 `RUN_SITE_UPDATE_DOCKER_TESTS=1` 后执行同一命令，测试会创建临时 Git 仓库、随机 Compose 项目、样例账号和独立数据库卷，实际构建、演练、切换和回退。两种宿主机使用同一测试入口。
