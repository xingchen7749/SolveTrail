package xyz.xingchen7749.solvetrail

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import java.io.ByteArrayOutputStream
import java.util.Date
import org.junit.Test
import xyz.xingchen7749.solvetrail.SitePolicy.Route

class SitePolicyTest {
    private val policy = SitePolicy("train.example.com")

    @Test fun onlyAnExplicitSameSiteTapChecksForUpdates() {
        val url = policy.home + "download/?check=1"
        assertTrue(policy.isUpdateCheck(url, true, true, false, "GET"))
        assertFalse(policy.isUpdateCheck(url, false, true, false, "GET"))
        assertFalse(policy.isUpdateCheck(url, true, false, false, "GET"))
        assertFalse(policy.isUpdateCheck(url, true, true, true, "GET"))
        assertFalse(policy.isUpdateCheck(url, true, true, false, "POST"))
        assertFalse(policy.isUpdateCheck(url.replace("train.", "other."), true, true, false, "GET"))
        assertFalse(policy.isUpdateCheck(url + "&url=other", true, true, false, "GET"))
        assertEquals("https://train.example.com/downloads/latest.json", policy.releaseUrl)
        assertEquals("https://train.example.com/downloads/SolveTrail.apk", policy.apkUrl)
    }

    @Test fun updateUsesBeijingDayAndVerifiesLengthAndDigest() {
        assertEquals("1970-01-01", AppRelease.today(Date(57599999)))
        assertEquals("1970-01-02", AppRelease.today(Date(57600000)))
        val release = AppRelease("2026.12.27", 4, 3,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "")
        val data = ByteArrayOutputStream()
        var percent = 0
        release.copyVerified("abc".byteInputStream(), data) { percent = it }
        assertEquals("abc", data.toString())
        assertEquals(100, percent)
        for (invalid in listOf("ab", "abd", "abcd")) {
            assertThrows(IllegalArgumentException::class.java) {
                release.copyVerified(invalid.byteInputStream(), ByteArrayOutputStream()) {}
            }
        }
        assertThrows(IllegalArgumentException::class.java) { release.copy(size = 0) }
        assertThrows(IllegalArgumentException::class.java) { release.copy(size = 134217729) }
        assertThrows(IllegalArgumentException::class.java) { release.copy(code = -1) }
        assertThrows(IllegalArgumentException::class.java) { release.copy(sha256 = "oops") }
    }

    @Test fun navigation() {
        assertEquals(Route.SITE, policy.route("https://TRAIN.example.com:443/records/?q=动态规划#main"))
        assertEquals(Route.BROWSER, policy.route("https://codeforces.com/contest/1"))
        assertEquals(Route.BROWSER, policy.route("https://train.example.com.other.example/"))
        for (url in listOf("http://train.example.com/", "https://train.example.com:8080/",
            "https://train.example.com@other.example", "https://other.example\\@train.example.com",
            "javascript:alert(1)", "file:///something", "content://example/data",
            "intent://example", "data:text/html,test", "//train.example.com/")) {
            assertEquals(url, Route.BLOCK, policy.route(url))
        }
    }

    @Test fun onlyDjangoSessionIsSaved() {
        val id = "1234567890abcdef".repeat(2)
        assertEquals(id, policy.session("csrftoken=sample; sessionid=$id; other=value"))
        assertNull(policy.session("othersessionid=$id"))
        assertNull(policy.session("sessionid=bad"))
        assertNull(policy.session("sessionid="))
        assertNull(policy.session(null))
    }
}
