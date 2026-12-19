"""按需提供三相机实时预览及 D405 对齐深度图。"""

import argparse
from contextlib import ExitStack
import errno
import glob
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
import logging
from pathlib import Path
import selectors
import threading
import time
from urllib.parse import parse_qs, urlsplit


class CameraError(Exception):
    pass


def jpeg(image):
    import cv2

    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 78])
    if not ok:
        raise CameraError("编码失败")
    return data.tobytes()


def viewer_colorizer(rs):
    """使用本机 RealSense Viewer 的 Dynamic 预设和 Jet 色表。"""
    colorizer = rs.colorizer()
    settings = (
        (rs.option.visual_preset, 0),
        (rs.option.color_scheme, 0),
        (rs.option.min_distance, 0.05),
        (rs.option.max_distance, 4.0),
        # SDK 设置距离时会关闭直方图均衡，需最后开启。
        (rs.option.histogram_equalization_enabled, 1),
    )
    for option, value in settings:
        colorizer.set_option(option, value)
    for option, value in settings:
        if abs(colorizer.get_option(option) - value) > 1e-6:
            raise CameraError(f"D405 上色参数未生效：{option}")
    return colorizer


def depth_colors(depth, colorizer):
    """对齐后的 Z16 帧由 SDK 上色，转成 OpenCV 编码需要的 BGR。"""
    import cv2
    import numpy as np

    rgb = colorizer.colorize(depth)
    return cv2.cvtColor(np.asanyarray(rgb.get_data()), cv2.COLOR_RGB2BGR)


class DepthProcessor:
    """每次打开 D405 创建一组滤波器，处理完整帧组以保留标定和对应 RGB。"""

    def __init__(self, rs):
        self.rs = rs
        self.decimation = rs.decimation_filter()
        self.decimation.set_option(rs.option.filter_magnitude, 2)
        self.to_disparity = rs.disparity_transform(True)
        self.spatial = rs.spatial_filter()
        self.spatial.set_option(rs.option.filter_magnitude, 2)
        self.spatial.set_option(rs.option.filter_smooth_alpha, 0.5)
        self.spatial.set_option(rs.option.filter_smooth_delta, 20)
        self.spatial.set_option(rs.option.holes_fill, 0)
        self.reset_temporal()
        self.to_depth = rs.disparity_transform(False)
        self.align = rs.align(rs.stream.color)
        self.checked_profiles = False

    def reset_temporal(self):
        self.temporal = self.rs.temporal_filter()
        self.temporal.set_option(self.rs.option.filter_smooth_alpha, 0.4)
        self.temporal.set_option(self.rs.option.filter_smooth_delta, 20)
        # SDK 默认 Persistency 3：最近 4 帧至少 2 帧有效时，允许用历史深度补缺。
        self.temporal.set_option(self.rs.option.holes_fill, 3)
        self.last_timestamp = None

    def process(self, frames):
        raw, rgb = frames.get_depth_frame(), frames.get_color_frame()
        if not raw or not rgb:
            raise CameraError("D405 彩色或深度流中断")
        timestamp = raw.get_timestamp()
        if self.last_timestamp is not None and not 0 < timestamp - self.last_timestamp <= 500:
            self.reset_temporal()
        self.last_timestamp = timestamp

        # 先在原深度坐标系降噪，再用 SDK 标定映射到原始 RGB 像素。
        filtered = self.decimation.process(frames)
        filtered = self.to_disparity.process(filtered)
        filtered = self.spatial.process(filtered)
        filtered = self.temporal.process(filtered)
        filtered = self.to_depth.process(filtered)
        aligned = self.align.process(filtered.as_frameset())
        color, depth = aligned.get_color_frame(), aligned.get_depth_frame()
        if not color or not depth or color.get_frame_number() != rgb.get_frame_number() or (
                depth.get_frame_number() != raw.get_frame_number()):
            raise CameraError("D405 后处理帧组不匹配")
        if not self.checked_profiles:
            target = rgb.profile.as_video_stream_profile().get_intrinsics()
            result = depth.profile.as_video_stream_profile().get_intrinsics()
            fields = ("width", "height", "fx", "fy", "ppx", "ppy", "model", "coeffs")
            if any(getattr(result, key) != getattr(target, key) for key in fields):
                raise CameraError("D405 深度输出与 RGB 相机内参不一致")
            self.checked_profiles = True
        return color, depth


