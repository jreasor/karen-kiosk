package com.valis.karenkiosk;

import android.animation.Keyframe;
import android.animation.ObjectAnimator;
import android.animation.PropertyValuesHolder;
import android.app.Activity;
import android.graphics.Typeface;
import android.net.ConnectivityManager;
import android.net.NetworkInfo;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.util.TypedValue;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicInteger;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;

public class MainActivity extends Activity {
    private static final String KAREN_URL = "http://192.168.86.144:8283/";
    private static final String ALLOWED_HOST = "192.168.86.144";
    private static final int WIFI_TIMEOUT_MS = 120000;
    private static final int SERVER_TIMEOUT_MS = 90000;
    private static final int POLL_MS = 2000;
    private static final int PULSE_MS = 3000;
    private static final int COLOR_BRIGHT = 0xFF57FF4A;
    private static final int COLOR_DIM = 0xFF2FBB2F;
    private static final char[] SPINNER_FRAMES = { '|', '/', '-', '\\' };

    private WebView webView;
    private TextToSpeech tts;
    private boolean ttsReady;
    private final AtomicInteger ttsSeq = new AtomicInteger(0);

    private LinearLayout loadingBox;
    private TextView loadingSpinner;
    private TextView loadingText;
    private Handler uiHandler;
    private Thread bootThread;
    private int spinnerPos;

