package com.yangtaoer.autodev.admin;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import android.webkit.CookieManager;
import java.security.KeyStore;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Protects an app session if Android WebView drops its aged cookie. */
final class DeviceSession {
    private static final String ALIAS = "autodev.mobile-session";
    private static final String RECORD = "session";
    private static final String COOKIE = "autodev_session";
    private static final Pattern TOKEN = Pattern.compile("[A-Za-z0-9_-]{43}");
    private static final Pattern IN_COOKIE = Pattern.compile("(?:^|;\\s*)" + COOKIE + "=([A-Za-z0-9_-]{43})(?:$|;)");
    private final String workspace;
    private final SharedPreferences preferences;

    DeviceSession(Context context, String workspace) {
        this.workspace = workspace;
        this.preferences = context.getSharedPreferences(ALIAS, Context.MODE_PRIVATE);
    }

    private static SecretKey key() throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (store.containsAlias(ALIAS)) return (SecretKey) store.getKey(ALIAS, null);
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build());
        return generator.generateKey();
    }

    private String cookie() {
        String header = CookieManager.getInstance().getCookie(workspace);
        if (header == null) return null;
        Matcher match = IN_COOKIE.matcher(header);
        return match.find() ? match.group(1) : null;
    }

    private String load() throws Exception {
        String stored = preferences.getString(RECORD, null);
        if (stored == null) return null;
        String[] parts = stored.split(":", 2);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, key(), new GCMParameterSpec(128, Base64.decode(parts[0], Base64.NO_WRAP)));
        return new String(cipher.doFinal(Base64.decode(parts[1], Base64.NO_WRAP)), java.nio.charset.StandardCharsets.UTF_8);
    }

    void save() {
        String token = cookie();
        if (token == null) {
            preferences.edit().remove(RECORD).apply();
            return;
        }
        try {
            if (token.equals(load())) return;
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, key());
            byte[] ciphertext = cipher.doFinal(token.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            preferences.edit().putString(RECORD,
                    Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP) + ":" + Base64.encodeToString(ciphertext, Base64.NO_WRAP)).apply();
        } catch (Exception ignored) {
            // WebView's regular persistent cookie is still available.
        }
    }

    void restore(final Runnable ready) {
        if (cookie() != null) {
            ready.run();
            return;
        }
        try {
            String token = load();
            if (token != null && TOKEN.matcher(token).matches()) {
                CookieManager.getInstance().setCookie(workspace, COOKIE + "=" + token
                        + "; Path=/; Max-Age=34560000; Secure; HttpOnly; SameSite=Strict",
                        new android.webkit.ValueCallback<Boolean>() {
                            @Override public void onReceiveValue(Boolean ignored) { ready.run(); }
                        });
                return;
            }
        } catch (Exception ignored) {
            preferences.edit().remove(RECORD).apply();
        }
        ready.run();
    }
}
