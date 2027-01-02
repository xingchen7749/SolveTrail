package xyz.xingchen7749.solvetrail

import java.net.URI

internal class SitePolicy(private val host: String) {
    val home = "https://$host/"
    val releaseUrl = home + "downloads/latest.json"
    val apkUrl = home + "downloads/SolveTrail.apk"

    fun isUpdateCheck(url: String, mainFrame: Boolean, gesture: Boolean, redirect: Boolean, method: String) =
        url == home + "download/?check=1" && mainFrame && gesture && !redirect && method == "GET"

    enum class Route { SITE, BROWSER, BLOCK }

    fun route(url: String): Route {
        val uri = runCatching { URI(url) }.getOrNull() ?: return Route.BLOCK
        if (uri.host == null || uri.rawUserInfo != null || uri.port > 65535) return Route.BLOCK
        val secure = uri.scheme.equals("https", true)
        if (!secure && !uri.scheme.equals("http", true)) return Route.BLOCK
        if (!uri.host.equals(host, true)) return Route.BROWSER
        return if (secure && (uri.port == -1 || uri.port == 443)) Route.SITE else Route.BLOCK
    }

    fun session(cookies: String?): String? = cookies?.split(';')
        ?.map { it.trim() }?.firstOrNull { it.startsWith("sessionid=") }
        ?.substringAfter('=')?.takeIf { it.matches(Regex("[a-z0-9]{32}")) }
}
