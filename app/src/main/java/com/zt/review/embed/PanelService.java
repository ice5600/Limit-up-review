package com.zt.review.embed;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.res.AssetManager;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 前台服务：常驻进程内跑 Python 面板服务（127.0.0.1:8770）。
 * 先 startForeground（避免 8.0+ 五秒规则被杀），再在后台线程解压 web、拉起 Python。
 * 每一步都写 files/data/boot.log，手机上打不开时把这段读出来就能定位。
 *
 * v2.0：启动逻辑收进 ensurePanel()，onCreate / onStartCommand 都会调，
 * 并且真的去探 8770 端口而不是只看「Python.isStarted()」——
 * 之前 Python 进程活着但 HTTP 线程没起来时，服务会一直以为自己是好的。
 */
public class PanelService extends Service {
    private static final String TAG = "zt-panel";
    private static final String CH = "zt-panel";
    private static final int NID = 1001;
    private static final int PORT = 8770;

    private static final AtomicBoolean STARTING = new AtomicBoolean(false);

    /** 日志开关：现在一律不输出（不打 logcat、不写 boot.log），排查问题再临时改 true。 */
    private static final boolean LOG_ENABLED = false;

    private File logFile() {
        File dir = new File(getFilesDir(), "data");
        if (!dir.exists()) dir.mkdirs();
        return new File(dir, "boot.log");
    }

    private void jlog(String msg) {
        if (!LOG_ENABLED) return;
        Log.i(TAG, msg);
        try {
            FileOutputStream fos = new FileOutputStream(logFile(), true);
            fos.write((android.text.format.DateFormat.format("yyyy-MM-dd HH:mm:ss", System.currentTimeMillis())
                    + " [java] " + msg + "\n").getBytes("UTF-8"));
            fos.close();
        } catch (Exception ignored) {
        }
    }

    private void jlog(String msg, Throwable t) {
        StringWriter sw = new StringWriter();
        t.printStackTrace(new PrintWriter(sw));
        jlog(msg + " :: " + sw.toString().replace("\n", " | "));
    }

    @Override
    public void onCreate() {
        super.onCreate();
        jlog("service onCreate, sdk=" + Build.VERSION.SDK_INT);
        startForegroundWithNotice();
        ensurePanel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        ensurePanel();
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }

