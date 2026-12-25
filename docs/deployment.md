# 部署手册：auto.yangtaoer.com.cn

> 当前实际使用的是双服务器拓扑：Caddy 在 `162.14.113.130`，应用在 `121.4.77.6:28765`。请优先按照 [two-server-deployment.md](two-server-deployment.md) 部署。本页保留为“Caddy 与应用同机”时的备用说明。

## 1. 准备 DNS 与服务器

1. 为 `auto.yangtaoer.com.cn` 添加指向服务器公网 IP 的 A 记录；只有确实配置 IPv6 时才添加 AAAA 记录。
2. 安装 Docker Engine 和 Docker Compose v2。
3. 在云防火墙和系统防火墙开放 TCP 80、TCP 443；UDP 443 用于 HTTP/3，可选。
4. 不需要为 Windows 本机开放任何入站端口。

Caddy 会自动申请和续期 HTTPS 证书，因此部署时域名必须已经解析到当前服务器，并且 80/443 能从公网访问。

## 2. 部署云端控制台

把整个压缩包上传并解压到服务器，例如 `/opt/autodev`：

```sh
cd /opt/autodev/deploy/cloud
cp .env.production.example .env.production
vi .env.production
chmod +x deploy.sh upgrade.sh backup.sh
./deploy.sh
```

`.env.production` 至少修改：

```dotenv
CADDY_EMAIL=你的证书通知邮箱
SMTP_HOST=你的SMTP服务器
SMTP_PORT=587
SMTP_USERNAME=SMTP账号
SMTP_FROM=交付发件人地址
SMTP_FROM_NAME=AutoDev · 自主研发交付
SMTP_STARTTLS=1
```

SMTP 密码写入 `deploy/cloud/secrets/smtp_password.txt`。如果暂不配置 SMTP，系统仍会生成邮件预览文件，但不会真的发信。

首次运行会生成：

- `secrets/bootstrap_admin_password.txt`：`admin` 的初始密码。
- `secrets/autodev_secret_key.txt`：登录会话密钥。
- `secrets/runner_token.txt`：本机执行器共享令牌。

检查服务：

```sh
docker compose ps
docker compose logs -f web caddy
curl -fsS https://auto.yangtaoer.com.cn/healthz
```

## 3. 安装 Windows 本机执行器

在需要运行 Codex、已有代码仓库并能访问 TFS 的电脑上安装 Python 3.11+ x64 与 Node.js 18+，然后以普通用户 PowerShell 执行：

```powershell
Set-Location "C:\你的路径\全自助需求研发交付"
.\local-runner\install.ps1
```

编辑 `local-runner\.env.runner`，确认：

```dotenv
AUTODEV_CLOUD_URL=https://auto.yangtaoer.com.cn
AUTODEV_RUNNER_ID=yangtao-pc
CODEX_MODEL=gpt-6.1-sol
CODEX_REASONING_EFFORT=xhigh
```

然后：

1. 把云端 `secrets/runner_token.txt` 的内容安全写入本机 `local-runner\secrets\runner-token.txt`。
2. 把 TFS PAT 写入 `tfs-pat.txt`。
3. 仅四川自动审核需要把专用审核账号 PAT 写入 `tfs-reviewer-pat.txt`，并配置 `TFS_REVIEWER_ID` 与 `TFS_REVIEWER_NAME`。
4. 确认当前 Windows 用户可以正常使用 Codex；默认复用本机已有登录态。
5. 先运行 `.\local-runner\start.ps1`，云端左下角应在约 20 秒内显示 `yangtao-pc` 在线。

执行器使用独立锁定的 CLI（`local-runner/codex-runtime/package.json`），不再使用 Python SDK 附带的旧版 CLI。已有 `.venv` 的电脑升级时，也必须在执行器空闲并停止后重新运行 `install.ps1` 同步依赖，再重启。可用 `CODEX_BIN` 指定其他已验证的原生 CLI 路径；默认模型为 GPT-6.1 Sol / xhigh，升级失败不会自动降级。`scripts/codex_smoke.py` 使用同一配置进行只读真实模型连通性检查。

