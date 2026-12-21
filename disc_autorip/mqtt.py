"""A small MQTT 3.1.1 client (standard library only), enough for Home Assistant: connect with a user name,
password and a last will, publish (QoS 0, retained or not), subscribe, keep-alive pings, optional TLS.

Used only by the Home Assistant bridge (homeassistant.py). Not a general client: QoS 1/2 messages from the broker
are accepted and acknowledged, but everything this side sends is QoS 0, which is what Home Assistant's MQTT
discovery, states and commands use."""
import errno, os, select, socket, ssl, struct, time

CONNECT, CONNACK, PUBLISH, PUBACK, PUBREC, PUBREL, PUBCOMP = 1, 2, 3, 4, 5, 6, 7
SUBSCRIBE, SUBACK, PINGREQ, PINGRESP, DISCONNECT = 8, 9, 12, 13, 14

CONNACK_ERRORS = {1: "the broker doesn't speak MQTT 3.1.1", 2: "the broker refused the client id",
                  3: "the broker is unavailable", 4: "wrong user name or password", 5: "not authorized (check the MQTT user name and password)"}

class MQTTError(Exception):
    pass

def _str(s):
    b = s.encode("utf-8") if isinstance(s, str) else bytes(s)
    return struct.pack("!H", len(b)) + b

def _remaining(n):
    out = bytearray()
    while True:
        d, n = n % 128, n // 128
        out.append(d | (0x80 if n else 0))
        if not n: return bytes(out)

def packet(ptype, flags, body):
    return bytes([(ptype << 4) | flags]) + _remaining(len(body)) + body

def connect_packet(client_id, keepalive, username=None, password=None, will=None, clean=True):
    """will = (topic, payload, retain)."""
    flags = 0x02 if clean else 0
    payload = _str(client_id)
    if will:
        topic, msg, retain = will
        flags |= 0x04 | (0x20 if retain else 0)
        payload += _str(topic) + _str(msg)
    if username:
        flags |= 0x80; payload += _str(username)
        if password is not None: flags |= 0x40; payload += _str(password)
    body = _str("MQTT") + bytes([4, flags]) + struct.pack("!H", keepalive) + payload
    return packet(CONNECT, 0, body)

def publish_packet(topic, payload, retain=False):
    if isinstance(payload, str): payload = payload.encode("utf-8")
    return packet(PUBLISH, 0x01 if retain else 0, _str(topic) + bytes(payload))

def subscribe_packet(pid, topics):
    return packet(SUBSCRIBE, 0x02, struct.pack("!H", pid) + b"".join(_str(t) + b"\x00" for t in topics))

def topic_matches(pattern, topic):
    """MQTT wildcards: + is one level, # is the rest."""
    p, t = pattern.split("/"), topic.split("/")
    for i, part in enumerate(p):
        if part == "#": return True
        if i >= len(t) or (part != "+" and part != t[i]): return False
    return len(p) == len(t)

class PipeStream:
    """A connection made by another program (on a Mac, /usr/bin/nc started by mqtt-relay.sh), reached through two
    named pipes: what is written to `up` goes to the broker, what the broker sends comes out of `down`. Looks
    enough like a socket for Client. Opens `up` first, then `down`, the order the relay script opens them in."""
    def __init__(self, down, up, wait=15):
        end = time.monotonic() + wait
        while True:
            try:
                self.w = os.open(up, os.O_WRONLY | os.O_NONBLOCK); break    # fails until the relay is reading
            except OSError as e:
                if e.errno != errno.ENXIO or time.monotonic() > end: raise OSError(f"the network relay isn't running: {e}")
                time.sleep(0.1)
        os.set_blocking(self.w, True)
        try: self.r = os.open(down, os.O_RDONLY)
        except OSError: os.close(self.w); raise
    def fileno(self): return self.r
    def recv(self, n): return os.read(self.r, n)
    def sendall(self, data):
        view = memoryview(data)
        while view: view = view[os.write(self.w, view):]
    def close(self):
        for fd in (self.w, self.r):
            try: os.close(fd)
            except OSError: pass
        self.w = self.r = -1

