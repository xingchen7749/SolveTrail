package xyz.xingchen7749.solvetrail

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import xyz.xingchen7749.solvetrail.SitePolicy.Route

class SitePolicyTest {
    private val policy = SitePolicy("train.example.com")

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
