package com.silvaneyeoptics.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ContentValues;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.MediaStore;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

/** The customer app of the shop's own system, in a window of its own. The screens live in optiflow/static/customer. */
public class MainActivity extends Activity {
    private static final int PHOTO = 1;
    private static final Uri HOME = Uri.parse(BuildConfig.APP_URL);

    private WebView web;
    private View offline;
    private boolean failed;
    private ValueCallback<Uri[]> wanted;
    private Uri camera;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(true);   // a chosen photo is read from a content address
        web.setWebViewClient(new Pages());
        web.setWebChromeClient(new Photos());
        web.setBackgroundColor(Color.WHITE);

        offline = offlinePage();
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.WHITE);
        root.addView(web);
        root.addView(offline);
        root.setOnApplyWindowInsetsListener((v, in) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                Insets i = in.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(i.left, i.top, i.right, i.bottom);
                return WindowInsets.CONSUMED;
            }
            v.setPadding(in.getSystemWindowInsetLeft(), in.getSystemWindowInsetTop(), in.getSystemWindowInsetRight(), in.getSystemWindowInsetBottom());
            return in.consumeSystemWindowInsets();
        });
        setContentView(root);
        if (saved == null || web.restoreState(saved) == null) web.loadUrl(BuildConfig.APP_URL);
    }

    private View offlinePage() {
        int gap = Math.round(24 * getResources().getDisplayMetrics().density);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setGravity(Gravity.CENTER);
        page.setPadding(gap, gap, gap, gap);
        page.setBackgroundColor(Color.WHITE);
        page.setVisibility(View.GONE);
        TextView title = new TextView(this), text = new TextView(this);
        title.setText(R.string.offline_title);
        title.setTextSize(20);
        title.setTextColor(getColor(R.color.ink));
        title.setGravity(Gravity.CENTER);
        text.setText(R.string.offline_text);
        text.setTextSize(16);
        text.setGravity(Gravity.CENTER);
        text.setPadding(0, gap / 3, 0, gap);
        Button again = new Button(this);
        again.setText(R.string.try_again);
        again.setAllCaps(false);
        again.setOnClickListener(v -> {
            failed = false;
            web.loadUrl(BuildConfig.APP_URL);
        });
        page.addView(title);
        page.addView(text);
        page.addView(again, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT));
        return page;
    }

    private final class Pages extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            Uri to = r.getUrl();
            boolean ours = HOME.getScheme().equals(to.getScheme()) && HOME.getAuthority().equals(to.getAuthority())
                    && to.getPath() != null && to.getPath().startsWith("/app");
            if (ours) return false;
            // phone numbers, maps and anything else belong to the phone's own apps
            String how = "tel".equals(to.getScheme()) ? Intent.ACTION_DIAL
                    : "https".equals(to.getScheme()) || "mailto".equals(to.getScheme()) ? Intent.ACTION_VIEW : null;
            if (how != null) {
                try {
                    startActivity(new Intent(how, to));
                } catch (ActivityNotFoundException ignored) {
                    // nothing on this phone opens it
                }
            }
            return true;
        }

        @Override
        public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
            if (r.isForMainFrame()) down();
        }

        @Override
        public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse e) {
            if (r.isForMainFrame()) down();
        }

        private void down() {
            failed = true;
            offline.setVisibility(View.VISIBLE);
        }

        @Override
        public void onPageFinished(WebView v, String url) {
            if (!failed) offline.setVisibility(View.GONE);
        }
    }

    private final class Photos extends WebChromeClient {
        @Override
        public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> back, FileChooserParams params) {
            if (wanted != null) wanted.onReceiveValue(null);
            wanted = back;
            Intent pick = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("image/*");
            Intent ask = Intent.createChooser(pick, getString(R.string.choose_photo));
            if (Build.VERSION.SDK_INT >= 29) {   // older phones need a storage permission for this: they choose a photo instead
                ContentValues cv = new ContentValues();
                cv.put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg");
                camera = getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, cv);
                if (camera != null) {
                    Intent take = new Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT, camera)
                            .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
                    ask.putExtra(Intent.EXTRA_INITIAL_INTENTS, new Intent[]{take});
                }
            }
            try {
                startActivityForResult(ask, PHOTO);
            } catch (ActivityNotFoundException e) {
                answer(null);
            }
            return true;
        }
    }

    private void answer(Uri photo) {
        if (camera != null && !camera.equals(photo)) getContentResolver().delete(camera, null, null);
        camera = null;
        if (wanted != null) wanted.onReceiveValue(photo == null ? null : new Uri[]{photo});
        wanted = null;
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != PHOTO) return;
        Uri chosen = data == null ? null : data.getData();
        answer(result != RESULT_OK ? null : chosen != null ? chosen : camera);
    }

    @SuppressLint("GestureBackNavigation")
    @Override
    public void onBackPressed() {
        if (offline.getVisibility() == View.VISIBLE) {
            moveTaskToBack(true);
            return;
        }
        // an open sheet closes first; from the first screen, back leaves the app
        web.evaluateJavascript("(()=>{const d=document.querySelector('dialog[open]');if(d){d.close();return 1}"
                + "return /^#\\/(up|in)?$|^$/.test(location.hash)?2:0})()", r -> {
            if ("2".equals(r) || ("0".equals(r) && !web.canGoBack())) moveTaskToBack(true);
            else if (!"1".equals(r)) web.goBack();
        });
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }
}