管理员已保存的全局配置不会被代码默认值覆盖；升级现有平台时，需在执行器真实上报支持 GPT-6.1 Sol / xhigh 后，于“研发设置”显式保存新配置。新开工任务使用此配置；运行中或原会话续作任务继续使用已有 `run_model_configs` 快照。

如启用 OSS 交付，在 `local-runner/.env.runner` 中配置 `ALIYUN_ACCESS_KEY_ID`、`ALIYUN_ACCESS_KEY_SECRET`、`ALIYUN_OSS_REGION`、`ALIYUN_OSS_ENDPOINT` 和 `ALIYUN_OSS_BUCKET`。默认对象前缀为 `autodev`，签名链接和产物保留期为 3 天，Runner 每 72 小时执行一次 OSS 与本机交付目录清理。

验收完成后注册开机自启：

```powershell
.\local-runner\install-startup-task.ps1
.\local-runner\status.ps1
```

首次注册需要确认 Windows UAC 管理员提示。计划任务同时包含开机、当前用户登录和每 5 分钟恢复触发器；执行器会容忍开机初期网络未就绪并持续重连云端。

日常管理命令：

```powershell
.\local-runner\logs.ps1 -Follow
.\local-runner\stop.ps1
.\local-runner\restart.ps1
```

## 4. 配置账号与本机项目目录

管理员打开 `https://auto.yangtaoer.com.cn`：

1. 新建项目经理账号，可维护多个真实交付邮箱。
2. 通过 Codex 对话新增或修改 `local-runner/project-presets/*.json`。
3. 仓库路径填写 Windows 本机的绝对路径，例如 `D:\workspace\sc-project`。
4. 配置允许的 TFS Area Path、基础分支、构建命令和产物匹配。
5. 本机执行器会自动把预设同步为云端只读项目目录，所有账号均可查看；发起时只填 TFS 编号，执行器综合 Area Path、标题、需求说明与验收标准识别项目。
6. 涉及多个项目时，TFS 标题建议连续填写标准项目名，例如 `【网络发令APP】【四川省调网络发令】需求标题`。系统最多并行拆分 5 个项目，并在全部子任务完成后统一交付。

## 5. 运维

### TFS 构建查询中断

遇到 HTTP 401、408、429、500、502、503、504 或临时网络故障，执行器只重试当前的只读请求。已有构建编号时，重试间隔依次为 3、8、15、30、60、60、60、60 秒。发版前检查最多重试前三次。重试受原发版超时限制，遇到明确拒绝访问的 HTTP 403 则直接提示核对权限。提交构建和部署操作不会因为查询中断而重发。

查询恢复后，继续检查原构建的结果、预期产物和项目要求的依赖证明。达到重试上限后，打开任务的「发版构建」或「系统发版」详情，按保留的 Build 编号在 TFS 核对结果。持续出现 401 时检查本机执行器的 TFS 凭据和访问权限。已完成的构建还需单独核查部署状态，避免重复发版。

### 云端程序升级和备份

```sh
cd /opt/autodev/deploy/cloud
./upgrade.sh
```

备份数据库和交付物：

```sh
./backup.sh
```

备份文件保存在 `deploy/cloud/backups/`。还应把 `secrets/` 独立保存在受控密码库中。不要把 `.env.production`、secret 文件、数据库或交付物提交到 Git。

## 6. Caddy 2 配置

正式配置在 `deploy/cloud/Caddyfile`，核心内容如下：

```caddyfile
auto.yangtaoer.com.cn {
    encode zstd gzip
    reverse_proxy web:8765
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "strict-origin-when-cross-origin"
    }
}
```

Compose 内应使用 `web:8765`；如果 Caddy 直接安装在宿主机，则把上面的反向代理地址改为仅监听回环地址的 Web 端口，例如 `127.0.0.1:8765`，并且不要再启动 Compose 中的 Caddy 服务。
