package com.ohm.alnoe

/**
 * Sprint 32: which new messages buzz the phone. Pure, so it is unit tested; the watcher service only delivers.
 *
 * Buzz (urgent): a card that is waiting for you (never a routine auto row, never one already decided).
 * Buzz: an agent's question. Quiet notice: an agent finished its job. Never: your own messages, "is ready" chatter.
 */
data class PhoneAlert(val messageId: String, val title: String, val text: String, val urgent: Boolean)

object NotifyRules {
    fun alertsFor(newMessages: List<WorkspaceMessage>, agents: Map<String, AgentSpec>): List<PhoneAlert> {
        val out = mutableListOf<PhoneAlert>()
        for (m in newMessages) {
            if (m.agent == "person") continue
            val name = agents[m.agent]?.label ?: m.agent.replaceFirstChar { it.uppercase() }
            val card = m.card
            when {
                m.kind == "approval_card" && card != null -> {
                    if (card.auto || card.resolution != null) continue
                    val why = card.asksBecause.joinToString("; ").ifBlank { card.whyStopped }
                    out.add(PhoneAlert(m.id, "$name needs your yes", listOf(card.readableAction, why)
                        .filter { it.isNotBlank() }.joinToString(" - "), urgent = true))
                }
                m.kind == "ask" -> out.add(PhoneAlert(m.id, "$name has a question", m.text, urgent = true))
                m.kind == "status" && m.text.trim().endsWith("finished", ignoreCase = true) ->
                    out.add(PhoneAlert(m.id, "$name finished", "Open Ohm1 to see what it did.", urgent = false))
            }
        }
        return out
    }
}
