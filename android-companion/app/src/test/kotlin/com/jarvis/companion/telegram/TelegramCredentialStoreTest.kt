package com.jarvis.companion.telegram

import android.content.SharedPreferences
import android.content.SharedPreferences.Editor
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.charset.StandardCharsets
import java.util.ArrayDeque
import java.util.Base64

class TelegramCredentialStoreTest {
    @Test
    fun savingCredentialsStoresOnlyEncryptedHashAndCanLoadItAgain() {
        val preferences = MemoryPreferences()
        val store = TelegramCredentialStore(preferences, TestSecretCipher())

        assertTrue(store.save("12345", "0123456789abcdef0123456789abcdef"))

        assertEquals("12345", preferences.getString("api_id", null))
        assertNull(preferences.getString("api_hash", null))
        assertTrue(preferences.contains("api_hash_iv"))
        assertTrue(preferences.contains("api_hash_ciphertext"))
        assertFalse(preferences.all.values.contains("0123456789abcdef0123456789abcdef"))
        assertEquals("0123456789abcdef0123456789abcdef", store.load()?.apiHash)
    }

    @Test
    fun legacyApiHashMigratesAndRemovesPlaintextOnlyAfterEncryptedCommit() {
        val preferences = MemoryPreferences(
            mapOf(
                "api_id" to "12345",
                "api_hash" to "0123456789abcdef0123456789abcdef",
            ),
        )
        val store = TelegramCredentialStore(preferences, TestSecretCipher())

        assertEquals("0123456789abcdef0123456789abcdef", store.load()?.apiHash)
        assertNull(preferences.getString("api_hash", null))
        assertTrue(preferences.contains("api_hash_ciphertext"))
    }

    @Test
    fun failedLegacyHashEncryptionCommitRetainsOriginalPlaintext() {
        val legacy = "0123456789abcdef0123456789abcdef"
        val preferences = MemoryPreferences(mapOf("api_id" to "12345", "api_hash" to legacy))
        preferences.commitResults.add(false)
        val store = TelegramCredentialStore(preferences, TestSecretCipher())

        val failure = runCatching { store.load() }.exceptionOrNull()

        assertTrue(failure is IllegalStateException)
        assertEquals(legacy, preferences.getString("api_hash", null))
        assertFalse(preferences.contains("api_hash_ciphertext"))
    }

    @Test
    fun failedLegacyHashCleanupKeepsBothCopyAndRetriesMigration() {
        val legacy = "0123456789abcdef0123456789abcdef"
        val preferences = MemoryPreferences(mapOf("api_id" to "12345", "api_hash" to legacy))
        preferences.commitResults.add(true)  // encrypted replacement
        preferences.commitResults.add(false) // legacy removal
        val store = TelegramCredentialStore(preferences, TestSecretCipher())

        assertTrue(runCatching { store.load() }.exceptionOrNull() is IllegalStateException)
        assertEquals(legacy, preferences.getString("api_hash", null))
        assertTrue(preferences.contains("api_hash_ciphertext"))
        assertEquals(legacy, store.load()?.apiHash)
        assertNull(preferences.getString("api_hash", null))
    }

    @Test
    fun legacyDatabaseKeyMigratesAndFailureDoesNotDiscardIt() {
        val legacyBytes = ByteArray(32) { (it + 1).toByte() }
        val legacy = Base64.getEncoder().withoutPadding().encodeToString(legacyBytes)
        val preferences = MemoryPreferences(mapOf("tdlib_db_key" to legacy))
        val store = TelegramCredentialStore(preferences, TestSecretCipher())

        preferences.commitResults.add(false)
        assertTrue(runCatching { store.databaseKey() }.exceptionOrNull() is IllegalStateException)
        assertEquals(legacy, preferences.getString("tdlib_db_key", null))
        assertFalse(preferences.contains("tdlib_db_key_ciphertext"))

        assertArrayEquals(legacyBytes, store.databaseKey())
        assertNull(preferences.getString("tdlib_db_key", null))
        assertTrue(preferences.contains("tdlib_db_key_ciphertext"))
    }

    @Test
    fun newDatabaseKeyIsNotReturnedUntilEncryptedRecordCommits() {
        val preferences = MemoryPreferences()
        preferences.commitResults.add(false)
        val store = TelegramCredentialStore(preferences, TestSecretCipher())

        assertTrue(runCatching { store.databaseKey() }.exceptionOrNull() is IllegalStateException)
        assertFalse(preferences.contains("tdlib_db_key"))
        assertFalse(preferences.contains("tdlib_db_key_ciphertext"))
    }

