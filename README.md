# AutoDev

自主研发与交付工作台 · [官网与客户端](https://auto.yangtaoer.com.cn/official/#windows) · [最新发布](https://github.com/yangtaoer/auto-dev/releases/latest)

## 目录

- `autodev-website/`：独立的多页面品牌官网（Vue 3 + TypeScript + Vite），包含产品、解决方案、场景、定价、文档、关于和可提交的演示申请；独立运行与部署说明见该目录的 README。

| 入口 | 实现 |
| --- | --- |
| 测试与版本 | [repo.py](scripts/repo.py) · [CI](.github/workflows/check.yml) |
| 发布 | [publish-github.ps1](scripts/publish-github.ps1) · [手动工作流](.github/workflows/release-latest.yml) |
| 部署 | [应用](deploy/backend/deploy.sh) · [更新](deploy/backend/update-from-github.sh) · [备份](deploy/backend/backup.sh) |
| 测试范围 | [离线预检](scripts/scope_preflight.py) · [用例与历史来源](tests/fixtures/knowledge.json) |
| 客户端 | [Windows](desktop/) · [移动端](mobile/) |
