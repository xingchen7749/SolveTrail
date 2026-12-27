# SolveTrail Android

SolveTrail 以系统 WebView 打开 [SolveTrail](https://train.xingchen7749.xyz)，需要联网。Android 入口是 Kotlin 的 MainActivity。Flutter CLI 和 Gradle 负责编译与打包，Dart 入口仅供构建使用。可以单独检出或复制这个目录，构建时无需网站源码、Django、数据库或服务器配置。

| 项目 | 当前值 |
| --- | --- |
| 应用名 / 包名 | SolveTrail / `xyz.xingchen7749.solvetrail` |
| 本地开发默认版本 | `2026.12.27`，versionCode `4` |
| 最低 / 目标 API | 24 / 36 |
| 默认站点 | `https://train.xingchen7749.xyz` |

## 版本规则

安卓端按北京时间的发版日期命名，格式为 `年.月.日`，月、日不补零，例如 `2027.1.5`。同一天再次发版时保留日期，每次发版都将 `versionCode` 加一。重新构建同一版本时保持原值。

正式版本由[版本脚本](../.github/android_release.py)在 CI 临时目录中写入 [pubspec.yaml](pubspec.yaml) 和 [Gradle 配置](android/app/build.gradle.kts)，不会向分支提交版本改动。正式构建号记录在标签注释和 Release 说明里。查看已发布版本请以 APK 清单为准。

## 构建与测试

安装 Flutter 3.50.3（含 Dart 3.14.3）、Android SDK 36、Build Tools 36.0.0、NDK 28.2.13676358。使用 Android Studio 自带的 JBR，设置 `JAVA_HOME` 和 `ANDROID_HOME`，将 Flutter 的 bin 和 SDK 的 platform-tools 加入 PATH。项目使用 Gradle Wrapper 9.5.0。首次构建需要能获取 Pub、Gradle 和 Maven 依赖，缓存齐备后可用 `flutter pub get --offline`。

在包含 `pubspec.yaml` 的 Android 工程根目录用 PowerShell 执行。从网站根目录进入时先运行 `Set-Location SolveTrail-Android`。第一次先执行 Flutter 构建，让它写入本机 SDK 路径和版本信息。

```powershell
flutter pub get
flutter analyze --no-pub
flutter build apk --debug --target-platform android-arm64 --no-pub
Push-Location android
try {
    .\gradlew.bat :app:testDebugUnitTest -Ptarget-platform=android-arm64
} finally {
    Pop-Location
}
$apk = "build/app/outputs/flutter-apk/app-debug.apk"
$tools = Join-Path $env:ANDROID_HOME "build-tools/36.0.0"
& "$tools/apksigner.bat" verify --verbose --print-certs $apk
& "$tools/aapt.exe" dump badging $apk
```

Kotlin 测试覆盖站内链接、外链、非法协议和会话格式。构建目标为 ARM64，应用使用系统 WebView，打包时排除 Flutter 引擎、Dart 内核和字体资源。没有原生动态库的 APK 不会显示 `native-code` 行。核对应用名、包名、版本和签名证书的 SHA-256 后，再在已授权的 ARM64 测试机上安装。

```powershell
adb -d install -r $apk
adb -d shell am start -n xyz.xingchen7749.solvetrail/.MainActivity
```

调试包使用本机 Android 调试密钥。覆盖安装需要包名与签名一致、版本号不降低。换电脑时先妥善迁移原签名密钥，核对旧包证书。正式发布需单独配置发布签名。保留的 APK 放在根目录 `artifacts/`，该目录不进入 Git，也不受 `flutter clean` 影响。每次构建都会更新 `build/app/outputs/flutter-apk/app-debug.apk`，归档时使用不同文件名。

自建站点请在构建命令末尾追加 `--dart-define=SOLVETRAIL_HOST=train.example.com`。只填域名，确保手机能打开对应的 HTTPS 登录页。站点配置独立维护。

## 代码与站点交互

- [MainActivity.kt](android/app/src/main/kotlin/xyz/xingchen7749/solvetrail/MainActivity.kt) 负责 WebView、系统栏、下拉刷新、返回、外链、选图和错误页。[lib/main.dart](lib/main.dart) 是 Flutter 构建入口。
- [SitePolicy.kt](android/app/src/main/kotlin/xyz/xingchen7749/solvetrail/SitePolicy.kt) 校验网址和会话格式。[SiteSession.kt](android/app/src/main/kotlin/xyz/xingchen7749/solvetrail/SiteSession.kt) 使用 Android Keystore 中的密钥加密保存站点域名和 `sessionid`。应用不保存账号密码或平台凭据。退出或检测到登录失效时清除旧会话。
- 从 `GET /` 进入站点。登录、注册、头像上传、平台绑定、同步、进度查询和管理操作沿用网页的 Django 会话、CSRF、权限及重定向规则。更新检查复用公开下载接口。页面通过 `signed-out` 标识未登录状态，返回操作使用 `dialog[open]`、`drawer-open` 和 `menu-close`。
- 仅在应用内加载指定域名的 HTTPS 页面。用户点选第三方网页链接时交给系统打开。证书错误会中止连接，主页面遇到网络异常或 401、403、404、5xx 时提示重试。

## 检查更新

从构建号 4 开始，每个北京时间自然日首次打开或返回前台时自动检查一次。也可在「设置 → 个人账号 → 检查更新」随时检查。构建号 3 及以前的版本需先从[网站](https://train.xingchen7749.xyz/download/)手动安装一次新版。正式版可以覆盖安装同签名的旧正式版，调试版不能直接覆盖。

[AppUpdates.kt](android/app/src/main/kotlin/xyz/xingchen7749/solvetrail/AppUpdates.kt) 从当前 HTTPS 站点的 `/downloads/latest.json` 读取 `version_code`、`version`、`size`、`sha256` 和可选的 `notes`，不附带网页会话，不跟随重定向。仅当构建号更大时弹出更新提示。点击「稍后再说」可继续使用。自动检查失败时不弹窗，手动检查会提示结果。

点击「立即更新」后，Android 8 及以上可能要求在系统设置中允许 SolveTrail 安装应用。返回后从同站 `/downloads/SolveTrail.apk` 下载，进度窗口可取消。文件仅保存到应用缓存，最大 128 MiB。客户端核对大小、SHA-256、包名、版本、系统兼容性、非调试标记及与当前应用一致的签名，再通过 FileProvider 临时授权系统安装器读取 APK。安装由用户确认，不会静默安装。

手动入口依赖 WebView 的 `SolveTrailAndroid/<构建号>` 标识。只拦截用户在本站顶层页面点击的 `GET /download/?check=1`。网页不能指定下载源，普通浏览器不显示按钮。

## 真机验收

使用独立 HTTPS 样例站点和样例账号。检查登录后冷启动恢复、退出后历史隔离、只读成员、统计、过题筛选、赛程、补题和同步。手动核对以下操作。

1. 页面顶部下拉时重新 GET 当前网址，横向滑动图表不触发刷新。
2. 系统返回依次处理弹窗、侧栏和网页历史，首页两秒内再按一次退出。
3. 外链由系统打开，换头像可选择图片或取消。断网后恢复连接，点击重新加载回到首页。

4. 核对每日检查、同日手动检查、稍后再说、取消下载、安装权限返回、同签名覆盖安装、版本回退和签名异常拦截。断网时网页仍可重试，退出后会话保持隔离。

## 持续集成

仓库的 Android 检查在独立的 Linux 作业中运行静态分析、Debug 构建、Kotlin 单元测试和 APK 签名验证。CI 的临时调试密钥只用于验证构建。给已安装的客户端升级时，继续使用原有签名并核对证书。

## 仓库管理

提交 Kotlin 源码、资源、测试、Flutter 配置、`pubspec.lock`、`.metadata` 和完整 Gradle Wrapper。忽略本机 `android/local.properties`、签名密钥、凭据、缓存、构建输出和 APK。移动目录后在新根目录重新运行构建命令，勿复制其他机器的 SDK 路径。

## 正式发布

从 [GitHub Releases](https://github.com/xingchen7749/SolveTrail/releases) 下载对应的 APK 和同名 .sha256 文件。用 PowerShell 的 `Get-FileHash` 比对 SHA-256。正式证书 SHA-256 为 `aab1c0fe1b1343890f511a1f2ac3ebb42930f94d4caa7a5e8874e8f9b288034e`。从调试版切换时需要卸载，先确认能重新登录。正式版升级使用原证书，保留应用数据。

管理员在独立的 Android 发布工作区提交客户端改动后执行以下命令。

```powershell
git push origin android-release
```

[发布工作流](../.github/workflows/android-release.yml) 只监听 `android-release`。应用目录的 `android/`、`lib/`、`assets/`、`pubspec.yaml`、`pubspec.lock` 或 `.metadata` 变化才会触发。仅改网站、Markdown、工作流、Android 测试目录不会发版。测试完成再推送，提交标题会出现在公开的更新说明和手机弹窗中。工作流选取上次发版以来最多五条相关提交标题。

1. 按北京时间自动确定版本。首发构建号为 3，之后按历史构建号加一。同日第二版示例为 `android-2026.12.27-2`，文件为 `SolveTrail-2026.12.27-2.apk` 和同名 `.sha256`，版本名仍为 `2026.12.27`。
2. 依次执行静态分析、调试构建、Kotlin 测试和正式构建。在独立作业中校验 APK 清单、对齐、正式签名和证书。验证通过才创建带注释的标签并发布，标签指向本次推送的提交。无须手工更新版本或打标签。
3. 在 [Actions](https://github.com/xingchen7749/SolveTrail/actions) 查看结果。失败后排除原因再重跑全部作业。已发布的版本跳过，同一提交创建的未完成标签可复用。遇到历史冲突请核查标签和 Release，避免覆盖或删除已有标签。
4. 服务器沿用网站升级设置定时同步，也可从管理员控制台手动同步。核对下载摘要、证书并测试安装和启动。

发布分支只允许管理员推送。`android-production` 仅授权该分支，保留 ANDROID_KEYSTORE_BASE64、ANDROID_KEYSTORE_PASSWORD、ANDROID_KEY_ALIAS、ANDROID_KEY_PASSWORD 四项 Secrets 和 ANDROID_CERT_SHA256 变量。仓库写入者可以创建日期格式的 Android 标签，修改和删除仍限管理员。推送标签不会触发正式签名。仅发布作业使用内置令牌的仓库内容写权限。

### 本地复核

本地重建特定版本时，在独立临时副本里按对应标签注释同步版本字段，再运行以下命令。同日第二版给签名脚本加 `-Suffix -2`。构建环境不同可能导致文件摘要不同，分发以 Release 附件为准。

```powershell
flutter build apk --release --target-platform android-arm64 --no-pub
./sign-release.ps1
```

Gradle 生成未签名的中间包，禁止直接分发。Windows 脚本读取当前用户主目录下 .solvetrail/signing/solvetrail-release.p12 和由 ConvertFrom-SecureString 生成的 password.dpapi，使用 solvetrail 别名和同一库密码签名，校验证书、对齐和清单后归档至 artifacts/local/。密钥库和密码须分别备份，DPAPI 文件依赖原 Windows 账号。禁止提交密钥或输出密码。
