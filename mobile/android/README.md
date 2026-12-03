# AutoDev 管理端 · APK

适用于支持 Android 应用的设备，也用于 HarmonyOS 4.2 等系统的手机验收。应用加载 AutoDev 的手机工作台，沿用现有管理员登录、任务提交和进度查看。

在 Windows 上使用 JDK 21、Android SDK Platform 35 和 Build Tools 35.0.0。使用本机的签名密钥库和密钥别名构建，脚本会在本机询问密码并验签。安装包默认输出到仓库的 dist 目录。

```powershell
.\mobile\android\Build-AndroidApk.ps1 `
  -JdkRoot 'C:\path\to\jdk-21' `
  -AndroidJar 'C:\path\to\android-35\android.jar' `
  -BuildTools 'C:\path\to\build-tools\35.0.0' `
  -Keystore 'C:\private\autodev-debug.p12'
```

在已授权的调试设备上通过 ADB 安装后，从桌面打开 AutoDev 管理端。
