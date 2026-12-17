"""Wave 10: the native parts of the bot's own apps (Capacitor 7).

The bot never builds Android itself: these files go into the app repo and run on GitHub's build machine, after
`npx cap add android` and tools/apply_assets.py. Only the switches that are on (app.json "native") change anything,
so with every switch off an app builds exactly as before.

  plugins()            the npm packages of the switches that are on (official @capacitor/* plus one for biometrics)
  capacitor_plugins()  their part of capacitor.config.json (splash screen, push)
  APPLY_NATIVE         the script that patches AndroidManifest.xml, MainActivity, build.gradle, res/ and adds a small
                       plugin of our own (HubNative: keep awake, immersive, picture in picture, the audio service, bar colors)
  offline_page()       www/offline.html: retry on its own (apk_offline_autoretry) and try backup addresses (apk_server_fallback)
  apk_native_player    (2.35.0) the full player: a Capacitor plugin (HubPlayer) with Media3 ExoPlayer and the FFmpeg
                       decoder (AC3, E-AC3, DTS, TrueHD): audio tracks, MKV, embedded and outside subtitles, hardware or
                       software decoding, playing in the background, picture in picture, the same order of buttons as MX
"""
from __future__ import annotations

import json

CAP = "^7.0.0"
PLUGINS = {
    "apk_push_fcm": {"@capacitor/push-notifications": CAP},
    "apk_local_notifs": {"@capacitor/local-notifications": CAP},
    "apk_native_splash": {"@capacitor/splash-screen": CAP},
    "splash_branding": {"@capacitor/splash-screen": CAP},
    "apk_native_share": {"@capacitor/share": CAP},
    "apk_clipboard_hint": {"@capacitor/clipboard": CAP},
    "apk_network_aware": {"@capacitor/network": CAP},
    "apk_biometric": {"@aparajita/capacitor-biometric-auth": "^9.0.0"},
}
OWN_PLUGIN = {"apk_keep_awake", "apk_immersive", "apk_pip_video", "apk_bg_audio", "apk_statusbar_theme", "share_target",
              "apk_native_player"}
MEDIA3 = "1.9.0"                           # the FFmpeg decoder below is built for this Media3 version
FFMPEG_DECODER = "org.jellyfin.media3:media3-ffmpeg-decoder:1.9.0+1"     # (GPL-3.0, prebuilt by the Jellyfin project)