def d405():
    import numpy as np
    import pyrealsense2 as rs

    context = rs.context()
    devices = [dev for dev in context.query_devices()
               if "D405" in dev.get_info(rs.camera_info.name)]
    if len(devices) != 1:
        raise CameraError("未检测到唯一的 D405")
    pipeline = rs.pipeline(context)
    config = rs.config()
    config.enable_device(devices[0].get_info(rs.camera_info.serial_number))
    config.enable_stream(rs.stream.color, 1280, 720, rs.format.bgr8, 30)
    config.enable_stream(rs.stream.depth, 1280, 720, rs.format.z16, 30)
    pipeline.start(config)
    try:
        processor = DepthProcessor(rs)
        colorizer = viewer_colorizer(rs)
        # 刚打开时自动曝光和白平衡尚未稳定。
        for _ in range(6):
            pipeline.wait_for_frames(3000)
        while True:
            color, depth = processor.process(pipeline.wait_for_frames(3000))
            bgr = np.asanyarray(color.get_data())
            z16 = np.asanyarray(depth.get_data())
            if z16.shape != bgr.shape[:2]:
                raise CameraError("D405 对齐后图像尺寸不一致")
            heat = depth_colors(depth, colorizer)
            yield jpeg(bgr), jpeg(heat)
    finally:
        pipeline.stop()


def ugreen():
    return usb_camera("绿联 CM930", "UGREEN*CM930", 3840, 2160)


def palm():
    return usb_camera("掌部相机", "RYS_CAMERA317024", 1920, 1080)


def usb_camera(name, model, width, height):
    import cv2

    # 不依赖 /dev/videoN 编号，避免 USB 重连后误用其他相机。
    paths = glob.glob(f"/dev/v4l/by-id/*{model}*video-index0")
    if len(paths) != 1:
        raise CameraError(f"未检测到唯一的{name}")
    cap = cv2.VideoCapture(paths[0], cv2.CAP_V4L2)
    try:
        if not cap.isOpened():
            raise CameraError(f"{name}无法打开，请检查占用情况")
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        cap.set(cv2.CAP_PROP_FPS, 30)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)
        # 相机已提供 JPEG，直接传给浏览器，避免解码后再压缩。
        cap.set(cv2.CAP_PROP_CONVERT_RGB, 0)
        if (cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) != (width, height):
            raise CameraError(f"{name}的 {width}×{height} 模式启动失败")
        while True:
            ok, image = cap.read()
            if not ok:
                raise CameraError(f"{name}读取中断")
            if image.ndim == 3:
                yield jpeg(image)
            else:
                data = image.tobytes()
                if not data.startswith(b"\xff\xd8"):
                    raise CameraError(f"{name}未输出 MJPEG")
                yield data
    finally:
        cap.release()


class Camera:
    """每路只有一个采集线程。所有浏览器共享最新帧，不排队缓存旧画面。"""

    def __init__(self, source, idle_seconds=4.0):
        self.source = source
        self.idle_seconds = idle_seconds
        self.changed = threading.Condition()
        self.until = 0.0
        self.waiters = 0
        self.closed = False
        self.frame = None
        self.frame_id = 0
        self.captured = 0.0
        self.error = None
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def read(self, after=0, timeout=4.0):
        deadline = time.monotonic() + timeout
        with self.changed:
            self.waiters += 1
            self.changed.notify_all()
            try:
                while not self.closed:
                    if self.error:
                        raise CameraError(self.error)
                    now = time.monotonic()
                    if self.frame is not None and self.frame_id != after and now - self.captured < 1:
                        return self.frame_id, self.frame
                    if now >= deadline:
                        raise CameraError("等待图像超时")
                    self.changed.wait(deadline - now)
                raise CameraError("预览已关闭")
            finally:
                self.waiters -= 1
                self.until = time.monotonic() + self.idle_seconds

    def _run(self):
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.closed or self.waiters or self.until > time.monotonic())
                if self.closed:
                    return
            try:
                stream = self.source()
                try:
                    for frame in stream:
                        with self.changed:
                            now = time.monotonic()
                            if self.closed or (not self.waiters and now >= self.until):
                                break
                            self.frame_id += 1
                            self.frame, self.captured = frame, now
                            self.changed.notify_all()
                    else:
                        raise CameraError("采集中断")
                finally:
                    with self.changed:
                        self.frame = None
                    stream.close()
            except Exception as exc:
                logging.warning("%s: %s", self.source.__name__, exc.__cause__ or exc)
                with self.changed:
                    self.error = (str(exc) if isinstance(exc, CameraError)
                                  else "相机连接失败，请检查连接和占用情况")
                    self.changed.notify_all()
                    self.changed.wait_for(lambda: self.closed, timeout=1.5)
                    self.error = None

    def close(self):
        with self.changed:
            self.closed = True
            self.changed.notify_all()
        self.worker.join(timeout=4)


