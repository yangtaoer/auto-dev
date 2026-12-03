# AutoDev · iOS

管理员和项目经理在同一个 App 登录。管理员可浏览全局任务，项目经理看板显示自己提交的任务。两种账号都能提交自主研发或问题分析，查看状态和进展。

工程支持 iOS 15 及以上。用 Mac 上的 Xcode 打开 `AutoDev.xcodeproj`，选择 AutoDev scheme 后可运行模拟器。连接 iPhone 调试时，在目标的 Signing & Capabilities 中选择自己的 Apple 团队，再选择设备运行。[Apple 真机运行说明](https://developer.apple.com/documentation/xcode/running-your-app-in-simulator-or-on-a-device)

在装有 Xcode 和 iPhoneOS SDK 的 Mac 上，从工程目录执行以下命令，可以免开发者账号编译 Release 设备包。生成的未签名 IPA 存在当前目录的 `dist/`，后续真机安装需要有效签名。GitHub Actions 中的手动工作流 `Build unsigned iPhone package` 执行同一构建命令。

```sh
sh build-unsigned.sh
```

```sh
xcodebuild -project mobile/ios/AutoDev.xcodeproj -scheme AutoDev \
  -configuration Debug -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```
