package com.jarvis.companion.telegram

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyStore
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Telegram API credentials entered on the phone. They are encrypted with a
 * per-install Android Keystore AES-GCM key. They are not shared with Mac
 * server profiles and are never read from the Mac Keychain or embedded in the
 * APK.
 */
class TelegramCredentialStore internal constructor(
    private val prefs: SharedPreferences,
    private val cipher: TelegramSecretCipher,
) {
    constructor(context: Context) : this(
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE),
        AndroidKeystoreTelegramSecretCipher(),
    )

    fun load(): ApiCredentials? {
        val id = prefs.getString(KEY_ID, null) ?: return null
        val hashBytes = readSecret(
            field = FIELD_API_HASH,
            encryptedIvKey = KEY_HASH_IV,
            encryptedValueKey = KEY_HASH_CIPHER,
            legacyKey = KEY_HASH,
        ) ?: return null
        val hash = hashBytes.toString(Charsets.UTF_8)
        return ApiCredentials.parse(id, hash)
    }

    /** Returns false for invalid values or a failed durable write. */
    fun save(rawId: String, rawHash: String): Boolean {
        val credentials = ApiCredentials.parse(rawId, rawHash) ?: return false
        val encrypted = cipher.encrypt(FIELD_API_HASH, credentials.apiHash.toByteArray(Charsets.UTF_8))
        // First persist the encrypted replacement without deleting the legacy
        // plaintext. Only remove plaintext after the encrypted copy is durable.
        if (!prefs.edit()
                .putString(KEY_ID, credentials.apiId.toString())
                .putString(KEY_HASH_IV, encode(encrypted.iv))
                .putString(KEY_HASH_CIPHER, encode(encrypted.ciphertext))
                .commit()
        ) return false

        val legacyHashRemains = prefs.contains(KEY_HASH)
        return !legacyHashRemains || prefs.edit().remove(KEY_HASH).commit()
    }

    /**
     * TDLib's database key is generated once and survives process/app restarts.
     * A newly generated key is never returned unless its encrypted record was
     * durably committed. Existing legacy plaintext is retained until its
     * encrypted replacement has committed successfully.
     */
    fun databaseKey(): ByteArray {
        val encryptedIv = prefs.getString(KEY_DB_IV, null)
        val encryptedValue = prefs.getString(KEY_DB_CIPHER, null)
        if (encryptedIv != null || encryptedValue != null) {
            if (encryptedIv == null || encryptedValue == null) {
                throw IllegalStateException("Telegram database key record is incomplete.")
            }
            val plaintext = try {
                cipher.decrypt(FIELD_DATABASE_KEY, decode(encryptedIv), decode(encryptedValue))
            } catch (_: Exception) {
                throw IllegalStateException("Telegram database key failed integrity validation.")
            }
            if (plaintext.size != DATABASE_KEY_BYTES) {
                throw IllegalStateException("Telegram database key has an invalid size.")
            }
            if (prefs.contains(KEY_DB) && !prefs.edit().remove(KEY_DB).commit()) {
                throw IllegalStateException("Legacy Telegram database key cleanup could not be saved.")
            }
            return plaintext
        }

        val legacy = prefs.getString(KEY_DB, null)
        if (legacy != null) {
            val plaintext = try {
                Base64.getDecoder().decode(legacy)
            } catch (_: IllegalArgumentException) {
                throw IllegalStateException("Legacy Telegram database key is malformed.")
            }
            if (plaintext.size != DATABASE_KEY_BYTES) {
                throw IllegalStateException("Legacy Telegram database key has an invalid size.")
            }
            val encrypted = cipher.encrypt(FIELD_DATABASE_KEY, plaintext)
            val committed = prefs.edit()
                .putString(KEY_DB_IV, encode(encrypted.iv))
                .putString(KEY_DB_CIPHER, encode(encrypted.ciphertext))
                .commit()
            if (!committed) {
                throw IllegalStateException("Telegram database key migration could not be saved; the original key was retained.")
            }
            if (!prefs.edit().remove(KEY_DB).commit()) {
                throw IllegalStateException("Legacy Telegram database key cleanup could not be saved.")
            }
            return plaintext
        }

        val fresh = ByteArray(DATABASE_KEY_BYTES).also { java.security.SecureRandom().nextBytes(it) }
        val encrypted = cipher.encrypt(FIELD_DATABASE_KEY, fresh)
        val committed = prefs.edit()
            .putString(KEY_DB_IV, encode(encrypted.iv))
            .putString(KEY_DB_CIPHER, encode(encrypted.ciphertext))
            .commit()
        if (!committed) {
            throw IllegalStateException("Telegram database key could not be stored; no key was returned.")
        }
        return fresh
    }

    /**
     * Migrates a legacy plaintext hash in two commits. The old value remains
     * present unless the encrypted replacement has first been written.
     */
    private fun readSecret(
        field: String,
        encryptedIvKey: String,
        encryptedValueKey: String,
        legacyKey: String,
    ): ByteArray? {
        val iv = prefs.getString(encryptedIvKey, null)
        val ciphertext = prefs.getString(encryptedValueKey, null)
        if (iv != null || ciphertext != null) {
            if (iv == null || ciphertext == null) {
                throw IllegalStateException("Telegram credential record is incomplete.")
            }
            val plaintext = try {
                cipher.decrypt(field, decode(iv), decode(ciphertext))
            } catch (_: Exception) {
                throw IllegalStateException("Telegram credential failed integrity validation.")
            }
            if (prefs.contains(legacyKey) && !prefs.edit().remove(legacyKey).commit()) {
                throw IllegalStateException("Legacy Telegram credential cleanup could not be saved.")
            }
            return plaintext
        }

        val legacy = prefs.getString(legacyKey, null) ?: return null
        val plaintext = legacy.toByteArray(Charsets.UTF_8)
        val encrypted = cipher.encrypt(field, plaintext)
        val committed = prefs.edit()
            .putString(encryptedIvKey, encode(encrypted.iv))
            .putString(encryptedValueKey, encode(encrypted.ciphertext))
            .commit()
        if (!committed) {
            throw IllegalStateException("Telegram credential migration could not be saved; the original was retained.")
        }
        if (!prefs.edit().remove(legacyKey).commit()) {
            throw IllegalStateException("Legacy Telegram credential cleanup could not be saved.")
        }
        return plaintext
    }

    /** Returns false if credentials could not be durably removed. */
    fun clear(): Boolean = prefs.edit()
        .remove(KEY_ID)
        .remove(KEY_HASH)
        .remove(KEY_HASH_IV)
        .remove(KEY_HASH_CIPHER)
        .remove(KEY_DB)
        .remove(KEY_DB_IV)
        .remove(KEY_DB_CIPHER)
        .commit()

    private fun encode(value: ByteArray): String = Base64.getEncoder().withoutPadding().encodeToString(value)
    private fun decode(value: String): ByteArray = Base64.getDecoder().decode(value)

    private companion object {
        const val PREFS = "jarvis_telegram_credentials"
        const val KEY_ID = "api_id"
        const val KEY_HASH = "api_hash"
        const val KEY_HASH_IV = "api_hash_iv"
        const val KEY_HASH_CIPHER = "api_hash_ciphertext"
        const val KEY_DB = "tdlib_db_key"
        const val KEY_DB_IV = "tdlib_db_key_iv"
        const val KEY_DB_CIPHER = "tdlib_db_key_ciphertext"
        const val FIELD_API_HASH = "telegram-api-hash-v1"
        const val FIELD_DATABASE_KEY = "telegram-tdlib-database-key-v1"
        const val DATABASE_KEY_BYTES = 32
    }
}

