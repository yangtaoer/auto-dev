# AutoDev Windows 内部分发

本项目的 Windows 代码签名使用个人自签名证书，发布者为 Theo Yang，仅供已核实来源并获准使用的同事。证书不提供公共身份认证，也不会消除所有 SmartScreen 警告。

## 签名账户

使用 PowerShell 7.3 或更高版本。首次配置在打包账户下执行一次。

~~~powershell
.\desktop\publisher\certificate.ps1 -Initialize
~~~

证书有效期三年，仅允许代码签名。私钥在当前账户的 Windows CNG 密钥容器中，不可导出。脚本将公钥证书保存在 %LOCALAPPDATA%\AutoDev\Signing\publisher.cer，后续按证书内容匹配。重复初始化会复用已登记证书。不要删除原账户、私钥或登记文件。保留公钥文件无法恢复私钥。

## 打包

配置好 Rust、FFmpeg、NSIS 和 Windows .NET Framework 4.x 编译器后，在仓库根目录运行以下命令。

~~~powershell
.\desktop\build.ps1 -MakeNSIS 'makensis.exe' -SignUpdate
~~~

打包机登记证书后，普通构建会自动签名。没有登记证书的开发机仍可生成未签名开发包。使用 -SignUpdate 时还需要已有的独立更新签名密钥，缺少任何一套密钥都会停止。程序、卸载器、安装包和首次安装工具都会签名，最后才按安装包的实际字节生成更新清单。未指定 -TimestampServer 时采用本地签名，无第三方时间戳。需要时间戳时可传入组织批准且兼容 Set-AuthenticodeSignature 的服务地址。

同事首次使用时提供 dist 中的 *-FirstInstall.zip，并通过另一条可信渠道发送匹配的 *-核对信息.txt。请勿把同版本重签的文件覆盖到已有公开下载地址。重打包会改变文件哈希。公开升级沿用现有的版本登记与发布流程。

## 只读验收

~~~powershell
.\scripts\check-windows-publisher.ps1 -Zip '<首次安装 ZIP 路径>' -SevenZip '7z.exe'
~~~

该检查在临时目录解包，核对四个可执行文件的签名、公钥证书和安装包完整性，模拟证书和安装包被替换。工具的 --check 模式只做检查。退出码 0 表示本机信任签名，2 表示签名匹配但本机尚未信任自签名根，1 表示校验失败。打包和测试均不会将证书导入受信任的根。

## 证书更换

证书过期、私钥丢失或怀疑泄露时，停止使用旧证书，通知同事使用原工具移除旧信任。新证书需要独立核对新指纹并重新确认。请勿通过相同的显示名自动接受新证书。

## 官网下载

在签名账户下使用已有的 OSS 发布环境。首次安装包发布前会调用上述只读验收脚本。若 7z.exe 不在 PATH 中，将 AUTODEV_7ZIP 设为其完整路径。

* 新版本打包后，运行 `python scripts/sync-client-releases.py --publish-windows-oss`。分发脚本使用 dist 中同版本的首次安装包、安装程序、公钥和核对文件，校验后上传到以 SHA-256 区分的地址。
* 只补充当前版本的手动下载时，运行 `python scripts/sync-client-releases.py --publish-windows-install '<内部版输出目录>'`。该目录需使用上面的打包流程生成。现有应用内升级包及签名清单保持不变。

随后按现有流程运行 `scripts/publish-official-assets.py` 并部署官网。发布者换证时需通过独立渠道确认新证书，再更新发布脚本中的 PUBLISHER_PIN。官网同时显示的文件和指纹不能单独证明发布者身份。
