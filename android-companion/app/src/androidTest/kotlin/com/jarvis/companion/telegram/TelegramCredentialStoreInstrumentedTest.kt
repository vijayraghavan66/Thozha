package com.jarvis.companion.telegram

import android.content.Context
import android.content.ContextWrapper
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.util.Base64
import java.util.UUID

/** Exercises the production AndroidKeyStore AES-GCM implementation on-device. */
@RunWith(AndroidJUnit4::class)
class TelegramCredentialStoreInstrumentedTest {
    @Test
    fun legacyCredentialsMigrateToKeystoreCiphertextAndSurviveStoreRecreation() {
        val target = InstrumentationRegistry.getInstrumentation().targetContext
        val namespace = "telegram-credential-test-${UUID.randomUUID()}"
        val context = NamespacedPreferencesContext(target, namespace)
        val prefs = context.getSharedPreferences("jarvis_telegram_credentials", Context.MODE_PRIVATE)
        val apiHash = "0123456789abcdef0123456789abcdef"
        val databaseKey = ByteArray(32) { (it * 3).toByte() }
        prefs.edit()
            .putString("api_id", "12345")
            .putString("api_hash", apiHash)
            .putString("tdlib_db_key", Base64.getEncoder().withoutPadding().encodeToString(databaseKey))
            .commit()

        try {
            val firstStore = TelegramCredentialStore(context)
            assertEquals(apiHash, firstStore.load()?.apiHash)
            assertArrayEquals(databaseKey, firstStore.databaseKey())

            val stored = prefs.all
            assertFalse(stored.values.contains(apiHash))
            assertFalse(stored.values.contains(Base64.getEncoder().withoutPadding().encodeToString(databaseKey)))
            assertFalse(stored.containsKey("api_hash"))
            assertFalse(stored.containsKey("tdlib_db_key"))
            assertNotNull(stored["api_hash_ciphertext"])
            assertNotNull(stored["tdlib_db_key_ciphertext"])

            val restored = TelegramCredentialStore(context)
            assertEquals(apiHash, restored.load()?.apiHash)
            assertArrayEquals(databaseKey, restored.databaseKey())
            assertTrue(restored.clear())
            assertTrue(prefs.all.isEmpty())
        } finally {
            prefs.edit().clear().commit()
        }
    }

    private class NamespacedPreferencesContext(
        private val base: Context,
        private val namespace: String,
    ) : ContextWrapper(base) {
        override fun getApplicationContext(): Context = this
        override fun getSharedPreferences(name: String?, mode: Int) =
            base.getSharedPreferences("$namespace-$name", mode)
    }
}
