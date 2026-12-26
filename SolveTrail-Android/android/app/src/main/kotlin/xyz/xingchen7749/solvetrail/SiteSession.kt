package xyz.xingchen7749.solvetrail

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.webkit.CookieManager
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Retain the previous APK's encrypted format across upgrades. */
internal class SiteSession(context: Context, private val site: SitePolicy) {
    private val cookies = CookieManager.getInstance()
    private var current: String? = null
    private val alias = "solvetrail.session"
    private val prefs = context.getSharedPreferences("session", Context.MODE_PRIVATE)

    // Keep the non-exportable key separate from the encrypted session cookie.
    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(alias, null) as? SecretKey)?.let { return it }
        val spec = KeyGenParameterSpec.Builder(
            alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
        ).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
         .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build()
        return KeyGenerator.getInstance("AES", "AndroidKeyStore").apply { init(spec) }.generateKey()
    }

    private fun save(value: String) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val bytes = cipher.iv + cipher.doFinal(value.toByteArray())
        check(prefs.edit().putString(alias, Base64.encodeToString(bytes, Base64.NO_WRAP)).commit())
    }

    private fun restore(): String? {
        val data = prefs.getString(alias, null) ?: return null
        val bytes = Base64.decode(data, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes, 0, 12))
        return String(cipher.doFinal(bytes, 12, bytes.size - 12), Charsets.UTF_8)
    }

    private fun install(id: String, done: () -> Unit) {
        // Replace the server's persistent cookie with a session-only one.
        cookies.setCookie(site.home, "sessionid=$id; Path=/; Secure; HttpOnly; SameSite=Lax") { done() }
    }

    fun start(done: () -> Unit) {
        val id = runCatching {
            val value = JSONObject(restore() ?: return@runCatching null)
            if (value.getString("host") == BuildConfig.SITE_HOST)
                site.session("sessionid=" + value.getString("id")) else null
        }.getOrNull()
        current = id
        if (id == null) prefs.edit().clear().apply()
        // Never resume another host's WebView cookies.
        cookies.removeAllCookies {
            if (id == null) done() else install(id, done)
        }
    }

    fun update(signedOut: Boolean): Boolean {
        val id = if (signedOut) null else site.session(cookies.getCookie(site.home))
        if (id == current) return false
        current = id
        prefs.edit().clear().apply()
        if (id == null) {
            cookies.setCookie(site.home, "sessionid=; Max-Age=0; Path=/; Secure; HttpOnly")
        } else {
            runCatching { save(JSONObject().put("host", BuildConfig.SITE_HOST).put("id", id).toString()) }
            install(id) {}
        }
        return true
    }
}
