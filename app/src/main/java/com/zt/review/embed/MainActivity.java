package com.zt.review.embed;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.TextView;

import java.net.InetSocketAddress;
import java.net.Socket;

/**
 * 内嵌版：启动前台服务跑 Python 面板，WebView 连本机 127.0.0.1:8770。
 *
 * 关键改动（v2.0，修「第一次装好打开必然是网页无法打开」）：
 * 旧做法是先 loadUrl(HOME) 再靠 onPageFinished 判断成功，可是 WebView 连不上时
 * 会加载自己的错误页，错误页同样触发 onPageFinished，于是 hideHint() 把 tries 直接
 * 推到上限，自动重试从此中断 —— 首次冷启动（chaquopy 解压 Python 运行时 10–60 秒）
 * 必然卡死在那张错误页上，只能切走再开一次。
 *
 * 现在改成「端口驱动」：先在本机探 8770，通得了才 loadUrl；期间只显示自绘的等待层，
 * 永远不把 WebView 的错误页暴露给用户。服务意外停掉时探针也会把它重新拉起来。
 */
public class MainActivity extends Activity {

    private static final String HOME = "http://127.0.0.1:8770/";
    private static final int PORT = 8770;
    private static final long MAX_WAIT_MS = 180_000L;   // 3 分钟还没起来就提示手动重试
    private static final long PROBE_GAP_MS = 700L;     // 探针间隔

    private WebView web;
    private TextView hint;
    private final Handler h = new Handler(Looper.getMainLooper());