    @Test
    fun clearReportsCommitFailureAndRemovesLegacyAndEncryptedFieldsOnSuccess() {
        val preferences = MemoryPreferences(
            mapOf(
                "api_id" to "12345",
                "api_hash" to "0123456789abcdef0123456789abcdef",
                "api_hash_iv" to "iv",
                "api_hash_ciphertext" to "cipher",
                "tdlib_db_key" to "legacy",
                "tdlib_db_key_iv" to "db-iv",
                "tdlib_db_key_ciphertext" to "db-cipher",
            ),
        )
        val store = TelegramCredentialStore(preferences, TestSecretCipher())

        preferences.commitResults.add(false)
        assertFalse(store.clear())
        assertTrue(preferences.contains("api_hash"))
        assertTrue(preferences.contains("tdlib_db_key"))

        assertTrue(store.clear())
        assertTrue(preferences.all.isEmpty())
    }
}

private class TestSecretCipher : TelegramSecretCipher {
    override fun encrypt(field: String, plaintext: ByteArray): EncryptedTelegramSecret {
        val iv = "iv:$field".toByteArray(StandardCharsets.UTF_8)
        val prefix = "$field:".toByteArray(StandardCharsets.UTF_8)
        return EncryptedTelegramSecret(iv, prefix + Base64.getEncoder().encode(plaintext))
    }

    override fun decrypt(field: String, iv: ByteArray, ciphertext: ByteArray): ByteArray {
        require(String(iv, StandardCharsets.UTF_8) == "iv:$field")
        val prefix = "$field:".toByteArray(StandardCharsets.UTF_8)
        require(ciphertext.take(prefix.size).toByteArray().contentEquals(prefix))
        return Base64.getDecoder().decode(ciphertext.copyOfRange(prefix.size, ciphertext.size))
    }
}

private class MemoryPreferences(initial: Map<String, Any> = emptyMap()) : SharedPreferences {
    private val values = initial.toMutableMap()
    val commitResults = ArrayDeque<Boolean>()

    override fun getAll(): MutableMap<String, *> = values.toMutableMap()
    override fun getString(key: String?, defValue: String?): String? = values[key] as? String ?: defValue
    @Suppress("UNCHECKED_CAST")
    override fun getStringSet(key: String?, defValues: MutableSet<String>?): MutableSet<String>? =
        (values[key] as? Set<String>)?.toMutableSet() ?: defValues
    override fun getInt(key: String?, defValue: Int): Int = values[key] as? Int ?: defValue
    override fun getLong(key: String?, defValue: Long): Long = values[key] as? Long ?: defValue
    override fun getFloat(key: String?, defValue: Float): Float = values[key] as? Float ?: defValue
    override fun getBoolean(key: String?, defValue: Boolean): Boolean = values[key] as? Boolean ?: defValue
    override fun contains(key: String?): Boolean = values.containsKey(key)
    override fun edit(): Editor = MemoryEditor()
    override fun registerOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit
    override fun unregisterOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit

    private inner class MemoryEditor : Editor {
        private val updates = mutableMapOf<String, Any?>()
        private val removals = mutableSetOf<String>()
        private var clearAll = false

        override fun putString(key: String?, value: String?): Editor = set(key, value)
        override fun putStringSet(key: String?, values: MutableSet<String>?): Editor = set(key, values?.toMutableSet())
        override fun putInt(key: String?, value: Int): Editor = set(key, value)
        override fun putLong(key: String?, value: Long): Editor = set(key, value)
        override fun putFloat(key: String?, value: Float): Editor = set(key, value)
        override fun putBoolean(key: String?, value: Boolean): Editor = set(key, value)
        override fun remove(key: String?): Editor {
            if (key != null) removals += key
            return this
        }
        override fun clear(): Editor {
            clearAll = true
            return this
        }
        override fun commit(): Boolean {
            val success = if (commitResults.isEmpty()) true else commitResults.removeFirst()
            if (!success) return false
            if (clearAll) values.clear()
            removals.forEach(values::remove)
            updates.forEach { (key, value) -> if (value == null) values.remove(key) else values[key] = value }
            return true
        }
        override fun apply() { commit() }

        private fun set(key: String?, value: Any?): Editor {
            if (key != null) updates[key] = value
            return this
        }
    }
}
