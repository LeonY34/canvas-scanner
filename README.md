# Canvas Scanner

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](./LICENSE)

监控一门课的交大课堂直播，区分当前课程签到码和其他二维码。Python 3.12+，使用 uv 管理依赖。默认只预览。仅在课程允许、本人有权限并实际参与课堂时启用提交。

## 先离线验证

```sh
uv sync --locked
uv run pytest -q
uv run canvas-scanner --video sample.mp4 --course 42
```

前两条命令完成安装和测试。第三条可选，将 sample.mp4 换成自己的本地视频，42 换成预期的数字 courseCode。本地视频只输出识别结果，不会签到、推送或写入正式状态库。测试套件自行生成同时包含问卷和签到二维码的 MP4，用模拟接口检查结果，用本机回环服务验证通知格式。

## 直播和通知

运行前按需通过进程环境提供下列配置。不要把凭据或带签名的直播地址提交到 Git、粘贴到聊天或写进命令行参数。项目不自动加载 .env。

| 变量 | 用途 |
| --- | --- |
| LIVE_URL | 已获授权的 HTTPS 直播媒体地址，例如 PPT 视角的 HLS 流。Canvas 课程网页不能直接播放 |
| NTFY_URL | ntfy 根地址。同机可用 http://127.0.0.1:8080，远端使用 Tailscale Serve 提供的 HTTPS 地址 |
| NTFY_TOPIC | 专用私有主题，例如 canvas-alerts |
| NTFY_TOKEN | 具有该主题写权限的 ntfy 访问令牌 |
| SJTU_AUTH | 仅提交模式需要本人有效的移动课堂 Authorization 值。与 Canvas API Token 不同 |

```sh
# 测试通知，手机锁屏时确认能及时收到
uv run canvas-scanner --test-notify

# 直播预览，识别到任何二维码都会推送提醒
uv run canvas-scanner --live --course 42 --notify
```

### ntfy 与 Tailscale

1. 在监控主机运行 [ntfy](https://docs.ntfy.sh/config/)，监听 127.0.0.1:8080。打开身份验证并设置 `auth-default-access: deny-all`。分别给发布端和手机分配该主题的写、读权限。
2. 检查现有的 `tailscale serve status` 配置。若默认 HTTPS 端口空闲，可以用 `tailscale serve --bg 8080` 将服务开放给有访问权限的 tailnet 设备。限制访问范围到自己的设备。详见 [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)。
3. 手机上连接 Tailscale，在 ntfy 客户端添加 Serve 输出的 HTTPS 服务器地址和订阅账号，订阅相同主题。发送测试通知，并在切换 Wi-Fi、蜂窝网络及锁屏后分别确认送达。
4. [Android 即时送达](https://docs.ntfy.sh/subscribe/phone/#instant-delivery)使用前台服务。[iOS 即时通知](https://docs.ntfy.sh/config/#ios-instant-notifications)需配置外部唤醒服务与 APNs，手机还要能经 Tailscale 连接自建服务器获取内容。Tailscale 直连失败可能走中继。

### 可选的真实提交

`--live --submit` 会对真实考勤记录产生影响。只使用本人获准访问的当前课程直播。程序检查二维码的课程字段，但无法自行判断提供的媒体是否正在直播。请先用预览确认课程、画面和通知，再明确指定接口版本。示例仅展示参数组合。

```sh
uv run canvas-scanner --live --course 42 --notify --submit --api-version 1
```

两个社区项目使用不同接口路径。版本 1 参考 [sjtu-canvas-reminder](https://github.com/determine123/sjtu-canvas-reminder/blob/main/auto-sign.js)，版本 2 参考 [AutoCanvas](https://github.com/Milvoid/AutoCanvas/blob/main/autocanvas/attendance.py)。两种路径都未用真实账户验收。程序不会自动切换接口、模拟定位、处理额外验证或续期登录。版本 1 的参考实现还会携带浏览器 Cookie，本程序只发送 Authorization，学校若要求额外会话则需人工处理。

## 处理规则

- PyAV 解码视频，每秒约取两帧交给 ZXing-C++，忙时只保留最新采样。视频仍需解码，整体负载取决于编码、分辨率和并发数。直播断流后每 3 秒重连原地址。地址过期时需手动更新并重启。目前没有自动查课表、发现直播或刷新签名地址的功能。
- 仅匹配交大移动课堂指定 HTTPS 主机和扫码路径，三个必填字段均须唯一、格式合法，courseCode 必须匹配当前配置。程序仅请求固定学校接口。其余二维码一律不访问，提醒查看直播。预览模式按二维码完整原文区分链接，参数变化也会立即提醒。同一链接从上次提醒起满 60 秒且再次扫到时提醒，离开画面后不会定时空发。提醒显示域名、可识别的路径和六位摘要编号，隐藏参数值和未知路径。提交模式下签到事件仍按点名编号处理。
- 每门课每个 signHistoryId 最多三次，轮换二维码共享计数。收到明确成功回执后立即通知。连接未建立时短暂退避并等待后续画面，码过期时只尝试新码。连续三次失败或 8 秒内没有可用的新画面或新码，提醒人工处理。
- 要求登录、定位、验证、提交后读超时、回执不确定时立即提醒人工核对。中途崩溃后，使用相同状态库重启会提醒核对上次未完成的提交。
- SQLite 保留事件状态和未送达的通知。通知失败独立退避重试，最多间隔 60 秒，开启通知并重启后继续发送。ntfy 接收回执不保证手机已读，网络中断时可能有迟到或重复通知。通知不会再次触发签到。
- 每个监控实例使用独立的状态库。默认路径为 runtime/events.sqlite3，可用 `--state` 指定。单个状态库仅供一个进程和固定的通知接收方使用，切换账号或接收方请更换路径。

## 许可证

本项目采用 [MIT + NO CLAUDE（MITNC-1.0）](./LICENSE)。使用或再分发时，请留意第 2 条对 Anthropic 及其关联方的授权限制。
