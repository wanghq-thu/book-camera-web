"""按顺序把绿联原始 JPEG 送到 SAM3，并将同帧结果交给网页。"""

from contextlib import closing
import hmac
from http.client import HTTPConnection, HTTPException
import json
import os
from uuid import uuid4


class TrackingError(Exception):
    pass


def track_books(camera, host, port, *, single=None, initial=None, after=0):
    """每次重连都创建新会话。推理期间不排队，下一次直接取相机最新帧。"""
    stream = single or uuid4().hex
    frame_id = after
    key = os.environ.get("BOOK_SAM_TOKEN", "").encode()
    if not key:
        raise TrackingError("请配置 SAM3 服务签名密钥")
    with closing(HTTPConnection(host, port, timeout=12)) as connection:
        while True:
            if initial:
                frame_id, image, seed = initial
                initial = None
                header = json.dumps(seed, separators=(',', ':')).encode()
            else:
                frame_id, image = camera.read(after=frame_id, timeout=5)
                header = b''
            body = header + b'\n' + image if single else image
            signature = hmac.new(key, f"{stream}:{frame_id}:".encode(), "sha256")
            signature.update(body)
            try:
                connection.request("POST", "/track", body=body, headers={
                    "Content-Type": "application/octet-stream" if single else "image/jpeg",
                    "X-Stream-Id": stream,
                    "X-Frame-Id": str(frame_id),
                    "X-Signature": signature.hexdigest(),
                })
                response = connection.getresponse()
                if response.status != 200:
                    raise TrackingError(f"SAM3 服务返回 HTTP {response.status}，正在重试")
                data = response.read()
                result = json.loads(data)
            except (OSError, HTTPException) as exc:
                raise TrackingError("无法连接 SAM3 服务，正在重试") from exc
            except ValueError as exc:
                raise TrackingError("SAM3 返回的数据无法解析，正在重试") from exc
            if (not isinstance(result, dict) or result.get("stream") != stream
                    or type(result.get("frame")) is not int or result["frame"] != frame_id
                    or not isinstance(result.get("tracks"), list)):
                raise TrackingError("SAM3 结果与当前帧不匹配，正在重试")
            yield data, image
