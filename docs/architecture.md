# 路由、会话与画面协议 v1

## 路由和隔离

一个服务实例管理一个 ADB Server 下的多个设备。`adb.server_socket` 为 `inherit` 时以守护进程的 `ADB_SERVER_SOCKET` 为准，未设置按空字符串；显式指定时客户端环境必须匹配。两端的键为 `hex_lower(SHA256(UTF8(server + NUL + serial)))`。不猜测缺失的设备，不根据 IPC 自动 connect。仅 `devices` 内明确启用项接受唤醒，`-s` 优先于 `ANDROID_SERIAL`。不同网络命名空间中同名端点未必相同；必须由部署者保证实际路由一致。

`adb.forward_host` 是 **ADB Server 所在主机动态转发端口的可达地址**，不是 Android 地址。推荐在同一网络命名空间走回环。远端 ADB Server 若仅对其自己的回环提供转发，改变此字段不能突破该限制，应将服务移至该主机或建立受保护的网络路径。自定义网段还需调整 systemd 地址白名单；不要向公网公开 ADB 监听端口。

## 运行时与 IPC

主进程持有 `runtime_root/daemon.lock`。启动时撤销旧帧，根据 `sessions/*.video.json` 尝试恢复配置中仍可识别的残留映射。会话 `sleeping → pending → starting → streaming → stopping → sleeping`。失败进入带抖动的指数退避，初始 500 ms，上限 10 s。只有截图或显式唤醒续期；重连、指标、预览不续期。忙时最多运行 `runtime.max_active_devices` 个 Worker，余下等待空位或超时；请求照常回退。新唤醒不会打断同设备的清理。完全休眠时阻塞等 IPC，无视频轮询。SIGINT/TERM 先撤销心跳，通知子进程清理并等待退出；断网时不能保证设备立即可达，需保留恢复记录，见 [视频说明](video.md)。

`runtime_root` 默认 `/run/adb-stream-gateway`。AF_UNIX/SOCK_DGRAM，UTF-8 JSON，每包不超过 1024 字节。示例：`{"v":1,"op":"wake","device":"<64位小写十六进制键>"}`。`control.sock` 接受 wake、touch（仅续期）及 metric；`admin.sock` 接受 sleep 和 restart。由 Linux 组权限隔离，非阻塞尽力送达，无响应包。控制客户端发送成功不等价于已就绪，需查询 `status.json`。指标为提示信息，不能用于授权或审计。多使用者应属于同一信任域：read 组可看到全部已启用设备，不提供租户隔离。

`status.json` 原子替换，包含主 PID、按键组织的 devices 和 metrics；状态变化和活跃时约每秒更新。`hits`、`fallbacks`、`fallback_reasons`、`avg_hit_ms` 为客户端成功上报的计数和命中路径平均时间（不含进程启动及 stdout 写出）；`stream_bytes_total` 为已采样的视频字节，不含 ADB 其他流量。无配置、未匹配、IPC 不通等不会产生服务端指标。日志输出 JSON 到 stderr/journald：wake、first_frame、fallback、metrics、stop、sleep、stream_error、reconnect 等，以键的前 12 位关联。只记录错误类型，不记录 argv、截图、完整 serial 或凭证。

## 发布与只读预览

流握手、完整包解码及单槽覆盖见 [视频说明](video.md)。发布端对最新解码 BGR 帧执行策略，再用 OpenCV PNG 压缩级别 1 编码一次，避免为每个读取者重复编码。目录为 `runtime.cache_root/<key>`，默认在 `/dev/shm/adb-stream-gateway`。先在同目录原子发布不可变 `frame-<session_id>-<frame_id>.png`，再替换 `meta.json`（会话随机数、序号、宽高、发布单调时钟、lossless_required），最后移除旧文件。打开文件的读者不受 unlink 影响，错过文件的客户端短暂重试。每个活动槽的当前帧与新帧合计上限为 `max_cache_bytes / max_active_devices`，另需预留元数据、已打开旧文件和独立解码内存。单帧上限 64 MiB、16777216 像素、单边 16384。超限停止发布并回退。

`alive` 含相同 `session_id` 和 Linux CLOCK_MONOTONIC 的 `monotonic_ns`。首次发布、活动抽样及静态健康回调驱动心跳，不按图片 mtime 过期。客户端校验前后心跳、会话、PNG 完整性；冷等、轮询、心跳时限分别为 `client.cold_wait_ms`、`poll_interval_ms`、`heartbeat_timeout_ms`。推荐 250/10/3000；静态约每秒心跳，阈值过低会频繁误退。主机和容器需共享同一单调时钟基准。静态下即使 ADB 探测成功也不能完全排除编码器冻结，请做画面变化验收。

已安装环境的可信预览程序可将 `/opt/adb-stream-gateway` 加到 Python 搜索路径；预览只读，无隐式保活，返回流 PNG 或 None，不触发策略要求的原生截图：

```python
import os
from pathlib import Path
from asg.cache import preview
from asg.config import device_key

key = device_key(os.getenv('ADB_SERVER_SOCKET', ''), os.environ['ANDROID_SERIAL'])
data = preview(Path('/dev/shm/adb-stream-gateway') / key)
```

控制层当前固定 `control=false`。`worker.run` 的 transport 接口为 `stream(cfg, device, key, stop, on_frame)`；未来双通道实现应自行协商控制 socket、坐标与生命周期，在独立受权限约束的控制 IPC 上接入，不能把任意命令交给 ADB。MaaTouch 的长连接事件无法由一次性 Wrapper 观察，需要视频时显式 wake。

## 调参和选择性无损

`devices[]` 浅覆盖 `defaults`，策略对象整体替换。原始分辨率 `max_size=0`，避免缩放；`max_fps` 是上限，`video_bit_rate` 是目标 bit/s，`keyframe_interval_sec` 是编码器请求值，设备可能忽略。建议以 15 FPS、12000000 bit/s、2 秒开始；低带宽试 10/4000000/3，小图标试 15/24000000/1，并用模板矩阵比较。指定 `video_encoder` 时仅填设备 MediaCodec 名，连续启动失败重试使用平台默认。不要以码率代替识别测试。H.264 色度抽样和色彩转换不可逆，即使输出 PNG 也不代表源图无损。

默认 `policy.enabled=false`。将自有锚点裁图放入配置同级的 `templates/`，由 root 管理并让服务只读。下面的对象放入目标设备的 `policy` 字段：

```json
{
  "enabled": true, "type": "template", "reference_size": [1280,720],
  "rules": [{"roi": [420,180,440,300], "template": "precision-dialog.png", "threshold": 0.95, "action": "native"}]
}
```

ROI 为参考尺寸下 `[x,y,width,height]`，模板须能放入其中。将局部区域映射到参考分辨率只用于判断；在所有候选位置取 `1 - RGB均方根误差/255` 的最大值，任一规则达到阈值即对这帧的每次请求执行原生截图。与验收脚本的相关系数不是同一指标。宽高比偏离超过 2% 也保守回退。若模板不可用或策略报错，该设备不会发布不可信图，修正配置后重启。扩展时在 `daemon/asg/policy.py` 实现 `native(bgr) -> bool` 并静态注册到 REGISTRY，不从配置动态加载代码。
