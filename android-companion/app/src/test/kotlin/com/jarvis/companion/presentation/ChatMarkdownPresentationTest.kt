package com.jarvis.companion.presentation

import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatMarkdownPresentationTest {
    @Test
    fun formatsHeadingsListsAndCommonInlineStyles() {
        val rendered = ChatMarkdownPresentation.render(
            "## Examples\n- **Minecraft**\n- *IntelliJ* and `Kotlin`\n1. First\n> Quoted",
        )

        assertEquals("Examples\n• Minecraft\n• IntelliJ and Kotlin\n1. First\n› Quoted", rendered.text)
        assertTrue(rendered.spanStyles.any { it.item.fontWeight == FontWeight.Bold })
        assertTrue(rendered.spanStyles.any { it.item.fontStyle == FontStyle.Italic })
        assertTrue(rendered.spanStyles.any { it.item.fontFamily == FontFamily.Monospace })
    }

    @Test
    fun preservesPlainTextAndUnclosedMarkdownMarkers(): Unit {
        val input = "A plain answer\nUnclosed **bold marker"
        assertEquals(input, ChatMarkdownPresentation.render(input).text)
    }
}
