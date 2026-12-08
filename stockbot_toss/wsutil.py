"""웹소켓 프레임과 재연결 뒤 주문 재동기화 표시.

주문 채널은 끊긴 동안의 이벤트를 다시 주지 않아요.
그래서 연결이 붙을 때마다 needs_resync 를 켜고, 호출자가
GET /orders 와 GET /conditional-orders 로 상태를 맞춰요.
"""
import base64, hashlib, os, socket, ssl, struct

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def encode_frame(payload, opcode=0x1, mask=None):
    if isinstance(payload, str):
        payload = payload.encode()
    mask = mask if mask is not None else os.urandom(4)
    n = len(payload)
    b1 = 0x80 | (opcode & 0x0F)
    if n < 126:
        header = struct.pack("!BB", b1, 0x80 | n)
    elif n < 65536:
        header = struct.pack("!BBH", b1, 0x80 | 126, n)
    else:
        header = struct.pack("!BBQ", b1, 0x80 | 127, n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return header + mask + masked


def encode_server_frame(payload, opcode=0x1):
    """서버→클라이언트 프레임은 마스크가 없어요."""
    if isinstance(payload, str):
        payload = payload.encode()
    n = len(payload)
    b1 = 0x80 | (opcode & 0x0F)
    if n < 126:
        header = struct.pack("!BB", b1, n)
    elif n < 65536:
        header = struct.pack("!BBH", b1, 126, n)
    else:
        header = struct.pack("!BBQ", b1, 127, n)
    return header + payload


def decode_frames(buf):
    frames = []
    while True:
        frame, buf = _decode_one(buf)
        if frame is None:
            break
        frames.append(frame)
    return frames, buf


def _decode_one(buf):
    if len(buf) < 2:
        return None, buf
    b1, b2 = buf[0], buf[1]
    opcode = b1 & 0x0F
    masked = (b2 & 0x80) != 0
    n = b2 & 0x7F
    i = 2
    if n == 126:
        if len(buf) < 4:
            return None, buf
        n = struct.unpack("!H", buf[2:4])[0]
        i = 4
    elif n == 127:
        if len(buf) < 10:
            return None, buf
        n = struct.unpack("!Q", buf[2:10])[0]
        i = 10
    if masked:
        if len(buf) < i + 4 + n:
            return None, buf
        mask = buf[i:i + 4]
        i += 4
        payload = bytes(b ^ mask[j % 4] for j, b in enumerate(buf[i:i + n]))
    else:
        if len(buf) < i + n:
            return None, buf
        payload = bytes(buf[i:i + n])
    return (opcode, payload), buf[i + n:]


def accept_key(sec_key):
    digest = hashlib.sha1((sec_key + GUID).encode()).digest()
    return base64.b64encode(digest).decode()


class ResyncTracker:
    """연결이 성립할 때마다 주문 재조회가 필요해요. 끊기기 전의 이벤트는 다시 안 와요."""

    def __init__(self):
        self.connected = False
        self.needs_resync = False
        self.connects = 0
        self.disconnects = 0

    def on_connect(self):
        self.connected = True
        self.needs_resync = True
        self.connects += 1

    def on_disconnect(self):
        self.connected = False
        self.disconnects += 1
        self.needs_resync = True

    def consume(self):
        if not self.needs_resync:
            return False
        self.needs_resync = False
        return True


def backoff_seconds(attempt):
    return min(60, 2 ** min(max(attempt, 0), 6))


def subscription_message(account_seq, req_id="st-1"):
    seq = str(account_seq)
    return [
        {"id": req_id},
        {"type": "personal:order", "codes": [seq]},
        {"type": "personal:conditional-order", "codes": [seq]},
    ]


class WebSocketClient:
    """최소 텍스트 웹소켓. 60초마다 글자 PING 을 보내는 쪽은 호출자가 해요."""

    def __init__(self, host, port, path, token, use_ssl=True, timeout=10):
        self.host = host
        self.port = port
        self.path = path
        self.token = token
        self.use_ssl = use_ssl
        self.timeout = timeout
        self.sock = None
        self.buf = b""

    def connect(self):
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.use_ssl:
            ctx = ssl.create_default_context()
            raw = ctx.wrap_socket(raw, server_hostname=self.host)
        raw.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"Authorization: Bearer {self.token}\r\n"
            "\r\n"
        )
        raw.sendall(req.encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = raw.recv(4096)
            if not chunk:
                raw.close()
                raise ConnectionError("websocket handshake closed")
            data += chunk
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin1", "replace")
        if " 101 " not in head.split("\r\n", 1)[0]:
            raw.close()
            raise ConnectionError("websocket upgrade failed")
        self.sock = raw
        self.buf = data.split(b"\r\n\r\n", 1)[1]
        return key

    def send_text(self, text):
        self.sock.sendall(encode_frame(text))

    def recv_text(self):
        while True:
            frames, self.buf = decode_frames(self.buf)
            for opcode, payload in frames:
                if opcode == 0x1:
                    return payload.decode()
                if opcode == 0x8:
                    raise ConnectionError("closed")
                if opcode == 0x9:  # ping
                    self.sock.sendall(encode_frame(payload, opcode=0xA))
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("closed")
            self.buf += chunk

    def close(self):
        if self.sock is not None:
            try:
                self.sock.sendall(encode_frame(b"", opcode=0x8))
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
