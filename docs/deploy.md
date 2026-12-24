# Linux 部署与回退

推荐同一台 Linux 主机运行现有 ADB Server、网关和调用程序。安装需要 root；运行账号是不可登录的 `adb-stream`，不是 root。网关不接管 ADB Server，不替换 `/usr/bin/adb`，不需要复制已有账号的 `.android`、私钥或 USB 权限。只用于可信主机、已授权设备；本机能访问 ADB Server 的进程通常也能操作设备，网关的组权限不能隔离原生 ADB。

## 1. 安装

需要 systemd（建议 247+）、Bash、GNU coreutils、util-linux、用户管理工具、curl、CA 证书、Go 1.22+、Python 3.11+（含 venv、pip）及真正的 `/usr/bin/adb`。推荐 Python 3.11–3.13、具有对应二进制 wheel 的 Linux amd64/arm64。确认 `sudo` 的 PATH 也能找到 Go 和 Python。首次安装会访问 Python 包索引和 GitHub Releases；只在已审查的可信源码树上执行。

```bash
# 先用原有 ADB 用户验证本机 Server 和设备授权
/usr/bin/adb devices -l
# 在仓库根目录
sudo bash scripts/install.sh
sudoedit /etc/adb-stream-gateway/config.json
```

安装从 `client` 编译两个 Go 程序，把 `daemon/asg`、独立 venv 和校验过 SHA-256 的 scrcpy-server 3.3.3 放在 `/opt/adb-stream-gateway` 的版本目录下，`current` 切换生效；`asg`、`venv`、`lib` 为稳定入口。CLI 为 `/usr/local/bin/adb-stream` 和 `/usr/local/bin/asgctl`。首次只初始化配置，不自动启动。重复安装保留配置内容、模板、systemd drop-in 和启用状态，更新权限；构建或下载失败不会切换版本。已运行的服务会重启，应先暂停调用任务。配置已就绪时可用 `sudo bash scripts/install.sh --enable` 安装并启用服务。

- 将 `devices` 中占位序列号替换为已确认的精确序列号，删除不需要的条目；只允许目标设备 `enabled: true`。保留默认运行目录、缓存目录和本机 `forward_host`。按 `/dev/shm` 实际空闲量设置缓存预算，给临时编码和其他使用者留余量。
- 默认 `adb.server_socket: "inherit"`：若现有服务在标准回环端口 5037，网关和调用者均不设置 `ADB_SERVER_SOCKET`。systemd 不继承登录终端变量。使用非标准本机端口时，例如 5038，执行 `sudo systemctl edit adb-stream-gateway.service` 写入以下内容，并让**所有调用进程**也设置完全相同的 `ADB_SERVER_SOCKET=tcp:127.0.0.1:5038`。不要混用旧地址/端口变量。即使指向同一端口，不同字符串也可能造成缓存未命中。

```ini
[Service]
Environment=ADB_SERVER_SOCKET=tcp:127.0.0.1:5038
```

由原来的账号或外部服务负责先启动 ADB Server，保证与 `/usr/bin/adb` 版本匹配，必要时用 drop-in 的 `After=` 指定现有服务。原生 adb 在目标服务缺失或版本不一致时可能尝试启动或重启它。unit 默认 `IPAddressDeny=any`、`IPAddressAllow=localhost`，仅允许回环 IP；由外部 ADB Server 负责设备网络连接与本机转发。依赖内核和 systemd 支持 cgroup BPF，不支持时不能依赖该过滤，应另行配置主机防火墙。不要将 ADB 端口暴露给不可信网络。安装、诊断、卸载脚本均不执行 `kill-server`。

## 2. 授权、启动、验证

```bash
# 分别替换为实际 Linux 用户名；管理员必须同时具备 read 组
sudo usermod -aG adb-stream-read READER
sudo usermod -aG adb-stream-read,adb-stream-admin OPERATOR
sudo systemctl daemon-reload
sudo systemctl enable --now adb-stream-gateway.service
# 配置修改后用 sudo systemctl restart adb-stream-gateway.service
# 重新登录或重启调用方服务，确保新组生效
id
bash scripts/doctor.sh
/usr/local/bin/adb-stream -s SERIAL exec-out screencap -p > frame.png
```

