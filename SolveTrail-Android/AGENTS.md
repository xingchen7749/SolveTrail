# SolveTrail Android 协作约定

本目录仅维护 Android 应用。用 Kotlin 和系统 WebView 显示远端 HTTPS 站点，沿用 Flutter CLI 和 Gradle Wrapper 构建。构建过程不得读取网站源码、数据库、服务器配置或上级项目文件。站点行为与构建步骤见 [README.md](README.md)。

## 代码边界

- `android/app/src/main/kotlin/xyz/xingchen7749/solvetrail/` 下的 MainActivity 负责 WebView、系统栏、下拉刷新、返回、外链、选图与错误页。SitePolicy 校验 URL 和会话格式，SiteSession 处理 Android Keystore 加密、会话恢复及清理。
- AppUpdates 处理每日检查、下载校验和系统安装确认。更新只访问当前 HTTPS 站点的固定公开地址，不能使用网页传入的下载源。
- 保持 HTTPS 同域限制、证书错误拦截、退出清理和跨域会话隔离。不要记录密码、Cookie 或平台凭据。使用样例账号，禁止提交真实数据、签名文件和本机路径。
- 变更站点交互时核对网页的 signed-out、drawer-open、menu-close 与 dialog[open]。统计、同步、权限与表单校验仍由站点处理。
- 保持包名和既有签名兼容性。正式版本由工作流在临时检出中同步写入 pubspec.yaml 与 android/app/build.gradle.kts。保留两个文件中唯一的版本声明，按生成的构建号检查 APK 清单和证书。保留 Wrapper 脚本、JAR、校验值和 pubspec.lock，勿手改自动生成的 local.properties。

## 验收

按照 README 完成依赖安装、静态分析、Kotlin 单元测试、ARM64 Debug 构建和签名验证。修改策略时补充 SitePolicyTest。真机检查登录和冷启动恢复、失效和退出隔离、菜单与弹窗返回、横滑与下拉、外链、头像、断网和重试。使用样例站点复核只读成员、统计、记录筛选、赛程、补题和同步。没有设备时明确记录未测范围。

改动行为、版本、依赖或构建方式时同步更新 README。交付时区分自动测试和真机结果，说明 APK 路径及签名是否匹配。

正式发布遵循 [发布说明](README.md#正式发布)，Gradle 输出未签名的中间包，单独签名并核验证书和 APK 清单。
