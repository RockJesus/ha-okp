<p align="center">
  <img src="custom_components/okp_cloud/brand/logo.png" alt="OKP" width="128">
</p>

# OKP 扫地机器人（OKP Cloud）

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=RockJesus&repository=ha-okp&category=integration"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="在 HACS 中打开" height="40"></a>
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=okp_cloud"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="添加到我的 Home Assistant" height="40"></a>
  <a href="https://github.com/RockJesus/ha-okp/releases/latest"><img src="https://img.shields.io/badge/%E4%B8%8B%E8%BD%BD-%E6%9C%80%E6%96%B0%E7%89%88%E6%9C%AC-41BDF5?style=for-the-badge&logo=github" alt="下载最新版本" height="40"></a>
</p>

[![GitHub Release](https://img.shields.io/github/v/release/RockJesus/ha-okp?style=flat-square)](https://github.com/RockJesus/ha-okp/releases/latest)
[![HACS](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=flat-square)](https://hacs.xyz/)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.6+-%23049cdb?style=flat-square&logo=home-assistant&logoColor=white)](https://www.home-assistant.io/)
[![Last Commit](https://img.shields.io/github/last-commit/RockJesus/ha-okp?style=flat-square)](https://github.com/RockJesus/ha-okp/commits/main)

通过 **OKP 云账号（用户名 + 密码）** 把 OKP / 乐帆（Lefant）扫地机器人（如 **OKP K5 Ultra**）接入 Home Assistant，无需本地密钥、无需第三方中转。

> **怎么用这三个按钮**
>
> - **在 HACS 中打开** —— 跳到你家 HA 的 HACS 页面并定位到本仓库，直接点下载
> - **添加到我的 Home Assistant** —— 装好并重启后点它，直接弹出账号密码配置窗，省得在集成列表里翻
> - **下载最新版本** —— 手动安装用，跳到 GitHub Releases
>
> 前两个是 My Home Assistant 的官方跳转：链接里只有仓库名，**不含你的 HA 地址**，打开时由你的浏览器从本地存储里认出实例，不会泄露给第三方。

## ✨ 功能

- 🔐 **用户名 + 密码登录** OKP 云（`api-cn.okplife.com`），自动完成请求签名与令牌管理
- 🏠 自动发现账号下的家庭与扫地机器人设备
- ⚡ **实时推送**：像 App 一样保持一条 CoolKit WebSocket 长连接，机器上报的状态 1 秒内进 HA（清扫中尤其明显）；断线自动重连，连不上就退回轮询，功能不受影响
- 📡 3 分钟状态轮询兜底：电量、清扫状态、工作状态、故障码、信号强度、固件版本、清扫面积/次数、定时任务摘要、最近清扫时间、固件更新检查等
- 🎮 完整控制：开始清扫 / 暂停 / 停止 / 三档吸力（安静 · 标准 · 强力）/ 回充 / 地毯增压开关；清扫模式选择器的真实指令键尚在标定（见「已知限制」）
- 🕹️ **手动遥控**：像 App 摇杆一样前后左右点动（5 个按钮），也可用 `okp_cloud.move` 服务按住指定时长或按住不放；松开由集成负责，超时会自动松开
- 🗺️ 清扫地图（camera 实体，PNG 渲染，5 分钟探测 / 30 分钟自动刷新）
- 🔄 CoolKit 令牌过期自动静默刷新；**不自动密码重登**（OKP 云单会话，重登会顶掉手机 App）——令牌彻底失效时自动弹窗重新认证
- 💾 云端离线时保留最后已知状态（实体永不 `unavailable`）

## 📦 安装

### 方式一：HACS（推荐）

本仓库已收录进 **HACS 默认仓库**（[hacs/default#13225](https://github.com/hacs/default/pull/13225)，2026-11-04 合并），**不需要添加自定义仓库**：

1. 点上面的 **「在 HACS 中打开」** —— 或者手动：HACS → 搜索 **OKP 扫地机器人**（或 OKP Cloud）
2. 下载并安装
3. 重启 Home Assistant
4. 点 **「添加到我的 Home Assistant」** 直接开始配置；也可手动「设置 → 设备与服务 → 添加集成」→ 搜索 **OKP 扫地机器人**

> 若搜索不到，先确认 HACS 本体已更新（HACS → 「更新」里升级 HACS 后重启）；旧版 HACS 的默认仓库列表是缓存的。
>
> 早期版本曾要求「自定义仓库」方式添加。**已经添加过的请照旧使用**，不必删除——同一个仓库同时以两种身份登记时，HACS 可能列出两条，删掉自定义的那条即可，实体与配置条目不受影响。

### 方式二：手动安装

1. 下载最新 [Release](https://github.com/RockJesus/ha-okp/releases/latest) 源码包
2. 解压出 `custom_components/okp_cloud` 目录，放入 `config/custom_components/`
3. 重启 Home Assistant

## ⚙️ 配置

点顶部的 **「添加到我的 Home Assistant」** 一键进入配置向导；或手动「设置 → 设备与服务 → 添加集成」→ 搜索 **OKP 扫地机器人**。

输入 OKP App 的**账号（手机号）**与**密码**，提交即自动完成登录、家庭与设备发现。

后续若令牌失效可在集成上点「重新认证」，或「重新配置」更换账号。

## 📡 局域网自动发现

OKP 云是 CoolKit 贴牌，扫地机和易微联（eWeLink）设备一样，会在局域网里通过 mDNS（`_ewelink._tcp`，端口 8081）广播自己的设备 ID。集成声明了该服务类型，所以：

- **首次安装**不用手动搜集成名：设备会出现在「设置 → 设备与服务」的**已发现**列表里，点一下即可开始；
- 发现卡片会先显示设备名、型号与 IP 让你确认，确认后仍要输入 OKP 账号密码 —— 发现只负责「认出这台机器」，真正接入哪些设备以云端账号为准，不会凭 mDNS 自己建条目；
- 已经在集成里的设备会被**静默忽略**，不会重复弹卡；集成配好之后，家里其他 CoolKit/易微联设备（插座、传感器等）也不会再来打扰；
- 局域网发现只是入口，控制与状态仍走 OKP/CoolKit 云（`iot_class: cloud_push`），两条通道互不影响。

排查时把日志级别调到 `debug` 并搜索 `OKP zeroconf`，会打印服务名、型号、IP、端口和 TXT 键名。

## 🧹 实体（设备：OKP K5 Ultra）

| 实体 | 类型 | 说明 |
| --- | --- | --- |
| `vacuum.okp_cloud_*` | 扫地机 | 清扫状态 / 电量 / 吸力档位 / 控制 |
| `select.okp_cloud_*_mode` | 选择器 | 清扫模式（智能/随机/沿边/螺旋；写指令暂未标定，见「已知限制」） |
| `switch.okp_cloud_*_carpet_booster` | 开关 | 地毯增压（可控制） |
| `sensor.okp_cloud_*_work_state` | 传感器 | 工作状态（清扫/回充/暂停/待机） |
| `sensor.okp_cloud_*_clean_mode` | 传感器 | 清扫模式（smart/random/wall_follow/spiral） |
| `sensor.okp_cloud_*_rssi` | 传感器 | 信号强度（dBm，诊断） |
| `sensor.okp_cloud_*_fault_code` | 传感器 | 故障码（诊断） |
| `sensor.okp_cloud_*_firmware_version` | 传感器 | 固件版本（诊断） |
| `sensor.okp_cloud_*_cleaning_area` | 传感器 | 清扫面积 |
| `sensor.okp_cloud_*_cleaning_times` | 传感器 | 清扫次数 |
| `sensor.okp_cloud_*_battery` | 传感器 | 电量（%） |
| `sensor.okp_cloud_*_dp31` | 传感器 | 数据点 dp31（诊断） |
| `sensor.okp_cloud_*_last_clean_start` | 传感器 | 上次清扫开始（诊断） |
| `sensor.okp_cloud_*_last_clean_end` | 传感器 | 上次清扫结束（诊断） |
| `sensor.okp_cloud_*_ui_active` | 传感器 | 界面活跃值（诊断） |
| `sensor.okp_cloud_*_call` | 传感器 | 呼叫计数（诊断） |
| `sensor.okp_cloud_*_timers` | 传感器 | 定时任务摘要（诊断） |
| `sensor.okp_cloud_*_online` | 传感器 | 在线状态（诊断） |
| `camera.okp_cloud_*_cleaning_map` | 摄像头 | 清扫地图（PNG 渲染） |
| `sensor.okp_cloud_*_firmware_update` | 传感器 | 固件更新检查（OTA，有新版时显示目标版本，否则「已是最新」） |
| `sensor.okp_cloud_*_realtime` | 传感器 | 实时推送通道状态（诊断，见下） |
| `button.okp_cloud_*_move_*` | 按钮 | 手动遥控：前进 / 后退 / 左转 / 右转 / 松开（每次 0.5 秒点动） |

> 扫地机实体还附带扩展属性：`work_state`、`clean_mode`、`fault_code`、`rssi`、`firmware_version`、`cleaning_area`、`cleaning_times`、`carpet_booster`、`online`、`last_error`。

## ⚡ 实时推送

集成会像 App 一样，向云端的区域节点开一条 WebSocket 长连接（`dispatch/app` → `wss://…/api/ws` → `userOnline`），
设备每次上报的 dp 变化立刻合并进实体状态，**不再等 3 分钟轮询**。这条通道是只读的——所有控制仍然走
HTTP 接口，所以它不可能把机器人置成 App 里做不出来的状态。

3 分钟轮询并未取消，仍然是兜底：连接断了、被路由器掐了、账号会话异常，都只是"慢回 3 分钟"，实体照常工作。
连续推送时也至少每 15 分钟强制做一次 HTTP 读取，保证令牌续期、地图刷新、OTA 检查不会饿死。

`sensor.okp_cloud_*_realtime` 会显示当前通道状态：`connected` 已连接 / `connecting` 连接中 /
`disconnected` 断线重连中 / `error` 连接失败（仍在轮询） / `disabled` 未启用。属性里有
`host`（当前节点）、`device_pushes`（收到的设备推送条数）、`last_push_at`、`last_poll_at`、`last_error`。

如果测试发现这条连接和手机 App 抢会话（打开 App 后推送变 `error` 或反复重连），在
**「设置 → 设备与服务 → OKP 扫地机器人 → 配置」** 里关掉「启用实时推送」即可，其他功能完全不变。

## 🕹️ 手动遥控

App 的摇杆在协议层就是按压/松开两件事：按住某个方向时写 `{"move": 0..3}`，手指抬起写 `{"move": 4}`。
集成把它拆成两层，方便点按也方便做真正的摇杆：

- **五个按钮**（`button.okp_cloud_*_move_forward` 等）：每次点击 = 0.5 秒点动，适合「把它从餐桌底下挪出来」这种微调
- **`okp_cloud.move` 服务**：`direction` 选方向、`duration` 选按住多久（上限 10 秒）；`duration: 0` 表示一直按住，
  直到再发一次 `direction: stop`

```yaml
# 一次 1.5 秒的前进
action: okp_cloud.move
data:
  direction: forward
  duration: 1.5

# 摇杆式：按住走、松手停（例如按下时发这个，抬起时发 direction: stop）
action: okp_cloud.move
data:
  direction: left
  duration: 0
```

**松开这件事集成会兜底**：给了 `duration` 就一定会在结束时（包括服务调用被中断）发 `{"move": 4}`；
`duration: 0` 的按住状态也有关机保护——超过 10 秒没人松开，集成会自动松开并在日志里提醒一句，
所以不会出现「卡片关了、机器还在跑」的情况。同一时刻只允许一路按压，重入的调用会被串行化。

关于方向值：`0/1/2/3` 对应前后左右是**厂商约定**，尚未在真机上核对。如果你发现某个按钮方向不对，
先用 `value:` 传原始值试（`0`–`3` 方向、`4` 松开），确认后告诉我，我把映射表改掉。

怎么确认「到底发出去的是什么」：`move` 是**命令位**，设备执行但不回报——在线报文中只有 App 写的
`userAgent:"app"` 帧，从来没有设备回传 `move`，所以 `sensor.okp_cloud_*_movement_state` 基本恒为 `4`。
集成把最近一次发出去的命令放在扫地机实体的 `remote_move` 属性里（`value` / `direction` / `at`），
点一下「前进」再去看它，就知道实际发的是 `0`；配合机器人的实际动作就能校准映射。

## 🧪 原始 dp 读写（排障）

云端协议只公开了一部分 dp，遇到「某个按钮做的是另一件事」这类问题时，猜没用，
`okp_cloud.set_dp` 服务直接读写设备上报的原始 dp：

```yaml
# 只读：不传 params，返回该设备当前上报的全部 dp
action: okp_cloud.set_dp
response_variable: dp
data: {}

# 写入：键是 dp 名，值是标量
action: okp_cloud.set_dp
data:
  params:
    charge: 1
```

只能写标量（布尔 / 数字 / 字符串），嵌套对象不支持；写入由云端校验，设备不认识的
dp 名会被拒绝并返回原因。多台机器人时用 `device_id` 指定目标（即实体 ID 中间那段
CoolKit 设备 ID）。

## 🎛️ 支持设备

- **OKP K5 Ultra**（实测，CoolKit / ThingClips 云）
- 其他 OKP / 乐帆云账号下的扫地机理论上兼容（协议相同）

## 🔧 技术说明（协议要点）

<details>
<summary>点击展开</summary>

- 登录：`POST /v5/client/login-with-password`（`password` + `account`）
- 签名：`MD5(client-id=...&timestamp=<ms>&key=...)`——算法与 App 客户端 `TokenInterceptor` 一致，43/43 个在线请求复算命中
- 设备：`/v2/home/list` → `/v9/home/device-list` → `/v5/home/device-detail-info`
- 令牌：`GET /v1/coolkit/get-user-info`（okplife，带签名头）换取 CoolKit `at`/`rt`/`apikey`；
  续期走 `POST cn-apia.coolkit.cn/v2/user/refresh`（body `{"rt":…}`，且**必须**带 `Authorization: Bearer <hex>`）
- 状态：`POST cn-apia.coolkit.cn/v2/device/thing`（body `{"thingList":[…]}`）
- 控制：在实时 WebSocket 上发 `{"action":"update","apikey","deviceid","params":{…},"selfApikey","sequence","userAgent":"app"}`，云端回同 `sequence` 的 `{"error":0,…}` 确认
- 实时：`GET cn-dispa.coolkit.cn/dispatch/app` 取节点 → `wss://<domain>:443/api/ws` →
  发 `{"action":"userOnline","apikey","appid","at","version":8}` → 回 `{"error":0,"config":{"hbInterval":145}}` →
  约每 72 秒发文本 `ping` 收 `pong`；设备上报为 `{"action":"update","userAgent":"device","params":{…}}`

</details>

## ⚠️ 已知限制

- **回充**：App 的「回充」按钮在 CoolKit 实时通道下发状态机指令 `{"mode": 2}`（回充中），设备随后上报 `wstate:4, mode:2`；控制一律经 WebSocket `update` 帧下发，HTTP 状态端点会被网关拒绝。若点击后机器没动，先用 `okp_cloud.set_dp` 确认设备在线（离线时任何写入都会被云端拒绝，返回 4002）
- **清扫模式选择器**：本机 `mode` 数据点是状态机（0 待机 / 1 清扫 / 2 回充），并非清扫模式选择；真实的智能/随机/沿边/螺旋指令键尚未标定，该选择器暂不接受写入，标定后再开放
- **暂停 = 停止清扫**（`sweep=0`），与 App 行为一致
- 密码保存在 HA 配置存储（`.storage/`）中，仅用于首次配置/重新认证时登录；运行中不使用密码
