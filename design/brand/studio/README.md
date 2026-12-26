# AutoDev 官网首屏模型

使用 Blender 4.5.3 的 Python 模块与 Cycles 制作，模型、材质、灯位和 192 帧动画均由 `build_sculpture.py` 生成。模型以品牌图标中的双环为中心，橙色和青色珐琅面板沿空间曲线交错，代码括号独立悬浮。场景内含移动柔光源和地面反射，不需要外部贴图。

在独立 Python 3.11 环境安装 `bpy==4.5.3`、`numpy<2`，再从仓库根目录运行以下命令。请在新进程中执行，生成脚本会从空场景开始。

```sh
python design/brand/studio/build_sculpture.py dist/brand proof
python design/brand/studio/build_sculpture.py dist/brand poster
python design/brand/studio/build_sculpture.py dist/brand film
ffmpeg -i dist/brand/poster.png -c:v libwebp -quality 93 app/official_site/assets/folded-circuit.webp
ffmpeg -framerate 24 -i dist/brand/frame-%04d.png -an -vf "scale=1152:720:flags=lanczos:out_color_matrix=bt709,format=yuv420p" -colorspace bt709 -color_primaries bt709 -color_trc bt709 -c:v libx264 -preset slow -crf 20 -g 24 -movflags +faststart app/official_site/assets/folded-circuit.mp4
```

`poster` 同时导出可编辑的 `dist/brand/AutoDev-Folded-Circuit.blend`。浏览器首先显示 WebP 静帧，动效开启且首屏可见时才加载静音 MP4。关闭动效、离开首屏或切到后台时暂停播放。左右拖动可浏览原始渲染帧。若浏览器无法解码或不允许自动播放，静帧仍可独立展示。
