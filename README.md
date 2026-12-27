# 涨停复盘 · 安卓内嵌版（单 APK，不用终端/不用 Termux）

这个工程把 **Python 面板服务整只塞进 APK**：App 一开，前台服务在进程内跑 Python，
本机 `127.0.0.1:8770` 起来，WebView 直接连它。**不需要任何终端、不需要 Termux**，也不怕被系统回收。

- 包名：`com.zt.review.embed`
- Python：Chaquopy 16.0.0 内嵌 CPython 3.11（纯标准库，无第三方依赖）
- 数据：存 App 私有目录（`files/data/zt.db`），网页静态文件从 `assets/web` 首次复制到 `files/web`
- 网络：已开 `INTERNET` + `usesCleartextTraffic` + `network_security_config`（东财/新浪都是 http，必须明文）

## 一、在你电脑上构建（本机没有 Java/Gradle/SDK，出不了包，必须用电脑）

1. 装 **Android Studio**（自带 JDK17 + SDK）。手机这端的工程已经生成好，整个 `zt-embedded-apk` 文件夹拷到电脑。
2. Android Studio → Open → 选 `zt-embedded-apk` 目录，等 Gradle 同步。
   - 首次会联网下 Gradle 8.2 + AGP 8.2.2 + Chaquopy 16，约 300~500MB。
3. 关键一步：**把 `app/build.gradle` 里的 `buildPython` 指向你电脑的 python**（Chaquopy 构建时需要）：
   ```
   buildPython "C:/Python311/python.exe"      # Windows
   # buildPython "/usr/bin/python3"           # macOS/Linux
   ```
   如果电脑 python3 已在 PATH，可留空让它自动找。
4. Build → Build Bundle(s)/APK(s) → Build APK(s)。
   产物：`app/build/outputs/apk/debug/app-debug.apk`，拷到手机安装。

命令行也可：
```
cd zt-embedded-apk
gradle assembleDebug        # 需本机 Gradle 8.2+，或先生成 wrapper
```

## 二、装到手机后

1. 安装 APK，打开。
2. 首次会显示「面板正在启动…」几秒（在解压 Python 运行时），之后自动进面板。
3. 后台常驻：设置 → 应用 → 涨停复盘 → 电池 → 不限制（防止被系统杀）。
4. Android 13+ 若想看到常驻通知，允许「通知」权限。

## 三、“连不上网/打不开”的排查

- **页面白屏 / 连接被拒**：说明 Python 服务没起来。看 logcat 关键字 `zt-panel`、`python start failed`。
- **抓数据失败**：数据源是 http（东财/新浪），工程已 `usesCleartextTraffic=true` + `network_security_config` 全放行明文；确认手机本身有网。
- **过一会就离线**：系统把 App 杀了。设电池「不限制」；前台服务已在跑（有常驻通知）。
- **想换端口/换地址**：改 `app/src/main/python/boot.py` 里的 `8770`，并同步改 `MainActivity.java` 的 `HOME`。

## 四、目录说明
```
zt-embedded-apk/
├─ settings.gradle / build.gradle / gradle.properties
└─ app/
   ├─ build.gradle                 Chaquopy + 架构过滤
   └─ src/main/
      ├─ AndroidManifest.xml       权限 + 前台服务 + 明文放行
      ├─ java/com/zt/review/embed/
      │   ├─ MainActivity.java       WebView 连本机，带重试
      │   └─ PanelService.java       前台服务里启动 Python 面板
      ├─ python/
      │   ├─ boot.py                 设数据/网页目录 → 起 8770 服务
      │   └─ app/                    后端（config 已支持 ZT_DATA_DIR/ZT_WEB_DIR 覆盖）
      ├─ assets/web/                 面板静态文件（首次复制到私有目录）
      └─ res/                        图标、主题、网络安全配置
```

## 五、和“壳 APK”的区别
- `android/`、`android-lite/`：只是浏览器壳，**服务还得靠 Termux/电脑跑**，脱离终端就连不上。
- **本工程 `zt-embedded-apk`：服务在 App 里面，真正脱离终端。**
