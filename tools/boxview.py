#!/usr/bin/env python3
"""See and drive a Halo box from your desktop, and get code onto it.

A development aid. Screens, keys and status go through OpenWebif on the box
(screen grab, remote control, status) and its stream port, so nothing extra
runs on the box. update and deploy use SSH. Python 3 standard library only;
ffmpeg is used for MP4 output if it is on PATH.

    tools/boxview.py shot                     # screenshot -> out/boxview/
    tools/boxview.py key menu right ok --shot # press keys, then grab
    tools/boxview.py record -s 10             # screen grabs over time (MP4)
    tools/boxview.py clip -s 10               # the live stream, no menus
    tools/boxview.py info                     # channel, standby, image
    tools/boxview.py serve                    # live view on localhost
    tools/boxview.py update --branch main     # box pulls a branch from GitHub
    tools/boxview.py deploy                   # send this working copy

The box address comes from --box or $BOXVIEW_HOST. If OpenWebif needs a
login, set $BOXVIEW_USER and $BOXVIEW_PASSWORD.
"""

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(ROOT, "out", "boxview")
DEFAULT_REPO = "stumarti/MartinEnigma2"
RESTART_GUI = "init 4 && sleep 3 && init 3"

# Linux input key codes, as OpenWebif's /api/remotecontrol expects them.
KEYS = {
	"power": 116, "ok": 352, "exit": 174, "back": 174, "menu": 139,
	"up": 103, "down": 108, "left": 105, "right": 106,
	"red": 398, "green": 399, "yellow": 400, "blue": 401,
	"info": 358, "epg": 365, "help": 138, "text": 388,
	"audio": 392, "video": 393, "tv": 377, "radio": 385,
	"volup": 115, "voldown": 114, "mute": 113,
	"chup": 402, "chdown": 403, "next": 407, "previous": 412,
	"play": 207, "pause": 119, "stop": 128, "record": 167,
	"rewind": 168, "fastforward": 208,
	"0": 11, "1": 2, "2": 3, "3": 4, "4": 5,
	"5": 6, "6": 7, "7": 8, "8": 9, "9": 10,
}


def keyCode(name):
	"""Key name (case-insensitive) or a raw numeric code."""
	name = str(name).lower()
	if name.isdigit() and len(name) > 1:
		return int(name)
	if name in KEYS:
		return KEYS[name]
	raise ValueError("unknown key %r (known: %s, or a numeric code)" % (name, ", ".join(sorted(KEYS))))


class Box:
	"""Thin client for OpenWebif, the stream port and SSH on a box."""

	def __init__(self, host, port=80, streamPort=8001, user=None, password=None, sshUser="root", timeout=15):
		self.host = host
		self.port = port
		self.streamPort = streamPort
		self.sshUser = sshUser
		self.timeout = timeout
		self.auth = None
		if user:
			token = base64.b64encode(("%s:%s" % (user, password or "")).encode()).decode()
			self.auth = "Basic " + token
		# Talk to the box directly, never through a configured proxy.
		self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

	def url(self, path, port=None, **params):
		url = "http://%s:%d%s" % (self.host, port or self.port, path)
		if params:
			url += "?" + urllib.parse.urlencode(params)
		return url

	def open(self, url, timeout=None):
		request = urllib.request.Request(url)
		if self.auth:
			request.add_header("Authorization", self.auth)
		try:
			return self.opener.open(request, timeout=timeout or self.timeout)
		except urllib.error.HTTPError as err:
			if err.code == 401:
				raise SystemExit("OpenWebif wants a login: set BOXVIEW_USER and BOXVIEW_PASSWORD")
			raise

	def get(self, path, **params):
		with self.open(self.url(path, **params)) as response:
			return response.read()

	def getJson(self, path, **params):
		return json.loads(self.get(path, **params))

	def grab(self, mode="all", fmt="jpg", width=1280):
		"""Screen grab. mode: all (video + menus), osd (menus only) or video."""
		# t defeats any caching between grabs.
		return self.get("/grab", format=fmt, mode=mode, r=width, t=int(time.time() * 1000))

	def press(self, name, long=False):
		params = {"command": keyCode(name)}
		if long:
			params["type"] = "long"
		return self.getJson("/api/remotecontrol", **params)

	def status(self):
		return self.getJson("/api/statusinfo")

	def streamUrl(self, sref=None):
		if sref is None:
			sref = self.status().get("currservice_serviceref", "")
		if not sref:
			raise SystemExit("no service is playing (is the box in standby?)")
		return self.url("/" + sref, port=self.streamPort)

	def saveStream(self, path, seconds, sref=None):
		"""Copy the raw transport stream for `seconds`. Returns bytes saved."""
		deadline = time.time() + seconds
		size = 0
		with self.open(self.streamUrl(sref), timeout=seconds + 15) as response, open(path, "wb") as out:
			while time.time() < deadline:
				chunk = response.read(64 * 1024)
				if not chunk:
					break
				out.write(chunk)
				size += len(chunk)
		return size

	def ssh(self, command, stdin=None):
		"""Run a shell command on the box. $BOXVIEW_SSH replaces the ssh binary (tests)."""
		ssh = os.environ.get("BOXVIEW_SSH", "ssh")
		subprocess.run([ssh, "%s@%s" % (self.sshUser, self.host), command], stdin=stdin, check=True)


