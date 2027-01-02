# SolveTrail

SolveTrail 是本机运行的个人算法训练网站。可同步多个在线判题站的提交，查看赛事日程，跟踪补题进度，并整理个人训练记录。

[Android 客户端](SolveTrail-Android/README.md) 位于 `SolveTrail-Android/`，通过系统 WebView 访问 HTTPS 站点。网站镜像不包含该目录，部署网站无需安装 Flutter 或 Android SDK。

登录或注册页右上角、登录后菜单底部的「获取 APP」均可打开下载入口。电脑可扫码，Android 手机可直接下载，公开页面为 `/download/`。按[安装包部署说明](docs/deployment.md#发布-android-安装包)配置一次后，宿主机按「管理员控制台 → 网站升级」的时段从 GitHub Releases 同步 Android 正式版。用户始终从本站下载。

Android 构建号 4 起每天首次打开或返回前台时检查本站版本，也可从「设置 → 个人账号 → 检查更新」手动检查。旧版用户须先从网站手动安装一次新版。详见[获取 APP](docs/usage.md#获取-app)。

## 从绑定账号开始

1. 在「设置 → 平台账号」绑定一个 OJ 账号，按填写指南补充需要的会话。后台会自动排队首次同步。
2. 在训练总览查看 Rating、热力图和平台分布。点选日期查看当日提交，或到「过题记录」搜索题名和题号。
3. 在赛事中心核验参赛记录，再到「补题 Tracker」查看赛内通过和赛后补题情况。

## 订阅公开比赛日程

Solve 等客户端可匿名请求 `GET /api/v1/contests/`，无需登录或携带 Cookie。默认返回上海今天至第 30 天（含首尾）的公开比赛，每场比赛的 `category` 字段按补题 Tracker 的规则标注赛事系列。可用 `?category=ABC,ARC` 同时订阅两个系列，也可叠加平台和状态筛选。启动本地服务后可试用以下命令。

```sh
curl "http://127.0.0.1:8000/api/v1/contests/?platform=codeforces,atcoder"
```

接口只读取 Worker 已存的快照。客户端按比赛 ID 更新日程，不能根据缺失推断取消。详见 [Solve 比赛日程 API](docs/solve-contests-api.md)。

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
