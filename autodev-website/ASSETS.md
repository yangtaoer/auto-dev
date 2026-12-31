# 图片生成记录

所有新位图使用内置 `image_gen.imagegen` 生成，以用户给出的 AutoDev 长页设计图为参考。该工具不提供模型选择参数，也没有在返回值中报告模型版本，因此版本记录为“不可核验”，没有标注为 imagegen 2.5。

原始场景输出为 1672×941，设备输出为 1536×1024。交付文件只进行 WebP 格式转换（quality 90，method 6），没有用程序替代生成或修改画面。原始输出保留在 Codex 的 generated_images 目录；网站只引用项目自身的 `public/images/`。

| 文件 | 用途 | 参考 |
| --- | --- | --- |
| `hero-01.webp` | 无设备的山脉光环、关于页与其他品牌页面 | 设计图第 1 段 |
| `hero-complete.webp` | 首页及产品页的山脉、光环和真实产品设备 | hero-01、真实控制台截图、设计图第 1 段 |
| `hero-02.webp` | 需求理解空间 | 设计图第 2 段；按文字要求保持统一工业空间 |
| `hero-03.webp` | 代码与验证空间 | 设计图第 3 段 |
| `hero-04.webp` | 深黑地球与橙色路径 | 设计图第 4 段 |
| `final-cta.webp` | 黑色山脉与柔和晨光 | 设计图倒数第 2 段 |
| `laptop.webp` | 暖白产品区域设备展示 | 真实控制台截图、设计图暖白段 |

Logo 和 favicon 来自原平台 `app/static/brand/`；品牌资产没有重新发明。设备屏幕截图由 `qa/capture_product.py` 启动临时数据库中的真实系统获取，模拟了 12 项任务，保留真实排版和模块。

## 最终提示词

### hero-01

Use case: stylized-concept. Asset: AutoDev website first hero static cinematic background, 16:9 widescreen 2560x1440. Input image is a REFERENCE of the website design. Recreate ONLY the environment behind the FIRST section, expand its mountain composition to 16:9. Keep reference design language very faithfully: near-black jagged obsidian mountain landscape with intricate realistic crags, dark still water on the lower left, a huge thin warm-orange solar energy ring rising behind the mountains in the center-right, warm haze and smoky clouds lit by its orange edge. One fine luminous circular arc, no other effects. The left 44% is very dark quiet negative space for live text. Mountains at right and bottom, ring centered at 65% x, 40% y, radius 29% of image height. Premium Apple product film lighting, physically realistic black stone, deep black #07090B, small #FF5A24 orange accents. Important: output ONLY background artwork, REMOVE ALL website text, UI, laptops, logos, buttons, navigation, dividers. No text or lettering. No blue/purple, no stars, no robots, no futuristic city. Match the reference's photographed lighting and composition, not an invented design.

### hero-02

Use case: stylized-concept. Asset: AutoDev requirement-to-tasks section BACKGROUND ONLY, widescreen 16:9. Input reference is the supplied entire website. Match section TWO's cinematography faithfully, adapted to the user's written constraint of a unified black industrial future world. Spacious near-black architectural AI workspace, dark vertical glass partitions and brushed graphite structure in background, very shallow depth of field. A single thin warm orange energy line runs diagonally from bottom center toward upper right, subtle reflection on a dark table/floor. Right 60% has softly blurred dark industrial structures with narrow warm white vertical light on far right. Left 42% nearly black clean empty negative space. NO people as user written specification takes precedence. No UI, no task panels, no words, no icons, no diagrams: real HTML will be overlaid. Keep same palette as reference first scene: #07090B, charcoal, restrained #FF5A24, quiet volumetric light, rich cinematic atmosphere. No sci-fi city, no blue, no purple, no bright gradients, no HUD. Photo-real luxury technology film frame, not an illustration.

### hero-03

Use case: stylized-concept. Asset: AutoDev CODE TO VALIDATION section widescreen 16:9 static cinematic background. Reference image is the website design; match its THIRD strip's environment and art direction, but output environment only. High-end black industrial software-engineering space, out-of-focus tall glass and graphite columns, subtle horizontal amber data/light line at mid-lower right, soft dark reflected light on polished floor, few fine deep-orange luminous filaments suggesting measured flowing data, not literal code. The left 43 percent is pure dark quiet negative space (#07090B). Right center midtones softly visible behind future HTML code editor, do not render the editor. Composition with depth and subtle charcoal metal texture, little orange light, quiet cinematic photography, matching reference. No UI, NO WORDS, no numbers, no laptops, no chips, no circuit boards, no neon, no green glow, no robots, no people, no HUD, no purple or blue. Deep black 80%, neutral charcoal 15%, amber orange light 5%. Do not use a generic colorful tech wallpaper.