internal data class EncryptedTelegramSecret(val iv: ByteArray, val ciphertext: ByteArray)

/** Injectable only for focused tests; production always uses Android Keystore. */
internal interface TelegramSecretCipher {
    fun encrypt(field: String, plaintext: ByteArray): EncryptedTelegramSecret
    fun decrypt(field: String, iv: ByteArray, ciphertext: ByteArray): ByteArray
}

private class AndroidKeystoreTelegramSecretCipher : TelegramSecretCipher {
    override fun encrypt(field: String, plaintext: ByteArray): EncryptedTelegramSecret {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, key())
        cipher.updateAAD(aad(field))
        return EncryptedTelegramSecret(cipher.iv, cipher.doFinal(plaintext))
    }

    override fun decrypt(field: String, iv: ByteArray, ciphertext: ByteArray): ByteArray {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(TAG_BITS, iv))
        cipher.updateAAD(aad(field))
        return cipher.doFinal(ciphertext)
    }

    private fun key(): SecretKey {
        val keyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (keyStore.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setRandomizedEncryptionRequired(true)
                .build(),
        )
        return generator.generateKey()
    }

    private fun aad(field: String): ByteArray = "$AAD_PREFIX|$field".toByteArray(Charsets.UTF_8)

    private companion object {
        const val KEYSTORE = "AndroidKeyStore"
        const val KEY_ALIAS = "jarvis_telegram_credentials_aes_gcm_v1"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val TAG_BITS = 128
        const val AAD_PREFIX = "jarvis-telegram-secret"
    }
}