    private volatile boolean pageLoaded = false;  // 页面已成功载入
    private volatile boolean probing = false;     // 一次探测正在进行
    private long startedAt = 0L;
    private long lastKick = 0L;                   // 上次补拉服务的时间
    private int kicks = 0;                        // 已补拉次数

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#070a0e"));

        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        // 关键：关掉 overview / wideViewPort 的自动缩放，避免整页被当成 980px 宽
        // 从而出现「整个页面左右晃」而不是「表格单独横滑」。
        s.setLoadWithOverviewMode(false);
        s.setUseWideViewPort(false);
        // 关掉双指缩放：WebView 的缩放会抢走横向滑动手势，表格就滑不动。
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        // 横向滚动条可见（部分 WebView 默认不画）
        web.setHorizontalScrollBarEnabled(false);   // 页面本身不横滚
        web.setVerticalScrollBarEnabled(true);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setBackgroundColor(Color.parseColor("#070a0e"));
        web.setWebViewClient(new WebViewClient() {
            @Override public void onReceivedError(WebView v, int code, String desc, String url) {
                // 载入过程中服务断了：退回等待态继续探端口，不把错误页交给用户
                pageLoaded = false;
                showWaiting(System.currentTimeMillis() - startedAt);
                startProbe();
            }
            @Override public void onPageFinished(WebView v, String url) {
                // 只有「端口确认已通 + 页面确实载入完成」才收起等待层
                if (pageLoaded) hideHint();
            }
        });
        root.addView(web, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        hint = new TextView(this);
        hint.setTextColor(Color.parseColor("#9fb2c4"));
        hint.setTextSize(14);
        hint.setPadding(48, 48, 48, 48);
        hint.setGravity(Gravity.CENTER);
        hint.setLineSpacing(10f, 1f);
        hint.setBackgroundColor(Color.parseColor("#070a0e"));   // 盖住 WebView，别让错误页透出来
        hint.setClickable(true);
        hint.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                restart();
            }
        });
        root.addView(hint, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        setContentView(root);

        startPanelService();
        startedAt = System.currentTimeMillis();
        showWaiting(0);
        startProbe();
    }

    private void startPanelService() {
        try {
            Intent it = new Intent(this, PanelService.class);
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(it);
            else startService(it);
        } catch (Throwable t) {
            appendHint("启动服务失败：" + t);
        }
    }

    private void restart() {
        pageLoaded = false;
        kicks = 0;
        lastKick = 0L;
        startedAt = System.currentTimeMillis();
        hint.setText("正在重启面板服务…\n");
        startPanelService();
        startProbe();
    }

    @Override
    protected void onResume() {
        super.onResume();
        // 从后台回来：服务或页面可能已经没了，重新探一次
        if (!pageLoaded) startProbe();
    }

    // ---------------- 端口探针 ----------------

    private void startProbe() {
        h.removeCallbacks(probe);
        h.post(probe);
    }

    private final Runnable probe = new Runnable() {
        @Override public void run() {
            if (pageLoaded) {
                // 已载入也每 5 秒看一眼，服务挂了立刻重拉
                h.removeCallbacks(health);
                h.postDelayed(health, 5000);
                return;
            }
            if (probing) {
                h.postDelayed(probe, PROBE_GAP_MS);
                return;
            }
            probing = true;
            new Thread(new Runnable() {
                @Override public void run() {
                    final boolean ok = portOpen();
                    h.post(new Runnable() {
                        @Override public void run() {
                            probing = false;
                            long waited = System.currentTimeMillis() - startedAt;
                            if (ok) {
                                loadPanel();
                                return;
                            }
                            showWaiting(waited);
                            // 6 秒还没起来就补拉服务（最多 3 次，每次隔 10 秒）
                            if (waited > 6000 && kicks < 3
                                    && System.currentTimeMillis() - lastKick > 10_000) {
                                lastKick = System.currentTimeMillis();
                                kicks++;
                                startPanelService();
                            }
                            if (waited < MAX_WAIT_MS) {
                                h.postDelayed(probe, PROBE_GAP_MS);
                            }
                        }
                    });
                }
            }, "zt-probe").start();
        }
    };

    private final Runnable health = new Runnable() {
        @Override public void run() {
            new Thread(new Runnable() {
                @Override public void run() {
                    final boolean ok = portOpen();
                    h.post(new Runnable() {
                        @Override public void run() {
                            if (!ok && pageLoaded) {
                                pageLoaded = false;
                                startedAt = System.currentTimeMillis();
                                showWaiting(0);
                                startPanelService();
                                startProbe();
                            } else if (ok && pageLoaded) {
                                h.postDelayed(health, 5000);
                            }
                        }
                    });
                }
            }, "zt-health").start();
        }
    };

    /** 服务就绪，真正载入页面。 */
    private void loadPanel() {
        pageLoaded = true;
        hint.setText("面板已就绪，正在载入…\n");
        hint.setVisibility(View.VISIBLE);
        web.loadUrl(HOME);
        h.postDelayed(new Runnable() {
            @Override public void run() {
                // 3 秒兜底：页面若还停在 WebView 自己的错误页，就再载一次
                if (pageLoaded) web.reload();
            }
        }, 3000);
        h.removeCallbacks(health);
        h.postDelayed(health, 8000);
    }

    /** 非阻塞短连接探测 127.0.0.1:8770。 */
    private boolean portOpen() {
        Socket so = new Socket();
        try {
            so.connect(new InetSocketAddress("127.0.0.1", PORT), 700);
            return true;
        } catch (Exception e) {
            return false;
        } finally {
            try { so.close(); } catch (Exception ignored) { }
        }
    }

    // ---------------- 等待层 ----------------

    private void showWaiting(long waitedMs) {
        if (hint == null) return;
        long sec = Math.max(0, waitedMs / 1000);
        String head;
        if (waitedMs < 6000) {
            head = "正在启动…";
        } else if (waitedMs < MAX_WAIT_MS) {
            head = "正在启动… " + sec + " 秒\n点一下可以重启";
        } else {
            head = "启动超时，点一下重试";
        }
        hint.setText(head);
        hint.setGravity(Gravity.CENTER);
        hint.setVisibility(View.VISIBLE);
    }

    private void appendHint(String msg) {
        if (hint != null) {
            hint.setText(hint.getText() + "\n" + msg);
            hint.setVisibility(View.VISIBLE);
        }
    }

    private void hideHint() {
        if (hint != null) hint.setVisibility(View.GONE);
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK && web != null && web.canGoBack()) {
            web.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        h.removeCallbacksAndMessages(null);
        if (web != null) { web.destroy(); web = null; }
        super.onDestroy();
    }
}