### hero-04

Use case: stylized-concept. Asset: AutoDev BUILD TO DEPLOY scene, full 16:9 cinematic background. Reference input: match the dark globe environment in section FOUR of the website. Output background only, no website. A huge photoreal near-black earth curvature occupies lower and right portions; its horizon sweeps from bottom left up to 55% height at 70% width, then descends toward right. Black and graphite land textures with very faint geographical topography, no labeled world map, no blue seas, no dense urban dots. Thin warm neutral-white atmosphere rim, a subtle warm orange sunrise behind the right side of horizon. The upper half is deep near-black (#07090B) space without stars. Left upper 43% perfectly quiet dark negative space for headline. A SINGLE thin warm orange arc gently spans over the curvature on the right, visual metaphor for deployment, no icons or route nodes (will be live DOM). Elegance, scientific realism, premium black-orange brand cinematography, minimal restrained lighting. No words, no letters, no cards, no UI, no rockets, no airplanes, no satellites, no blue glow, no HUD.

### final-cta

Use case: stylized-concept. Asset: AutoDev final call-to-action BACKGROUND ONLY. Cinematic widescreen 16:9. Input is the provided website reference; precisely match the peaceful black mountain sunrise in the penultimate strip, adapted to a 640px tall section. Deep black jagged mountain ridges on left and right framing a valley through center. A soft warm golden-orange dawn beyond the far central mountains, dramatic but restrained amber clouds. Black obsidian foreground crags detailed and photoreal, no vegetation, no structures. The sun is behind cloud at center, warm light hugs mountain edges. Soft warm light in the center upper half, while the central text zone remains dark enough to overlay warm white headline. Low camera, panoramic landscape, sophisticated Apple technology film photography. Palette mostly #07090B and charcoal with a modest muted peach/amber sunrise, softer than main hero. Do not invent a new design. NO TEXT, no logo, no CTA, no UI, no people, no laptops, no glowing ring here, no star fields, no blue/purple. Output only gorgeous background environment, preserve original reference's composition and mood.

### hero-complete

Use case: compositing. Image 1 is EDIT TARGET: original AutoDev mountain-ring hero background. Image 2 is supporting insert: actual AutoDev dashboard screenshot. Image 3 is reference design, match laptop placement from its first section. Keep image 1 mountains and orange ring unchanged. Add only a beautiful thin dark-graphite laptop resting on the lower right foreground rock ledge, matching design image 3. Laptop entire bounding box must be x=51% to 95% of canvas, y=40% to 91%. Display lid in subtle perspective, right edge slightly higher, 3 degree y rotation, thin black frame, silver edge on thin keyboard base. Screen MUST use exact Image 2 interface, ivory background, black sidebar with AutoDev logo, 任务总览 title, metrics and running task as provided, do not invent new UI. Laptop stands naturally in this environment with reflected warm orange light on its frame. Keep left 47% completely free of laptop or objects because live hero text will appear there. Keep orange ring visible behind laptop. Do not add ANY website text, buttons or words outside laptop screen. Physically photographed integration and subtle perspective like premium tech advertisement, no checkerboards, no transparency needed: output full opaque 16:9 landscape hero with integrated laptop. This is the final website hero artwork, not a screenshot of a site. Preserve exact input background composition.

### laptop

Use case: product-mockup. Create final AutoDev laptop product image for a warm-white website section. Image 1 is exact screen content reference; use its actual AutoDev dashboard screenshot preserving ivory interface, black sidebar logo, task metrics and running task list. Image 2 reference: match the laptop in its WARM WHITE fifth section. Photoreal premium thin dark graphite laptop viewed front on, screen open slightly tilted away 5 degrees, 3:2 screen aspect. Full device centered occupying 85% of canvas width, with slim silver-black metal base seen in very slight overhead perspective. Every edge entirely inside canvas, 7% padding. Scene background is SOLID PURE WHITE #FFFFFF, including corners. No checkerboard, no transparency, no gradients behind device, no patterns. A very soft natural contact shadow only directly underneath base. Soft neutral studio lighting, exceptionally realistic dark metal chassis, thin bezels, no hardware logos. Do not redesign the screen. Output a clean opaque photographic cutout on solid white, landscape 3:2 image. No words outside the screen, no labels, no additional objects. High-end product render precisely suited to the reference's warm-white product showcase.

## 迭代

首版设备图要求透明背景，但工具生成了 RGB 棋盘格背景。检查图像模式确认其不含 alpha 后弃用，重新生成与深色场景融合的首屏以及白底设备图。没有将错误棋盘格通过 CSS 隐藏后冒充透明素材。
