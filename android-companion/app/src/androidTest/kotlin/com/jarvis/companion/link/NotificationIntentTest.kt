package com.jarvis.companion.link

import android.content.Context
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.*
import org.junit.Test

/** Real Android Intent tests. No activity launch, credentials, notifications, or server calls. */
class NotificationIntentTest {
    private val context: Context = ApplicationProvider.getApplicationContext()
    private val scope = NotificationPolicy.profileScope("supervisor", "https://fixture.invalid", "sha256:" + "a".repeat(64), "b".repeat(32))!!

    @Test fun explicitContentTargetSurvivesIntentCopyUsedForColdAndWarmDelivery() {
        val target = NotificationPolicy.target(scope, NotificationPolicy.APPROVAL, "c".repeat(32))!!
        val intent = LinkAlerts.openIntent(context, target)
        assertEquals("com.jarvis.companion.MainActivity", intent.component?.className)
        assertEquals(target, LinkAlerts.targetFromIntent(intent))
        assertEquals(target, LinkAlerts.targetFromIntent(Intent(intent)))
        assertTrue(intent.flags and Intent.FLAG_ACTIVITY_SINGLE_TOP != 0)
        assertTrue(intent.flags and Intent.FLAG_ACTIVITY_CLEAR_TOP != 0)
    }

    @Test fun differentProfilesOrRecordsNeverAliasOnlyByExtras() {
        val first = NotificationPolicy.target(scope, NotificationPolicy.TASK, "c".repeat(32))!!
        val second = NotificationPolicy.target(scope, NotificationPolicy.TASK, "d".repeat(32))!!
        assertFalse(LinkAlerts.openIntent(context, first).filterEquals(LinkAlerts.openIntent(context, second)))
    }

    @Test fun changedPayloadAndLegacyUnboundIntentAreRefused() {
        val target = NotificationPolicy.target(scope, NotificationPolicy.APPROVAL, "c".repeat(32))!!
        val altered = LinkAlerts.openIntent(context, target).putExtra(LinkAlerts.EXTRA_TARGET, target.encode().replace("c".repeat(32), "d".repeat(32)))
        assertNull(LinkAlerts.targetFromIntent(altered))
        assertNull(LinkAlerts.targetFromIntent(Intent("com.jarvis.link.OPEN_APPROVAL").putExtra(LinkAlerts.EXTRA_APPROVAL_ID, target.id)))
    }
}
