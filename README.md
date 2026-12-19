# 多相机实时预览

在 Linux 主机上运行一个 Python 服务，即可在浏览器中查看三台相机的四路画面。服务直接从 USB 设备取帧，网页、图标和脚本均由本机提供。运行时只需 `server.py`、`index.html` 和相机依赖，无需其他工程、GPU 或外部服务。

| 画面 | 采集方式 | 分辨率 | 目标帧率 |
| --- | --- | --- | --- |
| RealSense D405 | RealSense SDK 彩色流 | 1280 × 720 | 30 FPS |
| D405 深度 | Z16 深度后处理，再对齐到同一帧组的彩色画面，转换为伪彩图 | 1280 × 720 | 30 FPS |
| 绿联 CM930 4K | V4L2，直接传输相机的 MJPEG 帧 | 3840 × 2160 | 30 FPS |
| 掌部相机 RYS CAMERA317024 | V4L2，直接传输相机的 MJPEG 帧 | 1920 × 1080 | 30 FPS |

默认四画面同屏，可选择「D405」「深度」「绿联4K」或「掌部」单独放大。网页按窗口大小等比例显示，并标明解码分辨率和浏览器实际刷新帧率。绿联单独查看和四画面查看均使用原生 4K。按相机图标将当前 JPEG 保存到浏览器下载目录。中心参考线仅在网页上显示，不会写入图片。

## 快速启动

使用 Python 3.10 和有相机访问权限的 Linux 账号，在仓库根目录执行以下命令。新环境使用无图形界面的 OpenCV。如果已有可用的 OpenCV、NumPy 和 pyrealsense2，可直接运行最后一行。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python server.py
```

默认只在本机提供预览。打开 [本机预览](http://127.0.0.1:8080/) 后，首次启动相机通常需要 1–3 秒。缺少某台相机时，其他通道仍可使用。

要从局域网打开网页，将 `--bind` 设为接相机的主机 IPv4 地址，每个允许访问的客户端单独指定一次 `--allow`。例如在当前机器人上运行以下命令后，可从允许的电脑打开 [机器人预览](http://192.168.1.100:8080/)。

```bash
python server.py --bind 192.168.1.100 --port 8080 --allow 192.168.1.117 --allow 192.168.1.105
```

服务也允许绑定地址本身访问。HTTP 画面没有加密或密码验证，仅在可信局域网中使用。

## D405 深度后处理与对齐

D405 彩色和深度使用同一条采集管线。每次显示深度图时，网页在同一个请求中获取同一帧组的彩色和深度画面。点击深度卡片中的 **RGB**，可以叠加 45% 不透明度的同帧彩色画面，便于检查物体边缘。再次点击关闭叠加。暂停时也可切换。

1. 在深度坐标系内做 2 倍降采样，转到视差域后先做空间滤波，再做时间滤波，最后转回深度。参数已按 RealSense SDK 2.59.2 的默认值核对。空间滤波迭代 2 次，Alpha 为 0.5、Delta 为 20、Holes Fill 为 0。时间滤波 Alpha 为 0.4、Delta 为 20、Persistency 为 3。最近 4 帧中至少有 2 帧有效时，允许用历史深度补当前缺失值。独立空洞填充滤镜关闭。深度时间戳不递增、间隔超过 500 ms 或重新打开设备时，重置时间滤波历史。
2. 使用 `rs.align(rs.stream.color)` 按设备标定把处理后的深度投影到原始 RGB 的 1280 × 720 像素坐标系。初始化时检查投影内参和畸变参数，每帧检查各自的源帧号和输出图像尺寸。对齐不增加降采样后的深度细节。
3. 对齐后的 Z16 深度帧由 `pyrealsense2` 的 `rs.colorizer()` 上色。沿用机器人上 RealSense Viewer 的 Dynamic 预设（0）和 Jet 色表（0），设置最小距离 0.05 m、最大距离 4 m 后，最后开启直方图均衡并读回校验。SDK 输出 RGB8，转为 BGR 后再用 OpenCV 编码 JPEG。

图例表示相对远近，近蓝、远红、无效深度为黑色。动态模式根据每帧有效深度的分布分配颜色，距离设置不会把颜色固定到某个米数。同一物体在不同场景中可能变色。若 Viewer 显示原始深度而网页显示对齐后的深度，参与均衡的像素会有差异。深度截图保存伪彩 JPEG，不包含叠加的 RGB、参考线或原始 16 位深度值。

## 切换到其他相机程序

每个相机的所有观看者共享一个采集线程。暂停、切到其他标签页、切换为单路或关闭页面都会停止请求相应的画面。最后一个观看者停止请求约 4 秒后，服务释放对应相机。如果要使用 RealSense Viewer 或原有采集程序，请先暂停所有预览窗口，或停止网页服务。

三路相机独立重试。遇到“重连中”时，可检查 USB 连接，以及是否有其他进程占用相机。D405 根据型号选择。绿联和掌部相机分别按 `/dev/v4l/by-id/` 下的 `*UGREEN*CM930*video-index0` 和 `*RYS_CAMERA317024*video-index0` 选择，均要求只有一个匹配设备。

## 使用 systemd 管理预览

`book-camera-web.service` 是当前机器人的用户服务配置。部署到其他主机时，先将 `WorkingDirectory` 改为仓库所在目录，将 `ExecStart` 中的 Python 路径、绑定地址和允许访问的地址改为本机配置。当前机器人使用 `~/workspace/book_robot/camera_web` 和 `~/anaconda3/envs/book_robot/bin/python`。

在仓库根目录执行以下命令安装用户服务。手动运行的预览进程应先退出，以释放端口和设备。

```bash
mkdir -p ~/.config/systemd/user
systemctl --user link "$PWD/book-camera-web.service"
systemctl --user daemon-reload
systemctl --user enable --now book-camera-web.service
```

修改服务文件后先执行 `systemctl --user daemon-reload`。更新 Python 或 HTML 后，执行 `systemctl --user restart book-camera-web` 并刷新网页。使用 `systemctl --user status book-camera-web` 查看状态，使用 `journalctl --user -u book-camera-web -n 30 --no-pager` 查看最近日志。

## 测试

在仓库根目录运行 `python -m unittest discover -s tests -v`。测试使用本机回环和模拟帧，不会打开相机。
