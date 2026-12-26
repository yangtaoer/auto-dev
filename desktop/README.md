# AutoDev 研发工作台 · Windows 原生版

从 [官网下载 Windows x64 安装程序](https://auto.yangtaoer.com.cn/official/#windows)。支持 Windows 10 / 11 x64，当前用户安装。首次登录需联网，升级前请从托盘退出旧客户端。安装程序未做 Authenticode 签名，官网提供 SHA-256，可用 PowerShell 的 Get-FileHash 进行核对。

## 使用

- 使用现有管理员或项目经理账号。Beta.104 从原来的浏览器内核迁移到原生界面，首次打开需要重新登录。为避免访问旧的浏览器凭据，程序不会迁移旧版 Cookie。
- 勾选「在此电脑保持登录」后，Windows 凭据管理器保存服务端签发的会话。密码仅在登录时提交。共用电脑请取消勾选，离开前主动退出。离线退出会清除本机凭据和任务快照，服务端会话可能仍然有效。
- 保持登录时，本机加密缓存最近打开的任务总览、默认交付记录、任务详情、项目识别与发版详情。最多保存 72 份快照，每份不超过 4 MiB，时间上限 7 天。断网期间页面只读，不能提交任务或下载文件。联网恢复后重新校验账号和权限。管理员停用账号、修改密码后，在线客户端将在下一次校验时清除旧会话。断网设备无法立即得知远端撤销。
- 项目经理可发起研发、分析、追问和验收，使用需求助手、系统问答、每日填报、创意工坊和系统发版。管理员另有自主项目、项目经验、统计、账号、模型及对话审阅。数据与写入权限由控制台 API 校验。真实 TFS 创建、发版、修复和自动计划仍需在各自的确认步骤提交。
- 在标签间切换，或按「新窗口」独立查看当前页面。任务详情支持查看进展、实时输出、预览和保存交付物。下载中心显示本次运行的进度，可取消未完成的下载或打开已保存文件所在目录，不覆盖同名文件。
- 任务弹窗默认开启，中文语音和托盘驻留默认关闭。中文播报需要本机简体中文语音包，只读状态。关闭窗口后如已驻留，单击托盘或再次启动即可恢复。后台系统通知由 Windows 控制。主题选择会同步平台偏好，原生界面采用相应侧栏配色。

| 快捷键 | 操作 |
| --- | --- |
| Ctrl + N | 发起任务 |
| Ctrl + 1 / 2 | 任务总览 / 交付记录 |
| Ctrl + F / F5 | 查找 / 刷新 |
| Ctrl + Tab / Ctrl + W | 下一个标签 / 关闭标签 |
| Ctrl + J / Ctrl + , | 下载中心 / 桌面设置 |
| Esc | 关闭弹窗或预览 |

## 实现和验证

- `ui/workspace.slint` 在编译时生成原生控件，使用 Slint 的 winit 桌面后端和软件渲染。主程序不依赖 WebView2，不读取控制台 HTML。外部 TFS、仓库和官网链接交由系统浏览器打开。服务器保留 Beta.103 的兼容资源。独立的 local-runner 仍负责执行器进程。
- `src/api.rs` 通过 Tokio、Reqwest 直接访问固定的 HTTPS 站点。会话只随平台 API 请求发送，下载跳转不带凭据。网络错误不自动重放写入。个人 PAT 采用现有执行器的公钥封装协议。
- `src/storage.rs` 使用 Windows Credential Manager、DPAPI 和 SQLite。原生配置和数据库位于 `%LOCALAPPDATA%\AutoDev\Workspace\Native`。凭据目标是 `AutoDev.Workspace/auto.yangtaoer.com.cn`。不缓存对话、管理页、凭据或实时输出。卸载时移除原生会话、数据库和窗口设置。
- `src/main.rs` 负责窗口、标签、请求调度和会话失效处理。状态轮询只向服务端请求允许当前用户查看的最近 100 项任务，每 15 秒检查一次。首次载入不补报，批量变化合并提醒。`src/shell.rs` 和 `src/alerts.rs` 实现 Win32 托盘、快捷键、原生文件对话框和 SAPI。

在 Windows x64 使用 PowerShell 7、Rust、Unicode NSIS 3。需要支持编译 SQLite 的 C 工具链。MSVC 需 Windows SDK 与 rc.exe，GNU 需 MinGW GCC 与 windres.exe。在仓库根目录运行以下命令。

```powershell
cargo test --manifest-path desktop/Cargo.toml --locked --release
cargo clippy --manifest-path desktop/Cargo.toml --locked --release --all-targets -- -D warnings
cargo test --manifest-path desktop/Cargo.toml --locked --release public_https_is_reachable -- --ignored
```

测试专用的 `local-fixture` 仅连本机 127.0.0.1:28941，使用独立的凭据目标和临时数据库。关闭其他工作台实例后再运行。Python 需服务端依赖、Pillow 和 uiautomation。可加 `--preview-voice` 试听。

```powershell
cargo build --manifest-path desktop/Cargo.toml --locked --release --features local-fixture
$target = (cargo metadata --manifest-path desktop/Cargo.toml --no-deps --format-version 1 | ConvertFrom-Json).target_directory
python scripts/check-windows-workspace.py "$target/release/autodev-workspace.exe"
```

发布时执行 `./desktop/build.ps1 -MakeNSIS makensis.exe`，脚本重新构建正式客户端并拒绝包含测试地址的二进制。四个版本化客户端包放入 dist 后执行 `python scripts/sync-client-releases.py` 更新官网和摘要，再执行仓库测试和发布流程。只提交代码、站点素材、锁文件及下载清单。