class PreviewServer(ThreadingHTTPServer):
    # 外层 selector 已等待可读事件，避免二次等待阻塞其他监听地址。
    timeout = 0

    def verify_request(self, request, client_address):
        # 即使监听 0.0.0.0，也按本次连接实际到达的网卡地址检查来源。
        destination = request.getsockname()[0]
        source = client_address[0]
        return source == destination or (not destination.startswith("127.") and source in self.clients)


class PreviewHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    timeout = 12

    def reply(self, code, content_type, data, frame_id=None, color_length=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        if frame_id is not None:
            self.send_header("X-Frame-Id", str(frame_id))
        if color_length is not None:
            self.send_header("X-Color-Length", str(color_length))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        try:
            self.serve_preview()
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def serve_preview(self):
        host = self.headers.get("Host", "").split(":")[0].lower()
        address = self.connection.getsockname()[0]
        valid_host = host == address or (address == "127.0.0.1" and host == "localhost")
        if not valid_host or (self.path != "/" and self.headers.get("Sec-Fetch-Site") == "cross-site"):
            self.send_error(403)
            return
        url = urlsplit(self.path)
        if url.path == "/":
            self.reply(200, "text/html; charset=utf-8", self.server.page)
        elif url.path in self.server.cameras or url.path in ("/frame/depth", "/frame/d405-pair"):
            try:
                after = int(parse_qs(url.query, max_num_fields=3).get("after", ["0"])[0])
            except ValueError:
                self.send_error(400)
                return
            try:
                source = "/frame/d405" if url.path in ("/frame/depth", "/frame/d405-pair") else url.path
                frame_id, image = self.server.cameras[source].read(after, timeout=5)
            except CameraError as exc:
                self.reply(503, "text/plain; charset=utf-8", str(exc).encode())
                return
            if source == "/frame/d405":
                color, depth = image
                if url.path == "/frame/d405-pair":
                    # 同一帧组中的两张 JPEG 一次发送，避免两次请求跨帧。
                    self.reply(200, "application/octet-stream", color + depth, frame_id, len(color))
                    return
                image = depth if url.path == "/frame/depth" else color
            self.reply(200, "image/jpeg", image, frame_id)
        else:
            self.send_error(404)

    def log_request(self, code="-", size="-"):
        # 每帧一次请求，避免持续写入访问日志。
        if code not in (200, 503):
            super().log_request(code, size)


def run_servers(servers):
    """所有地址共享采集线程，每个 HTTP 连接仍由独立线程处理。"""
    pending = list(servers)
    retry_at = 0
    with selectors.DefaultSelector() as selector:
        while True:
            if pending and time.monotonic() >= retry_at:
                for server in pending.copy():
                    try:
                        server.server_bind()
                    except OSError as exc:
                        # 网卡尚未获取地址时保留其他监听。端口冲突等错误直接报告。
                        if exc.errno != errno.EADDRNOTAVAIL or len(servers) == 1:
                            raise
                        if not retry_at:
                            logging.warning("地址 %s 暂不可用，每 5 秒重试", server.server_address[0])
                        continue
                    server.server_activate()
                    selector.register(server, selectors.EVENT_READ)
                    pending.remove(server)
                    logging.info("预览已监听 %s:%s", *server.server_address)
                retry_at = time.monotonic() + 5

            timeout = max(0, retry_at - time.monotonic()) if pending else None
            for key, _ in selector.select(timeout):
                key.fileobj.handle_request()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", action="append", help="监听的本机 IPv4，可重复，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8080, help="所有地址共用的端口，默认 8080")
    parser.add_argument("--allow", action="append", default=[], help="允许访问的客户端 IPv4，可重复")
    args = parser.parse_args()
    try:
        addresses = dict.fromkeys(IPv4Address("127.0.0.1" if host == "localhost" else host)
                                  for host in args.bind or ["127.0.0.1"])
    except ValueError as exc:
        parser.error(str(exc))
    if len(addresses) > 1 and any(ip.is_unspecified for ip in addresses):
        parser.error("0.0.0.0 已包含所有 IPv4 地址，不能与其他 --bind 一起使用")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    page = Path(__file__).with_name("index.html").read_bytes()
    with ExitStack() as stack:
        cameras = {}
        for path, source in (("/frame/d405", d405), ("/frame/ugreen", ugreen), ("/frame/palm", palm)):
            cameras[path] = Camera(source)
            stack.callback(cameras[path].close)

        servers = []
        for address in addresses:
            host = str(address)
            server = stack.enter_context(PreviewServer((host, args.port), PreviewHandler,
                                                       bind_and_activate=False))
            server.page = page
            server.clients = {host} if address.is_loopback else {host, *args.allow}
            server.cameras = cameras
            servers.append(server)
        try:
            run_servers(servers)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
