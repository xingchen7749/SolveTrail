package xyz.xingchen7749.solvetrail

import android.app.AlertDialog
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.widget.ProgressBar
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.FileProvider
import androidx.core.content.pm.PackageInfoCompat
import androidx.lifecycle.Lifecycle
import org.json.JSONObject
import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.net.URL
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.Executors
import javax.net.ssl.HttpsURLConnection

internal data class AppRelease(
    val version: String, val code: Long, val size: Long, val sha256: String, val notes: String
) {
    init {
        require(version.matches(Regex("[0-9]{4}\\.[0-9]{1,2}\\.[0-9]{1,2}")))
        require(code in 1..Int.MAX_VALUE.toLong() && size in 1..128L * 1024 * 1024)
        require(sha256.matches(Regex("[0-9a-f]{64}")))
    }

    fun copyVerified(input: InputStream, output: OutputStream, progress: (Int) -> Unit) {
        val digest = MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(32768)
        var total = 0L
        while (true) {
            val count = input.read(buffer)
            if (count == -1) break
            total += count
            require(total <= size)
            output.write(buffer, 0, count)
            digest.update(buffer, 0, count)
            progress((total * 100 / size).toInt())
        }
        require(total == size && digest.digest().joinToString("") { "%02x".format(it) } == sha256)
    }

    companion object {
        fun today(now: Date = Date()): String = SimpleDateFormat("yyyy-MM-dd", Locale.US).apply {
            timeZone = TimeZone.getTimeZone("Asia/Shanghai")
        }.format(now)

        fun parse(text: String): AppRelease = JSONObject(text).run {
            AppRelease(getString("version"), getLong("version_code"), getLong("size"),
                getString("sha256"), optString("notes", "").trim().take(1000))
        }
    }
}

