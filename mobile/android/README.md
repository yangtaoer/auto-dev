# AutoDev · APK

适用于支持 Android 应用的设备，也用于 HarmonyOS 4.2 等系统的手机验收。管理员和项目经理通过同一个 App 登录。管理员查看全部任务，项目经理查看自己提交的任务。两种账号都可以提交任务和查看进度。

在 Windows 上使用 JDK 21、Android SDK Platform 35 和 Build Tools 35.0.0。使用本机的签名密钥库和密钥别名构建，脚本会在本机询问密码并验签。安装包默认输出到仓库的 dist 目录。

```powershell
.\mobile\android\Build-AndroidApk.ps1 `
  -JdkRoot 'C:\path\to\jdk-21' `
  -AndroidJar 'C:\path\to\android-35\android.jar' `
  -BuildTools 'C:\path\to\build-tools\35.0.0' `
  -Keystore 'C:\private\autodev-debug.p12'
```

在已授权的调试设备上通过 ADB 安装后，从桌面打开 AutoDev。
