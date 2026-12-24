package org.biflok.android.core.ui

import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mikepenz.markdown.m3.Markdown
import com.mikepenz.markdown.m3.markdownColor
import com.mikepenz.markdown.m3.markdownTypography
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors

@Composable
fun MarkdownText(
    markdown: String,
    modifier: Modifier = Modifier,
) {
    val biflokColors = LocalBiflokColors.current
    Markdown(
        content = markdown,
        colors =
            markdownColor(
                text = MaterialTheme.colorScheme.onSurface,
                codeBackground = biflokColors.sunken,
                inlineCodeBackground = biflokColors.raised,
                dividerColor = biflokColors.line,
                tableBackground = MaterialTheme.colorScheme.surface,
            ),
        typography =
            markdownTypography(
                h1 = MaterialTheme.typography.headlineMedium,
                h2 = MaterialTheme.typography.headlineSmall,
                h3 = MaterialTheme.typography.titleLarge,
                h4 = MaterialTheme.typography.titleMedium,
                h5 = MaterialTheme.typography.titleSmall,
                h6 = MaterialTheme.typography.titleSmall,
                text = MaterialTheme.typography.bodyLarge,
                paragraph = MaterialTheme.typography.bodyLarge,
                code = MaterialTheme.typography.bodyMedium.copy(fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace),
                quote = MaterialTheme.typography.bodyMedium,
                list = MaterialTheme.typography.bodyLarge,
                ordered = MaterialTheme.typography.bodyLarge,
                bullet = MaterialTheme.typography.bodyLarge,
            ),
        modifier = modifier,
    )
}

@Preview(showBackground = true)
@Composable
private fun MarkdownTextPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MarkdownText(
            markdown = "## Hive report\n\nThe bees are **busy** today.\n\n- One\n- Two",
            modifier = Modifier.padding(16.dp),
        )
    }
}