/** Updates use fixed public HTTPS URLs and never read WebView cookies or session storage. */
internal class AppUpdates(private val activity: ComponentActivity, private val site: SitePolicy) {
    private val worker = Executors.newSingleThreadExecutor()
    private var dialog: AlertDialog? = null
    private var pending: (() -> Unit)? = null
    private var checking = false
    private var manualCheck = false
    private var waitingForPermission: AppRelease? = null
    @Volatile private var generation = 0
    private val permission = activity.registerForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        val release = waitingForPermission ?: return@registerForActivityResult
        waitingForPermission = null
        whenResumed {
            if (canInstall()) download(release)
            else toast("未允许安装应用，已取消更新")
        }
    }

    fun resume() {
        val action = pending
        pending = null
        if (action != null) action()
        else if (waitingForPermission == null && dialog == null) check(manual = false)
    }

    private fun whenResumed(action: () -> Unit) {
        if (activity.isFinishing || activity.isDestroyed) return
        if (activity.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) action()
        else pending = action
    }

    private fun toast(text: String) = Toast.makeText(activity, text, Toast.LENGTH_SHORT).show()

    private fun <T> read(url: String, block: (InputStream) -> T): T {
        val connection = URL(url).openConnection() as HttpsURLConnection
        try {
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 10000
            connection.readTimeout = 20000
            connection.useCaches = false
            connection.setRequestProperty("Accept-Encoding", "identity")
            require(connection.responseCode == 200)
            return connection.inputStream.use(block)
        } finally {
            connection.disconnect()
        }
    }

    fun check(manual: Boolean) {
        if (manual) {
            manualCheck = true
            toast("正在检查更新…")
        }
        if (checking) return
        val prefs = activity.getSharedPreferences("app_updates", 0)
        val today = AppRelease.today()
        if (!manual && prefs.getString(site.home, null) == today) return
        prefs.edit().putString(site.home, today).apply()
        checking = true
        val id = generation
        worker.execute {
            val release = runCatching {
                read(site.releaseUrl) { input ->
                    val text = StringBuilder()
                    val reader = input.bufferedReader()
                    val buffer = CharArray(2048)
                    while (true) {
                        val count = reader.read(buffer)
                        if (count < 0) break
                        require(text.length + count <= 16384)
                        text.append(buffer, 0, count)
                    }
                    AppRelease.parse(text.toString())
                }
            }.getOrNull()
            activity.runOnUiThread {
                if (id != generation) return@runOnUiThread
                whenResumed {
                    checking = false
                    val notify = manualCheck
                    manualCheck = false
                    when {
                        release == null -> if (notify) toast("暂时无法检查更新，请稍后重试")
                        release.code > BuildConfig.VERSION_CODE -> offer(release)
                        notify -> toast("当前已是最新版 ${BuildConfig.VERSION_NAME}（${BuildConfig.VERSION_CODE}）")
                    }
                }
            }
        }
    }

    private fun show(builder: AlertDialog.Builder): AlertDialog = builder.create().also { next ->
        dialog?.dismiss()
        dialog = next
        next.setOnDismissListener { if (dialog === next) dialog = null }
        next.show()
    }

    private fun offer(release: AppRelease) {
        val text = buildString {
            append("当前版本　${BuildConfig.VERSION_NAME}（${BuildConfig.VERSION_CODE}）\n")
            append("最新版本　${release.version}（${release.code}）\n")
            append("安装包　　${android.text.format.Formatter.formatFileSize(activity, release.size)}")
            if (release.notes.isNotEmpty()) append("\n\n更新说明\n${release.notes}")
        }
        show(AlertDialog.Builder(activity).setTitle("发现新版本").setMessage(text)
            .setNegativeButton("稍后再说", null)
            .setPositiveButton("立即更新") { _, _ ->
                if (canInstall()) download(release)
                else requestPermission(release)
            })
    }

    private fun canInstall() = Build.VERSION.SDK_INT < 26 || activity.packageManager.canRequestPackageInstalls()

    private fun requestPermission(release: AppRelease) {
        show(AlertDialog.Builder(activity).setTitle("允许安装更新")
            .setMessage("请在系统设置中允许 SolveTrail 安装应用。返回后将下载安装包，安装前还需你确认。")
            .setNegativeButton("取消", null).setPositiveButton("打开设置") { _, _ ->
                waitingForPermission = release
                runCatching {
                    permission.launch(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:${activity.packageName}")))
                }.onFailure {
                    waitingForPermission = null
                    toast("无法打开安装权限设置")
                }
            })
    }

    private fun download(release: AppRelease) {
        val id = ++generation
        val progress = ProgressBar(activity, null, android.R.attr.progressBarStyleHorizontal)
        val margin = (24 * activity.resources.displayMetrics.density).toInt()
        progress.setPadding(margin, margin, margin, margin)
        val window = show(AlertDialog.Builder(activity).setTitle("正在下载更新 · 0%")
            .setView(progress)
            .setNegativeButton("取消") { _, _ -> generation++ }.setOnCancelListener { generation++ })
        worker.execute {
            var file: File? = null
            val result = runCatching {
                val folder = File(activity.cacheDir, "updates")
                folder.mkdirs()
                val apk = File(folder, "SolveTrail-${release.code}.apk")
                file = apk
                var last = 0
                read(site.apkUrl) { input ->
                    apk.outputStream().use { output ->
                        release.copyVerified(input, output) { percent ->
                            check(generation == id)
                            if (last != percent) {
                                last = percent
                                activity.runOnUiThread {
                                    if (generation == id) {
                                        progress.progress = percent
                                        window.setTitle(if (percent == 100) "正在校验安装包…" else "正在下载更新 · $percent%")
                                    }
                                }
                            }
                        }
                    }
                }
                verifyPackage(apk, release)
                apk
            }
            if (result.isFailure || generation != id) file?.delete()
            activity.runOnUiThread {
                if (generation != id) return@runOnUiThread
                window.dismiss()
                whenResumed {
                    result.onSuccess { install(it) }.onFailure {
                        toast("下载或校验失败，未安装更新。请稍后重新检查")
                    }
                }
            }
        }
    }

    @Suppress("DEPRECATION")
    private fun verifyPackage(apk: File, release: AppRelease) {
        val pm = activity.packageManager
        val flags = if (Build.VERSION.SDK_INT >= 28) PackageManager.GET_SIGNING_CERTIFICATES
            else PackageManager.GET_SIGNATURES
        val installed = pm.getPackageInfo(activity.packageName, flags)
        val candidate = requireNotNull(pm.getPackageArchiveInfo(apk.absolutePath, flags))
        require(candidate.packageName == installed.packageName && candidate.versionName == release.version)
        require(PackageInfoCompat.getLongVersionCode(candidate) == release.code &&
            release.code > PackageInfoCompat.getLongVersionCode(installed))
        val app = requireNotNull(candidate.applicationInfo)
        require(app.flags and ApplicationInfo.FLAG_DEBUGGABLE == 0 && app.minSdkVersion <= Build.VERSION.SDK_INT)
        fun signers(info: PackageInfo) = if (Build.VERSION.SDK_INT >= 28)
            info.signingInfo?.apkContentsSigners?.toSet() else info.signatures?.toSet()
        val expected = signers(installed)
        require(!expected.isNullOrEmpty() && signers(candidate) == expected)
    }

    private fun install(file: File) {
        runCatching {
            val uri = FileProvider.getUriForFile(activity, "${activity.packageName}.updates", file)
            activity.startActivity(Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
        }.onFailure { toast("无法打开系统安装程序，请稍后重试") }
    }

    fun close() {
        generation++
        pending = null
        dialog?.dismiss()
        worker.shutdownNow()
    }
}
