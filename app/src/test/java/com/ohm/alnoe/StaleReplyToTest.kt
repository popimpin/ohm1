package com.ohm.alnoe

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class StaleReplyToTest {
    private fun msg(id: String, agent: String = "claude", kind: String = "say"): WorkspaceMessage =
        WorkspaceMessage(
            id = id,
            agent = agent,
            colour = "#FFFFFF",
            kind = kind,
            text = "hello"
        )

    @Test
    fun idPresentInMessagesIsKept() {
        val messages = listOf(msg("msg_001062"), msg("msg_001063"))
        assertEquals("msg_001062", WorkspaceEngine.liveSelectedMsgId("msg_001062", messages))
    }

    @Test
    fun idAbsentAfterStreamChangeReturnsNull() {
        val messages = listOf(msg("msg_002001"), msg("msg_002002"))
        assertNull(WorkspaceEngine.liveSelectedMsgId("msg_001062", messages))
    }

    @Test
    fun nullSelectedIdReturnsNull() {
        val messages = listOf(msg("msg_002001"))
        assertNull(WorkspaceEngine.liveSelectedMsgId(null, messages))
    }

    @Test
    fun emptyStreamReturnsNull() {
        assertNull(WorkspaceEngine.liveSelectedMsgId("msg_001062", emptyList()))
    }

    @Test
    fun replyToForPendingAskFromTargetWins() {
        val messages = listOf(
            msg("msg_001001", agent = "claude", kind = "say"),
            msg("msg_001002", agent = "claude", kind = "ask"),
            msg("msg_001003", agent = "agy", kind = "say")
        )
        assertEquals("msg_001002", WorkspaceEngine.replyToFor("claude", "msg_001001", messages))
    }

    @Test
    fun replyToForSelectedFromTargetIsKept() {
        val messages = listOf(
            msg("msg_001001", agent = "claude", kind = "say"),
            msg("msg_001002", agent = "agy", kind = "ask")
        )
        assertEquals("msg_001001", WorkspaceEngine.replyToFor("claude", "msg_001001", messages))
    }

    @Test
    fun replyToForSelectedFromAnotherAgentReturnsNull() {
        val messages = listOf(
            msg("msg_001001", agent = "claude", kind = "say"),
            msg("msg_001002", agent = "agy", kind = "say")
        )
        assertNull(WorkspaceEngine.replyToFor("agy", "msg_001001", messages))
    }

    @Test
    fun replyToForSelectedIdNotInStreamReturnsNull() {
        val messages = listOf(msg("msg_002001", agent = "agy", kind = "say"))
        assertNull(WorkspaceEngine.replyToFor("agy", "msg_001062", messages))
    }

    @Test
    fun replyToForNothingReturnsNull() {
        val messages = listOf(msg("msg_002001", agent = "agy", kind = "say"))
        assertNull(WorkspaceEngine.replyToFor("agy", null, messages))
    }
}