    /** 幂等：Python 没起就起 Python，端口没通就把 HTTP 线程补起来。 */
    private void ensurePanel() {
        if (!STARTING.compareAndSet(false, true)) {
            jlog("ensurePanel 已在运行，跳过");
            return;
        }
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    copyWebOnce();
                    if (Python.isStarted()) {
                        if (portOpen()) {
                            jlog("python 已在跑且 8770 已监听，无需重启");
                            return;
                        }
                        jlog("python 已启动但 8770 未监听，补起 HTTP 线程");
                        try {
                            Python.getInstance().getModule("boot").callAttr("ensure_http");
                            if (waitPort(15_000)) {
                                jlog("HTTP 线程补起成功");
                                return;
                            }
                        } catch (Throwable t) {
                            jlog("调用 boot.ensure_http 失败", t);
                        }
                    }
                    for (int attempt = 1; attempt <= 3; attempt++) {
                        try {
                            if (!Python.isStarted()) {
                                jlog("Python.start() 第 " + attempt + " 次");
                                Python.start(new AndroidPlatform(getApplicationContext()));
                            }
                            Python.getInstance().getModule("boot");
                            jlog("python boot 完成，等待 8770 监听");
                            if (waitPort(60_000)) {
                                jlog("8770 已监听，面板就绪");
                                return;
                            }
                            jlog("port 未就绪，重试第 " + attempt + " 轮");
                        } catch (Throwable t) {
                            jlog("python start failed (attempt " + attempt + ")", t);
                        }
                        try { Thread.sleep(1500); } catch (InterruptedException ignored) { }
                    }
                    jlog("面板启动失败：3 轮都未监听 8770");
                } catch (Throwable t) {
                    jlog("ensurePanel 崩溃", t);
                } finally {
                    STARTING.set(false);
                }
            }
        }, "zt-python").start();
    }

    private boolean portOpen() {
        Socket so = new Socket();
        try {
            so.connect(new InetSocketAddress("127.0.0.1", PORT), 500);
            return true;
        } catch (Exception e) {
            return false;
        } finally {
            try { so.close(); } catch (Exception ignored) { }
        }
    }

    private boolean waitPort(long ms) {
        long end = System.currentTimeMillis() + ms;
        while (System.currentTimeMillis() < end) {
            if (portOpen()) return true;
            try { Thread.sleep(400); } catch (InterruptedException ignored) { }
        }
        return false;
    }

    /** web 静态文件只在版本变化或缺失时复制一次，省掉每次启动的 648K 搬运。 */
    private void copyWebOnce() {
        File dest = new File(getFilesDir(), "web");
        File stamp = new File(getFilesDir(), ".webver");
        String want = appVersion();    // 跟随版本号：每次发版自动重刷 web
        try {
            if (stamp.exists() && want.equals(readSmall(stamp)) && new File(dest, "index.html").exists()) {
                return;
            }
            copyAssets("web", dest);
            writeSmall(stamp, want);
            jlog("web assets ready");
        } catch (Throwable t) {
            jlog("copyAssets failed", t);
        }
    }

    /** 版本指纹：versionName#versionCode。
     *  只用 versionName 会漏刷新 —— 版本名不变、只递增 versionCode 时，
     *  旧逻辑会认定"已是最新"，WebView 里跑的永远是第一次装进去的那版 web。 */
    private String appVersion() {
        try {
            android.content.pm.PackageInfo pi =
                    getPackageManager().getPackageInfo(getPackageName(), 0);
            long vc = (Build.VERSION.SDK_INT >= 28) ? pi.getLongVersionCode() : pi.versionCode;
            // 加上安装时间：版本号不变的修复包覆盖安装后，也能重刷 assets/web
            return String.valueOf(pi.versionName) + "#" + vc + "#" + pi.lastUpdateTime;
        } catch (Exception e) {
            return "0#0";
        }
    }

    private String readSmall(File f) {
        try {
            byte[] b = new byte[(int) Math.min(f.length(), 64)];
            java.io.FileInputStream in = new java.io.FileInputStream(f);
            int n = in.read(b);
            in.close();
            return new String(b, 0, Math.max(n, 0), "UTF-8").trim();
        } catch (Exception e) {
            return "";
        }
    }

    private void writeSmall(File f, String s) {
        try {
            FileOutputStream out = new FileOutputStream(f);
            out.write(s.getBytes("UTF-8"));
            out.close();
        } catch (Exception ignored) { }
    }

    private void startForegroundWithNotice() {
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel ch = new NotificationChannel(CH, "面板服务", NotificationManager.IMPORTANCE_LOW);
            nm.createNotificationChannel(ch);
        }
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            b = new Notification.Builder(this, CH);
        } else {
            b = new Notification.Builder(this);
        }
        b.setContentTitle("涨停复盘面板")
         .setContentText("服务运行中 · http://127.0.0.1:8770/")
         .setSmallIcon(android.R.drawable.stat_sys_download_done)
         .setOngoing(true);
        startForeground(NID, b.build());
    }

    /** 把 assets/sub 整个目录复制到 dest（首次运行准备可读的 web 静态文件）。 */
    private void copyAssets(String sub, File dest) {
        try {
            AssetManager am = getAssets();
            copyDir(am, sub, dest);
        } catch (Exception e) {
            if (LOG_ENABLED) Log.e(TAG, "copyAssets failed", e);
        }
    }

    private void copyDir(AssetManager am, String path, File dest) throws Exception {
        String[] list = am.list(path);
        if (list != null && list.length > 0) {
            if (!dest.exists()) dest.mkdirs();
            for (String name : list) {
                copyDir(am, path + "/" + name, new File(dest, name));
            }
        } else {
            if (dest.getParentFile() != null) dest.getParentFile().mkdirs();
            InputStream in = am.open(path);
            OutputStream out = new FileOutputStream(dest);
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            out.close();
            in.close();
        }
    }
}