# ---------------------------------------------------------------- commands

def stamp():
	return time.strftime("%Y%m%d-%H%M%S")


def outPath(args, defaultName):
	path = args.output or os.path.join(args.out_dir, defaultName)
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	return path


def cmdShot(box, args):
	data = box.grab(args.mode, args.format, args.width)
	path = outPath(args, "shot-%s.%s" % (stamp(), args.format))
	with open(path, "wb") as f:
		f.write(data)
	print(os.path.abspath(path))
	return path


def cmdKey(box, args):
	for i, name in enumerate(args.keys):
		if i:
			time.sleep(args.delay)
		box.press(name, long=args.long)
		print("pressed %s" % name)
	if args.shot:
		time.sleep(args.settle)
		args.output = None
		return cmdShot(box, args)
	return None


def cmdRecord(box, args):
	"""Screen grabs at a fixed rate; encoded to MP4 when ffmpeg exists."""
	framesDir = os.path.join(args.out_dir, "record-%s" % stamp())
	os.makedirs(framesDir)
	interval = 1.0 / args.fps
	deadline = time.time() + args.seconds
	count = 0
	while time.time() < deadline:
		started = time.time()
		data = box.grab(args.mode, "jpg", args.width)
		count += 1
		with open(os.path.join(framesDir, "frame_%05d.jpg" % count), "wb") as f:
			f.write(data)
		time.sleep(max(0.0, interval - (time.time() - started)))
	print("%d frames in %s" % (count, os.path.abspath(framesDir)))

	ffmpeg = shutil.which("ffmpeg")
	if args.no_video or not ffmpeg or count == 0:
		if not args.no_video and not ffmpeg:
			print("ffmpeg not found: kept the frames only")
		return framesDir
	path = outPath(args, os.path.basename(framesDir) + ".mp4")
	subprocess.check_call([
		ffmpeg, "-y", "-loglevel", "error", "-framerate", str(args.fps),
		"-i", os.path.join(framesDir, "frame_%05d.jpg"),
		"-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
		"-c:v", "libx264", "-pix_fmt", "yuv420p", path])
	print(os.path.abspath(path))
	return path


