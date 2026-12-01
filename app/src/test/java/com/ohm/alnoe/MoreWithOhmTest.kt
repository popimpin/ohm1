package com.ohm.alnoe

import org.junit.Assert.*
import org.junit.Test
import java.io.File

/** Sprint 26 acceptance (Claude's; the builder does not edit this file). Rules R1-R4, K1-K2. */
class MoreWithOhmTest {

    @Test
    fun eachMomentHasItsOwnLinkOnTheOwnersSite() {
        val urls = Moment.values().associateWith { MoreWithOhm.hintFor(it, emptySet(), emptySet())!!.url }
        assertEquals("https://agent-ohm.com/", urls[Moment.SECOND_PC])
        assertEquals("https://agent-ohm.com/design-space/", urls[Moment.VISUAL_FILES])
        assertEquals("https://agent-ohm.com/app/", urls[Moment.ALWAYS_ON])
    }

    @Test
    fun r2ShowsOnceAndDismissIsForever() {
        for (m in Moment.values()) {
            assertNotNull(MoreWithOhm.hintFor(m, emptySet(), emptySet()))
            assertNull("shown before -> not again", MoreWithOhm.hintFor(m, setOf(m), emptySet()))
            assertNull("dismissed -> never", MoreWithOhm.hintFor(m, emptySet(), setOf(m)))
        }
        // one moment shown does not silence another
        assertNotNull(MoreWithOhm.hintFor(Moment.VISUAL_FILES, setOf(Moment.SECOND_PC), setOf(Moment.ALWAYS_ON)))
    }

    @Test
    fun secondPcOnlyWhenADifferentPcIsScanned() {
        assertTrue(MoreWithOhm.isSecondPc("pc-a", "pc-b"))
        assertFalse("same PC re-paired", MoreWithOhm.isSecondPc("pc-a", "pc-a"))
        assertFalse("first pairing ever", MoreWithOhm.isSecondPc(null, "pc-a"))
        assertFalse("no current id", MoreWithOhm.isSecondPc("", "pc-a"))
    }

    @Test
    fun visualFilesByExtensionCaseInsensitive() {
        assertTrue(MoreWithOhm.touchesVisualFiles(listOf("src/app.py", "site/Index.HTML")))
        for (ext in listOf("htm", "css", "svg", "jsx", "tsx", "vue")) {
            assertTrue(ext, MoreWithOhm.touchesVisualFiles(listOf("x/file.$ext")))
        }
        assertFalse(MoreWithOhm.touchesVisualFiles(listOf("a.py", "b.kt", "README.md", "html_notes.txt")))
        assertFalse(MoreWithOhm.touchesVisualFiles(emptyList()))
    }

    @Test
    fun menuAlwaysListsAllThreeEvenIfDismissed() {
        assertEquals(Moment.values().toSet(), MoreWithOhm.menuRows().map { it.moment }.toSet())
    }

    @Test
    fun k2CopyIsPlainNoHypeNoNumbers() {
        for (h in MoreWithOhm.menuRows()) {
            val text = h.title + " " + h.body
            assertFalse("no '!' in ${h.moment}", text.contains("!"))
            assertFalse("no 'upgrade now' in ${h.moment}", text.lowercase().contains("upgrade now"))
            assertFalse("no numbers in ${h.moment}: $text", text.any { it.isDigit() })
            assertTrue("body <= 140 chars in ${h.moment}", h.body.length <= 140)
            assertTrue(h.title.isNotBlank() && h.body.isNotBlank())
        }
        val second = MoreWithOhm.hintFor(Moment.SECOND_PC, emptySet(), emptySet())!!.body.lowercase()
        assertTrue("SECOND_PC says the free app keeps working: $second",
            second.contains("keeps working") || second.contains("still works"))
    }

    @Test
    fun r3NoNetworkCodeInTheHintSource() {
        val src = File("src/main/java/com/ohm/alnoe/MoreWithOhm.kt").readText(Charsets.UTF_8)
        for (banned in listOf("OkHttp", "HttpURLConnection", "AlnoeClient", "URL(", "Socket", "java.net", "okhttp3")) {
            assertFalse("MoreWithOhm.kt must make no network call ($banned)", src.contains(banned))
        }
    }
}
