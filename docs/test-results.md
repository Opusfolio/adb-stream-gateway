# 本次验证记录

环境：Windows amd64，Go 1.27.5、Python 3.12.14、PyAV 16.1.0、NumPy 2.2.6、OpenCV headless 4.12.0.88。没有可用的 WSL、Linux systemd 宿主机或已授权的实际 Android 设备。

| 验证 | 结果 |
|---|---|
| `go test -count=1 -cover ./...`（client，Windows） | 4 个可运行包通过。asgctl 77.1%、adb 95.7%、config 56.1%、gateway 87.5%；不含 Linux 专用文件 |
| `go vet ./...` | Windows、linux/amd64、linux/arm64 通过 |
| Linux Go 测试编译、CLI 交叉构建 | 两种架构均通过；核对 adb-stream 和 asgctl 共 4 个 ELF 及机器类型 |
| `python -m unittest discover -s tests` | 共 25 项，24 通过，Linux Unix 数据报与 Go 读取 Python 帧联合测试 1 项跳过 |
| `python -m unittest discover -s benchmarks` | 9 项通过，含 45 组计划生成、模板评分、回滚和并发修改保护 |
| `python -m asg --config config/gateway.example.json --check` | 通过，1 个启用的占位设备 |
| 静态检查 | Ruff 通过；Git Bash 检查所有脚本语法通过，下载脚本另经 sh -n 检查 |

视频测试使用合成画面和真实 PyAV 编解码，验证单次更新后静止时仍发布、慢消费者只取最新解码帧、拆包、错误和 EOF。其余测试覆盖两个实际 Worker 子进程（模拟传输）、策略不改像素、跨会话拒读、设备隔离、退避和正向转发所有权。测试日志的首帧耗时来自本地模拟，不代表设备性能。

未执行：Linux 原生进程透传和 Unix Socket 的运行时测试、安装/卸载、systemd 沙箱内启停、真实 ADB/scrcpy 端到端、Android 编码器兼容性、断网恢复、原生/热截图耗时、画面变化延迟、闲置 CPU 和带宽及真实模板矩阵。请先在 Linux 上运行 `bash scripts/test.sh`，再按 [部署](deploy.md) 和 [真机验收](acceptance.md) 验证。不要将构建通过等同于真机验收通过。
