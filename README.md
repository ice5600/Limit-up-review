## 一、装到手机后

1. 安装 APK，打开。
2. 首次会显示「面板正在启动…」几秒（在解压 Python 运行时），之后自动进面板。
3. 后台常驻：设置 → 应用 → 涨停复盘 → 电池 → 不限制（防止被系统杀）。
4. Android 13+ 若想看到常驻通知，允许「通知」权限。

## 二、“连不上网/打不开”的排查

- **页面白屏 / 连接被拒**：说明 Python 服务没起来。看 logcat 关键字 `zt-panel`、`python start failed`。
- **抓数据失败**：数据源是 http（东财/新浪），工程已 `usesCleartextTraffic=true` + `network_security_config` 全放行明文；确认手机本身有网。
- **过一会就离线**：系统把 App 杀了。设电池「不限制」；前台服务已在跑（有常驻通知）。
- **想换端口/换地址**：改 `app/src/main/python/boot.py` 里的 `8770`，并同步改 `MainActivity.java` 的 `HOME`。

## 三、目录说明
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

## 四、作用
```
主要用来搜集A股资讯数据，股票涨停

