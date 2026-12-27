package xyz.xingchen7749.solvetrail

import android.annotation.SuppressLint
import android.content.Intent
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.Color
import android.net.Uri
import android.net.http.SslError
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.view.MotionEvent
import android.view.View
import android.webkit.*
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.graphics.ColorUtils
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout
import xyz.xingchen7749.solvetrail.SitePolicy.Route

class MainActivity : ComponentActivity() {
    private val site = SitePolicy(BuildConfig.SITE_HOST)
    private val updates = AppUpdates(this, site)
    private lateinit var web: WebView
    private lateinit var session: SiteSession
    private lateinit var refresh: SwipeRefreshLayout
    private lateinit var progress: ProgressBar
    private lateinit var message: View
    private lateinit var retry: View
    private var failed = false
    private var exitUntil = 0L
    private var upload: ValueCallback<Array<Uri>>? = null
    private val images = arrayOf("image/jpeg", "image/png", "image/webp")
    private val picker = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val image = uri?.takeIf {
            it.scheme == "content" && runCatching { contentResolver.getType(it) in images }.getOrDefault(false)
        }
        upload?.onReceiveValue(image?.let { arrayOf(it) })
        upload = null
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        setContentView(R.layout.activity_main)
        ViewCompat.setOnApplyWindowInsetsListener(findViewById(R.id.root)) { view, insets ->
            val edges = insets.getInsets(WindowInsetsCompat.Type.systemBars() or
                WindowInsetsCompat.Type.displayCutout() or WindowInsetsCompat.Type.ime())
            view.setPadding(edges.left, edges.top, edges.right, edges.bottom)
            WindowInsetsCompat.CONSUMED
        }
        web = findViewById(R.id.web)
        useSystemTheme()
        refresh = findViewById(R.id.refresh)
        progress = findViewById(R.id.progress)
        message = findViewById(R.id.message)
        retry = findViewById(R.id.retry)
        session = SiteSession(this, site)
        refresh.setColorSchemeColors(Color.rgb(56, 102, 239))
        // Keep sideways chart and table gestures out of the pull-to-refresh handler.
        var startX = 0f
        var startY = 0f
        var horizontal = false
        refresh.setOnChildScrollUpCallback { _, _ -> horizontal || web.canScrollVertically(-1) }
        web.setOnTouchListener { _, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    startX = event.x
                    startY = event.y
                    horizontal = false
                }
                MotionEvent.ACTION_MOVE -> horizontal = kotlin.math.abs(event.x - startX) >
                    kotlin.math.abs(event.y - startY)
            }
            false
        }
        refresh.setOnRefreshListener {
            // A new GET avoids replaying a POST (including failed form validation).
            web.loadUrl(web.url?.takeIf { site.route(it) == Route.SITE } ?: site.home)
        }
        retry.setOnClickListener { openHome() }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() = back()
        })
        configureBrowser()
        refresh.visibility = View.INVISIBLE
        session.start { if (!isDestroyed && !isFinishing) openHome() }
    }

    private fun openHome() {
        failed = false
        retry.visibility = View.GONE
        findViewById<TextView>(R.id.title).text = "SolveTrail"
        findViewById<TextView>(R.id.detail).text = BuildConfig.SITE_HOST
        web.loadUrl(site.home)
    }

    override fun onResume() {
        super.onResume()
        updates.resume()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureBrowser() {
        WebView.setWebContentsDebuggingEnabled(false)
        web.settings.apply {
            userAgentString = "$userAgentString SolveTrailAndroid/${BuildConfig.VERSION_CODE}"
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            cacheMode = WebSettings.LOAD_NO_CACHE
        }
        web.isSaveEnabled = false
        if (Build.VERSION.SDK_INT >= 26) web.importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false)
        web.webViewClient = Navigation()
        web.webChromeClient = object : WebChromeClient() {
            override fun onProgressChanged(view: WebView, value: Int) {
                progress.progress = value
                progress.visibility = if (value < 100 && !failed) View.VISIBLE else View.GONE
            }

            override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>,
                                           params: FileChooserParams): Boolean {
                if (site.route(view.url.orEmpty()) != Route.SITE || upload != null) return false
                upload = callback
                runCatching { picker.launch(images) }.onFailure {
                    upload = null
                    callback.onReceiveValue(null)
                    toast("无法打开图片选择器")
                }
                return true
            }
        }
        web.setDownloadListener { url, _, _, _, _ -> external(Uri.parse(url)) }
    }

    private fun external(uri: Uri) {
        if (site.route(uri.toString()) == Route.BLOCK) return
        runCatching {
            startActivity(Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE))
        }.onFailure { toast("未找到可以打开链接的应用") }
    }

    private inner class Navigation : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            if (site.route(view.url.orEmpty()) == Route.SITE &&
                site.isUpdateCheck(request.url.toString(), request.isForMainFrame, request.hasGesture(),
                    request.isRedirect, request.method)) {
                updates.check(manual = true)
                return true
            }
            val route = site.route(request.url.toString())
            if (route == Route.SITE) return false
            if (route == Route.BROWSER && request.isForMainFrame && request.hasGesture() && !request.isRedirect &&
                request.method == "GET") external(request.url)
            return true
        }

        // shouldOverrideUrlLoading does not cover POST requests.
        override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
            if (site.route(request.url.toString()) == Route.SITE) return null
            return WebResourceResponse("text/plain", "UTF-8", 403, "Blocked", emptyMap(), null)
        }

        override fun onPageStarted(view: WebView, url: String, icon: Bitmap?) {
            exitUntil = 0
            upload?.onReceiveValue(null)
            upload = null
            if (site.route(url) != Route.SITE) {
                view.stopLoading()
                fail("已停止加载", "只能在应用内访问 " + BuildConfig.SITE_HOST)
            }
        }

        override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
            handler.cancel()
            if (error.url == view.url || error.url == site.home)
                fail("无法验证站点证书", "请检查设备时间和网站 HTTPS 配置。")
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (!request.isForMainFrame || failed) return
            if (error.errorCode == ERROR_FAILED_SSL_HANDSHAKE) {
                fail("安全连接失败", "请检查设备时间和网站 HTTPS 配置。")
            } else fail("无法连接 SolveTrail", "请检查网络连接，稍后再试。")
        }

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
            if (!request.isForMainFrame) return
            when (response.statusCode) {
                401 -> {
                    session.update(true)
                    web.clearHistory()
                    fail("登录已过期", "请重新登录。")
                }
                403 -> fail("无法访问此页面", "权限或登录状态已变化，请返回首页。")
                404 -> fail("页面不存在", "请返回首页重新选择。")
                in 500..599 -> fail("站点暂不可用", "服务器可能正在维护或升级，请稍后重试。")
            }
        }

        override fun onPageFinished(view: WebView, url: String) {
            if (failed || view.url != url || site.route(url) != Route.SITE) return
            refresh.isRefreshing = false
            refresh.visibility = View.VISIBLE
            message.visibility = View.GONE
            view.evaluateJavascript("document.body.classList.contains('signed-out')") { signedOut ->
                if (isDestroyed || view.url != url || failed) return@evaluateJavascript
                if (session.update(signedOut == "true")) {
                    view.clearHistory()
                    view.clearCache(true)
                    view.clearFormData()
                    WebStorage.getInstance().deleteAllData()
                }
                theme()
            }
        }
    }

    private fun theme() {
        web.evaluateJavascript("getComputedStyle(document.body).backgroundColor") { value ->
            val rgb = Regex("[0-9]+").findAll(value.orEmpty()).map { it.value.toInt() }.toList()
            if (isDestroyed || rgb.size != 3) return@evaluateJavascript
            if (!failed) systemBars(Color.rgb(rgb[0], rgb[1], rgb[2]))
        }
    }

    private fun systemBars(color: Int) {
        findViewById<View>(R.id.root).setBackgroundColor(color)
        val light = ColorUtils.calculateLuminance(color) > 0.4
        WindowCompat.getInsetsController(window, web).apply {
            isAppearanceLightStatusBars = light
            isAppearanceLightNavigationBars = light
        }
    }

    private fun useSystemTheme() {
        val night = resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK ==
            Configuration.UI_MODE_NIGHT_YES
        systemBars(if (night) Color.rgb(33, 33, 33) else Color.WHITE)
        findViewById<TextView>(R.id.title).setTextColor(if (night) Color.WHITE else Color.rgb(30, 32, 36))
        findViewById<TextView>(R.id.detail).setTextColor(if (night) Color.LTGRAY else Color.DKGRAY)
    }

    override fun onConfigurationChanged(config: Configuration) {
        super.onConfigurationChanged(config)
        if (failed) useSystemTheme() else web.post { if (!isDestroyed) theme() }
    }

    private fun fail(title: String, detail: String) {
        failed = true
        refresh.isRefreshing = false
        progress.visibility = View.GONE
        refresh.visibility = View.INVISIBLE
        useSystemTheme()
        findViewById<TextView>(R.id.title).text = title
        findViewById<TextView>(R.id.detail).text = detail
        retry.visibility = View.VISIBLE
        message.visibility = View.VISIBLE
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_SHORT).show()

    private fun back() {
        if (failed || refresh.visibility != View.VISIBLE) return finish()
        web.evaluateJavascript("""
            (() => {
              const dialog = document.querySelector('dialog[open]');
              if (dialog) { dialog.close(); return true; }
              if (document.body.classList.contains('drawer-open')) {
                document.getElementById('menu-close').click();
                return true;
              }
              return false;
            })()
        """.trimIndent()) { closed ->
            if (closed == "true" || isDestroyed) return@evaluateJavascript
            if (web.canGoBack()) web.goBack()
            else if (SystemClock.elapsedRealtime() < exitUntil) finish()
            else {
                exitUntil = SystemClock.elapsedRealtime() + 2000
                toast("再按一次返回退出 SolveTrail")
            }
        }
    }

    override fun onDestroy() {
        updates.close()
        upload?.onReceiveValue(null)
        refresh.removeView(web)
        web.destroy()
        super.onDestroy()
    }
}
