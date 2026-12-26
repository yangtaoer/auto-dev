# UI 图片与视频 OSS 加速

公开界面素材通过 `app/static/media-manifest.json` 映射到 OSS HTTPS 地址，直接由浏览器获取，后端和执行器不转发大文件。云端不需要 OSS 密钥。逻辑文件路径和本地原件保留，关闭 `AUTODEV_UI_MEDIA_ENABLED` 或加载失败时可回退；主题设置、动效和交付文件不受影响。

## 更新素材

1. 修改 `app/static/brand/`、`media/`、`themes/backgrounds/` 或 `themes/previews/` 的公开素材。
2. 在本机设置 `AUTODEV_ENV_FILE` 指向 `local-runner/.env.runner`，使用执行器的 Python 运行 `scripts/publish-ui-media.py`；可先加 `--dry-run` 估算。发布器需要 OSS SDK 和 `scripts/requirements-media.txt` 的 Pillow。
3. 发布器校验每个对象匿名 HEAD、缓存、大小、类型，以及视频的 206 Range 分段读取。全部成功后才生成新的映射。
4. 按常规流程测试、提交映射和发布代码。不要提交密钥、临时转换文件或环境文件。

主题图转换为 WebP，背景保留足够清晰度，预览图按卡片尺寸缩小。文件名带内容哈希，一年 immutable 缓存，不随应用版本重复下载；内容变更使用新地址。图片异步解码，预览卡片仅在打开主题面板时懒加载。视频保持原比例、自动播放、海报与原布局。

UI 对象使用 `autodev-static/v1/` 独立前缀并设置对象级 public-read；不会修改桶 ACL、CORS、生命周期或交付物权限。执行器交付物仍在 `autodev/`，三天自动清理不会删除 UI 素材。以后若配置桶级生命周期，也需要排除静态目录；旧的哈希对象可留作版本回退，不自动删除。

OSS 加速的是资源传输，不能消除所有 3D 渲染开销。可在个人外观中使用轻柔或静止动效降低较弱设备的 GPU 负担。此方案未开通付费 CDN、跨区域复制或额外加速服务；未来可再按访问地区配置 CDN 域名。

## 品牌官网

官网独立使用 app/official_site/oss.json。准备当前版本的四个安装包、桌面签名清单及截图后，先运行 scripts/sync-client-releases.py --publish-windows-oss。随后在已配置 OSS 的发布工作站运行以下命令，需安装 esbuild 和执行器 Python 依赖。

```powershell
python scripts/publish-official-assets.py --esbuild esbuild --dry-run
python scripts/publish-official-assets.py --esbuild esbuild
```

发布脚本只打包许可列表内的公开素材。将脚本依赖合并为一个经典脚本，将站点字体嵌入样式表，无需为模块和字体打开存储桶跨域访问。每份版本目录由全部文件摘要决定，写入时禁止覆盖，回读全部对象并检查视频和下载文件的分段读取。只提交清单、原始站点文件和公开截图。更新任何输入文件后重新发布，未匹配时入口文档使用同源站点。

页面入口由平台返回，展示资源走 OSS。应用界面、登录和在线升级接口保持同源。Windows 版有独立镜像和源站备用链接，HarmonyOS 开发包、iOS 工程与主屏幕描述文件随品牌素材发布。Android 安装包继续由官网校验并提供，默认 OSS 公网域名拒绝直接分发 APK。参考[阿里云错误说明](https://help.aliyun.com/zh/oss/user-guide/48-00000200)。如需由 OSS 直接分发 APK，需先绑定自有域名并验证 HTTPS。

如需暂时关闭加速，将 AUTODEV_UI_MEDIA_ENABLED 设为关闭并重启服务。站点图像、视频、样式或脚本单项请求失败时也会尝试读取本地原件。
