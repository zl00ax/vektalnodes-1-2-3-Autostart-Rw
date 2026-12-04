# VektalNodes KeepAlive

基于 **GitHub Actions + Patchright + sing-box** 的 [VektalNodes](https://panel.vektalnodes.in) 免费服务器多账号定时巡检与自动开机工具。

每天定时两次检查服务器运行状态：检测到 `Offline` 自动点击开机按钮，并将最终状态与控制台实时截图推送至 Telegram。

---

## 核心特性

- **多账号完全隔离**：每个账号使用独立的临时浏览器上下文与独立的 `sing-box` 进程，用完即焚，无 Cookie/缓存交叉污染。
- **单账号独立代理出口**：原生解析 `vless://`（含 Reality/WS/gRPC）、`vmess://`、`hy2://` / `hysteria2://`、`trojan://` 分享链接，同时支持直接填入原生 `sing-box` outbound JSON 对象。
- **Fail-Closed 防泄漏风控保护**：启动时先获取 Runner 真实直连 IP；每个账号启动 `sing-box` 后强制校验代理出口 IP，若节点不可用或出口 IP 与直连 IP 一致，立即中止操作并发送告警，严禁裸连。
- **反检测与拟人化交互**：
  - 采用 `patchright` 内核规避自动化指纹检测，强制禁用非代理 WebRTC UDP 防止真实 IP 泄漏。
  - 任务触发后随机延迟 1~8 分钟打散定时特征；多账号随机乱序执行，账号间随机冷却 20~45 秒。
  - 模拟人工打字节奏输入账号密码；进入控制台后等待 8~12 秒待 Wings WebSocket 同步真实状态再做离线判定。
- **适配 Blueprint 主题**：同时兼容文字按钮与 VektalNodes 控制台右上角纯图标电源按钮组。
- **Telegram 图文汇报**：推送账号、服务器 ID、脱敏出口 IP、执行状态及控制台实时截图。

---

## 项目目录结构

```text
.
├── .github/
│   └── workflows/
│       └── keepalive.yml    # GitHub Actions 定时任务（每天两次 + 手动触发）
├── main.py                  # 主控调度（随机延迟、多账号串行、异常兜底）
├── proxy_manager.py         # sing-box 节点解析、本地代理启动与出口 IP 强校验
├── browser_worker.py        # Patchright 拟人化登录、状态判定、开机与截图
├── notifier.py              # Telegram Bot 图文推送
├── requirements.txt         # Python 依赖清单
└── README.md
```

> 若将 4 个 `.py` 文件放在仓库根目录，请确认 `.github/workflows/keepalive.yml` 最后一行执行命令为 `python main.py`（若放在 `src/` 目录，则为 `python src/main.py`）。

---

## 变量与配置详解

### 1. GitHub Secrets（必填与通知配置）

在仓库进入 **Settings → Secrets and variables → Actions → New repository secret** 依次添加：

| 变量名 (Secret) | 必填 | 类型 | 默认值 | 说明 |
| :--- | :---: | :---: | :---: | :--- |
| `VEKTAL_ACCOUNTS` | **是** | JSON Array | 无 | 多账号配置数组，格式见下方详细说明 |
| `TG_BOT_TOKEN` | 否 | String | 空 | Telegram Bot Token（通过 `@BotFather` 创建获取），留空则跳过推送 |
| `TG_CHAT_ID` | 否 | String | 空 | 接收通知的用户 ID 或群组 ID（可通过 `@userinfobot` 获取） |

---

### 2. 运行时环境变量与 Workflow 输入

| 变量名 | 生效位置 | 类型 | 默认值 | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| `SKIP_JITTER` | 环境变量 | `"true"` / `"false"` | `"false"` | 是否跳过启动前的 1~8 分钟随机延迟。定时触发默认 `false`；手动触发时可在页面输入 `skip_jitter` 设为 `true` 立即执行 |

---

### 3. `VEKTAL_ACCOUNTS` 账号对象字段说明

`VEKTAL_ACCOUNTS` 必须是一个合法的 **JSON 数组**（`[ {...}, {...} ]`），数组中每个对象代表一个独立账号：

| 字段名 | 必填 | 类型 | 默认值 | 说明 |
| :--- | :---: | :---: | :---: | :--- |
| `username` | **是** | String | 无 | VektalNodes 面板登录邮箱或用户名 |
| `password` | **是** | String | 无 | VektalNodes 面板登录密码 |
| `node` | **是** | String / Object | 无 | 该账号专属的代理节点（严禁留空，且多账号请绑定不同出口 IP）。支持分享链接或原始 `sing-box` outbound JSON 对象 |
| `name` | 否 | String | 同 `username` | 账号自定义备注名，用于日志与 Telegram 通知展示 |
| `server_id` | 否 | String | `""` | 服务器控制台 URL 末尾的 8 位 ID（如 `/server/ec718ee5` 中的 `ec718ee5`）。**留空 `""` 会自动遍历该账号首页的所有服务器** |
| `timezone` | 否 | String | `"Asia/Singapore"` | 浏览器时区（IANA 格式，如 `Asia/Tokyo`、`Europe/London`、`America/Los_Angeles`），建议与节点地区一致 |
| `locale` | 否 | String | `"en-US"` | 浏览器语言环境（如 `en-US`、`en-GB`、`ja-JP`） |

---

### 4. `VEKTAL_ACCOUNTS` 完整配置示例

```json
[
  {
    "name": "账号1-SG",
    "username": "user1@example.com",
    "password": "your_password_1",
    "server_id": "ec718ee5",
    "timezone": "Asia/Singapore",
    "locale": "en-US",
    "node": "vless://uuid-here@sg.example.com:443?security=reality&sni=[www.microsoft.com](https://www.microsoft.com)&fp=chrome&pbk=public_key_here&sid=short_id_here&type=tcp&flow=xtls-rprx-vision#SG-Node"
  },
  {
    "name": "账号2-JP",
    "username": "user2@example.com",
    "password": "your_password_2",
    "server_id": "",
    "timezone": "Asia/Tokyo",
    "locale": "en-US",
    "node": "hy2://password-here@jp.example.com:443?sni=jp.example.com&insecure=0#JP-Node"
  },
  {
    "name": "账号3-US",
    "username": "user3@example.com",
    "password": "your_password_3",
    "server_id": "",
    "timezone": "America/Los_Angeles",
    "locale": "en-US",
    "node": "vmess://eyJ2IjoiMiIsInBzIjoiVVMiLCJhZGQiOiJ1cy5leGFtcGxlLmNvbSIsInBvcnQiOiI0NDMiLCJpZCI6InV1aWQiLCJhaWQiOiIwIiwibmV0Ijoid3MiLCJ0eXBlIjoibm9uZSIsImhvc3QiOiJ1cy5leGFtcGxlLmNvbSIsInBhdGgiOiIvd3MiLCJ0bHMiOiJ0bHMifQ=="
  }
]
```

> **提示**：填写入 GitHub Secret 前，建议先用 JSON 校验工具检查语法（注意最后一项后面不要多逗号）。

---

### 5. 支持的代理节点协议与参数

| 协议前缀 | 支持参数 |
| :--- | :--- |
| `vless://` | `flow`、`security` (`none`/`tls`/`reality`)、`sni`、`host`、`fp`、`pbk`、`sid`、`allowInsecure`、`type` (`tcp`/`ws`/`grpc`)、`path`、`serviceName` |
| `vmess://` | 标准 Base64 JSON：`add`、`port`、`id`、`aid`、`scy`、`tls`、`sni`、`host`、`allowInsecure`、`net` (`tcp`/`ws`/`grpc`)、`path` |
| `hy2://` / `hysteria2://` | `sni`、`insecure`、`obfs=salamander`、`obfs-password` |
| `trojan://` | `sni`、`allowInsecure`、`type=ws`、`path`、`host` |

---

> **提示**：填写入 GitHub Secret 前，建议先用 JSON 校验工具检查语法（注意最后一项后面不要多逗号）。

---

### 5. 支持的代理节点协议与参数

| 协议前缀 | 支持参数 |
| :--- | :--- |
| `vless://` | `flow`、`security` (`none`/`tls`/`reality`)、`sni`、`host`、`fp`、`pbk`、`sid`、`allowInsecure`、`type` (`tcp`/`ws`/`grpc`)、`path`、`serviceName` |
| `vmess://` | 标准 Base64 JSON：`add`、`port`、`id`、`aid`、`scy`、`tls`、`sni`、`host`、`allowInsecure`、`net` (`tcp`/`ws`/`grpc`)、`path` |
| `hy2://` / `hysteria2://` | `sni`、`insecure`、`obfs=salamander`、`obfs-password` |
| `trojan://` | `sni`、`allowInsecure`、`type=ws`、`path`、`host` |
| 原生 JSON 对象 | 任意合法的 `sing-box` `outbound` 配置（适用于 AnyTLS、ShadowTLS、WireGuard 等特殊协议） |

---

## 部署与运行

### 1. 创建私有仓库
**强烈建议设为 Private（私有）仓库**，将上述文件上传至仓库根目录及 `.github/workflows/` 目录，并按上文配置好 GitHub Secrets。

### 2. 手动触发测试
1. 进入仓库顶部 **Actions** → 左侧选择 **VektalNodes KeepAlive**。
2. 点击右侧 **Run workflow**，保持 `skip_jitter` 为 `true`，点击绿色按钮立即执行。
3. 等待约 1~2 分钟，在 Telegram 查看巡检报告与控制台截图。

### 3. 本地调试（可选）
确保本地已安装 Python 3.11+ 和 `sing-box`：

```bash
pip install -r requirements.txt
patchright install chromium

export VEKTAL_ACCOUNTS='[{"name":"test","username":"xxx","password":"xxx","node":"vless://..."}]'
export TG_BOT_TOKEN="你的Token"
export TG_CHAT_ID="你的ChatID"
export SKIP_JITTER="true"

python main.py
```

---

## 可调参数参考（代码内默认风控参数）

如需调整运行频率或等待时长，可直接修改对应文件：

| 参数项 | 所在文件 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 定时 Cron 表达式 | `.github/workflows/keepalive.yml` | `17 1,13 * * *` | 对应北京时间（UTC+8）每天 `09:17` 和 `21:17` |
| 启动随机延迟 | `main.py` | `60 ~ 480` 秒 | 打散固定定时触发时间特征 |
| 账号间冷却间隔 | `main.py` | `20 ~ 45` 秒 | 避免多账号连续密集请求 |
| 控制台状态同步等待 | `browser_worker.py` | `8 ~ 12` 秒 | 等待 Wings WebSocket 同步真实运行状态 |
| 点击开机后截图等待 | `browser_worker.py` | `10 ~ 15` 秒 | 等待启动日志刷出后再截取最终状态图 |

---

## 常见问题排查

- **提示 `风控保护触发：代理出口 IP 与本机直连 IP 一致`**
  - 代理节点未生效或未正确路由，脚本已强制拦截。请更换可用节点。
- **提示 `sing-box 启动失败`**
  - 节点链接格式有误或包含特殊参数，建议将该节点的原生 `sing-box` outbound JSON 直接填入 `node` 字段。
- **提示 `登录失败（密码错误或触发验证码）`**
  - 查看 Telegram 收到的截图：若出现 Cloudflare 人机验证，说明该代理节点 IP 风控分过高，请更换纯净度更高的落地节点。
- **提示 `检测到 Offline，但未找到可点击的 Start 按钮`**
  - 页面加载缓慢或面板前端主题更新导致按钮定位失效，结合 Telegram 截图确认页面实际渲染情况即可。

---

## 免责声明

- 请确保每个账号绑定独立出口 IP 的代理节点，切勿多账号共用同一节点。
- 本项目仅供个人服务器保活与自动化学习使用，请合理设置频率并遵守平台服务条款。