def cmdClip(box, args):
	"""Raw recording of the live channel (video only, no menus)."""
	path = outPath(args, "clip-%s.ts" % stamp())
	size = box.saveStream(path, args.seconds, args.sref)
	print("%s (%d KB)" % (os.path.abspath(path), size // 1024))
	return path


def cmdInfo(box, args):
	status = box.status()
	try:
		status["about"] = box.getJson("/api/about").get("info", {})
	except Exception as err:  # Older OpenWebif or restricted; status is enough.
		status["about_error"] = str(err)
	print(json.dumps(status, indent=2, sort_keys=True))
	return status


def cmdUpdate(box, args):
	"""The box downloads a release or a branch from GitHub itself."""
	options = ["sh", "-s", "--"]
	if args.branch:
		options += ["--branch", args.branch]
	if args.repo:
		options += ["--repo", args.repo]
	if args.no_restart:
		options.append("--no-restart")
	with open(os.path.join(ROOT, "tools", "box-update.sh"), "rb") as script:
		box.ssh(" ".join(shellQuote(o) for o in options), stdin=script)


def cmdDeploy(box, args):
	"""Build this working copy's packages and install them on the box."""
	version = args.version or "%s+dev.%s" % (readVersion(), time.strftime("%Y%m%d%H%M%S"))
	with tempfile.TemporaryDirectory() as out:
		subprocess.check_call([sys.executable, os.path.join(ROOT, "tools", "build_ipk.py"),
			"--repo", args.repo or DEFAULT_REPO, "--out", out, "--version", version], stdout=subprocess.DEVNULL)
		packages = sorted(name for name in os.listdir(out) if name.endswith(".ipk"))
		for name in packages:
			with open(os.path.join(out, name), "rb") as f:
				box.ssh("cat > /tmp/%s" % shellQuote(name), stdin=f)
		remote = " ".join("/tmp/" + shellQuote(name) for name in packages)
		command = "opkg install --force-reinstall %s && rm -f %s" % (remote, remote)
		if not args.no_restart:
			command += " && " + RESTART_GUI
		box.ssh(command, stdin=subprocess.DEVNULL)
	print("Deployed %s (%s)" % (version, ", ".join(packages)))
	return version


def readVersion():
	with open(os.path.join(ROOT, "VERSION")) as f:
		return f.read().strip()


def shellQuote(text):
	if text and all(c.isalnum() or c in "@%+=:,./-_" for c in text):
		return text
	return "'" + text.replace("'", "'\\''") + "'"


VIEW_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>boxview</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body{margin:0;background:#111;color:#ddd;font:14px system-ui,sans-serif}
 main{max-width:1280px;margin:0 auto;padding:12px}
 img{width:100%;background:#000;display:block}
 .keys{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
 button{padding:8px 12px;border:0;border-radius:4px;background:#333;color:#eee}
 .red{background:#9f1313}.green{background:#1f771f}
 .yellow{background:#a08500}.blue{background:#18188b}
 #status{opacity:.7}
</style></head><body><main>
<img id="screen" alt="box screen">
<div class="keys">{{BUTTONS}}</div>
<div id="status"></div>
<script>
const img = document.getElementById("screen");
const status = document.getElementById("status");
function refresh() { img.src = "/screen.jpg?t=" + Date.now(); }
img.onload = () => { status.textContent = "Updated " +
  new Date().toLocaleTimeString(); setTimeout(refresh, {{INTERVAL}}); };
img.onerror = () => { status.textContent = "Grab failed, retrying";
  setTimeout(refresh, 3000); };
async function press(k) {
  const r = await fetch("/key/" + k, {method: "POST"});
  status.textContent = r.ok ? "Pressed " + k : "Key failed: " + r.status;
  setTimeout(refresh, 400);
}
refresh();
</script></main></body></html>
"""

VIEW_BUTTONS = ["power", "menu", "exit", "up", "down", "left", "right", "ok",
	"red", "green", "yellow", "blue", "info", "epg", "chup", "chdown", "volup", "voldown"]


def makeViewHandler(box, intervalMs=1000):
	buttons = "".join('<button class="%s" onclick="press(\'%s\')">%s</button>' % (k, k, k) for k in VIEW_BUTTONS)
	page = VIEW_PAGE.replace("{{BUTTONS}}", buttons).replace("{{INTERVAL}}", str(int(intervalMs))).encode()
	grabs = {"/screen.jpg": "all", "/osd.jpg": "osd", "/video.jpg": "video"}

	class Handler(BaseHTTPRequestHandler):
		def send(self, code, body, contentType):
			self.send_response(code)
			self.send_header("Content-Type", contentType)
			self.send_header("Content-Length", str(len(body)))
			self.send_header("Cache-Control", "no-store")
			self.end_headers()
			self.wfile.write(body)

		def fail(self, err):
			self.send(502, ("box error: %s\n" % err).encode(), "text/plain")

		def do_GET(self):
			path = urllib.parse.urlparse(self.path).path
			try:
				if path == "/":
					self.send(200, page, "text/html; charset=utf-8")
				elif path in grabs:
					self.send(200, box.grab(grabs[path]), "image/jpeg")
				elif path == "/info":
					self.send(200, json.dumps(box.status()).encode(), "application/json")
				else:
					self.send(404, b"not found\n", "text/plain")
			except Exception as err:
				self.fail(err)

		def do_POST(self):
			path = urllib.parse.urlparse(self.path).path
			if not path.startswith("/key/"):
				return self.send(404, b"not found\n", "text/plain")
			try:
				box.press(path[len("/key/"):])
				self.send(200, b"ok\n", "text/plain")
			except ValueError as err:
				self.send(400, ("%s\n" % err).encode(), "text/plain")
			except Exception as err:
				self.fail(err)

		def log_message(self, format, *args):
			return

	return Handler


def cmdServe(box, args):
	server = ThreadingHTTPServer((args.bind, args.view_port), makeViewHandler(box, args.interval))
	host, port = server.server_address[:2]
	print("boxview on http://%s:%d/  (screen.jpg, osd.jpg, video.jpg, info, POST key/<name>)  Ctrl-C to stop" % (host, port))
	try:
		server.serve_forever()
	except KeyboardInterrupt:
		pass
	finally:
		server.server_close()


# ---------------------------------------------------------------- CLI

def buildParser():
	parser = argparse.ArgumentParser(prog="boxview", description=__doc__.split("\n\n")[0])
	parser.add_argument("--box", default=os.environ.get("BOXVIEW_HOST"), help="box IP or hostname (default: $BOXVIEW_HOST)")
	parser.add_argument("--port", type=int, default=80, help="OpenWebif port")
	parser.add_argument("--stream-port", type=int, default=8001)
	parser.add_argument("--ssh-user", default="root")
	parser.add_argument("--out-dir", default=DEFAULT_OUT, help="where files go (default: out/boxview)")
	sub = parser.add_subparsers(dest="command", required=True)

	def grabOptions(p):
		p.add_argument("--mode", choices=("all", "osd", "video"), default="all", help="all = video + menus, osd = menus only")
		p.add_argument("--width", type=int, default=1280)

	p = sub.add_parser("shot", help="save a screenshot")
	grabOptions(p)
	p.add_argument("--format", choices=("jpg", "png"), default="png")
	p.add_argument("-o", "--output")
	p.set_defaults(func=cmdShot)

	p = sub.add_parser("key", help="press remote-control keys")
	p.add_argument("keys", nargs="+", help="e.g. menu right ok, or 352")
	p.add_argument("--long", action="store_true", help="long press")
	p.add_argument("--delay", type=float, default=0.5, help="seconds between keys")
	p.add_argument("--shot", action="store_true", help="take a screenshot afterwards")
	p.add_argument("--settle", type=float, default=1.0, help="seconds to wait before that screenshot")
	grabOptions(p)
	p.add_argument("--format", choices=("jpg", "png"), default="png")
	p.set_defaults(func=cmdKey, output=None)

	p = sub.add_parser("record", help="screen grabs over time (to MP4)")
	p.add_argument("-s", "--seconds", type=float, default=10)
	p.add_argument("--fps", type=float, default=2)
	p.add_argument("--no-video", action="store_true", help="keep the frames, don't make an MP4")
	p.add_argument("-o", "--output", help="MP4 path")
	grabOptions(p)
	p.set_defaults(func=cmdRecord)

	p = sub.add_parser("clip", help="record the live stream (no menus)")
	p.add_argument("-s", "--seconds", type=float, default=10)
	p.add_argument("--sref", help="service reference (default: current)")
	p.add_argument("-o", "--output")
	p.set_defaults(func=cmdClip)

	p = sub.add_parser("info", help="current channel, standby, image")
	p.set_defaults(func=cmdInfo)

	p = sub.add_parser("serve", help="live view in a browser")
	p.add_argument("--bind", default="127.0.0.1", help="address to listen on (default: this PC only)")
	p.add_argument("--port", dest="view_port", type=int, default=8765)
	p.add_argument("--interval", type=int, default=1000, help="refresh interval in ms")
	p.set_defaults(func=cmdServe)

	p = sub.add_parser("update", help="box updates Halo from GitHub (SSH)")
	p.add_argument("--branch", help="a branch's latest pushed code (default: latest release)")
	p.add_argument("--repo", help="owner/name (default: the one baked into the installed plugin)")
	p.add_argument("--no-restart", action="store_true", help="don't restart the GUI")
	p.set_defaults(func=cmdUpdate)

	p = sub.add_parser("deploy", help="install this working copy on the box (SSH)")
	p.add_argument("--repo", help="repo baked into the packages (default: %s)" % DEFAULT_REPO)
	p.add_argument("--version", help="package version (default: <VERSION>+dev.<time>)")
	p.add_argument("--no-restart", action="store_true", help="don't restart the GUI")
	p.set_defaults(func=cmdDeploy)
	return parser


def main(argv=None):
	args = buildParser().parse_args(argv)
	if not args.box:
		raise SystemExit("set the box address with --box or BOXVIEW_HOST")
	box = Box(args.box, args.port, args.stream_port, os.environ.get("BOXVIEW_USER"),
		os.environ.get("BOXVIEW_PASSWORD"), args.ssh_user)
	try:
		return args.func(box, args)
	except subprocess.CalledProcessError as err:
		raise SystemExit("command on the box failed (exit %d)" % err.returncode)
	except (urllib.error.URLError, OSError) as err:
		raise SystemExit("can't reach the box at %s: %s" % (args.box, err))


if __name__ == "__main__":
	main()
