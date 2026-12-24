# 真机验收：先分清命中、回退和画面延迟

这里是操作规程，**不含真机实测结果**。从仓库根目录执行。准备独占测试机、已授权 Android 设备和已运行的网关；目标须在允许列表中并处于 `sleeping`。停止其他截图或保活客户端，保持屏幕亮、方向固定、原始分辨率，关闭无损策略，确认客户端和服务使用相同的 `ADB_SERVER_SOCKET`（包括是否设置）。不要在生产会话上跑。所有脚本都需要 Python 3.11+、NumPy 和 OpenCV，可在独立虚拟环境中安装 `numpy opencv-python-headless`。运行用户需要 ADB、读帧及 `asgctl sleep` 管理权限；闲置与画质测试还需读 `/proc`，画质矩阵应用需要系统管理权限。

```sh
# 离线：无需连接设备，不碰系统配置或服务
python -m unittest discover -s benchmarks -v
# 真机：先设置 SERIAL，再核对当前状态
/usr/bin/adb -s "$SERIAL" get-state
/usr/local/bin/asgctl status
```

公共参数 `--serial` 必填；`--native-adb /usr/bin/adb`、`--gateway-adb /usr/local/bin/adb-stream`、`--ctl /usr/local/bin/asgctl` 为默认路径。标准输出为 JSON Lines，可重定向保存，不存截图；模板文件名也会写入报告，避免敏感命名。**须检查退出码**；中途失败的部分数据不是通过报告。状态快照和 IPC 计数可能滞后或丢失，若不能核对请求数，测试失败，不能据此推断缓存命中。常规测试结束或抛错时尝试对目标执行 `sleep`，不清空其他设备转发、不停止 ADB Server。

## 截图请求耗时

```sh
python benchmarks/benchmark_screenshot.py -s "$SERIAL" --count 100 --warmup 5 --cold-count 3 > screenshot.jsonl
```

依次测原生、从睡眠状态开始的首次请求（每次重新休眠）、预热后的热请求。计时从启动命令前到完整收取 stdout 且进程结束，不包含后续 PNG 解码、状态查询和主动休眠。校验签名、结束块、可解码性及同分辨率；报告进程成功率、PNG 有效率、有效样本均值、最小值和 P50/P95/P99（毫秒）。冷请求允许超时后原生回退；另行等待进入 `streaming`，这个等待不计入冷截图耗时。热请求必须全命中且均值 ≤100 ms。速度比是原生均值除以热均值。少量冷样本不足以估计长尾，按需增大 `--cold-count`。

另在专用测试环境中由管理员停止服务、确认无残留 Worker 后运行以下命令，完成后恢复原服务并检查 `asgctl status`。该模式不调用 `asgctl`，也不代替人工核实故障条件；核对实际画面随设备变化，避免将陈旧缓存误判为回退。还可保持 ADB 可用，仅中断视频通道，结合状态中的 `fallback_reasons`、`reconnects` 及日志验证回退和恢复，勿中断共享 ADB Server。

```sh
python benchmarks/benchmark_screenshot.py -s "$SERIAL" --offline-wrapper --count 10
```

## 画面实际变化：仅在可安全点击的测试页执行

准备一个点击后只变化一次并保持静止的测试页。`AFTER` 是变化后才出现的非纯色 PNG 模板，阈值由本地正负例标定。以下命令**会发送一次真实触摸，不会撤销**，先确认坐标、设备和测试页面；不要选有支付、删除等副作用的操作。

```sh
python benchmarks/benchmark_latency.py -s "$SERIAL" --tap "$X" "$Y" --template "$AFTER" --threshold "$THRESHOLD"
```

从宿主机发出点击到首次收到并解码含目标的缓存 PNG，包含输入传输、应用响应、轮询间隙和本地解码，不是纯编码时延。初始帧已命中目标、后续超时或任何回退均不通过。重复测试前手动复位页面；结合设备实屏确认位置和内容，排除近似图标误匹配。不能用热请求返回快来替代此项。

## 自动休眠、闲置和资源释放

```sh
python benchmarks/benchmark_idle.py -s "$SERIAL" --idle-timeout 90 --observe-seconds 150 > idle.jsonl
```

