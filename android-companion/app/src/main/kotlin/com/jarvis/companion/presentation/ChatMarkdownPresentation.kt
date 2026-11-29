package com.jarvis.companion.presentation

import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle

/** A small, safe formatter for the Markdown forms commonly returned in assistant answers. */
object ChatMarkdownPresentation {
    fun render(source: String): AnnotatedString = AnnotatedString.Builder().apply {
        source.lineSequence().forEachIndexed { index, line ->
            if (index > 0) append('\n')
            appendBlockLine(line)
        }
    }.toAnnotatedString()

    private fun AnnotatedString.Builder.appendBlockLine(rawLine: String) {
        val line = rawLine.trimStart()
        if (line.isBlank()) return

        val headingPrefix = line.takeWhile { it == '#' }.takeIf { it.length in 1..6 }
            ?.takeIf { line.getOrNull(it.length) == ' ' }
        val orderedPrefix = Regex("^(\\d{1,3})\\.\\s+").find(line)
        val unordered = line.startsWith("- ") || line.startsWith("* ") || line.startsWith("• ")
        val quote = line.startsWith("> ")

        when {
            headingPrefix != null -> withStyle(SpanStyle(fontWeight = FontWeight.Bold)) {
                appendInline(line.drop(headingPrefix.length).trimStart())
            }
            orderedPrefix != null -> {
                append(orderedPrefix.groupValues[1])
                append(". ")
                appendInline(line.drop(orderedPrefix.range.last + 1))
            }
            unordered -> {
                append("• ")
                appendInline(line.drop(2))
            }
            quote -> {
                append("› ")
                appendInline(line.drop(2))
            }
            else -> appendInline(rawLine)
        }
    }

    private fun AnnotatedString.Builder.appendInline(text: String) {
        var index = 0
        while (index < text.length) {
            val token = findToken(text, index)
            if (token == null) {
                append(text.substring(index))
                return
            }
            if (token.start > index) append(text.substring(index, token.start))
            withStyle(token.style) { append(token.content) }
            index = token.endExclusive
        }
    }

    private data class InlineToken(
        val start: Int,
        val endExclusive: Int,
        val content: String,
        val style: SpanStyle,
    )

    private fun findToken(text: String, from: Int): InlineToken? {
        var cursor = from
        while (cursor < text.length) {
            val marker = when {
                text.startsWith("**", cursor) -> "**"
                text[cursor] == '`' -> "`"
                text[cursor] == '*' || text[cursor] == '_' -> text[cursor].toString()
                else -> null
            }
            if (marker == null) {
                cursor++
                continue
            }
            val close = text.indexOf(marker, cursor + marker.length)
            if (close <= cursor + marker.length) {
                cursor += marker.length
                continue
            }
            // A single '*' inside a bold token is not the closing delimiter.
            if (marker == "*" && (text.getOrNull(cursor - 1) == '*' || text.getOrNull(close + 1) == '*')) {
                cursor++
                continue
            }
            val content = text.substring(cursor + marker.length, close)
            val style = when (marker) {
                "**" -> SpanStyle(fontWeight = FontWeight.Bold)
                "`" -> SpanStyle(fontFamily = FontFamily.Monospace)
                else -> SpanStyle(fontStyle = FontStyle.Italic)
            }
            return InlineToken(cursor, close + marker.length, content, style)
        }
        return null
    }
}
