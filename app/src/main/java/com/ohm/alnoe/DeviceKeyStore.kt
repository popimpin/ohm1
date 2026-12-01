package com.ohm.alnoe

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class PairedSession(
    val baseUrl: String,
    val deviceId: String,
    val deviceKey: String,
    val serverId: String,
    val tlsPin: String
)

object DeviceKeyStore {
    private const val PREFS = "ohm1_pair_prefs"
    private const val KEY_ALIAS = "ohm1_device_key_v1"
    private const val ANDROID_KEYSTORE = "AndroidKeyStore"
    private const val TRANSFORMATION = "AES/GCM/NoPadding"

    private const val FIELD_BASE_URL = "base_url"
    private const val FIELD_DEVICE_ID = "device_id"
    private const val FIELD_ENC_KEY = "enc_device_key"
    private const val FIELD_IV = "enc_iv"
    private const val FIELD_SERVER_ID = "server_id"
    private const val FIELD_TLS_PIN = "tls_pin"

    private fun getOrCreateSecretKey(): SecretKey {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val existing = ks.getKey(KEY_ALIAS, null) as? SecretKey
        if (existing != null) return existing

        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        gen.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return gen.generateKey()
    }

    fun save(context: Context, session: PairedSession) {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateSecretKey())
        val ct = cipher.doFinal(session.deviceKey.toByteArray(Charsets.UTF_8))
        val iv = cipher.iv

        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString(FIELD_BASE_URL, session.baseUrl.trimEnd('/'))
            .putString(FIELD_DEVICE_ID, session.deviceId)
            .putString(FIELD_SERVER_ID, session.serverId)
            .putString(FIELD_TLS_PIN, session.tlsPin)
            .putString(FIELD_ENC_KEY, Base64.encodeToString(ct, Base64.NO_WRAP))
            .putString(FIELD_IV, Base64.encodeToString(iv, Base64.NO_WRAP))
            .apply()
    }

    fun load(context: Context): PairedSession? {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val baseUrl = prefs.getString(FIELD_BASE_URL, null) ?: return null
        val deviceId = prefs.getString(FIELD_DEVICE_ID, null) ?: return null
        val encB64 = prefs.getString(FIELD_ENC_KEY, null) ?: return null
        val ivB64 = prefs.getString(FIELD_IV, null) ?: return null
        // A pairing saved before PC identity existed cannot be checked, so it is treated as unpaired (re-pair once).
        val serverId = prefs.getString(FIELD_SERVER_ID, null) ?: return null
        // Pre-sprint-15 pairings cannot authenticate the secure link and must be repeated once.
        val tlsPin = prefs.getString(FIELD_TLS_PIN, null)
            ?.takeIf { it.matches(Regex("[0-9a-fA-F]{64}")) } ?: return null

        return runCatching {
            val cipher = Cipher.getInstance(TRANSFORMATION)
            val spec = GCMParameterSpec(128, Base64.decode(ivB64, Base64.NO_WRAP))
            cipher.init(Cipher.DECRYPT_MODE, getOrCreateSecretKey(), spec)
            val plain = cipher.doFinal(Base64.decode(encB64, Base64.NO_WRAP))
            PairedSession(
                baseUrl = baseUrl,
                deviceId = deviceId,
                deviceKey = String(plain, Charsets.UTF_8),
                serverId = serverId,
                tlsPin = tlsPin
            )
        }.getOrNull()
    }

    fun clear(context: Context) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply()
    }
}