    private final Runnable spinnerTick = new Runnable() {
        @Override
        public void run() {
            TextView sp = loadingSpinner;
            if (sp != null) {
                sp.setText(String.valueOf(SPINNER_FRAMES[spinnerPos % SPINNER_FRAMES.length]));
                spinnerPos++;
                uiHandler.postDelayed(this, 300);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        tts = new TextToSpeech(this, new TextToSpeech.OnInitListener() {
            @Override
            public void onInit(int status) {
                if (status == TextToSpeech.SUCCESS) {
                    tts.setAudioAttributes(new android.media.AudioAttributes.Builder()
                        .setUsage(android.media.AudioAttributes.USAGE_MEDIA)
                        .setContentType(android.media.AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build());
                    int res = tts.setLanguage(new Locale("en", "US"));
                    ttsReady = res != TextToSpeech.LANG_MISSING_DATA
                        && res != TextToSpeech.LANG_NOT_SUPPORTED;
                }
            }
        });

        // Report speech start/end to the page so its wave reacts to Karen's
        // voice (the WebView's WebAudio cannot sample native TTS output).
        // Utterance IDs are sequence-tagged: a QUEUE_FLUSH'd utterance's
        // onDone must not clear the speaking flag of its replacement.
        tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override
            public void onStart(String utteranceId) {
                pushTtsState(utteranceId, true);
            }

            @Override
            public void onDone(String utteranceId) {
                pushTtsState(utteranceId, false);
            }

            @Override
            public void onError(String utteranceId) {
                pushTtsState(utteranceId, false);
            }
        });

        webView = new WebView(this);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        if ((getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true);
        }

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                if (url == null) {
                    return true;
                }
                Uri uri = Uri.parse(url);
                String host = uri.getHost();
                return !ALLOWED_HOST.equalsIgnoreCase(host);
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        String host = request.getOrigin() != null ? request.getOrigin().getHost() : "";
                        if (!ALLOWED_HOST.equalsIgnoreCase(host)) {
                            request.deny();
                            return;
                        }
                        String[] requested = request.getResources();
                        for (String res : requested) {
                            if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(res)) {
                                request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                                return;
                            }
                        }
                        request.deny();
                    }
                });
            }
        });

        webView.addJavascriptInterface(this, "KarenTTS");

        uiHandler = new Handler(Looper.getMainLooper());
        setContentView(buildLoadingView());
        applyImmersiveMode();
        uiHandler.post(spinnerTick);
        bootThread = new Thread(new Runnable() {
            @Override
            public void run() {
                waitForConnection();
            }
        });
        bootThread.start();
    }

    private View buildLoadingView() {
        FrameLayout frame = new FrameLayout(this);
        frame.setBackgroundColor(0xFF000000);

        loadingBox = new LinearLayout(this);
        loadingBox.setOrientation(LinearLayout.VERTICAL);
        loadingBox.setGravity(Gravity.CENTER);
        loadingBox.setLayoutParams(new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        TextView title = new TextView(this);
        title.setText("KAREN");
        title.setTextColor(COLOR_BRIGHT);
        title.setTypeface(Typeface.MONOSPACE);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 34);
        title.setGravity(Gravity.CENTER);

        loadingSpinner = new TextView(this);
        loadingSpinner.setTextColor(COLOR_BRIGHT);
        loadingSpinner.setTypeface(Typeface.MONOSPACE);
        loadingSpinner.setTextSize(TypedValue.COMPLEX_UNIT_SP, 22);
        loadingSpinner.setGravity(Gravity.CENTER);
        loadingSpinner.setText("|");

        loadingText = new TextView(this);
        loadingText.setTextColor(COLOR_DIM);
        loadingText.setTypeface(Typeface.MONOSPACE);
        loadingText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        loadingText.setGravity(Gravity.CENTER);
        loadingText.setText("BOOTING");

        LinearLayout.LayoutParams titleLp = new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        titleLp.gravity = Gravity.CENTER_HORIZONTAL;
        title.setLayoutParams(titleLp);
        LinearLayout.LayoutParams spinnerLp = new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        spinnerLp.gravity = Gravity.CENTER_HORIZONTAL;
        spinnerLp.topMargin = (int) TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP, 16, getResources().getDisplayMetrics());
        loadingSpinner.setLayoutParams(spinnerLp);
        LinearLayout.LayoutParams textLp = new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        textLp.gravity = Gravity.CENTER_HORIZONTAL;
        textLp.topMargin = (int) TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP, 12, getResources().getDisplayMetrics());
        loadingText.setLayoutParams(textLp);

        loadingBox.addView(title);
        loadingBox.addView(loadingSpinner);
        loadingBox.addView(loadingText);
        frame.addView(loadingBox);

        // Burn-in discipline: the loading text holds full opacity, then dips
        // briefly to zero (80%..97% of the cycle) so no phosphor segment stays
        // lit statically.
        Keyframe kf0 = Keyframe.ofFloat(0f, 1f);
        Keyframe kf1 = Keyframe.ofFloat(0.80f, 1f);
        Keyframe kf2 = Keyframe.ofFloat(0.90f, 0f);
        Keyframe kf3 = Keyframe.ofFloat(0.97f, 1f);
        Keyframe kf4 = Keyframe.ofFloat(1f, 1f);
        PropertyValuesHolder alpha = PropertyValuesHolder.ofKeyframe(View.ALPHA, kf0, kf1, kf2, kf3, kf4);
        ObjectAnimator pulse = ObjectAnimator.ofPropertyValuesHolder(loadingBox, alpha);
        pulse.setDuration(PULSE_MS);
        pulse.setRepeatCount(ObjectAnimator.INFINITE);
        pulse.start();

        return frame;
    }

    private void waitForConnection() {
        boolean hadWifi = false;
        long wifiDeadline = 0;
        long serverDeadline = 0;
        boolean serverTimedOut = false;
        while (!Thread.currentThread().isInterrupted()) {
            boolean wifi = wifiConnected();
            long now = SystemClock.elapsedRealtime();
            if (wifi != hadWifi) {
                hadWifi = wifi;
                serverDeadline = 0;
                serverTimedOut = false;
            }
            if (!wifi) {
                if (wifiDeadline == 0) {
                    wifiDeadline = now + WIFI_TIMEOUT_MS;
                }
                setStatus(now > wifiDeadline ? "WI-FI TIMEOUT - STILL TRYING" : "WAITING FOR WI-FI");
            } else {
                wifiDeadline = 0;
                if (serverDeadline == 0) {
                    serverDeadline = now + SERVER_TIMEOUT_MS;
                }
                if (!serverTimedOut && now > serverDeadline) {
                    serverTimedOut = true;
                }
                if (serverUp()) {
                    break;
                }
                setStatus(serverTimedOut ? "SERVER TIMEOUT - STILL RETRYING" : "CONNECTING TO SERVER");
            }
            try {
                Thread.sleep(POLL_MS);
            } catch (InterruptedException e) {
                break;
            }
        }
        if (Thread.currentThread().isInterrupted()) {
            return;
        }
        swapToWebView();
    }

    private void setStatus(final String msg) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (loadingText != null) {
                    loadingText.setText(msg);
                }
            }
        });
    }

    private void swapToWebView() {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (isFinishing() || webView == null) {
                    return;
                }
                loadingBox = null;
                loadingText = null;
                loadingSpinner = null;
                uiHandler.removeCallbacks(spinnerTick);
                setContentView(webView);
                webView.loadUrl(KAREN_URL);
                applyImmersiveMode();
            }
        });
    }

    private boolean wifiConnected() {
        ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        NetworkInfo info = cm == null ? null : cm.getActiveNetworkInfo();
        return info != null && info.isConnected() && info.getType() == ConnectivityManager.TYPE_WIFI;
    }

    private boolean serverUp() {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(KAREN_URL + "api/state").openConnection();
            conn.setConnectTimeout(2500);
            conn.setReadTimeout(2500);
            conn.setRequestMethod("GET");
            int code = conn.getResponseCode();
            return code >= 200 && code < 300;
        } catch (Exception e) {
            return false;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private void applyImmersiveMode() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.KITKAT) {
            View content = findViewById(android.R.id.content);
            if (content != null) {
                content.setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                        | View.SYSTEM_UI_FLAG_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                        | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                );
            }
        }
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            applyImmersiveMode();
        }
    }

    @Override
    public void onBackPressed() {
        // Intentionally swallow back presses to keep the kiosk locked to Karen.
    }

    @JavascriptInterface
    public void speak(String text) {
        if (!ttsReady || text == null || text.length() == 0) {
            return;
        }
        int seq = ttsSeq.incrementAndGet();
        // The four-arg speak() is API-21+; this build's minSdk is 21.
        Bundle params = new Bundle();
        tts.speak(text, TextToSpeech.QUEUE_FLUSH, params, "u" + seq);
    }

    @JavascriptInterface
    public void stopTts() {
        if (tts != null) {
            tts.stop();
        }
    }

    private void pushTtsState(String utteranceId, boolean speaking) {
        int seq = 0;
        if (utteranceId != null && utteranceId.length() > 1 && utteranceId.charAt(0) == 'u') {
            try {
                seq = Integer.parseInt(utteranceId.substring(1));
            } catch (NumberFormatException e) {
                return;
            }
        } else {
            return;
        }
        final int fSeq = seq;
        final boolean fSpeaking = speaking;
        if (webView == null) {
            return;
        }
        webView.post(new Runnable() {
            @Override
            public void run() {
                if (webView != null) {
                    webView.evaluateJavascript(
                        "window.__karenTts && window.__karenTts(" + fSeq + "," + fSpeaking + ")", null);
                }
            }
        });
    }

    @Override
    protected void onDestroy() {
        if (bootThread != null) {
            bootThread.interrupt();
            bootThread = null;
        }
        if (uiHandler != null) {
            uiHandler.removeCallbacks(spinnerTick);
        }
        if (tts != null) {
            tts.stop();
            tts.shutdown();
            tts = null;
        }
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }
}
