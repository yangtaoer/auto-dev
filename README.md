# AutoDev

自主研发与交付工作台 · [官网与客户端](https://auto.yangtaoer.com.cn/official/#windows) · [最新发布](https://github.com/yangtaoer/auto-dev/releases/latest)

## 操作审计

管理员从「平台管理 → 审计日志」进入，也可通过登录后的 `/?view=audit` 访问。角色菜单与个人权限均可关闭入口，接口同时校验管理员身份及审计权限。时间按北京时间展示，按天切换。选择人员、来源端、时段或操作类型后，可以从任意事件追踪同一对象，或在重点操作中查看权限变动、发版、删除与失败记录。合并只影响展示，每位管理员单独标记已阅。

默认时间线显示业务操作。「全部含同步」可查看后台同步、审计访问等记录。服务端按业务请求记录结果，界面补充菜单切换和部分本地筛选事件。静态资源、健康检查、执行器心跳与高频取件轮询不纳入人员操作。来源地址取服务端实际连接信息，经过代理时可能显示代理地址。记录中不复制请求正文、认证头或搜索原文。历史数据只呈现可确认的事实。

## 目录

- `autodev-website/`：独立的多页面品牌官网（Vue 3 + TypeScript + Vite），包含产品、解决方案、场景、定价、文档、关于和可提交的演示申请；独立运行与部署说明见该目录的 README。

| 入口 | 实现 |
| --- | --- |
| 测试与版本 | [repo.py](scripts/repo.py) · [CI](.github/workflows/check.yml) |
| 发布 | [publish-github.ps1](scripts/publish-github.ps1) · [手动工作流](.github/workflows/release-latest.yml) |
| 部署 | [应用](deploy/backend/deploy.sh) · [更新](deploy/backend/update-from-github.sh) · [备份](deploy/backend/backup.sh) |
| 测试范围 | [离线预检](scripts/scope_preflight.py) · [用例与历史来源](tests/fixtures/knowledge.json) |
| 客户端 | [Windows](desktop/) · [移动端](mobile/) |
