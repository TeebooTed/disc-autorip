"""A throwaway Mosquitto broker for the MQTT tests: on a free local port, in its own folder.

start() waits for it to answer a real MQTT connection (not just a TCP connect) and raises unittest.SkipTest, with
Mosquitto's own log, when it isn't installed or won't start, so a CI run says why instead of failing later with
"connection refused"."""
import os, shutil, socket, subprocess, tempfile, time, unittest

MOSQUITTO = shutil.which("mosquitto") or next((p for p in ("/usr/sbin/mosquitto", "/opt/homebrew/sbin/mosquitto",
                                                            "/usr/local/sbin/mosquitto") if os.path.exists(p)), None)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


class Broker:
    def __init__(self, users=None, wait=20):
        """users: {name: password} for a broker that refuses anonymous clients; None allows them."""
        if not MOSQUITTO: raise unittest.SkipTest("mosquitto is not installed")
        self.dir = tempfile.mkdtemp(); self.proc = None
        self.log_path = os.path.join(self.dir, "mosquitto.log")
        try:
            lines = ["persistence false", "log_dest stderr"]
            if users:
                pw = os.path.join(self.dir, "passwd")
                tool = shutil.which("mosquitto_passwd") or os.path.join(os.path.dirname(MOSQUITTO), "..", "bin", "mosquitto_passwd")
                for i, (u, p) in enumerate(users.items()):
                    r = subprocess.run([tool] + (["-c"] if i == 0 else []) + ["-b", pw, u, p], capture_output=True, text=True)
                    if r.returncode != 0: raise unittest.SkipTest(f"mosquitto_passwd didn't work: {(r.stderr or r.stdout).strip()}")
                os.chmod(pw, 0o600)
                lines += ["allow_anonymous false", f"password_file {pw}"]
            else:
                lines += ["allow_anonymous true"]
            if os.geteuid() == 0: lines.append("user root")      # as root it would switch to the mosquitto user
            for attempt in range(3):                              # a port picked as free can be taken meanwhile
                self.port = free_port()
                conf = os.path.join(self.dir, "m.conf")
                with open(conf, "w") as f: f.write("\n".join([f"listener {self.port} 127.0.0.1"] + lines) + "\n")
                with open(self.log_path, "a") as log:
                    self.proc = subprocess.Popen([MOSQUITTO, "-c", conf], stdout=log, stderr=log)
                if self._ready(wait, users): return
                self._stop()
            raise unittest.SkipTest("mosquitto didn't start: " + self.log()[-600:])
        except BaseException:
            self.close(); raise

    def _ready(self, wait, users):
        from disc_autorip import mqtt
        user, pw = next(iter(users.items())) if users else (None, None)
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if self.proc.poll() is not None: return False
            try:
                mqtt.Client("127.0.0.1", self.port, "ready-check", username=user, password=pw, timeout=2).connect().disconnect()
                return True
            except (OSError, mqtt.MQTTError):
                time.sleep(0.2)
        return False

    def log(self):
        try:
            with open(self.log_path, errors="replace") as f: return f.read()
        except OSError:
            return ""

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try: self.proc.wait(10)
            except subprocess.TimeoutExpired: self.proc.kill(); self.proc.wait()
        self.proc = None

    def close(self):
        self._stop(); shutil.rmtree(self.dir, ignore_errors=True)
