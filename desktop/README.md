# AutoDev 研发工作台 · Windows 原生版

从 [官网下载 Windows x64 安装程序](https://auto.yangtaoer.com.cn/official/#windows)。支持 Windows 10 / 11 x64，当前用户安装。首次登录需联网，升级前请从托盘退出旧客户端。安装程序未做 Authenticode 签名，官网提供 SHA-256，可用 PowerShell 的 Get-FileHash 进行核对。

[单页导航、三端授权、创意工坊与 10 套原生主题操作说明](../docs/windows-studio.md)

## 安装与在线升级

安装向导提供目录选择页，可浏览或输入当前用户可写的专用目录。支持中文和空格。Beta.106 及更早版本没有在线升级入口，先从托盘退出旧版，再从官网下载并安装一次新版。

- 客户端启动时和运行期间每 30 分钟检查一次。网络检查失败后 5 分钟重试。验签确认有新版才显示升级箭头和橙色提示点，登录页、工作台顶栏、独立窗口和托盘菜单共用同一状态。关闭提示后可再次点击，下载中显示进度，校验完成显示绿色勾选。也可在「设置 → 在线升级」重新检查，选择「下载更新」。下载过程中可继续使用、取消或关闭弹窗，重启前请保存工作。点击「重启并安装」后升级当前目录并重新打开工作台，不改变用户配置目录。
- 更新请求不携带会话。Beta.110 起，已登记加速地址的版本优先从 OSS 下载。遇到连接异常、无效分段或摘要不符，丢弃本次内容再从官网重试。两处均失败时不会安装。旧版仍可通过官网原地址升级。客户端使用内置公钥验证版本、文件大小、SHA-256 和可复用片段的签名。登录影片匹配时只下载前后两段，服务器不支持分段或本地影片不同则下载完整包。运行前再次检查文件摘要，拒绝版本回退或损坏的文件。应用内签名与 Windows Authenticode 是两种不同的检查。
- 安装程序先在目标卷暂存三个文件，保留原文件至新程序窗口启动。文件占用会触发还原，不能还原时会提示保留的临时目录。安装目录内的其他文件不会被递归删除。

## 需求助手与系统问答

- 两个工作区使用原生历史栏、按时间排列的消息和底部输入区。Enter 发送，Shift + Enter 换行。可复制单条消息、搜索当前历史列表或切换到其他会话。未发出的输入按窗口和对话保留在内存中，退出登录、关闭窗口或重启时清除。
- 需求助手允许直接发送描述，自动识别未能确定项目时可在输入区明确选择。侧边草稿显示标题、范围和验收条件，可在对话中点「回答此项」或打开批量确认。调研、导入和创建前核对仍使用对应接口。正式创建保留原确认流程。
- 系统问答支持上传附件、移除、预览、下载、继续提问和生成图片。用「停止回答」和「重试回答」操作对应轮次。管理员审阅使用只读路径，没有输入区。窄窗口用标题旁的历史和草稿按钮展开侧栏。
- 处理期间每秒读取一次当前会话的公开状态和可用回复片段。没有进行中任务时降低刷新频率。检查对话可在开发环境运行 scripts/check-conversations.py，参数为 local-fixture 程序路径和独立截图目录。测试使用临时库模拟执行器反馈，不写入 TFS。

## 使用

- 使用现有管理员或项目经理账号。Beta.104 从原来的浏览器内核迁移到原生界面，首次打开需要重新登录。为避免访问旧的浏览器凭据，程序不会迁移旧版 Cookie。
- 勾选「在此电脑保持登录」后，Windows 凭据管理器保存服务端签发的会话。密码仅在登录时提交。共用电脑请取消勾选，离开前主动退出。离线退出会清除本机凭据和任务快照，服务端会话可能仍然有效。
- 保持登录时，本机加密缓存最近打开的任务总览、默认交付记录、任务详情、项目识别与发版详情。最多保存 72 份快照，每份不超过 4 MiB，时间上限 7 天。断网期间页面只读，不能提交任务或下载文件。联网恢复后重新校验账号和权限。管理员停用账号、修改密码后，在线客户端将在下一次校验时清除旧会话。断网设备无法立即得知远端撤销。
- 项目经理可发起研发、分析、追问和验收，使用需求助手、系统问答、每日填报、Skills 共享、创意工坊和系统发版。管理员另有自主项目、项目经验、统计、账号、模型及对话审阅。数据与写入权限由控制台 API 校验。真实 TFS 创建、发版、修复和自动计划仍需在各自的确认步骤提交。
- 每个窗口只显示一页，按 Alt + ← 返回上一页。需要并排核对时，可用「新窗口」独立查看当前页面。任务详情支持查看进展、实时输出、预览和保存交付物。下载中心显示本次运行的进度，可取消未完成的下载或打开已保存文件所在目录，不覆盖同名文件。
- 交付记录支持起止日期、快捷日期范围和按关键词搜索项目。日报可直接用月历切换日期，填报设置里的时间既可点选，也可手动输入任意分钟。详见[组件操作与逐页审查](../docs/desktop-components.md)。
- 点击左上角的菜单按钮，在完整名称和图标导航之间切换。需求助手、系统问答会自动收起工作台菜单，可在本次对话中临时展开。返回其他页面时使用原来的偏好。
- 「每日填报」和网页共用个人设置、草稿和处理记录。左侧输入工作记录或查找父项，右侧核对并编辑标题、正文与验收条件。停止等待不会取消已发出的任务，看到回执不确定时请先核对原单。详见[每日填报](../docs/daily-reports.md)。
- 在「Skills 共享」点「分享技能」，粘贴 GitHub 公开链接，按预览核对内容后分享。可在[共享说明](../docs/shared-skills.md)查看链接格式、预览权限和移除方式。
- 按 Ctrl + , 打开「桌面设置」，开关即时保存。「启动与窗口」可选择开机自启动（默认关闭），作用于当前 Windows 用户。选中「自启动时收至托盘」后，只有保留有效登录且托盘可用时才会在后台启动。手动打开或单击托盘可恢复窗口。Windows 的启动应用策略有最终决定权。
- 「关闭后驻留系统托盘」独立于自启动。关闭后可继续接收任务通知，右键托盘菜单可彻底退出。任务弹窗默认开启，后台通知由 Windows 控制。主题选择会同步平台偏好，原生界面采用相应侧栏配色。
- 「声音与提醒」可单独打开提示音或中文语音，默认均关闭。中文播报依赖本机简体中文语音包，只读状态。提醒音量仅影响本应用，设为零也会静音试听。开启夜间静音后，本地时间 22:00 至次日 08:00 只暂停自动声音提醒，仍可主动试听。上述通知与音量按工作台账号保存在本机。

| 快捷键 | 操作 |
| --- | --- |
| Ctrl + N | 发起任务 |
| Ctrl + 1 / 2 | 任务总览 / 交付记录 |
| Ctrl + F / F5 | 查找 / 刷新 |
| Alt + ← | 返回上一页 |
| Ctrl + J / Ctrl + , | 下载中心 / 桌面设置 |
| Esc | 关闭弹窗或预览 |

## 动效

在任务总览点击「打开剧场」，也可以通过桌面设置进入。点击小橙或按空格可以切换旋转、舞步、飞行巡游。拖动模型改变方位和俯仰，滚轮缩放，左右键切换十套场景，Esc 返回。剧场内的切换只影响当前窗口，个人主题仍在创意工坊确认。首页可收起场景，保留工作区域。

- 桌面设置里的「节能动画」降低刷新频率，保留互动。「减少动态效果」暂停连续播放。Windows 关闭动画或账号选择静态、减少动效时也会停播。最小化和收至托盘会暂停动画时钟。
- 登录短片以 24 帧/秒在工作线程解码，登录后释放资源。十个 Blender 模型内置于程序，进入工作台即可离线实时渲染。显卡不支持时提供图集和矢量动画。
- 独立场景验证用 `python scripts/check-live-effects.py <fixture.exe> <输出目录> --video`。只接受本地回环测试版，记得启用 Windows 动画。录像需要 PATH 中的 FFmpeg。

## 实现和验证

- `ui/workspace.slint` 在编译时生成原生控件，使用 Slint 的 winit 桌面后端，优先通过 FemtoVG 和 OpenGL 绘制，也保留软件渲染。主程序不依赖 WebView2，不读取控制台 HTML。外部 TFS、仓库和官网链接交由系统浏览器打开。服务器保留 Beta.103 的兼容资源。独立的 local-runner 仍负责执行器进程。
- `src/api.rs` 通过 Tokio、Reqwest 直接访问固定的 HTTPS 站点。会话只随平台 API 请求发送，下载跳转不带凭据。网络错误不自动重放写入。个人 PAT 采用现有执行器的公钥封装协议。
- `src/storage.rs` 使用 Windows Credential Manager、DPAPI 和 SQLite。原生配置和数据库位于 `%LOCALAPPDATA%\AutoDev\Workspace\Native`。凭据目标是 `AutoDev.Workspace/auto.yangtaoer.com.cn`。不缓存对话、管理页、凭据或实时输出。卸载时移除原生会话、数据库和窗口设置。
- `src/main.rs` 负责窗口、单页导航、请求调度和会话失效处理。状态轮询只向服务端请求允许当前用户查看的最近 100 项任务，每 15 秒检查一次。首次载入不补报，批量变化合并提醒。`src/shell.rs` 和 `src/alerts.rs` 实现 Win32 托盘、快捷键、原生文件对话框和 SAPI。

在 Windows x64 使用 PowerShell 7、Rust、Unicode NSIS 3。需要支持编译 SQLite 的 C 工具链。MSVC 需 Windows SDK 与 rc.exe，GNU 需 MinGW GCC 与 windres.exe。在仓库根目录运行以下命令。

```powershell
cargo test --manifest-path desktop/Cargo.toml --locked --release
cargo clippy --manifest-path desktop/Cargo.toml --locked --release --all-targets -- -D warnings
cargo test --manifest-path desktop/Cargo.toml --locked --release public_https_is_reachable -- --ignored
```

测试专用的 `local-fixture` 仅连本机 127.0.0.1:28941，使用独立的凭据目标和临时数据库。请先关闭其他 QA 测试实例，正式版本使用独立窗口标识。Python 需服务端依赖、Pillow 和 uiautomation。可加 `--preview-voice` 试听。

```powershell
cargo build --manifest-path desktop/Cargo.toml --locked --release --features local-fixture
$target = (cargo metadata --manifest-path desktop/Cargo.toml --no-deps --format-version 1 | ConvertFrom-Json).target_directory
python scripts/check-windows-workspace.py "$target/release/autodev-workspace.exe"
```

发布时执行 `./desktop/build.ps1 -MakeNSIS makensis.exe -SignUpdate`，脚本重新构建正式客户端并拒绝包含测试地址的二进制。四个版本化客户端包放入 dist 后在本机将 AUTODEV_ENV_FILE 指向执行器配置，执行 `python scripts/sync-client-releases.py --publish-windows-oss` 上传并校验正式安装包、更新官网链接和摘要，再执行仓库测试和发布流程。只提交代码、站点素材、锁文件及下载清单。


### OSS 发布

使用执行器的 Python 环境。上传前先验证 Windows 签名清单和安装包摘要。独立目录 autodev-static/v1/windows/ 按 SHA-256 和文件名区分版本，使用对象级只读下载和不可覆盖写入。上传后匿名核对文件头、首尾 Range 和完整文件摘要。完成校验后才写入官网两个主下载链接与更新加速标志。源站入口保留为「备用下载」。发布不更改桶权限和其他文件。未传 --publish-windows-oss 时不上传，新包使用官网原地址，重复同步同一已验证文件则保留加速。

可用 scripts/check-update-badge.py 配合已安装的隔离版主程序和截图目录，检查登录页、工作台和窄窗口的升级图标，以及镜像正常、断连和文件损坏三个场景。只在隔离环境使用不可执行的测试字节，不安装新版本。

### 发布工作站

构建还需要 FFmpeg、PowerShell 7 和 Python cryptography。正式版本使用本机用户的 Windows CNG 签名密钥，私钥不进入仓库或部署包。desktop/update-key.b64 是匹配已发客户端的公开验证密钥。sign-update.ps1 的 Initialize 只用于首次建立信任，不可用于日常重新生成密钥。迁移发布环境需提前规划密钥交接，丢失原私钥将需要手动安装带新公钥的受信版本。每次重建安装程序后重新签名并同步清单，签名不匹配的包不可发布。

使用 encode-motion.ps1 将媒体写到待测程序旁的 login.mjpg。运行 scripts/check-windows-workspace.py 时可加 --motion 验证窗口帧变化。只有在角色源模型改变时才需要用 Playwright 和 scripts/render-windows-companion.py 重绘透明图集。

升级回归使用两个不同版本的 local-fixture 构建，以 NSIS 的 /DFIXTURE 参数打包，使用 desktop/register-update.py 的 --fixture 参数签署测试清单。它们使用专用注册表键、窗口名、签名域与本机临时数据。先将旧测试版安装到自选目录，再运行 python scripts/check-windows-update.py <已安装的测试版主程序> <新测试安装包> <截图目录>。测试使用本机回环服务验证损坏数据拒绝、两段下载、重启和登录恢复。
