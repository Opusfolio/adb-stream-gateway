# adb-stream-gateway

独立 Linux 宿主机服务 + Go ADB 客户端。上层只需指定客户端为 ADB 路径；不修改 MAA、MaaDesk 等程序，不替换系统 adb。云手机、redroid、Wi-Fi 真机均以现有 ADB Server 已授权的 serial 路由。适用 linux/amd64 和 linux/arm64，**不在 Windows 上运行 Daemon**。

## 开始使用

先读 [安装、权限、容器和卸载](docs/deploy.md)。准备 Python 3.11–3.13、venv、Go 1.22+、systemd 和真正的 `/usr/bin/adb`。安装时下载 Python wheel 和固定摘要的 scrcpy-server 3.3.3，不需要安卓 root。请在可信源码目录中执行：

```bash
/usr/bin/adb devices -l
sudo bash scripts/install.sh
sudoedit /etc/adb-stream-gateway/config.json  # 修改 devices 中的 serial 和 enabled
sudo usermod -aG adb-stream-read,adb-stream-admin "$USER"  # 运维账号
# 应用服务账号只加入 adb-stream-read，不要授予 admin
sudo systemctl enable --now adb-stream-gateway.service
# 重新登录以应用用户组；重启应用服务以加载新组
bash scripts/doctor.sh
```

```bash
# SERIAL 设为已授权且已配置的精确设备标识
asgctl wake -s "$SERIAL"
asgctl status                     # 等待目标 state 为 streaming
adb-stream -s "$SERIAL" exec-out screencap -p > frame.png
asgctl metrics                    # 检查 hits，而不只是检查有无图片
asgctl sleep -s "$SERIAL"         # 否则默认 90 秒无请求后休眠
```

确认命中后再将上层 ADB 路径改为 `/usr/local/bin/adb-stream`，例如 `MAA_WEB_ADB_PATH=/usr/local/bin/adb-stream`。服务不可用或策略要求无损时直接运行原生 adb；原生设备离线等错误会如实保留。`asgctl wake|sleep|restart` 接收 `-s SERIAL` 或 `--all`，请求异步执行。`asgctl status` 和 `metrics` 读取最近一次快照，不唤醒设备。修改配置用 `sudo systemctl restart adb-stream-gateway.service`，会短暂中断全部网关会话。

## 目录与数据流

| 目录 | 职责 |
|---|---|
| [client](client/README.md) | Go 截图白名单、非阻塞 Unix 数据报、PNG 校验、原生 exec 和 asgctl |
| [daemon/asg](daemon/asg) | Python 事件循环、每设备进程、[scrcpy 传输与清理](docs/video.md)、PyAV、策略和原子发布 |
| [config](config/gateway.example.json) | JSON 配置示例；[协议、策略、预览及调参](docs/architecture.md) |
| [deploy](deploy)、[scripts](scripts) | systemd、tmpfiles、安装、诊断和卸载 |
| [tests](tests)、[benchmarks](benchmarks) | 离线测试及[真机验收](docs/acceptance.md) |

只有明确的 `-s SERIAL exec-out screencap -p` 或设置 `ANDROID_SERIAL` 的 `exec-out screencap -p` 进入加速路径。未指定目标、额外显示参数、`shell screencap`、MaaTouch、minitouch、`connect`、`devices`、转发及其他命令保持原生行为。若调用程序实际不使用此命令，不会命中。服务不提供任意 shell、HTTP 或网络控制接口。**透传不等于权限过滤**：用户原有的 adb 权限保持不变。

网关输出是标准 PNG，但流来自有损 H.264，不能保证逐像素等于原生截图。保持分辨率、调码率和 ROI 无损回退用于改善识别。50–100 ms 是热截图目标而非承诺；首次唤醒默认最多等待约 250 ms 再回退，可能慢于原生；热响应与画面实际变化延迟分开验证。

## 离线验证

从仓库根目录执行，装好依赖后测试不需要设备或公网。Linux 上还会实跑原生 exec、Unix 数据报和 Go 读取 Python 缓存的测试。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r daemon/requirements.txt
bash scripts/test.sh
```

发布包中 `build/*-linux-{amd64,arm64}` 为预编译 CLI，安装脚本默认从本地源码重新构建。不要将示例中的占位 serial 当作真实目标。测试范围和未验收项见 [验证记录](docs/test-results.md)。
