# AutoDev 研发工作台 · Windows x64

在 [官网下载区](https://auto.yangtaoer.com.cn/official/#windows) 获取安装程序。适用于 Windows 10 / 11 x64，需要联网和 [Microsoft Edge WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/)。安装范围为当前 Windows 用户，创建开始菜单和桌面快捷方式。升级前请先退出托盘中的工作台。安装文件暂未使用 Authenticode 签名，官网提供 SHA-256，下载后可用 PowerShell 核对。

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath .\AutoDev-1.0-Beta.103-Windows-x64-Setup.exe
```

## 使用

直接使用平台的管理员或项目经理账号。窗口内加载正式控制台，沿用相同路由、项目数据、角色权限和在线更新。任务总览、交付记录、系统发版、需求助手、每日填报、系统问答、创意工坊均可使用，管理员还可进入项目运营和平台管理。执行器仍由独立的 `local-runner` 运行。

- 默认勾选「在此电脑保持登录」。会话保存在当前 Windows 用户独立的 WebView2 配置目录，客户端关闭了密码自动保存。持久会话的 HttpOnly Cookie 有效期为 400 天，进入工作台时刷新。退出账号、改密或停用会在服务端撤销会话。
- 共用设备请取消勾选。临时会话在彻底退出后清除，服务端最多保留 12 小时。开启驻留托盘后关闭窗口会继续运行，离开共用设备前请主动退出账号。
- 打开顶部显示器按钮进入「桌面偏好设置」。弹窗默认开，中文语音和关闭后驻留托盘默认关。语音只播报状态，需要系统安装简体中文语音包，可先试听。偏好按账号保存在本机。
- 工作台运行时约每 15 秒读取一次当前账号可见的最近 100 项任务状态。首次加载、切换账号或角色时不补报历史消息。同一批变更合并为一次提醒。窗口内可点击「查看」，后台提醒由 Windows 系统通知设置控制。断线不会自动重放提交。
- 单击托盘图标或再次启动可恢复窗口。右键菜单可打开偏好设置或彻底退出。窗口下次打开会恢复上次大小或最大化状态。卸载会清除工作台的本地配置和 WebView2 资料。

| 快捷键 | 功能 |
| --- | --- |
| Ctrl + , | 桌面偏好设置 |
| Ctrl + N | 发起任务 |
| Ctrl + 1 / 2 | 任务总览 / 交付记录 |
| Esc | 关闭新任务窗口或偏好设置 |

任务快捷键在控制台主页面可用。需求助手和系统问答保留各自的编辑交互。

## 构建、检查与发布

使用 Windows x64 Rust、PowerShell 7 和 Unicode NSIS 3。MSVC 需要 Windows SDK 的 rc.exe，GNU 需要 windres.exe 和 C 预处理器。构建脚本在 GNU 环境一并封装 x64 WebView2Loader.dll。命令在仓库根目录执行。

```powershell
cargo test --locked --release --manifest-path desktop/Cargo.toml
cargo clippy --locked --release --manifest-path desktop/Cargo.toml --all-targets -- -D warnings
./desktop/build.ps1 -MakeNSIS makensis.exe
```

安装后使用有服务端依赖、cryptography 和 Playwright 的 Python 环境运行窗口回归。测试在临时数据库和 WebView2 资料目录中启动本地 HTTPS 服务，检查本地标记后才提交随机生成的测试口令。关闭其他工作台实例再运行，可选参数 `--preview-voice` 会播放一次系统语音。

```powershell
python scripts/check-windows-workspace.py "$env:LOCALAPPDATA\Programs\AutoDev Workspace\AutoDev.exe"
```

每次发版同步 VERSION 与各应用版本。四个客户端包生成到 dist 后运行 `python scripts/sync-client-releases.py`，核对版本、官网链接和校验清单，再执行仓库规定的测试和发布流程。NSIS 重建后要重新核对摘要。仅提交源代码、锁文件和清单，所有安装包只通过发布流程分发。服务端沿用 app/mobile_packages 目录和 /official/downloads 白名单，先校验长度与 SHA-256 再响应。
