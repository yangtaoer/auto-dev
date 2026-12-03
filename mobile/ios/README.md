# AutoDev · iOS

管理员和项目经理在同一个 App 登录。管理员可浏览全局任务，项目经理看板显示自己提交的任务。两种账号都能提交自主研发或问题分析，查看状态和进展。

工程支持 iOS 15 及以上。用 Mac 上的 Xcode 打开 `AutoDev.xcodeproj`，选择 AutoDev scheme 后可运行模拟器。连接 iPhone 调试时，在目标的 Signing & Capabilities 中选择自己的 Apple 团队，再选择设备运行。[Apple 真机运行说明](https://developer.apple.com/documentation/xcode/running-your-app-in-simulator-or-on-a-device)

```sh
xcodebuild -project mobile/ios/AutoDev.xcodeproj -scheme AutoDev \
  -configuration Debug -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```