`--idle-timeout` 填目标实际配置值，不改配置；观察总长须超过超时值至少 11 秒。所有设备先休眠。脚本核对唤醒后新增的一条 scrcpy 转发、一个远端进程、本地 Worker、缓存及非零流量；最后一次 wake 后只轮询本地状态，等待自然休眠。核对 Worker PID 消失、设备缓存目录清空、全部转发及已识别的设备 scrcpy 进程 PID 集合恢复原状。随后至少静默采样 5 秒，检查视频字节增量为零、Daemon 未更换且仍无 Worker；再用首次截图唤醒、确认后续命中并验证显式休眠清理。

- `daemon_cpu_pct` 来自 `/proc/PID/stat` 的用户态与内核态 CPU 时间，100% 表示一个逻辑核。应接近测量下限（一个时钟 tick 除以采样时长），不规定跨机器固定阈值；应重复测量并调查持续消耗。流量基于 `stream_bytes_total`，不是整机网卡或 ADB 心跳字节数。
- Android 需支持 `ps -A -o PID,ARGS`，且可见 `asg-<nonce>` 或 scrcpy 主类；不可见、存在无关会话变动或权限不足会使测试无效。建议另开一个已知独立 scrcpy 会话，确认其画面在测试前后连续可用。必要时核对 `adb forward --list` 和设备进程，不要批量删除转发。

## 画质矩阵（默认只打印计划）

将自有非纯色图标裁成不缩放的 `*.png` 放入 `$TEMPLATES` 顶层，同一静态场景应包含这些图标，避免时钟、动画及浮窗。先验证模板和 45 组参数，不连接服务：

```sh
python benchmarks/benchmark_quality.py -s "$SERIAL" --templates "$TEMPLATES" \
  --bitrates 4M,8M,12M,16M,24M --fps 10,15,20 --keyframe-intervals 1,2,3
```

**仅限隔离的 systemd 测试主机**。下面是单组实测示例。先备份配置，核对服务处于 active、所有会话已休眠，禁止并发编辑和其他客户端。以可信管理员环境执行，确认 ADB Server 环境和 Python 依赖没有因切换身份改变。去掉三个矩阵筛选参数即运行完整矩阵，逐组重启整个服务，最后再重启一次。

```sh
python benchmarks/benchmark_quality.py -s "$SERIAL" --templates "$TEMPLATES" \
  --bitrates 12M --fps 15 --keyframe-intervals 2 --sample-seconds 10 \
  --threshold "$THRESHOLD" --apply-and-restart > quality.jsonl
```

- 仅覆盖 `/etc/adb-stream-gateway/config.json` 中目标设备的码率（十进制 bit/s）、FPS 上限、关键帧间隔（秒）、`max_size=0` 和禁用策略。采样时间加原生截图用时要短于空闲超时。逐组重新拍原生 PNG，只比较确认命中的缓存帧；参数是**请求值**，编码器可能不遵守，需结合设备日志验证。静态场景实际流量可能极低。`approx_video_Bps` 为状态快照字节差与观测时长之比，含快照延迟；`worker_cpu_pct` 含网络、解码和发布等整个 Worker 的用时。
- 逐模板输出 OpenCV 彩色 `TM_CCOEFF_NORMED` 全屏最高分、位置、相对原生分数下降量、原生匹配位置固定 ROI 的分数与 RGB 各通道平均绝对误差。可选 `--threshold` 报各组模板达标比例，不指定则不判定阈值。先核对原生位置和分数，再排查同类图标错位。另报灰度 SSIM 与全图三通道 PSNR（完全相同时 `identical=true`、`psnr_db=null`）。每组一对非同步截图，界面变化会污染结果；多场景重复、结合点击延迟和实际识别结果选择参数。
- 同目录独占创建原文件硬链接 `config.json.before-benchmark`，临时文件原子替换；正常退出、一般异常、单次 Ctrl+C/SIGTERM/SIGHUP 都尝试恢复原文件并重启。若存在旧备份则拒绝开始；检测到并发修改时保留备份而不覆盖新内容。**断电、SIGKILL、重复中断或重启失败须人工处理**：确认没有测试进程，核对现配置与备份，按需由管理员恢复原文件后 `systemctl restart adb-stream-gateway.service`，检查服务日志、配置与状态。只有输出 `restored=true` 且退出码 0 才视为矩阵完整结束。