class Client:
    def __init__(self, host, port=1883, client_id="disc-autorip", username=None, password=None, keepalive=60,
                 will=None, tls=False, tls_insecure=False, timeout=10, stream=None):
        """stream: a callable returning a connected PipeStream, used in place of a socket (TLS is then the relay's
        job)."""
        self.stream = stream
        self.host, self.port, self.client_id = host, int(port), client_id
        self.username, self.password, self.keepalive, self.will = username, password, int(keepalive), will
        self.tls, self.tls_insecure, self.timeout = tls, tls_insecure, timeout
        self.sock, self.buf, self.pid = None, b"", 0
        self.last_out = self.last_in = self.last_ping = 0.0
        self.on_message = None          # callback(topic, payload bytes)

    # ---- connection
    def connect(self):
        s = self.stream() if self.stream else socket.create_connection((self.host, self.port), timeout=self.timeout)
        try:
            if self.tls and not self.stream:
                ctx = ssl.create_default_context()
                if self.tls_insecure: ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
                s = ctx.wrap_socket(s, server_hostname=self.host)
            self.sock = s; self.buf = b""
            self._send(connect_packet(self.client_id, self.keepalive, self.username, self.password, self.will))
            ptype, _, body = self._read_packet(self.timeout)
            if ptype != CONNACK or len(body) < 2: raise MQTTError("the broker didn't answer the connection")
            if body[1] != 0: raise MQTTError(CONNACK_ERRORS.get(body[1], f"connection refused (code {body[1]})"))
            self.last_in = self.last_ping = time.monotonic()
        except BaseException:
            self.close(); raise
        return self

    def close(self):
        if self.sock:
            try: self.sock.close()
            except OSError: pass
        self.sock = None

    def disconnect(self):
        if self.sock:
            try: self._send(packet(DISCONNECT, 0, b""))
            except OSError: pass
        self.close()

    @property
    def connected(self): return self.sock is not None

    # ---- sending
    def _send(self, data):
        if not self.sock: raise MQTTError("not connected")
        self.sock.sendall(data); self.last_out = time.monotonic()

    def publish(self, topic, payload, retain=False):
        self._send(publish_packet(topic, payload, retain))

    def subscribe(self, *topics):
        self.pid = self.pid % 65535 + 1
        self._send(subscribe_packet(self.pid, topics))

    # ---- receiving
    def _fill(self, timeout):
        r, _, _ = select.select([self.sock], [], [], timeout) if not self._pending() else ([self.sock], [], [])
        if not r: return False
        data = self.sock.recv(65536)
        if not data: self.close(); raise MQTTError("the broker closed the connection")
        self.buf += data; self.last_in = time.monotonic()
        return True

    def _pending(self):
        return isinstance(self.sock, ssl.SSLSocket) and self.sock.pending() > 0

    def _parse(self):
        """One complete packet from the buffer, or None."""
        if len(self.buf) < 2: return None
        mult, n, i = 1, 0, 1
        while True:
            if i >= len(self.buf): return None
            d = self.buf[i]; n += (d & 0x7F) * mult; i += 1
            if not d & 0x80: break
            mult *= 128
            if mult > 128 ** 3: raise MQTTError("malformed packet from the broker")
        if len(self.buf) < i + n: return None
        head, body = self.buf[0], self.buf[i:i + n]
        self.buf = self.buf[i + n:]
        return head >> 4, head & 0x0F, body

    def _read_packet(self, timeout):
        end = time.monotonic() + timeout
        while True:
            p = self._parse()
            if p: return p
            left = end - time.monotonic()
            if left <= 0 or not self._fill(left): raise MQTTError("no answer from the broker")

    def loop(self, timeout=1.0):
        """Wait up to timeout for traffic, handle what came in, and keep the connection alive."""
        if not self.sock: raise MQTTError("not connected")
        now = time.monotonic()
        # Ping when nothing was sent for half the keepalive, and also when nothing was received for a whole one
        # (Dale, rc2): steady QoS 0 publishing during a rip keeps last_out fresh, but a QoS 0 publish gets no reply,
        # so without this the check below dropped a healthy connection every 90 seconds.
        if self.keepalive and (now - self.last_out >= self.keepalive / 2 or
                               (now - self.last_in >= self.keepalive and now - self.last_ping >= self.keepalive / 2)):
            self._send(packet(PINGREQ, 0, b""))
            self.last_ping = time.monotonic()
        if self.keepalive and now - self.last_in > self.keepalive * 1.5:
            self.close(); raise MQTTError("the broker stopped answering")
        self._fill(timeout)
        while True:
            p = self._parse()
            if not p: break
            self._handle(*p)

    def _handle(self, ptype, flags, body):
        if ptype == PUBLISH:
            qos = (flags >> 1) & 3
            tlen = struct.unpack("!H", body[:2])[0]
            topic = body[2:2 + tlen].decode("utf-8", "replace")
            rest = body[2 + tlen:]
            if qos:
                pid, rest = rest[:2], rest[2:]
                self._send(packet(PUBACK if qos == 1 else PUBREC, 0, pid))
            if self.on_message: self.on_message(topic, bytes(rest))
        elif ptype == PUBREL:
            self._send(packet(PUBCOMP, 0, body[:2]))
        # CONNACK, SUBACK, PINGRESP, PUBACK...: nothing to do
