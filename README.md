# 多相机实时预览

一个 Python 进程提供三台 USB 相机的四路画面。本机和局域网浏览器共享采集线程，打开多个窗口也只打开每台相机一次。服务在本机完成采集、深度处理和网页显示，无需 GPU 或外部推理服务。

## 在已部署的机器人上使用

| 从哪里打开浏览器 | 预览地址 |
| --- | --- |
| 机器人本机 | [http://127.0.0.1:8080/](http://127.0.0.1:8080/) 或 [http://localhost:8080/](http://localhost:8080/) |
| 已获准访问的局域网电脑 | [http://192.168.1.100:8080/](http://192.168.1.100:8080/) |

地址中要带 `:8080`。`127.0.0.1` 始终指向运行浏览器的那台电脑。首次打开通常需要 1–3 秒启动相机，缺少一台相机时，其他画面仍可使用。

在机器人的终端中以 `robot` 用户执行下列命令。如果从 Windows 或另一台电脑管理服务，先在终端执行 `ssh robot@192.168.1.100` 登录。服务使用 **用户级 systemd**，管理命令保留 `--user`，无需激活 Conda 环境。

### 日常启停和状态查询

| 操作 | 在机器人上执行 |
| --- | --- |
| 启动预览 | `systemctl --user start book-camera-web` |
| 查看当前状态、进程号和最近日志 | `systemctl --user status book-camera-web --no-pager -l` |
| 只查询运行状态 | `systemctl --user is-active book-camera-web` |
| 重启预览 | `systemctl --user restart book-camera-web` |
| 停止服务，释放所有相机 | `systemctl --user stop book-camera-web` |
| 查询是否已启用自动启动 | `systemctl --user is-enabled book-camera-web` |
| 查看最近 50 条日志 | `journalctl --user -u book-camera-web -n 50 --no-pager` |
| 实时跟踪日志 | `journalctl --user -u book-camera-web -f` |

`active` 表示服务正在运行，`inactive` 表示已停止，`failed` 表示启动或运行失败。`enabled` 表示用户服务配置了自动启动。手动停止不会取消下次自动启动。用 `Ctrl+C` 退出日志跟踪时，后台服务继续运行。

**暂停画面**仅暂停当前浏览器的请求。停止服务会中断所有客户端的预览。若只想暂时让 RealSense Viewer 使用 D405，可先让所有观看者暂停或关闭预览，等待约 4 秒。

### 验证监听和取图

在机器人上执行以下命令。正常时，`ss` 列出 `127.0.0.1:8080` 和 `192.168.1.100:8080`，两个地址属于同一个 Python 进程。三个首页请求都应返回 `200`。

```bash
ss -ltnp 'sport = :8080'
for host in 127.0.0.1 localhost 192.168.1.100; do
  curl --noproxy '*' -sS --max-time 5 -o /dev/null -w "$host HTTP %{http_code}\n" "http://$host:8080/"
done
```

首页能打开后，可单独检查相机。下面的命令会请求一帧 D405 彩色和深度图，只输出响应头。成功时能看到 `200 OK`、`X-Frame-Id` 和 `X-Color-Length`。检查其他画面可把路径改为 `/frame/ugreen` 或 `/frame/palm`。

```bash
curl --noproxy '*' -sS --max-time 10 -D - -o /dev/null http://127.0.0.1:8080/frame/d405-pair
```

### 部署位置和更新

| 项目 | 当前机器人配置 |
| --- | --- |
| 部署目录 | `~/workspace/book_robot/camera_web` |
| Python 解释器 | `~/anaconda3/envs/book_robot/bin/python` |
| 服务配置 | `~/workspace/book_robot/camera_web/book-camera-web.service` |
| 用户服务链接 | `~/.config/systemd/user/book-camera-web.service` |
| 局域网客户端 | `192.168.1.117` 和 `192.168.1.105` |

用 `systemctl --user cat book-camera-web` 查看生效的服务文件。用 `systemctl --user show book-camera-web -p ExecStart -p MainPID` 检查已加载的启动命令和进程号。

- 更新 `server.py` 或 `index.html` 后，重启服务并刷新浏览器。服务在启动时读取网页。
- 更换机器人 IP 或端口时，编辑服务文件 `ExecStart` 中的 `--bind` 或 `--port`。为新电脑授权时，添加一组 `--allow 客户端IPv4`。修改服务文件后执行以下命令。

```bash
systemctl --user daemon-reload
systemctl --user restart book-camera-web
systemctl --user status book-camera-web --no-pager -l
```

### 自动启动

- 启用并立即启动，在部署目录执行 `systemctl --user enable --now "$PWD/book-camera-web.service"`。
- 取消自动启动并立即停止，执行 `systemctl --user disable --now book-camera-web`。重新启用时使用上面的完整路径命令。

用户服务通常随用户会话启动。用 `loginctl show-user robot -p Linger` 查询。若为 `Linger=no`，仅执行 `enable` 不能保证无人登录时随系统启动。若确需开机即启动并在注销后保持运行，管理员可执行 `sudo loginctl enable-linger robot`。该设置影响 `robot` 的所有用户服务，可用 `sudo loginctl disable-linger robot` 恢复。详见 [loginctl 说明](https://man7.org/linux/man-pages/man1/loginctl.1.html) 和 [systemctl 说明](https://man7.org/linux/man-pages/man1/systemctl.1.html)。

## 手动运行和首次安装

### 已有机器人环境

先停止后台服务，以免端口或相机冲突。以下命令使用现有 Python 环境在前台运行，按 `Ctrl+C` 停止。

```bash
systemctl --user stop book-camera-web
cd ~/workspace/book_robot/camera_web
~/anaconda3/envs/book_robot/bin/python -u server.py \
  --bind 127.0.0.1 --bind 192.168.1.100 --port 8080 \
  --allow 192.168.1.117 --allow 192.168.1.105
```

结束调试后执行 `systemctl --user start book-camera-web` 恢复后台预览。

### 在另一台 Linux 主机安装

使用具备相机访问权限的 Linux 账号和 Python 3.10，在仓库根目录执行以下命令。若已有可用的 OpenCV、NumPy 和 pyrealsense2，可直接使用现有解释器。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python server.py
```

无参数启动仅监听 `127.0.0.1:8080`。若要安装为用户服务，按 `Ctrl+C` 停止前台进程，先将 `book-camera-web.service` 中的 `WorkingDirectory`、`ExecStart` 解释器绝对路径、地址和允许访问的客户端改为本机配置。虚拟环境的解释器位于仓库的 `.venv/bin/python`。在仓库根目录执行以下命令。

```bash
mkdir -p ~/.config/systemd/user
systemctl --user enable --now "$PWD/book-camera-web.service"
systemctl --user status book-camera-web --no-pager -l
```

### 监听和访问控制

| 参数 | 含义 |
| --- | --- |
| `--bind` | 指定本机 IPv4 地址。可重复，显式指定时只监听列出的地址。重复地址自动合并。 |
| `--port` | 所有监听地址使用的端口，默认 `8080`。 |
| `--allow` | 每次添加一个允许访问的局域网客户端 IPv4 地址。此选项不会增加监听地址。 |

机器人配置使用两个明确的地址。局域网网卡尚未获取指定地址时，回环地址仍可使用，程序每 5 秒重试绑定。局域网客户端需在允许列表内，本机可通过自己的绑定地址访问。浏览器使用实际 IP 访问，`localhost` 可作为 `127.0.0.1` 的别名。

#### 如何选择监听方式

- **固定地址**适用于当前机器人。只有指定地址接收连接，新增网卡不会自动提供预览。机器人局域网地址永久改变时，需要更新服务配置。
- **所有 IPv4 地址**适用于地址经常变化、确实需要在所有网络接口提供预览的主机。可将启动命令中的两个 `--bind` 替换为一个 `--bind 0.0.0.0`，保留访问白名单。例如在前台运行 `python server.py --bind 0.0.0.0 --port 8080 --allow 192.168.1.117 --allow 192.168.1.105`。浏览器仍填写回环地址或实际 IP。[Linux IPv4 监听说明](https://man7.org/linux/man-pages/man7/ip.7.html)

两种方式都按连接实际到达的地址校验 HTTP Host 和客户端来源。如果任一所需端口被其他进程占用，服务会报告冲突并退出，systemd 配置会在 5 秒后重试。服务使用明文 HTTP，无密码验证，请仅在可信网络内提供预览。

## 画面和相机操作

| 画面 | 采集方式 | 分辨率 | 目标帧率 |
| --- | --- | --- | --- |
| RealSense D405 | RealSense SDK 彩色流 | 1280 × 720 | 30 FPS |
| D405 深度 | Z16 深度后处理，再对齐到同一帧组的彩色画面，转换为伪彩图 | 1280 × 720 | 30 FPS |
| 绿联 CM930 4K | V4L2，直接传输相机的 MJPEG 帧 | 3840 × 2160 | 30 FPS |
| 掌部相机 RYS CAMERA317024 | V4L2，直接传输相机的 MJPEG 帧 | 1920 × 1080 | 30 FPS |

默认四画面同屏，可选择「D405」「深度」「绿联4K」或「掌部」单独放大。网页按窗口大小等比例显示，并标明解码分辨率和浏览器实际刷新帧率。绿联单独查看和四画面查看均使用原生 4K。按相机图标将当前 JPEG 保存到浏览器下载目录。中心参考线仅在网页上显示，不会写入图片。

## D405 深度后处理与对齐

D405 彩色和深度使用同一条采集管线。每次显示深度图时，网页在同一个请求中获取同一帧组的彩色和深度画面。点击深度卡片中的 **RGB**，可以叠加 45% 不透明度的同帧彩色画面，便于检查物体边缘。再次点击关闭叠加。暂停时也可切换。

1. 在深度坐标系内做 2 倍降采样，转到视差域后先做空间滤波，再做时间滤波，最后转回深度。参数已按 RealSense SDK 2.59.2 的默认值核对。空间滤波迭代 2 次，Alpha 为 0.5、Delta 为 20、Holes Fill 为 0。时间滤波 Alpha 为 0.4、Delta 为 20、Persistency 为 3。最近 4 帧中至少有 2 帧有效时，允许用历史深度补当前缺失值。独立空洞填充滤镜关闭。深度时间戳不递增、间隔超过 500 ms 或重新打开设备时，重置时间滤波历史。
2. 使用 `rs.align(rs.stream.color)` 按设备标定把处理后的深度投影到原始 RGB 的 1280 × 720 像素坐标系。初始化时检查投影内参和畸变参数，每帧检查各自的源帧号和输出图像尺寸。对齐不增加降采样后的深度细节。
3. 对齐后的 Z16 深度帧由 `pyrealsense2` 的 `rs.colorizer()` 上色。沿用机器人上 RealSense Viewer 的 Dynamic 预设（0）和 Jet 色表（0），设置最小距离 0.05 m、最大距离 4 m 后，最后开启直方图均衡并读回校验。SDK 输出 RGB8，转为 BGR 后再用 OpenCV 编码 JPEG。

图例表示相对远近，近蓝、远红、无效深度为黑色。动态模式根据每帧有效深度的分布分配颜色，距离设置不会把颜色固定到某个米数。同一物体在不同场景中可能变色。若 Viewer 显示原始深度而网页显示对齐后的深度，参与均衡的像素会有差异。深度截图保存伪彩 JPEG，不包含叠加的 RGB、参考线或原始 16 位深度值。

## 切换到其他相机程序

每个相机的所有观看者共享一个采集线程。暂停、切到其他标签页、切换为单路或关闭页面都会停止请求相应的画面。最后一个观看者停止请求约 4 秒后，服务释放对应相机。如果要使用 RealSense Viewer 或原有采集程序，请先暂停所有预览窗口，或停止网页服务。

三路相机独立重试。遇到“重连中”时，可检查 USB 连接，以及是否有其他进程占用相机。D405 根据型号选择。绿联和掌部相机分别按 `/dev/v4l/by-id/` 下的 `*UGREEN*CM930*video-index0` 和 `*RYS_CAMERA317024*video-index0` 选择，均要求只有一个匹配设备。

## 常见问题

| 现象 | 检查方法 |
| --- | --- |
| 本机提示连接被拒绝 | 检查 URL 是否带 `:8080`，执行 `is-active` 和上面的 `ss` 命令。若只看到局域网地址，检查是否已加载新版双监听配置。 |
| 本机能访问，其他电脑打不开 | 在机器人上执行 `ip -br -4 addr` 核对网卡地址，再检查客户端 IPv4 是否与 `--allow` 一致。未获准的连接会被关闭。 |
| HTTP 403 | 使用与监听地址匹配的 IP 或本机 `localhost`，直接打开预览首页，避免从其他网站嵌入画面。 |
| 服务报 `Address already in use` | 用 `ss -ltnp 'sport = :8080'` 查看端口占用，确认是否同时启动了前台和后台服务。 |
| 网页显示“重连中”或取图返回 503 | 查看服务日志，检查 `ls -l /dev/v4l/by-id/` 和 `fuser -v /dev/video*`，确认设备已连接、当前用户有权限且相机未被其他程序占用。 |
| `systemctl --user` 找不到服务或无法连接总线 | 确认已用部署账号登录机器人，检查 `systemctl --user cat book-camera-web`，首次部署按上文安装用户服务。 |

## 测试

在仓库根目录运行 `python -m unittest discover -s tests -v`。测试使用本机回环和模拟帧，不会打开相机。
