# 开发指南

首次运行按[本地启动](../README.md#本地启动)准备环境。使用独立的开发目录、样例账号和数据库。已有部署的升级、备份和恢复见[部署指南](deployment.md)。

## 修改网站

Compose 将源码复制进镜像。改动模板、Python 或静态文件后，在开发项目根目录重新构建并检查服务。

```powershell
docker compose up --build -d
docker compose ps
docker compose logs --tail 50 web worker
```

| 修改内容 | 从这里开始 | 建议优先运行的测试 |
| --- | --- | --- |
| 登录与用户管理 | `training/views/registration.py`、`training/views/admin_console.py` | `test_registration`、`test_user_admin`、`test_admin_console` |
| 训练总览与记录 | `training/views/records.py`、`training/services/activity.py` | `test_dashboard`、`test_records`、`test_ratings` |
| 平台绑定与同步 | `training/views/accounts.py`、`training/sync_adapters/`、`training/services/sync.py` | `test_accounts`、`test_platform_sync`、`test_sync_worker` |
| 赛事日程与补题 | `training/views/contest_center.py`、`training/contests/` | `test_contest_center`、`test_tracker` |
| 页面资源 | `training/templates/training/`、`training/static/training/` | `test_assets` 和对应业务测试 |

测试模块使用 `training.tests.` 前缀。只检查训练总览和过题记录时可以运行以下命令。

```powershell
docker compose exec web python manage.py test training.tests.test_dashboard training.tests.test_records
```

数据库结构变更要生成 Django 迁移并核对升级路径。修改接口时同步更新[接口清单](interfaces.md)。合并前按[测试与验收](testing.md)执行完整回归，尤其注意已排队任务、用户隔离、无 JavaScript 提交和安卓系统返回。

## Android

在 [SolveTrail-Android](../SolveTrail-Android/README.md) 目录内独立构建。网站镜像排除此目录。只改网页时无需重新打包 APK，涉及会话、返回或弹窗时仍需核对 WebView 行为。
