# 视频会话：scrcpy-server 3.3.3

仅在设备被唤醒时运行。网关没有启动桌面客户端，不需要显示服务，不提供任意 shell 接口；`audio=false`、`control=false`，不创建额外音频、控制通道。触控继续使用原生 ADB。本实现针对 **Linux + 现代 Android platform-tools**，设备 shell 需支持 `app_process`、`sha256sum`、`tr`、`head` 及读取同 UID 进程的 `/proc/<pid>/cmdline`。需要已授权且允许推送文件和录屏的设备；受保护的画面可能为黑屏。

## 安装与信任边界

从仓库根目录执行，参数是**文件路径**，默认 `build/scrcpy-server`：

```sh
sh scripts/fetch-scrcpy.sh build/scrcpy-server
sha256sum build/scrcpy-server
```

对应 [Genymobile 官方发布](https://github.com/Genymobile/scrcpy/releases/tag/v3.3.3) 的 `scrcpy-server-v3.3.3`，SHA-256 `7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0`。请将校验过的文件安装到 `scrcpy.server_path`，建议 root 所有、0644、父目录不可由服务用户写入。脚本只经 HTTPS 下载，校验成功才原子替换；运行时不联网下载。Worker 在 push 前检查版本与完整摘要，启动前在 Android 再验摘要，错误即放弃，不尝试未验证的替代版本。升级时需同时审核协议、更新两个摘要常量与配置并回归测试。

`adb.server_socket=inherit` 使用守护进程的 `ADB_SERVER_SOCKET`，显式配置则覆盖子进程的该变量。所有命令通过 argv 指定 `-s SERIAL`；设备命令由固定模板构建，编码器参数经配置层白名单及 shell 引用。`forward tcp:0` 在 **ADB Server 所在主机** 分配端口；`adb.forward_host` 是 Worker 可连接该端口的主机，不是手机 IP。推荐 Server 与 Worker 同机、仅监听回环。远程 ADB 服务可能只绑定其本机回环，请使用受信任的私有网络命名空间或安全隧道，不要把 ADB 或无认证的视频转发暴露给公网。ADB 授权本身足以执行 shell；勿与不受信任的用户共享设备、ADB Server 或运行时目录。

## 帧协议和延迟

- 每次启动使用随机 31 位 `scid`，8 位小写十六进制补零，目标 `localabstract:scrcpy_<scid>`。先建立正向转发，再启动 `app_process`。TCP 成功不代表 server 已可用，等待 `00` dummy；早期 EOF 短暂重试。
- 明确关闭 `send_device_meta`，保留 `send_codec_meta` 及 `send_frame_meta`。握手后直接读取 12 字节大端 `h264 + uint32 width + uint32 height`，后续为 `uint64 flags_and_pts + uint32 size + size 字节负载`。最高位是参数集标识，次高位是关键帧标识。按长度分片读取，单包上限 32 MiB，累计参数集上限 1 MiB。
- 参数集（SPS/PPS）拼到下一访问单元前，含旋转后重新发出的参数集。直接 `av.Packet` → 单线程 `h264.decode`，设置 `low_delay`；不用需要下一帧起始码的 `parse()`，不为每帧 flush。Android [KEY_MAX_B_FRAMES](https://developer.android.com/reference/android/media/MediaFormat#KEY_MAX_B_FRAMES) 默认 0，不强制传入旧设备可能不认识的可选键。厂商编码器若自行重排或缓冲，宿主端不能保证零重排。
- 独立线程按顺序解码所有参考帧；只保留最新一张已解码图像。消费端按需转换 BGR24，发布慢时跳过中间画面，不随请求堆积帧队列。不跳过压缩流中的 P 帧；若长期解码不及实时，需降低 FPS/分辨率或增加 CPU。字节计数含握手和 scrcpy 帧头，不含底层 ADB/TCP 开销。
- `startup_timeout_sec` 从拉起 shell 后计到首帧；ADB 短命令另受 `command_timeout_sec` 限制。空闲帧边界允许无限静止；约每秒 `on_frame(None, total)` 维持心跳，静止约 3 秒探测一次设备 shell。EOF、半包停滞、首帧超时、shell 退出、解码错误及探测失败向上抛出，交由 Worker/主进程退避重连。流结束先 `on_frame(None, -1)` 失效缓存，随后清理。设备可应答但编码器完全冻结与真正静止无法仅靠数据静默可靠区分；探测不等价于像素新鲜度证明。休眠后不继续探测。

协议核对：[DesktopConnection](https://github.com/Genymobile/scrcpy/blob/v3.3.3/server/src/main/java/com/genymobile/scrcpy/device/DesktopConnection.java)、[Streamer](https://github.com/Genymobile/scrcpy/blob/v3.3.3/server/src/main/java/com/genymobile/scrcpy/device/Streamer.java)、[Options](https://github.com/Genymobile/scrcpy/blob/v3.3.3/server/src/main/java/com/genymobile/scrcpy/Options.java)、[SurfaceEncoder](https://github.com/Genymobile/scrcpy/blob/v3.3.3/server/src/main/java/com/genymobile/scrcpy/video/SurfaceEncoder.java)。

## 生命周期与故障恢复

每个设备 key 同时只允许一个 Worker。先原子保存 `runtime_root/sessions/<key>.video.json`，再 push 独立的 `/data/local/tmp/asg-<96 bit nonce>.jar` 并建立转发，获得端口后更新记录。远端以 `exec app_process / --nice-name=asg-<nonce>` 启动，PID 存在同前缀 `.pid` 文件中。使用自管清理而非 scrcpy 辅助清理进程。

结束时对照 `forward --list` 的 serial、端口和抽象 socket，只有三者匹配才移除；若在分配端口与保存端口之间崩溃，按 serial + SCID 唯一匹配恢复。ADB 没有条件删除 API，避免同时由外部工具重绑同一端口。远端仅在 PID 和随机进程名匹配时发送 TERM，必要时重新确认后 KILL，再删除本次两个文件；绝不使用 `pkill` 或 `forward --remove-all`。离线清理失败保留记录，后续 `cleanup()` 或下一次 `stream()` 启动前重试。此机制依赖运行时目录仍在、原 ADB 环境与设备配置可用；删除运行目录、重启清空 tmpfs 或更换 Server 前务必先正常停服并确认清理。若记录丢失，不猜测其他会话的资源归属。

## 画质和复测

优先 `max_size=0` 保持原分辨率；在带宽允许时提高 `video_bit_rate`，减少 `max_fps` 以提升单帧预算。`keyframe_interval_sec` 以 `video_codec_options=i-frame-interval:int=N` 传给 MediaCodec，过短会挤占码率；硬件实现可能忽略请求。`video_encoder=null` 由系统选择；强制指定不可用的编码器时会失败并回退原生截屏，请先恢复 `null`。H.264 常见 4:2:0 色度采样不是无损编码，提高码率不能完全恢复彩色小图标边缘；对识别关键 ROI 应实测并按需启用无损回退。

```sh
PYTHONPATH=daemon python3 -m unittest discover -s tests -p test_video.py -v
```

离线测试包含 PyAV/libx264 实际编解码和本地 socket，不需要 Android。上线前还应在每种 ROM/编码器组合上核对首帧、旋转、静止、网络中断重连、睡眠后进程与转发消失，以及其他 ADB 用户的转发仍可用。
