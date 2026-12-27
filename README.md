# SolveTrail

SolveTrail 是本机运行的个人算法训练网站。可同步多个在线判题站的提交，查看赛事日程，跟踪补题进度，并整理个人训练记录。

[Android 客户端](SolveTrail-Android/README.md) 位于 `SolveTrail-Android/`，通过系统 WebView 访问 HTTPS 站点。网站镜像不包含该目录，部署网站无需安装 Flutter 或 Android SDK。

## 从绑定账号开始

1. 在「设置 → 平台账号」绑定一个 OJ 账号，按填写指南补充需要的会话。后台会自动排队首次同步。
2. 在训练总览查看 Rating、热力图和平台分布。点选日期查看当日提交，或到「过题记录」搜索题名和题号。
3. 在赛事中心核验参赛记录，再到「补题 Tracker」查看赛内通过和赛后补题情况。

## 本地启动

需要 Docker Desktop（Linux 容器）和 Docker Compose。已有部署请按[升级步骤](docs/deployment.md#已有部署升级)操作。首次使用时复制环境变量模板，为 `DJANGO_SECRET_KEY` 和 `POSTGRES_PASSWORD` 分别设置随机值。

```powershell
Copy-Item .env.example .env
```

可用 `python -c "import secrets; print(secrets.token_urlsafe(48))"` 生成随机值。编辑 `.env` 后启动服务。

```powershell
docker compose up --build -d
```

首次使用时打开[登录页](http://127.0.0.1:8000/login/)，点击「立即注册」，填写用户名和两次密码。注册成功后会自动登录并进入训练总览。已有账号可直接登录。

站点默认只监听本机端口。数据保存在 Compose 的 `training_data` 卷里。普通停机执行 `docker compose down`。

首次部署会初始化本地管理员。对外开放前请[修改默认密码](docs/administration.md#站内用户管理)。需要保存平台 Cookie 或 API 凭据时，另行配置 [`SOLVETRAIL_CREDENTIAL_KEY`](docs/platforms.md)，并与数据库一起妥善备份。

## 文档导航

| 目的 | 说明 |
| --- | --- |
| 使用网站 | [训练记录、赛事与个人设置](docs/usage.md) · [平台同步与凭据](docs/platforms.md) |
| 管理站点 | [用户、自动更新与访问统计](docs/administration.md) |
| 部署与维护 | [HTTPS、升级与备份](docs/deployment.md) · [宿主机升级与恢复](docs/site-updates.md) |
| 开发与排查 | [项目架构](docs/architecture.md) · [开发指南](docs/development.md) · [接口清单](docs/interfaces.md) |
| 测试 | [自动化检查和验收清单](docs/testing.md) · [Android 构建与真机测试](SolveTrail-Android/README.md) |

## 运行测试

服务运行后执行以下命令。Django 会创建独立的 PostgreSQL 测试数据库。

```powershell
docker compose exec web python manage.py test
```

Android 构建号 4 起支持每日检查和「设置 → 个人账号 → 检查更新」。老版本请先从[下载页](https://train.xingchen7749.xyz/download/)升级一次。Android 正式安装包见 [GitHub Releases](https://github.com/xingchen7749/SolveTrail/releases)，推送客户端代码到 `android-release` 后，GitHub Actions 自动计算版本、测试、签名、创建标签并发布。详见[独立发布说明](SolveTrail-Android/README.md#正式发布)。
