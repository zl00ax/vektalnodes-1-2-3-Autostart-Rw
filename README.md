# VektalNodes KeepAlive

基于 **GitHub Actions + Patchright + sing-box** 的 [VektalNodes](https://panel.vektalnodes.in) 免费服务器多账号自动巡检、续期与开机工具。

每天定时两次自动登录控制面板检查服务器状态：检测到 `Suspended` 自动跳转主站完成免费续期并切回面板开机/重启；检测到 `Offline` 自动点击开机；并将最终结果与控制台实时截图推送至 Telegram。

---

## 核心特性

- **多账号网络与风控隔离**：
  - 每个账号启动独立的 `sing-box` 本地代理进程（随机端口），用完即毁，强制禁止直连。
  - **Fail-Closed 防泄漏校验**：先获取 Runner 真实直连 IP，再通过代理校验出口 IP；若出口 IP 不可达、与直连 IP 一致或与其他账号重复，立即中止并告警。
  - **同网段 / 同 ASN 关联防护**：默认拦截命中同一 IPv4 `/24`（或 IPv6 `/48`）子网的多账号，并对同 ASN 机房节点输出风险提示（可配置为强拦截）。
- **单账号稳定设备指纹**：
  - 每个账号使用独立的临时浏览器数据目录（`user_data_dir`），结束后自动彻底清理，杜绝 Cookie/缓存交叉污染。
  - 按账号生成**跨次稳定、号间不同**的设备档案（10 组屏幕分辨率与 DPR、CPU 核数、内存、WebGL 显卡信息、Canvas/Audio 确定性微扰、独立打字节奏与拟人鼠标点击），同时不破坏 Patchright 与 Cloudflare 的 TLS/Client-Hints 一致性。
  - **时区与语言自动对齐出口 IP**：未手动配置 `timezone` / `locale` 时，自动通过代理识别出口 IP 所在时区与国家并对齐浏览器环境，避免 IP 与时区冲突。
  - 强制禁用非代理 WebRTC UDP，防止真实 IP 泄漏。
- **完整保活与自动续期闭环**：
  - 检测到 `Suspended`（48 小时周期到期锁定）时，自动登录主站 `vektalnodes.in` 完成免费续期（`Renew for FREE`），切回面板等待解封后自动执行 `Start` 或 `Restart`。
  - 检测到 `Offline` 时自动点击 `Start` 开机，同时兼容文字按钮与 VektalNodes Blueprint 纯图标三键电源组。
- **高效执行，避免 Actions 超时**：
  - 使用 `actions/cache` 缓存 `pip`、`sing-box` 与 Patchright Chromium，大幅缩减每次环境准备时间。
  - 支持**错峰并发**（默认 `MAX_CONCURRENCY=2`，每次派发错峰 `12~30` 秒）+ **智能轮询等待**（WebSocket 状态就绪即继续，消除无意义的长时间死等）。
- **多协议节点支持**：原生解析 `vless://`（含 Reality/WS/gRPC/HTTPUpgrade）、`vmess://`、`hy2://` / `hysteria2://`、`trojan://`、`ss://` 分享链接，以及原生 `sing-box` outbound JSON 对象。
- **Telegram 图文通知**：支持推送账号、服务器 ID、脱敏出口 IP、地区/ASN、最终状态与控制台截图，并支持仅在触发开机/续期/异常时通知。

---

## 项目目录结构

```text
.
├── .github/
│   └── workflows/
│       └── keepalive.yml    # GitHub Actions 定时任务（缓存 + 定时触发 + 手动触发）
├── main.py                  # 主控调度（随机抖动、错峰并发、IP/网段/ASN 风控校验）
├── proxy_manager.py         # sing-box 节点解析、本地代理启动与出口 IP/地理信息校验
├── browser_worker.py        # Patchright 独立指纹环境、面板巡检、主站自动续期与开机
├── notifier.py              # Telegram Bot 图文推送
├── requirements.txt         # Python 依赖清单
└── README.md
```

> 请将 4 个 `.py` 文件与 `requirements.txt` 放在仓库根目录；若放入 `src/` 子目录，请同步将 `.github/workflows/keepalive.yml` 最后一行改为 `python src/main.py`。

---

## 变量与配置详解

### 1. GitHub Secrets（必填与通知配置）

进入仓库 **Settings → Secrets and variables → Actions → Secrets → New repository secret** 添加：

| 变量名 (Secret) | 必填 | 类型 | 默认值 | 说明 |
| :--- | :---: | :---: | :---: | :--- |
| `VEKTAL_ACCOUNTS` | **是** | JSON Array | 无 | 多账号配置数组，格式见下方说明 |
| `TG_BOT_TOKEN` | 否 | String | 空 | Telegram Bot Token（通过 `@BotFather` 创建），留空则跳过推送 |
| `TG_CHAT_ID` | 否 | String | 空 | 接收通知的用户 ID 或群组 ID（可通过 `@userinfobot` 获取） |

---

### 2. GitHub Variables（可选风控与提速调优）

进入仓库 **Settings → Secrets and variables → Actions → Variables → New repository variable** 按需添加（不配置则全部使用默认值）：

| 变量名 (Variable) | 类型 | 默认值 | 说明 |
| :--- | :---: | :---: | :--- |
| `NOTIFY_ONLY_ON_ACTION` | `"true"` / `"false"` | `"false"` | 设为 `true` 时，服务器正常 `ONLINE` 不发 Telegram 通知，仅在开机、续期或失败时推送 |
| `MAX_CONCURRENCY` | Integer | `2` | 并发执行账号数（建议 `2~3`，设为 `1` 退回纯串行） |
| `STAGGER_MIN` | Integer | `12` | 并发派发相邻账号的最小错峰等待秒数 |
| `STAGGER_MAX` | Integer | `30` | 并发派发相邻账号的最大错峰等待秒数 |
| `JITTER_MIN` | Integer | `15` | 定时任务启动前最小随机延迟（秒） |
| `JITTER_MAX` | Integer | `90` | 定时任务启动前最大随机延迟（秒） |
| `STRICT_SUBNET_CHECK` | `"true"` / `"false"` | `"true"` | 是否强拦截落在同一 IPv4 `/24`（或 IPv6 `/48`）子网的多账号 |
| `STRICT_ASN_CHECK` | `"true"` / `"false"` | `"false"` | 是否强拦截同一 ASN 机房/运营商的多账号（`false` 时仅在日志打印告警） |

> 手动触发（`workflow_dispatch`）时还可在页面勾选 `skip_jitter`（默认 `true`），跳过启动前的随机等待立即执行。

---

### 3. `VEKTAL_ACCOUNTS` 账号对象字段说明

`VEKTAL_ACCOUNTS` 必须是合法的 **JSON 数组**（`[ {...}, {...} ]`），每个对象代表一个独立账号：

| 字段名 | 必填 | 类型 | 默认值 | 说明 |
| :--- | :---: | :---: | :---: | :--- |
| `username`（或 `email`） | **是** | String | 无 | VektalNodes 面板登录邮箱或用户名 |
| `password` | **是** | String | 无 | VektalNodes 面板登录密码 |
| `node` | **是** | String / Object | 无 | 该账号专属代理节点（严禁留空，且多账号请绑定不同网段出口 IP）。支持分享链接或原生 `sing-box` outbound JSON |
| `name` | 否 | String | 同 `username` | 账号备注名，用于日志与 Telegram 通知展示 |
| `server_id` | 否 | String | `""` | 服务器控制台 URL 末尾的 8 位 ID（如 `/server/ec718ee5` 中的 `ec718ee5`）。**留空会自动遍历首页所有服务器** |
| `site_email` | 否 | String | 同 `email`/`username` | 主站 `vektalnodes.in` 登录邮箱（仅在主站与面板账号不同时需要填写） |
| `site_password` | 否 | String | 同 `password` | 主站 `vektalnodes.in` 登录密码（仅在主站与面板密码不同时需要填写） |
| `timezone` | 否 | String | 自动匹配出口 IP | 浏览器时区（IANA 格式，如 `Asia/Tokyo`）。**建议留空让脚本自动对齐节点出口 IP 时区** |
| `locale` | 否 | String | 自动匹配出口 IP | 浏览器语言环境（如 `en-US`、`ja-JP`）。**建议留空让脚本自动对齐节点地区** |
| `fingerprint_seed` | 否 | String | 同 `username` | 自定义设备指纹种子，如需为某个账号重置设备指纹可修改此值 |

---

### 4. `VEKTAL_ACCOUNTS` 完整配置示例

```json
[
  {
    "name": "账号1-SG",
    "username": "user1@example.com",
    "password": "your_password_1",
    "server_id": "ec718ee5",
    "node": "vless://uuid-here@sg.example.com:443?security=reality&sni=[www.microsoft.com](https://www.microsoft.com)&fp=chrome&pbk=public_key_here&sid=short_id_here&type=tcp&flow=xtls-rprx-vision#SG-Node"
  },
  {
    "name": "账号2-JP",
    "username": "user2@example.com",
    "password": "your_password_2",
    "server_id": "",
    "node": "hy2://password-here@jp.example.com:443?sni=jp.example.com&insecure=0#JP-Node"
  },
  {
    "name": "账号3-US",
    "username": "user3@example.com",
    "password": "your_password_3",
    "site_email": "user3_site@example.com",
    "site_password": "your_site_password_3",
    "server_id": "",
    "node": "vmess://eyJ2IjoiMiIsInBzIjoiVVMiLCJhZGQiOiJ1cy5leGFtcGxlLmNvbSIsInBvcnQiOiI0NDMiLCJpZCI6InV1aWQiLCJhaWQiOiIwIiwibmV0Ijoid3MiLCJ0eXBlIjoibm9uZSIsImhvc3QiOiJ1cy5leGFtcGxlLmNvbSIsInBhdGgiOiIvd3MiLCJ0bHMiOiJ0bHMifQ=="
  }
]
```

> 填写入 GitHub Secret 前，请先用 JSON 校验工具检查语法（注意最后一项末尾不要多逗号）。

---

### 5. 支持的代理节点协议

| 协议前缀 | 支持参数 |
| :--- | :--- |
| `vless://` | `flow`、`security`（`none`/`tls`/`reality`）、`sni`、`host`、`fp`、`pbk`、`sid`、`allowInsecure`/`insecure`、`type`（`tcp`/`ws`/`grpc`/`httpupgrade`）、`path`、`serviceName` |
| `vmess://` | 标准 Base64 JSON：`add`、`port`、`id`、`aid`、`scy`、`tls`、`sni`、`host`、`fp`、`allowInsecure`/`insecure`、`net`（`tcp`/`ws`/`grpc`/`httpupgrade`）、`path` |
| `hy2://` / `hysteria2://` | `sni`、`insecure`/`allowInsecure`、`obfs=salamander`、`obfs-password` |
| `trojan://` | `sni`、`host`、`fp`、`allowInsecure`/`insecure`、`type`（`tcp`/`ws`/`grpc`）、`path`、`serviceName` |
| `ss://` | 标准 SIP002 / Base64 格式（支持常见加密方式） |
| 原生 JSON 对象 | 任意合法的 `sing-box` `outbound` JSON（适用于 AnyTLS、ShadowTLS、WireGuard 等协议） |

---

## 部署与运行

### 1. 创建私有仓库
**强烈建议设为 Private（私有）仓库**，将所有文件上传至仓库根目录及 `.github/workflows/` 目录，并按上文配置好 GitHub Secrets（及可选 Variables）。

### 2. 手动触发测试
1. 进入仓库顶部 **Actions** → 左侧选择 **VektalNodes KeepAlive**。
2. 点击右侧 **Run workflow**，保持 `skip_jitter` 为 `true`，点击绿色按钮运行。
3. 首次运行会下载并缓存 `sing-box` 与 Chromium（约 2~3 分钟），后续运行命中缓存后速度大幅提升；完成后在 Telegram 查看图文报告。

### 3. 本地调试（可选）
确保本地已安装 Python 3.11+ 和 `sing-box`：

```bash
pip install -r requirements.txt
patchright install chromium

export VEKTAL_ACCOUNTS='[{"name":"test","username":"xxx@example.com","password":"xxx","node":"vless://..."}]'
export TG_BOT_TOKEN="你的Token"
export TG_CHAT_ID="你的ChatID"
export SKIP_JITTER="true"

python main.py
```

---

## 常见问题排查

- **提示 `风控拦截：代理出口 IP 与 GitHub 本机直连 IP 一致`**
  - 节点未生效或配置有误，脚本已强制中止直连，请更换可用代理节点。
- **提示 `风控拦截：出口网段 (...) 与账号 ... 属于同一子网`**
  - 两个账号的节点落在同一个 IPv4 `/24`（或 IPv6 `/48`）网段内。建议更换不同机房/网段的节点；若暂时无法更换，可在仓库 Variables 中设置 `STRICT_SUBNET_CHECK=false`。
- **日志警告 `出口 ASN (...) 与账号 ... 相同`**
  - 多个账号使用了同一家机房/运营商的落地节点，虽然 IP 不同但仍有一定关联风险，建议逐步分散到不同地区的落地节点。
- **提示 `登录失败` 或 `主站触发 Cloudflare 盾拦截`**
  - 查看 Telegram 推送的截图：若出现 Cloudflare 人机验证，说明该节点出口 IP 纯净度较低，请更换更干净的落地节点；若主站与面板凭据不一致，请在账号配置中补充 `site_email` 和 `site_password`。
- **如何升级缓存中的 `sing-box` 版本？**
  - 编辑 `.github/workflows/keepalive.yml`，将 `key: ${{ runner.os }}-sing-box-v1` 改为 `v2` 即可触发重新下载最新版本。

---

## 免责声明

- 请为每个账号配置独立且不同网段的代理节点，切勿多账号共用同一节点。
- 本项目仅供个人服务器保活与自动化学习使用，请合理设置运行频率并遵守平台服务条款。
