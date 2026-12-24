# Linux 客户端

Go 1.22+，无第三方依赖。在本目录执行：

```sh
go test -count=1 ./...
go vet ./...
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -o ../build/adb-stream ./cmd/adb-stream
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -o ../build/asgctl ./cmd/asgctl
```

ARM64 将 `GOARCH` 改为 `arm64`。Windows 可直接运行上述测试和静态检查；实际 Unix 数据报、单调时钟和 `exec` 透传测试只在 Linux 执行。测试不连接真机。

客户端默认读取 `/etc/adb-stream-gateway/config.json`，可用 `ASG_CONFIG` 指定其他配置。与守护进程保持相同的 `ADB_SERVER_SOCKET`（未设置视为空字符串）；显式配置的 socket 必须与环境完全匹配。原生回退固定为 `/usr/bin/adb`，不可替换为 wrapper。

```sh
asgctl wake -s "$SERIAL"
adb-stream -s "$SERIAL" exec-out screencap -p > screen.png
asgctl status
asgctl metrics
asgctl restart -s "$SERIAL"
asgctl sleep --all
```

`wake`、`sleep`、`restart` 均接受 `-s SERIAL` 或 `--all`，仅对启用设备发送请求。成功表示数据报已发送，不保证操作已完成；休眠与重启需管理 socket 权限。`status`/`metrics` 读取最后一次快照，不唤醒设备，也不证明进程仍存活。`doctor` 提示使用部署检查脚本。

只拦截精确的 `exec-out screencap -p`，显式 `-s` 优先于 `ANDROID_SERIAL`。路由不明确、配置无效、无法发送唤醒、策略要求原生、损坏或超时均透传。`cold_wait_ms` 默认 250（0–10000），`poll_interval_ms` 默认 10（1–10000），`heartbeat_timeout_ms` 默认 3000（1–60000）；等待预算不包括 PNG 校验、输出和原生执行时间。静态帧只要求同一会话的单调时钟心跳有效，不按文件修改时间淘汰。完整解码校验后原样返回 PNG（最多 64 MiB、单边 16384、总像素 16777216），写出失败不再追加原生输出。统计为尽力发送，不记录透传后的原生执行时间。
