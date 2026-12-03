# AutoDev 管理端 · HarmonyOS

管理员使用现有 AutoDev 账号登录，可以按 TFS 编号提交自主研发或问题分析任务，并查看项目识别、任务状态和执行阶段。看板显示全部未结束任务及最近 40 条记录。移动端界面由 AutoDev 后端提供，鸿蒙应用通过 ArkWeb 加载 [AutoDev 手机工作台](https://auto.yangtaoer.com.cn/mobile/)。

鸿蒙应用的包名为 `com.yangtaoer.autodev.admin`，适配手机和平板，最低兼容 HarmonyOS 5.0.0（API 12）。工程使用 HarmonyOS 5.1.0（API 18）工具链构建。安卓和 iOS 可以复用移动端页面及服务接口。

## 编译 HAP

用 DevEco Studio 打开本目录，或在配置配套命令行工具后从本目录执行以下命令。[华为命令行编译指南](https://developer.huawei.com/consumer/cn/doc/HarmonyOS-Guides/ide-command-line-building-app/)

```text
ohpm install --all
hvigorw assembleHap --mode module -p product=default -p module=entry@default -p buildMode=debug --no-daemon
```

构建包位于 `entry/build/default/outputs/default/`。可用未签名包在支持的 DevEco 模拟器中调试。

## 真机安装

手机开启开发者模式和 USB 调试，并在连接电脑后允许调试。在 DevEco Studio 的项目签名设置中为已连接设备生成调试签名，再运行应用。已有调试签名时，可用相同包名、覆盖该设备的调试 Profile 和本地证书进行签名。[华为真机安装指南](https://developer.huawei.com/consumer/cn/doc/harmonyos-faqs/app-debugging-faq-0005/)

签名完成也可命令行安装。证书、设备 Profile、密钥和含签名路径或密码的本机配置仅保存在本机。

```text
hdc install <已签名的 HAP 路径>
```