用实际调用者运行诊断，不要用 root 代替。它检查安装、权限、配置、Python 依赖、服务端文件摘要，以及调用者默认/IPv4 回环 ADB 的只读 `host:version`；不唤醒设备，不验证视频链路。截图成功也可能是原生回退，应结合状态、日志和真机测试判断。将上层应用的 adb 路径改为 `/usr/local/bin/adb-stream`，不要重命名系统 adb。

| 路径 | 属主:组 / 权限 | 用途 |
| --- | --- | --- |
| `/etc/adb-stream-gateway/config.json` | `root:adb-stream-read` 0640 | 客户端和服务共读；不要放私钥 |
| `/run/adb-stream-gateway` | `adb-stream:adb-stream-read` 0750 | systemd 创建；restart 保留会话记录，显式 stop 会清除 |
| `/dev/shm/adb-stream-gateway` | `adb-stream:adb-stream-read` 0750 | tmpfiles 创建，帧含敏感画面 |
| `control.sock` / `admin.sock` | `adb-stream:adb-stream-read` / `adb-stream:adb-stream-admin` 0660 | 位于运行目录内的 Unix 数据报套接字 |

read 组可读取所有已启用设备的缓存及配置，仅授予可信账号。admin 组控制管理接口，不提供任意 shell，也不授予 sudo。wrapper 的其他 ADB 操作仍使用调用者原本权限。服务通过 `SupplementaryGroups` 获取 admin 组以设置套接字权限；只读系统、空 capability 集、私有临时目录、关闭直接设备访问，保留本机网络和共享缓存。`KillMode=mixed` 先向主进程发送 TERM，给子进程清理转发留出 30 秒。

排障：`sudo journalctl -u adb-stream-gateway.service -n 100`，`systemctl status adb-stream-gateway.service`，`df -h /dev/shm`。若手工清空共享目录，停止服务，执行 `sudo systemd-tmpfiles --create /etc/tmpfiles.d/adb-stream-gateway.conf` 后再启动。不要用 `chmod 777` 绕过权限问题。

## Docker 调用方

推荐 daemon 和 ADB Server 留在宿主机。Linux 容器内安装同架构客户端和真正的 `/usr/bin/adb`，以非 root 用户运行。示例为已有调用方镜像增加的 `docker run` 参数，镜像内预置 `adb-stream`：

```bash
docker run --rm --network host --user "$(id -u):$(id -g)" \
  --group-add "$(getent group adb-stream-read | cut -d: -f3)" \
  --mount type=bind,src=/etc/adb-stream-gateway,dst=/etc/adb-stream-gateway,readonly \
  --mount type=bind,src=/run/adb-stream-gateway,dst=/run/adb-stream-gateway,readonly \
  --mount type=bind,src=/dev/shm/adb-stream-gateway,dst=/dev/shm/adb-stream-gateway,readonly \
  IMAGE adb-stream -s SERIAL exec-out screencap -p > frame.png
```

仅可信容器使用 host 网络（能访问主机其他本地服务）；默认桥接的 `127.0.0.1` 不是宿主机。自定义端口时还需传 `-e ADB_SERVER_SOCKET=...`。确保命名空间中的数字 GID 映射正确。不需要 `--privileged`、`--ipc=host`、挂载整个 `/dev/shm` 或 admin 组。只读挂载不会阻止向有写权限的 Unix socket 发送数据报。宿主机显式 stop/start 重建运行目录后重建容器以更新绑定。此安装脚本不面向无 systemd 的容器；若自行容器化 daemon，需要独立处理运行目录、组、信号、共享卷和足够的共享内存（默认 64 MiB 小于示例预算）。

## 回退与卸载

先将调用方切回 `/usr/bin/adb`，暂停正在使用网关的任务，执行 `sudo bash scripts/uninstall.sh`。脚本停止并禁用服务，移除安装器管理的 unit、tmpfiles 规则、CLI 链接、程序和共享帧目录。保留 `/etc/adb-stream-gateway`、`/var/lib/adb-stream-gateway`、systemd drop-in、用户和组，避免删除已有授权或造成 UID/GID 复用；不再使用时由管理员审查后单独清理。回退版本可从可信旧源码重新安装，先检查保留的配置是否兼容。