def plugins(native: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in native or []:
        out.update(PLUGINS.get(k, {}))
    return out


def capacitor_plugins(app: dict) -> dict:
    nat = set(app.get("native") or [])
    out = {}
    if "apk_native_splash" in nat or "splash_branding" in nat:
        out["SplashScreen"] = {"launchShowDuration": 6000, "launchAutoHide": True, "backgroundColor": app.get("color") or "#0D0F14",
                               "androidScaleType": "CENTER_CROP", "showSpinner": False, "splashFullScreen": False}
    if "apk_push_fcm" in nat:
        out["PushNotifications"] = {"presentationOptions": ["badge", "sound", "alert"]}
    return out


def offline_page(app: dict, base: str) -> str:
    """www/offline.html with the wave 10 behaviour switched in (the plain page when both are off)."""
    nat = set(app.get("native") or [])
    urls = [app.get("url", "")] + [u + "/" + app["url"].split("/", 3)[3] if app.get("url", "").count("/") >= 3 else u
                                    for u in app.get("fallbacks") or []]
    script = ""
    if "apk_offline_autoretry" in nat or "apk_server_fallback" in nat:
        script = ("<script>\n(function(){\n"
                  f"var URLS={json.dumps([u for u in urls if u]).replace('</', '<' + chr(92) + '/')};\n"
                  f"var FALLBACK={'true' if 'apk_server_fallback' in nat else 'false'};\n"
                  "var busy=false;\n"
                  "function ping(u,ms){return new Promise(function(ok){var done=false,t=setTimeout(function(){if(!done){done=true;ok(false);}},ms);"
                  "fetch(u,{method:'HEAD',mode:'no-cors',cache:'no-store'}).then(function(){if(!done){done=true;clearTimeout(t);ok(true);}})"
                  ".catch(function(){if(!done){done=true;clearTimeout(t);ok(false);}});});}\n"
                  "function go(){if(busy)return;busy=true;var list=FALLBACK?URLS:URLS.slice(0,1),i=0;"
                  "(function next(){if(i>=list.length){busy=false;return;}var u=list[i++];ping(u,4000).then(function(ok){"
                  "if(ok){location.replace(u);}else{next();}});})();}\n"
                  "window.addEventListener('online',go);\n"
                  + ("setInterval(go,5000);\n" if "apk_offline_autoretry" in nat else "")
                  + "setTimeout(go,1500);\n})();\n</script>\n")
        base = base.replace('<button onclick="location.replace(', '<p id="auto" style="font-size:14px">מנסה להתחבר שוב לבד…</p>\n<button onclick="location.replace(')
    return base.replace("</body></html>", script + "</body></html>")


APPLY_NATIVE = r'''#!/usr/bin/env python3
"""Runs on GitHub's build machine (after `npx cap add android` and apply_assets.py): the wave 10 switches that are on.
Every step is idempotent and only touches what its switch needs."""
import base64
import glob
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = json.load(open(os.path.join(ROOT, "app.json"), encoding="utf-8"))
NAT = set(APP.get("native") or [])
AND = os.path.join(ROOT, "android", "app")
MAIN = os.path.join(AND, "src", "main")
MANIFEST = os.path.join(MAIN, "AndroidManifest.xml")
PKG = APP["package"]
JAVA = os.path.join(MAIN, "java", *PKG.split("."))
OWN = {"apk_keep_awake", "apk_immersive", "apk_pip_video", "apk_bg_audio", "apk_statusbar_theme", "share_target",
       "apk_native_player"}
MEDIA3 = "__MEDIA3__"
FFMPEG_DECODER = "__FFMPEG__"


def read(p):
    return open(p, encoding="utf-8").read()


def write(p, text):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def permission(m, name):
    if 'android:name="%s"' % name in m:
        return m
    return m.replace("</manifest>", '    <uses-permission android:name="%s" />\n</manifest>' % name)


def into_activity(m, text):
    """Inside MainActivity: after its launcher intent-filter, or before its end tag."""
    new, n = re.subn(r"(<category android:name=\"android.intent.category.LAUNCHER\"\s*/>\s*</intent-filter>[ \t]*\n?)",
                     lambda x: x.group(1).rstrip(" \t\n") + "\n" + text, m, count=1)
    if n:
        return new
    i = m.find('android:name=".MainActivity"')
    j = m.find("</activity>", i) if i >= 0 else -1
    if j < 0:
        print("native: MainActivity not found in the manifest, skipped")
        return m
    k = m.rfind("\n", 0, j) + 1
    return m[:k] + text + m[k:]


def patch_manifest():
    m = read(MANIFEST)
    if "apk_bg_audio" in NAT:
        for p in ("android.permission.FOREGROUND_SERVICE", "android.permission.FOREGROUND_SERVICE_MEDIA_PLAYBACK",
                  "android.permission.POST_NOTIFICATIONS", "android.permission.WAKE_LOCK"):
            m = permission(m, p)
        if "HubAudioService" not in m:
            m = m.replace("</application>", '        <service android:name=".HubAudioService" android:exported="false"'
                                            ' android:foregroundServiceType="mediaPlayback" />\n    </application>')
    if "apk_local_notifs" in NAT or "apk_push_fcm" in NAT:
        m = permission(m, "android.permission.POST_NOTIFICATIONS")
    if "apk_pip_video" in NAT and "supportsPictureInPicture" not in m:
        m = m.replace('android:name=".MainActivity"', 'android:name=".MainActivity"\n            android:supportsPictureInPicture="true"'
                                                      '\n            android:resizeableActivity="true"', 1)
    if "apk_deep_links" in NAT and APP.get("public_host") and "autoVerify" not in m:
        host = APP["public_host"]
        paths = "".join('                <data android:pathPrefix="%s" />\n' % p for p in ("/movies.html", "/music.html", "/index.html"))
        filt = ('            <intent-filter android:autoVerify="true">\n'
                '                <action android:name="android.intent.action.VIEW" />\n'
                '                <category android:name="android.intent.category.DEFAULT" />\n'
                '                <category android:name="android.intent.category.BROWSABLE" />\n'
                '                <data android:scheme="https" android:host="%s" />\n%s'
                '            </intent-filter>\n' % (host, paths))
        m = into_activity(m, filt)
    if "share_target" in NAT and "android.intent.action.SEND" not in m:
        filt = ('            <intent-filter>\n'
                '                <action android:name="android.intent.action.SEND" />\n'
                '                <category android:name="android.intent.category.DEFAULT" />\n'
                '                <data android:mimeType="text/plain" />\n'
                '            </intent-filter>\n')
        m = into_activity(m, filt)
    if "shortcuts_home_screen" in NAT and APP.get("public_host") and "android.app.shortcuts" not in m:
        m = into_activity(m, '            <meta-data android:name="android.app.shortcuts" android:resource="@xml/hub_shortcuts" />\n')
        shortcuts()
    if "apk_native_player" in NAT and "HubPlayerActivity" not in m:
        m = m.replace("</application>", '        <activity android:name=".HubPlayerActivity" android:exported="false"\n'
                                        '            android:theme="@style/AppTheme.NoActionBar"\n'
                                        '            android:supportsPictureInPicture="true" android:resizeableActivity="true"\n'
                                        '            android:configChanges="orientation|screenSize|screenLayout|smallestScreenSize|keyboardHidden|uiMode" />\n'
                                        '    </application>')
    if "apk_per_app_locale" in NAT and "localeConfig" not in m:
        m = m.replace("<application", '<application\n        android:localeConfig="@xml/locales_config"', 1)
        write(os.path.join(MAIN, "res", "xml", "locales_config.xml"),
              '<?xml version="1.0" encoding="utf-8"?>\n<locale-config xmlns:android="http://schemas.android.com/apk/res/android">\n'
              '    <locale android:name="he" />\n    <locale android:name="en" />\n</locale-config>\n')
    write(MANIFEST, m)


SHORTCUTS = (("movies", "/movies.html?app=1", "סרטים", "חיפוש סרטים וסדרות"), ("music", "/music.html?app=1", "מוזיקה", "השירים שלי"))


def shortcuts():
    """shortcuts_home_screen: a long press on the icon -> straight to movies or music."""
    host = APP["public_host"]
    items, strings = "", ""
    for key, path, short, long_ in SHORTCUTS:
        items += ('    <shortcut android:shortcutId="%s" android:enabled="true" android:icon="@mipmap/ic_launcher"\n'
                  '        android:shortcutShortLabel="@string/hub_sc_%s" android:shortcutLongLabel="@string/hub_sc_%s_long">\n'
                  '        <intent android:action="android.intent.action.VIEW" android:targetPackage="%s"\n'
                  '            android:targetClass="%s.MainActivity" android:data="https://%s%s" />\n'
                  '    </shortcut>\n' % (key, key, key, PKG, PKG, host, path.replace("&", "&amp;")))
        strings += '    <string name="hub_sc_%s">%s</string>\n    <string name="hub_sc_%s_long">%s</string>\n' % (key, short, key, long_)
    write(os.path.join(MAIN, "res", "xml", "hub_shortcuts.xml"),
          '<?xml version="1.0" encoding="utf-8"?>\n<shortcuts xmlns:android="http://schemas.android.com/apk/res/android">\n' + items + '</shortcuts>\n')
    write(os.path.join(MAIN, "res", "values", "hub_shortcuts.xml"), '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n' + strings + '</resources>\n')


PLUGIN = """package __PKG__;

import android.app.Activity;
import android.app.PictureInPictureParams;
import android.content.Intent;
import android.graphics.Color;
import android.os.Build;
import android.util.Rational;
import android.view.Window;
import android.view.WindowManager;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

/** The bot's own small plugin (wave 10): keep awake, immersive, picture in picture, the audio service, bar colors. */
@CapacitorPlugin(name = "HubNative")
public class HubNativePlugin extends Plugin {
    static volatile boolean autoPip = false;
    static volatile String pendingShare = null;

    @PluginMethod
    public void takeShare(PluginCall call) {
        JSObject r = new JSObject();
        r.put("text", pendingShare == null ? "" : pendingShare);
        pendingShare = null;
        call.resolve(r);
    }

    private boolean flag(PluginCall call) {
        Boolean b = call.getBoolean("on", false);
        return b != null && b;
    }

    @PluginMethod
    public void keepAwake(final PluginCall call) {
        final boolean on = flag(call);
        final Activity a = getActivity();
        a.runOnUiThread(new Runnable() {
            public void run() {
                if (on) a.getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                else a.getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                call.resolve();
            }
        });
    }

    @PluginMethod
    public void immersive(final PluginCall call) {
        final boolean on = flag(call);
        final Activity a = getActivity();
        a.runOnUiThread(new Runnable() {
            public void run() {
                Window w = a.getWindow();
                WindowInsetsControllerCompat c = WindowCompat.getInsetsController(w, w.getDecorView());
                if (on) {
                    c.setSystemBarsBehavior(WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                    c.hide(WindowInsetsCompat.Type.systemBars());
                } else {
                    c.show(WindowInsetsCompat.Type.systemBars());
                }
                call.resolve();
            }
        });
    }

    @PluginMethod
    public void bars(final PluginCall call) {
        final String color = call.getString("color", "#0D0F14");
        final Boolean lightBox = call.getBoolean("light", false);
        final boolean light = lightBox != null && lightBox;
        final Activity a = getActivity();
        a.runOnUiThread(new Runnable() {
            public void run() {
                try {
                    Window w = a.getWindow();
                    int c = Color.parseColor(color);
                    w.setStatusBarColor(c);
                    w.setNavigationBarColor(c);
                    WindowInsetsControllerCompat ic = WindowCompat.getInsetsController(w, w.getDecorView());
                    ic.setAppearanceLightStatusBars(light);
                    ic.setAppearanceLightNavigationBars(light);
                    call.resolve();
                } catch (Exception e) {
                    call.reject(e.getMessage());
                }
            }
        });
    }

    @PluginMethod
    public void pip(final PluginCall call) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            call.reject("Picture in picture needs Android 8");
            return;
        }
        final Activity a = getActivity();
        a.runOnUiThread(new Runnable() {
            public void run() {
                try {
                    a.enterPictureInPictureMode(new PictureInPictureParams.Builder().setAspectRatio(new Rational(16, 9)).build());
                    call.resolve();
                } catch (Exception e) {
                    call.reject(e.getMessage());
                }
            }
        });
    }

    @PluginMethod
    public void autoPip(PluginCall call) {
        autoPip = flag(call);
        call.resolve();
    }

    @PluginMethod
    public void audioService(PluginCall call) {
        Intent i = new Intent(getContext(), HubAudioService.class);
        i.putExtra("title", call.getString("title", ""));
        i.putExtra("text", call.getString("text", ""));
        try {
            if (flag(call)) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) getContext().startForegroundService(i);
                else getContext().startService(i);
            } else {
                getContext().stopService(i);
            }
            call.resolve();
        } catch (Exception e) {
            call.reject(e.getMessage());
        }
    }
}
"""

SERVICE = """package __PKG__;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import androidx.core.app.NotificationCompat;

/** apk_bg_audio: a foreground service of type mediaPlayback, so the music goes on with the screen off. */
public class HubAudioService extends Service {
    static final String CHANNEL = "hub_audio";

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Player", NotificationManager.IMPORTANCE_LOW));
        }
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pi = PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        String title = intent == null ? null : intent.getStringExtra("title");
        String text = intent == null ? null : intent.getStringExtra("text");
        Notification n = new NotificationCompat.Builder(this, CHANNEL)
                .setContentTitle(title == null || title.isEmpty() ? "Playing" : title)
                .setContentText(text == null ? "" : text)
                .setSmallIcon(getApplicationInfo().icon)
                .setContentIntent(pi)
                .setOngoing(true)
                .setSilent(true)
                .build();
        if (Build.VERSION.SDK_INT >= 29) startForeground(7, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
        else startForeground(7, n);
        return START_NOT_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
"""

ACTIVITY = """package __PKG__;

import android.app.PictureInPictureParams;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.util.Rational;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(HubNativePlugin.class);
        __REGISTER__
        super.onCreate(savedInstanceState);
        shared(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        shared(intent);
    }

    /** share_target: text shared to the app waits for the page (takeShare), and a page that is open gets it now. */
    private void shared(Intent i) {
        if (i == null || !Intent.ACTION_SEND.equals(i.getAction())) return;
        String t = i.getStringExtra(Intent.EXTRA_TEXT);
        if (t == null || t.trim().isEmpty()) return;
        HubNativePlugin.pendingShare = t.length() > 2000 ? t.substring(0, 2000) : t;
        try {
            final String js = "window.dispatchEvent(new CustomEvent('hubshare'))";
            if (getBridge() != null && getBridge().getWebView() != null) {
                getBridge().getWebView().post(() -> getBridge().getWebView().evaluateJavascript(js, null));
            }
        } catch (Exception ignored) {
        }
        i.setAction(Intent.ACTION_MAIN);
    }

    @Override
    protected void onUserLeaveHint() {
        super.onUserLeaveHint();
        if (HubNativePlugin.autoPip && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            try {
                enterPictureInPictureMode(new PictureInPictureParams.Builder().setAspectRatio(new Rational(16, 9)).build());
            } catch (Exception ignored) {
            }
        }
    }
}
"""

PLAYER_PLUGIN = """package __PKG__;

import android.content.Intent;
import android.content.SharedPreferences;
import androidx.activity.result.ActivityResult;
import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;

/** 2.35.0 apk_native_player: the full player (Media3 ExoPlayer + the FFmpeg decoder), opened from the movies page. */
@CapacitorPlugin(name = "HubPlayer")
public class HubPlayerPlugin extends Plugin {
    @PluginMethod
    public void open(PluginCall call) {
        String url = call.getString("url", "");
        if (url == null || url.isEmpty()) {
            call.reject("no url");
            return;
        }
        Intent i = new Intent(getContext(), HubPlayerActivity.class);
        i.putExtra("url", url);
        i.putExtra("title", call.getString("title", ""));
        i.putExtra("key", call.getString("key", url));
        Integer start = call.getInt("start", 0);
        i.putExtra("start", start == null ? 0 : start);
        JSArray subs = call.getArray("subs");
        i.putExtra("subs", subs == null ? "[]" : subs.toString());
        startActivityForResult(call, i, "playerResult");
    }

    @ActivityCallback
    private void playerResult(PluginCall call, ActivityResult result) {
        if (call == null) {
            return;
        }
        Intent d = result.getData();
        JSObject r = new JSObject();
        r.put("position", d == null ? 0 : d.getLongExtra("position", 0) / 1000);
        r.put("ended", d != null && d.getBooleanExtra("ended", false));
        call.resolve(r);
    }

    @PluginMethod
    public void position(PluginCall call) {
        SharedPreferences p = getContext().getSharedPreferences("hub_player", 0);
        JSObject r = new JSObject();
        r.put("position", p.getLong(call.getString("key", ""), 0) / 1000);
        call.resolve(r);
    }
}
"""

PLAYER_ACTIVITY = """package __PKG__;

import android.app.Activity;
import android.app.PictureInPictureParams;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.Configuration;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.util.Rational;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import androidx.annotation.OptIn;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;
import androidx.media3.common.C;
import androidx.media3.common.MediaItem;
import androidx.media3.common.MimeTypes;
import androidx.media3.common.PlaybackException;
import androidx.media3.common.Player;
import androidx.media3.common.util.UnstableApi;
import androidx.media3.exoplayer.DefaultRenderersFactory;
import androidx.media3.exoplayer.ExoPlayer;
import androidx.media3.exoplayer.mediacodec.MediaCodecInfo;
import androidx.media3.exoplayer.mediacodec.MediaCodecSelector;
import androidx.media3.exoplayer.mediacodec.MediaCodecUtil;
import androidx.media3.ui.AspectRatioFrameLayout;
import androidx.media3.ui.PlayerView;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * 2.35.0 apk_native_player: the full player. Media3 ExoPlayer with the FFmpeg decoder (AC3, E-AC3, DTS, TrueHD), MKV,
 * audio tracks and subtitles (embedded, or the file chosen in the app) from the player's own settings button,
 * hardware or software decoding, playing in the background, picture in picture. The top bar keeps MX's order:
 * back, title, lock, aspect, HW/SW, background, picture in picture.
 */
@OptIn(markerClass = UnstableApi.class)
public class HubPlayerActivity extends Activity {
    private static final int[] FITS = {AspectRatioFrameLayout.RESIZE_MODE_FIT, AspectRatioFrameLayout.RESIZE_MODE_ZOOM,
            AspectRatioFrameLayout.RESIZE_MODE_FILL};
    private static final String[] FIT_NAMES = {"התאמה", "מילוי", "מתיחה"};

    private ExoPlayer player;
    private PlayerView view;
    private LinearLayout bar;
    private TextView unlock;
    private TextView hwBtn;
    private TextView bgBtn;
    private String url = "";
    private String key = "";
    private String subs = "[]";
    private boolean software = false;
    private boolean background = false;
    private boolean locked = false;
    private boolean ended = false;
    private boolean triedSoftware = false;
    private int fit = 0;

    private static final MediaCodecSelector SOFTWARE = (mimeType, secure, tunneling) -> {
        List<MediaCodecInfo> all = MediaCodecUtil.getDecoderInfos(mimeType, secure, tunneling);
        List<MediaCodecInfo> out = new ArrayList<>();
        for (MediaCodecInfo i : all) {
            if (!i.hardwareAccelerated) {
                out.add(i);
            }
        }
        return out.isEmpty() ? all : out;
    };

    private int dp(int v) {
        return Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics()));
    }

    private TextView button(String text, String label, View.OnClickListener click) {
        TextView b = new TextView(this);
        b.setText(text);
        b.setContentDescription(label);
        b.setTextColor(Color.WHITE);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        b.setGravity(Gravity.CENTER);
        b.setMinWidth(dp(48));
        b.setMinHeight(dp(48));
        b.setPadding(dp(10), 0, dp(10), 0);
        TypedValue tv = new TypedValue();
        if (getTheme().resolveAttribute(android.R.attr.selectableItemBackgroundBorderless, tv, true)) {
            b.setBackgroundResource(tv.resourceId);
        }
        b.setOnClickListener(click);
        return b;
    }

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        WindowInsetsControllerCompat ic = WindowCompat.getInsetsController(getWindow(), getWindow().getDecorView());
        ic.setSystemBarsBehavior(WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
        ic.hide(WindowInsetsCompat.Type.systemBars());
        Intent in = getIntent();
        url = in.getStringExtra("url");
        key = in.getStringExtra("key");
        subs = in.getStringExtra("subs");
        String title = in.getStringExtra("title");
        if (url == null) url = "";
        if (key == null || key.isEmpty()) key = url;
        if (subs == null) subs = "[]";

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);
        view = new PlayerView(this);
        view.setShowSubtitleButton(true);
        view.setKeepScreenOn(true);
        root.addView(view, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setBackgroundColor(Color.argb(140, 0, 0, 0));
        bar.setPadding(dp(6), dp(6), dp(6), dp(6));
        bar.addView(button("✕", "חזרה", v -> done()));
        TextView t = new TextView(this);
        t.setText(title == null ? "" : title);
        t.setTextColor(Color.WHITE);
        t.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        t.setSingleLine(true);
        t.setPadding(dp(8), 0, dp(8), 0);
        bar.addView(t, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        bar.addView(button("🔒", "נעילה", v -> lock(true)));
        bar.addView(button("⤢", "יחס תצוגה", v -> {
            fit = (fit + 1) % FITS.length;
            view.setResizeMode(FITS[fit]);
            Toast.makeText(this, FIT_NAMES[fit], Toast.LENGTH_SHORT).show();
        }));
        hwBtn = button("HW", "מקודד חומרה או תוכנה", v -> {
            software = !software;
            rebuild();
            Toast.makeText(this, software ? "מקודד תוכנה (SW)" : "מקודד חומרה (HW)", Toast.LENGTH_SHORT).show();
        });
        bar.addView(hwBtn);
        bgBtn = button("🎧", "ניגון ברקע", v -> {
            background = !background;
            bgBtn.setAlpha(background ? 1f : 0.55f);
            Toast.makeText(this, background ? "ממשיך לנגן גם כשיוצאים מהאפליקציה" : "ניגון ברקע כבוי", Toast.LENGTH_SHORT).show();
        });
        bgBtn.setAlpha(0.55f);
        bar.addView(bgBtn);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            bar.addView(button("⧉", "תמונה בתוך תמונה", v -> pip()));
        }
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP);
        root.addView(bar, lp);

        unlock = button("🔓", "ביטול הנעילה", v -> lock(false));
        unlock.setBackgroundColor(Color.argb(110, 0, 0, 0));
        unlock.setVisibility(View.GONE);
        FrameLayout.LayoutParams ul = new FrameLayout.LayoutParams(dp(56), dp(56), Gravity.TOP | Gravity.START);
        ul.setMargins(dp(16), dp(16), dp(16), dp(16));
        root.addView(unlock, ul);
        setContentView(root);

        view.setControllerVisibilityListener((PlayerView.ControllerVisibilityListener) visibility ->
                bar.setVisibility(locked ? View.GONE : visibility));
        SharedPreferences p = getSharedPreferences("hub_player", 0);
        long start = Math.max(in.getIntExtra("start", 0) * 1000L, p.getLong(key, 0));
        build(start);
    }

    private void build(long position) {
        DefaultRenderersFactory rf = new DefaultRenderersFactory(this)
                .setExtensionRendererMode(DefaultRenderersFactory.EXTENSION_RENDERER_MODE_ON)
                .setEnableDecoderFallback(true)
                .setMediaCodecSelector(software ? SOFTWARE : MediaCodecSelector.DEFAULT);
        player = new ExoPlayer.Builder(this, rf).build();
        player.setTrackSelectionParameters(player.getTrackSelectionParameters().buildUpon()
                .setPreferredAudioLanguages("he", "en").setPreferredTextLanguage("he").build());
        view.setPlayer(player);
        hwBtn.setText(software ? "SW" : "HW");
        MediaItem.Builder b = new MediaItem.Builder().setUri(Uri.parse(url));
        List<MediaItem.SubtitleConfiguration> list = new ArrayList<>();
        try {
            JSONArray arr = new JSONArray(subs);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.getJSONObject(i);
                list.add(new MediaItem.SubtitleConfiguration.Builder(Uri.parse(o.getString("url")))
                        .setMimeType(MimeTypes.APPLICATION_SUBRIP)
                        .setLanguage(o.optString("lang", "he"))
                        .setLabel(o.optString("label", "כתוביות"))
                        .setSelectionFlags(i == 0 ? C.SELECTION_FLAG_DEFAULT : 0)
                        .build());
            }
        } catch (Exception ignored) {
        }
        b.setSubtitleConfigurations(list);
        player.addListener(new Player.Listener() {
            @Override
            public void onPlaybackStateChanged(int state) {
                if (state == Player.STATE_ENDED) {
                    ended = true;
                    done();
                }
            }

            @Override
            public void onPlayerError(PlaybackException e) {
                if (!software && !triedSoftware) {               // a decoder the phone can't run: software once, by itself
                    triedSoftware = true;
                    software = true;
                    rebuild();
                    Toast.makeText(HubPlayerActivity.this, "עובר למקודד תוכנה…", Toast.LENGTH_SHORT).show();
                    return;
                }
                Toast.makeText(HubPlayerActivity.this, "הקובץ לא נטען. נסו שוב, או פתחו ב-MX Player.", Toast.LENGTH_LONG).show();
            }
        });
        player.setMediaItem(b.build(), position);
        player.prepare();
        player.setPlayWhenReady(true);
    }

    private void rebuild() {
        long pos = player == null ? 0 : player.getCurrentPosition();
        if (player != null) {
            player.release();
        }
        build(pos);
    }

    private void lock(boolean on) {
        locked = on;
        view.setUseController(!on);
        if (on) {
            view.hideController();
        }
        bar.setVisibility(on ? View.GONE : View.VISIBLE);
        unlock.setVisibility(on ? View.VISIBLE : View.GONE);
    }

    private void pip() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        try {
            enterPictureInPictureMode(new PictureInPictureParams.Builder().setAspectRatio(new Rational(16, 9)).build());
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onPictureInPictureModeChanged(boolean pipMode, Configuration cfg) {
        super.onPictureInPictureModeChanged(pipMode, cfg);
        view.setUseController(!pipMode && !locked);
        bar.setVisibility(pipMode || locked ? View.GONE : View.VISIBLE);
    }

    @Override
    protected void onUserLeaveHint() {
        super.onUserLeaveHint();
        if (player != null && player.isPlaying() && !background) {
            pip();
        }
    }

    private void savePosition() {
        if (player == null) {
            return;
        }
        SharedPreferences.Editor e = getSharedPreferences("hub_player", 0).edit();
        if (ended) {
            e.remove(key);
        } else {
            e.putLong(key, player.getCurrentPosition());
        }
        e.apply();
    }

    @Override
    protected void onStop() {
        super.onStop();
        savePosition();
        boolean pipNow = Build.VERSION.SDK_INT >= Build.VERSION_CODES.N && isInPictureInPictureMode();
        if (player != null && !background && !pipNow) {
            player.pause();
        }
        if (background && player != null && player.isPlaying()) {
            try {                                              // the notification of apk_bg_audio, when the app has it
                Intent s = new Intent(this, Class.forName(getPackageName() + ".HubAudioService"));
                s.putExtra("title", "▶️");
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) startForegroundService(s);
                else startService(s);
            } catch (Exception ignored) {
            }
        }
    }

    private void done() {
        savePosition();
        Intent r = new Intent();
        r.putExtra("position", player == null ? 0 : player.getCurrentPosition());
        r.putExtra("ended", ended);
        setResult(RESULT_OK, r);
        finish();
    }

    @Override
    public void onBackPressed() {
        if (locked) {
            Toast.makeText(this, "המסך נעול: לחצו על 🔓", Toast.LENGTH_SHORT).show();
            return;
        }
        done();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        if (player != null) {
            player.release();
            player = null;
        }
        try {
            stopService(new Intent(this, Class.forName(getPackageName() + ".HubAudioService")));
        } catch (Exception ignored) {
        }
    }
}
"""

PROGUARD = """
# wave 10 (apk_shrink): Capacitor finds its plugins by reflection
-keep class com.getcapacitor.** { *; }
-keep @com.getcapacitor.annotation.CapacitorPlugin public class * { *; }
-keepclassmembers class * { @com.getcapacitor.PluginMethod public <methods>; }
-keep class org.apache.cordova.** { *; }
-keepattributes *Annotation*,JavascriptInterface,Signature,InnerClasses
-keepclassmembers class * { @android.webkit.JavascriptInterface <methods>; }
-keep class com.google.firebase.** { *; }
-keep class com.capacitorjs.** { *; }
-keep class com.aparajita.** { *; }
-dontwarn com.google.android.play.core.**
# 2.35.0 apk_native_player: Media3 finds the FFmpeg decoder by reflection
-keep class androidx.media3.decoder.ffmpeg.** { *; }
"""


def own_plugin():
    if not (NAT & OWN):
        return
    player = "apk_native_player" in NAT
    reg = "registerPlugin(HubPlayerPlugin.class);" if player else ""
    files = [("HubNativePlugin.java", PLUGIN), ("HubAudioService.java", SERVICE), ("MainActivity.java", ACTIVITY.replace("__REGISTER__", reg))]
    if player:
        files += [("HubPlayerPlugin.java", PLAYER_PLUGIN), ("HubPlayerActivity.java", PLAYER_ACTIVITY)]
    for name, text in files:
        write(os.path.join(JAVA, name), text.replace("__PKG__", PKG))


def player_gradle():
    """apk_native_player: Media3 ExoPlayer, its UI, and the FFmpeg decoder (AC3 / E-AC3 / DTS / TrueHD)."""
    if "apk_native_player" not in NAT:
        return
    g = os.path.join(AND, "build.gradle")
    t = read(g)
    if "media3-exoplayer" in t:
        return
    deps = ('    implementation "androidx.media3:media3-exoplayer:%s"\n'
            '    implementation "androidx.media3:media3-ui:%s"\n'
            '    implementation "%s"\n' % (MEDIA3, MEDIA3, FFMPEG_DECODER))
    t, n = re.subn(r"(\ndependencies\s*\{[ \t]*\n)", lambda x: x.group(1) + deps, t, count=1)
    if not n:
        t += "\ndependencies {\n" + deps + "}\n"
    write(g, t)
    p = os.path.join(AND, "proguard-rules.pro")
    cur = read(p) if os.path.exists(p) else ""
    if "media3.decoder.ffmpeg" not in cur:
        write(p, cur + "\n-keep class androidx.media3.decoder.ffmpeg.** { *; }\n")


def shrink():
    if "apk_shrink" not in NAT:
        return
    g = os.path.join(AND, "build.gradle")
    t = read(g)
    t = re.sub(r"minifyEnabled\s+false", "minifyEnabled true\n            shrinkResources true", t, count=1)
    t = t.replace("getDefaultProguardFile('proguard-android.txt')", "getDefaultProguardFile('proguard-android-optimize.txt')")
    write(g, t)
    p = os.path.join(AND, "proguard-rules.pro")
    cur = read(p) if os.path.exists(p) else ""
    if "apk_shrink" not in cur:
        write(p, cur + PROGUARD)


def push():
    if "apk_push_fcm" in NAT and APP.get("google_services_b64"):
        write(os.path.join(AND, "google-services.json"), base64.b64decode(APP["google_services_b64"]).decode("utf-8"))


def monochrome():
    """apk_adaptive_icon: a one-color layer for the themed icons of Android 13."""
    if "apk_adaptive_icon" not in NAT:
        return
    try:
        from PIL import Image
    except ImportError:
        return
    res = os.path.join(MAIN, "res")
    for path in glob.glob(os.path.join(res, "mipmap-*", "ic_launcher_foreground.png")):
        img = Image.open(path).convert("RGBA")
        a = img.split()[3]
        mono = Image.new("RGBA", img.size, (255, 255, 255, 0))
        mono.putalpha(a)
        mono.save(path.replace("ic_launcher_foreground.png", "ic_launcher_monochrome.png"))
    for path in glob.glob(os.path.join(res, "mipmap-anydpi-v26", "ic_launcher*.xml")):
        t = read(path)
        if "monochrome" not in t:
            write(path, t.replace("</adaptive-icon>", '    <monochrome android:drawable="@mipmap/ic_launcher_monochrome"/>\n</adaptive-icon>'))


def main():
    if not NAT:
        print("native: nothing to do")
        return
    patch_manifest()
    own_plugin()
    player_gradle()
    shrink()
    push()
    monochrome()
    print("native ok:", ", ".join(sorted(NAT)))


if __name__ == "__main__":
    main()
'''

APPLY_NATIVE = APPLY_NATIVE.replace("__MEDIA3__", MEDIA3).replace("__FFMPEG__", FFMPEG_DECODER)
